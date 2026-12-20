import csv
import hashlib
import json
import subprocess

import fitz
import pytest

from g3pp_benchmark import review100 as review
from g3pp_benchmark import review100_precheck as precheck
from g3pp_benchmark import review100_single as single
from g3pp_benchmark.utils.hashing import sha256_file


@pytest.fixture
def pack(tmp_path):
    (tmp_path / "items").mkdir()
    items = [
        {
            "item_id": f"R19-test-{n}",
            "question": f"Question {n} <script>alert(1)</script>",
            "reference_answer": "Answer & conditions",
            "specification_number": "38.104",
            "question_type": "single-passage",
            "required_answer_facts": [
                {"fact_id": "F1", "text": "Answer & conditions", "support_groups": [["EV-test"]]},
            ],
            "rubric": {
                "acceptable_equivalents": "Equivalent wording",
                "material_errors": "Wrong units",
            },
            "table_context": None,
            "evidence": [],
            "revision_flags": [],
        }
        for n in range(2)
    ]
    (tmp_path / "draft_items.jsonl").write_text(
        "".join(json.dumps(i) + "\n" for i in items),
        encoding="utf-8",
    )
    (tmp_path / "validation_summary.json").write_text(
        json.dumps(
            {
                "pack_id": "test-pack",
                "draft_items_sha256": sha256_file(tmp_path / "draft_items.jsonl"),
            }
        ),
        encoding="utf-8",
    )
    review.review_rows(tmp_path, items, create=True)
    return tmp_path, items


def save_reviews(path, rows):
    with (path / "review.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=review.FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def test_regeneration_preserves_exact_csv_and_escapes_text(pack):
    path, items = pack
    rows = review.review_rows(path, items)
    rows[0].update(
        overall_verdict="Revise",
        reviewer_id="sole reviewer",
        reason='Threshold wrong, "check units"',
        suggested_correction="Use < not <=",
    )
    save_reviews(path, rows)
    original = (path / "review.csv").read_bytes()
    review.regenerate(path)
    review.regenerate(path)
    assert (path / "review.csv").read_bytes() == original
    page = (path / "items/R19-test-0.html").read_text()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Use &lt; not &lt;=" in page
    assert "Revise: 1" in (path / "index.html").read_text()
    with (path / "draft_items.jsonl").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="Draft changed"):
        review.regenerate(path)
    assert (path / "review.csv").read_bytes() == original


@pytest.mark.parametrize(
    "change, message",
    [
        ("duplicate", "missing, duplicate or unknown"),
        ("hash", "stale"),
        ("verdict", "invalid verdict"),
    ],
)
def test_review_identity_and_verdict_are_fail_closed(pack, change, message):
    path, items = pack
    rows = review.review_rows(path, items)
    if change == "duplicate":
        rows[1] = rows[0]
    elif change == "hash":
        rows[0]["item_sha256"] = "stale"
    else:
        rows[0]["overall_verdict"] = "Automatically approved"
    save_reviews(path, rows)
    with pytest.raises(ValueError, match=message):
        review.review_rows(path, items)


def test_repeated_text_uses_exact_offsets_and_rendering_keeps_pdf_unchanged(tmp_path):
    path = tmp_path / "source.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((70, 80), "row A: 10 MHz")
        page.insert_text((70, 140), "row B: 10 MHz")
        pdf.save(path)
    original = sha256_file(path)
    with fitz.open(path) as pdf:
        page = pdf[0]
        raw = page.get_text("text", sort=False)
        hashed = hashlib.sha256(raw.encode()).hexdigest()
        start = raw.rindex("10 MHz")
        span = {
            "start_offset_page": start,
            "end_offset_page": start + 6,
            "evidence_text": "10 MHz",
            "page_text_sha256": hashed,
        }
        persisted = {"page_text": raw, "page_text_sha256": hashed}
        _, boxes = review.verify_slice(page, persisted, span)
        assert boxes[0][1] > 120
        first = {
            **span,
            "start_offset_page": raw.index("10 MHz"),
            "end_offset_page": raw.index("10 MHz") + 6,
        }
        _, first_boxes = review.verify_slice(page, persisted, first)
        image = review.render_images(
            page, boxes, tmp_path / "images", "second-row", {"EV-context": first_boxes}
        )
        assert image["context_highlight_boxes"] == {"EV-context": first_boxes}
        assert image["crop_bounds"][1] < first_boxes[0][1]
        assert all(
            (tmp_path / "images" / image[k]).exists()
            for k in ("full_page", "highlighted_page", "crop")
        )
        assert not list(page.annots())
        assert page.get_text("text", sort=False) == raw
        span["end_offset_page"] += 1
        with pytest.raises(ValueError, match="offset mismatch"):
            review.verify_slice(page, persisted, span)
    assert sha256_file(path) == original


def test_approved_export_requires_complete_single_human_review(pack, tmp_path, monkeypatch):
    path, items = pack
    monkeypatch.setattr(review, "validate", lambda _: {"passed": True})
    destination = tmp_path / "held-out-v1"
    with pytest.raises(ValueError, match="No human-approved"):
        review.export_approved(path, destination, "v1")
    rows = review.review_rows(path, items)
    rows[0].update(overall_verdict="Approved", reviewer_id="human", review_date="2026-12-12")
    save_reviews(path, rows)
    with pytest.raises(ValueError, match="Finish reviewing"):
        review.export_approved(path, destination, "v1")
    rows[1]["overall_verdict"] = "Rejected"
    save_reviews(path, rows)
    with pytest.raises(ValueError, match="five Pass"):
        review.export_approved(path, destination, "v1")
    rows[0].update({k: "Pass" for k in review.CHECKS})
    save_reviews(path, rows)
    review.export_approved(path, destination, "v1")
    try:
        exported = list(review.read_rows(destination / "held_out.jsonl"))
        assert exported == [items[0]]
        manifest = review.read_json(destination / "freeze_manifest.json")
        assert manifest["held_out_sha256"] == sha256_file(destination / "held_out.jsonl")
        assert manifest["review_decisions"] == [rows[0]]
        assert not (destination / "held_out.jsonl").stat().st_mode & 0o222
        with pytest.raises(FileExistsError):
            review.export_approved(path, destination, "v2")
    finally:
        destination.chmod(0o755)


@pytest.fixture
def single_pack(pack):
    path, items = pack
    pdf_path = path / "frozen.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((72, 72), "Verified text")
        page.get_pixmap().save(path / "preview.png")
        pdf.save(pdf_path)
    evidence = {
        "evidence_id": "EV-test",
        "clause": "1.2",
        "section_name": "Verified clause",
        "source_filename": "source.docx",
        "official_document_url": "",
        "official_archive_url": "https://www.3gpp.org/example.zip",
        "canonical_pdf_filename": pdf_path.name,
        "canonical_pdf_sha256": sha256_file(pdf_path),
        "absolute_pdf_path": str(pdf_path),
        "source_table_cell": None,
        "page_slices": [
            {
                "physical_pdf_page": 1,
                "printed_page_label": "",
                "start_offset_page": 0,
                "end_offset_page": 13,
                "evidence_text": "<b>text & evidence</b>",
                "pdf_page_uri": pdf_path.as_uri() + "#page=1",
                "absolute_pdf_path": str(pdf_path),
                "page_text_sha256": "example",
                "images": {
                    "crop": "preview.png",
                    "highlighted_page": "preview.png",
                    "full_page": "preview.png",
                },
            }
        ],
    }
    for item in items:
        item["evidence"] = [evidence]
    (path / "draft_items.jsonl").write_text(
        "".join(json.dumps(i) + "\n" for i in items),
        encoding="utf-8",
    )
    rows = list(review.read_rows(path / "draft_items.jsonl"))
    saved = [
        {
            "item_id": i["item_id"],
            "item_sha256": review.digest(i),
            "overall_verdict": "Revise",
            "reviewer_id": "human",
            "reason": "Preserve < my correction",
        }
        for i in rows
    ]
    save_reviews(path, saved)
    (path / "index.html").write_text("<html>Original dashboard</html>")
    (path / "validation_summary.json").write_text(
        json.dumps(
            {
                "automated_validation": {"passed": True},
                "draft_items_sha256": sha256_file(path / "draft_items.jsonl"),
                "input_paths_sha256": {},
                "image_sha256": {"preview.png": sha256_file(path / "preview.png")},
            }
        )
    )
    return path, items


def test_single_page_scopes_repeated_evidence_and_preserves_decisions(single_pack):
    path, items = single_pack
    original = {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}
    output = single.write_single_page(path)
    single.write_single_page(path)
    text = output.read_text()
    assert text.count('class="answer-column"') == len(items)
    assert text.count('class="evidence-column"') == len(items)
    assert text.count('class="reference"') == len(items)
    assert text.count('class="verification"') == len(items)
    assert text.count('class="check-row"') == len(items) * len(review.CHECKS)
    assert "&lt;b&gt;text &amp; evidence&lt;/b&gt;" in text
    assert "Preserve &lt; my correction" in text
    assert "Revise: 2" in text
    assert 'src="preview.png"' in text
    parser = single.PageLinks()
    parser.feed(text)
    for item in items:
        assert f"{item['item_id']}--EV-test" in parser.ids
    assert all(link[1:] in parser.ids for link in parser.links if link.startswith("#"))
    assert all((path / name).read_bytes() == content for name, content in original.items())
    saved = output.read_bytes()
    alternate = single.write_single_page(path, output_name="all_questions_prechecked.html")
    assert alternate.read_bytes() == saved
    assert output.read_bytes() == saved
    with pytest.raises(ValueError, match="HTML filename"):
        single.write_single_page(path, output_name="review.csv")


@pytest.mark.parametrize(
    "printed, label",
    [
        ("5176", "Document page 5176"),
        ("", "Document page unknown"),
        ("A <1> & 2", "Document page A &lt;1&gt; &amp; 2"),
    ],
)
def test_page_labels_agree_without_changing_physical_link(single_pack, printed, label):
    _, items = single_pack
    evidence = items[0]["evidence"][0]
    span = evidence["page_slices"][0]
    uri = span["pdf_page_uri"].split("#")[0] + "#page=5290"
    span.update(physical_pdf_page=5290, printed_page_label=printed, pdf_page_uri=uri)
    text = single.evidence_card(items[0], evidence)
    assert f"<h4>{label}</h4>" in text
    assert f'<a href="{uri}">Open {label} in frozen.pdf</a>' in text
    assert f'alt="Evidence crop - {label}"' in text
    assert "PDF page 5290" not in text
    assert "Physical PDF page" not in text
    for kind in ("Highlighted full page", "Unannotated full page"):
        assert f"<summary>{kind} - {label}</summary>" in text
        assert f'alt="{kind} - {label}"' in text
    parser = single.PageLinks()
    parser.feed(text)
    assert all(link == uri for link in parser.links if link.startswith("file:"))


@pytest.mark.parametrize(
    "filename, message",
    [
        ("draft_items.jsonl", "Draft items changed"),
        ("preview.png", "Validated screenshot changed"),
        ("frozen.pdf", "Frozen PDF changed"),
    ],
)
def test_single_page_rejects_stale_assets_without_replacing_view(single_pack, filename, message):
    path, _ = single_pack
    output = single.write_single_page(path)
    original = output.read_bytes()
    with (path / filename).open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match=message):
        single.write_single_page(path)
    assert output.read_bytes() == original


def test_browser_csv_roundtrip_and_fail_closed_import(single_pack):
    path, items = single_pack
    rows = review.review_rows(path, items)
    for row in rows:
        row["review_date"] = "2026-12-13T07:00:00Z"
    rows[0]["reason"] = 'Quoted "reason", with comma\r\nand Unicode: \u03bc'
    rows[0]["suggested_correction"] = "</script><img src=x onerror=alert(1)>"
    payload = {
        "fields": review.FIELDS,
        "checks": review.CHECKS,
        "statuses": review.STATUSES,
        "rows": rows,
    }
    program = (
        single.CSV_LOGIC
        + r"""
const assert=require('node:assert/strict');
const p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const csv=serializeCSV(p.rows,p.fields);
assert.deepEqual(validateReviewRows('\uFEFF'+csv,p),p.rows);
assert.deepEqual(validateReviewRows(serializeCSV([...p.rows].reverse(),p.fields),p),p.rows);
function reject(change,pattern){
  const copy=structuredClone(p.rows);change(copy);
  assert.throws(()=>validateReviewRows(serializeCSV(copy,p.fields),p),pattern);
}
reject(r=>r[0].item_sha256='different',/stale/);
reject(r=>r[1].item_id=r[0].item_id,/duplicate/);
reject(r=>r.pop(),/exactly one row/);
reject(r=>r[0].overall_verdict='Approved',/five Pass/);
reject(r=>r[0].reviewer_id='',/reviewer identity/);
reject(r=>r[0].review_date='not-a-date',/ISO review date/);
reject(r=>r[1].reviewer_id='another human',/multiple reviewers/);
reject(r=>r[0].question_clarity='Maybe',/blank, Pass or Fail/);
assert.throws(()=>parseCSV('"unterminated'),/Unclosed/);
assert.throws(()=>parseCSV('"value"extra'),/Unexpected/);
const approved=structuredClone(p.rows);
approved[0].overall_verdict='Approved';approved[0].suggested_correction='';
p.checks.forEach(k=>approved[0][k]='Pass');
assert.equal(validateReviewRows(serializeCSV(approved,p.fields),p)[0].overall_verdict,'Approved');
console.log('CSV roundtrip, approved review and invalid imports checked');
"""
    )
    result = subprocess.run(
        ["node", "-e", program],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    text = single.render_single_page(items, rows)
    assert "</script><img" not in text
    assert "\\u003c/script>" in text


def test_automated_prefills_preserve_human_entries_and_require_confirmation(single_pack):
    path, items = single_pack
    rows = review.review_rows(path, items)
    rows[0].update(overall_verdict="Pending", question_clarity="Fail")
    checks = {
        key: {"status": "Pass", "reason": "Test recommendation"} for key in review.CHECKS
    }
    reports = {row["item_id"]: {"checks": checks} for row in rows}
    program = (
        single.PREFILL_LOGIC
        + r"""
const assert=require('node:assert/strict');
const p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const original=JSON.stringify(p.rows);
const filled=prefillReviewRows(p.rows,p.keys,p.reports);
assert.equal(JSON.stringify(p.rows),original);
assert.equal(filled[0].question_clarity,'Fail');
assert.equal(filled[0].reference_answer_correctness,'Pass');
assert.equal(filled[0].overall_verdict,'Pending');
assert.equal(filled[0].reviewer_id,p.rows[0].reviewer_id);
assert.equal(filled[0].review_date,p.rows[0].review_date);
assert.deepEqual(filled[1],p.rows[1]);
const report=structuredClone(p.reports[p.rows[0].item_id]);
assert.match(precheckApprovalError(filled[0],report,false),/Personally verify/);
assert.equal(precheckApprovalError(filled[0],report,true),'');
report.checks.evidence_sufficiency.status='Unresolved';
const pending={...p.rows[0],evidence_sufficiency:'',reason:''};
assert.match(precheckApprovalError(pending,report,true),/Explain/);
pending.reason='Human inspected the missing context';
assert.equal(precheckApprovalError(pending,report,true),'');
report.checks.citation_and_screenshot_accuracy.status='Fail';
assert.match(precheckApprovalError(pending,report,true),/Citation verification failed/);
const suggestions=prefillReviewRows([pending],p.keys,{[pending.item_id]:report});
assert.equal(suggestions[0].evidence_sufficiency,'');
assert.equal(suggestions[0].citation_and_screenshot_accuracy,'Fail');
"""
    )
    result = subprocess.run(
        ["node", "-e", program],
        input=json.dumps({"rows": rows, "keys": review.CHECKS, "reports": reports}),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_precheck_render_is_bound_and_never_changes_csv(single_pack):
    path, items = single_pack
    semantic = path / "semantic.json"
    semantic.write_text("{}")
    report = {
        "schema_version": 1,
        "automated_only": True,
        "draft_items_sha256": sha256_file(path / "draft_items.jsonl"),
        "input_sha256": {str(semantic): sha256_file(semantic)},
        "provenance_checks": {"passed": True},
        "items": [
            {
                "item_id": item["item_id"],
                "item_sha256": review.digest(item),
                "checks": {
                    key: {"status": "Pass", "reason": "Test <reason> & context"}
                    for key in review.CHECKS
                },
                "findings": [],
            }
            for item in items
        ],
    }
    (path / "prechecks.json").write_text(json.dumps(report))
    before = (path / "review.csv").read_bytes()
    output = single.write_single_page(path)
    rendered = output.read_bytes()
    assert b"Automated: Pass" in rendered
    assert b"Test &lt;reason&gt; &amp; context" in rendered
    assert b'class="confirm-prechecks"' in rendered
    assert (path / "review.csv").read_bytes() == before
    report["items"][0]["item_sha256"] = "stale"
    with pytest.raises(ValueError, match="stale items"):
        precheck.check_entries(report, items, review.CHECKS)
    semantic.write_text('{"changed": true}')
    with pytest.raises(ValueError, match="Precheck input changed"):
        single.write_single_page(path)
    assert output.read_bytes() == rendered
    with pytest.raises(FileNotFoundError, match="Requested precheck"):
        single.write_single_page(path, path / "missing.json")


def test_fresh_render_detects_wrong_screenshot_with_same_dimensions(tmp_path):
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((70, 100), "Verified paragraph")
        boxes = [list(page.search_for("Verified paragraph")[0])]
        image = review.render_images(page, boxes, tmp_path, "source")
        span = {"images": image, "printed_page_label": ""}
        assert precheck.verify_visuals(page, span, tmp_path, tmp_path / "fresh") == []
        full = tmp_path / image["full_page"]
        pix = fitz.Pixmap(str(full))
        pix.clear_with(255)
        pix.save(full)
        failures = precheck.verify_visuals(page, span, tmp_path, tmp_path / "fresh")
        assert failures == ["full_page does not match a fresh rendering of the cited page"]


def test_legacy_validation_does_not_rewrite_historical_summary(pack, monkeypatch):
    path, _ = pack
    before = (path / "validation_summary.json").read_bytes()

    def writing_validator(temporary):
        (temporary / "validation_summary.json").write_text('{"new":true}')
        assert (temporary / "review.csv").read_bytes() == (path / "review.csv").read_bytes()
        return {"passed": True}

    monkeypatch.setattr(precheck, "validate", writing_validator)
    assert precheck.validate_without_changes(path) == {"passed": True}
    assert (path / "validation_summary.json").read_bytes() == before


def test_semantic_decisions_cannot_be_rebound_to_changed_drafts(pack):
    path, items = pack
    decisions = path / "decisions.json"
    decisions.write_text(json.dumps({
        "draft_items_sha256": sha256_file(path / "draft_items.jsonl"),
        "check_order": list(precheck.SEMANTIC_CHECKS),
        "limitations": ["AI recommendations only"],
        "items": [
            [i["item_id"], "PPUF", "Clear scope", "Supported answer",
             "Missing context", "Extraneous required fact"] for i in items
        ],
    }))
    output = path / "semantic.json"
    precheck.bind_semantic_decisions(path, decisions, output)
    bound = precheck.check_entries(review.read_json(output), items, precheck.SEMANTIC_CHECKS)
    assert bound[items[0]["item_id"]]["checks"]["evidence_sufficiency"]["status"] == "Unresolved"
    assert bound[items[0]["item_id"]]["checks"]["rubric_quality"]["status"] == "Fail"
    with pytest.raises(FileExistsError):
        precheck.bind_semantic_decisions(path, decisions, output)
    with (path / "draft_items.jsonl").open("a") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="different drafts"):
        precheck.bind_semantic_decisions(path, decisions, path / "other.json")


def test_disk_snapshot_contains_complete_approved_records_and_restores_reviews(single_pack):
    path, items = single_pack
    payload = {
        "rows": review.review_rows(path, items), "items": items,
        "fields": review.FIELDS, "checks": review.CHECKS, "statuses": review.STATUSES,
        "prechecks": {},
    }
    program = single.CSV_LOGIC + single.AUTOSAVE_LOGIC + r"""
const assert=require('node:assert/strict');
const p=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const rows=structuredClone(p.rows);
rows.forEach(r=>{r.overall_verdict='Pending';r.review_date=''});
rows[0].overall_verdict='Approved';
rows[0].reviewer_id='fixture-reviewer';rows[0].review_date='2026-12-13T03:00:00Z';
rows[0].suggested_correction='';p.checks.forEach(k=>rows[0][k]='Pass');
const saved=reviewSnapshot(rows,p,'file:///fixture-review.html');
assert.equal(saved.approved_records.length,1);
const approved=saved.approved_records[0];
assert.equal(approved.reference_answer,p.items[0].reference_answer);
assert.deepEqual(approved.evidence,p.items[0].evidence);
assert.deepEqual(approved.rubric,p.items[0].rubric);
assert.equal(approved.review.reviewer_id,'fixture-reviewer');
assert.deepEqual(restoreDiskRows(JSON.stringify(saved),p),rows);
rows[0].overall_verdict='Pending';rows[0].review_date='';
assert.equal(reviewSnapshot(rows,p,'file:///fixture-review.html').approved_records.length,0);
saved.review_rows[0].item_sha256='stale';
assert.throws(()=>restoreDiskRows(JSON.stringify(saved),p),/stale/);
delete saved.review_rows[0].reviewer_id;
assert.throws(()=>restoreDiskRows(JSON.stringify(saved),p),/Unsupported/);
"""
    result = subprocess.run(
        ["node", "-e", program], input=json.dumps(payload), text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    page = single.render_single_page(items, payload["rows"])
    assert 'id="enable-disk"' in page
    assert "review_results.json" in page


def test_disk_autosave_serializes_writes_and_reports_failure():
    program = single.AUTOSAVE_LOGIC + r"""
const assert=require('node:assert/strict');
(async()=>{
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  const writes=[],statuses=[];
  const enqueue=autosaveQueue(async snapshot=>{
    writes.push(snapshot);if(snapshot===1)await gate;
  },status=>statuses.push(status));
  const done=enqueue(1);enqueue(2);enqueue(3);release();await done;
  assert.deepEqual(writes,[1,3]);
  assert.equal(statuses.at(-1),'saved');
  assert.equal(statuses.filter(s=>s==='saved').length,1);
  let fail=true;
  const errors=[];
  const retry=autosaveQueue(async()=>{
    if(fail)throw Error('Permission revoked');
  },(status,error)=>errors.push([status,error?.message]));
  await retry(4);
  assert.deepEqual(errors.at(-1),['error','Permission revoked']);
  assert(!errors.some(([status])=>status==='saved'));
  fail=false;await retry(5);assert.equal(errors.at(-1)[0],'saved');
  let contents='previous',staged,aborted=0;
  const handle={
    getFile:async()=>({text:async()=>contents}),
    createWritable:async options=>{
      assert.equal(options.mode,'exclusive');
      return {write:async text=>{staged=text},close:async()=>{contents=staged},
              abort:async()=>{aborted++}};
    }
  };
  await writeDiskSnapshot(handle,'previous','next');
  assert.equal(contents,'next');
  await assert.rejects(writeDiskSnapshot(handle,'previous','stale'),/another tab/);
  assert.equal(contents,'next');assert.equal(aborted,1);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", program], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
