import copy
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import fitz
import pandas as pd
import pytest
from typer.testing import CliRunner

from g3pp_benchmark.cli import app
from g3pp_benchmark.scope import (
    AUDIT_FILES, EXCLUDED_FRAGMENT, Scope, ScopePolicy, component_inventory, write_json,
)
from g3pp_benchmark.scoped_pipeline import (
    REVIEW_CHECKS, ScopedCorpus, build_bundle, question_for,
)
from g3pp_benchmark.utils.hashing import sha256_file


def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.fixture
def scoped(tmp_path, monkeypatch):
    # Unit fixtures exercise policy/bundle boundaries, not the independent PDF validator.
    # The real reduced-scope audit separately runs that validator on all frozen pages.
    monkeypatch.setattr(Scope, "verify_frozen_inputs", lambda self: None)
    baseline = tmp_path / "data/interim/baseline"
    excluded = tmp_path / "data/interim/excluded"
    audit = tmp_path / "data/interim/reduced"
    records, pages = [], []
    for i in range(7):
        is_excluded = i == 6
        source = EXCLUDED_FRAGMENT if is_excluded else "included.docx"
        page = 30 if is_excluded else i + 10
        text = f"Term {i}: a concrete and complete definition number {i}."
        raw = "FOOTER\n" + text + "\n"
        record = {
            "document_id": "DOC-TEST", "source_filename": source,
            "source_sha256": ("b" if is_excluded else "a") * 64,
            "specification_type": "TS", "specification_number": "38.523-1",
            "specification_version": "19.0.0", "canonical_pdf_sha256": "c" * 64,
            "canonical_pdf_path": "frozen.pdf", "physical_pdf_page": page, "printed_page": str(page),
            "source_paragraph_index": i + 1, "paragraph_kind": "paragraph",
            "source_text": text, "evidence_text": text, "evidence_id": f"EV-{i}",
            "start_offset_page": 7, "end_offset_page": 7 + len(text),
            "page_text_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "clause": "7.1.13.26" if is_excluded else "3.1", "section_name": "Definitions",
            "accepted_for_review": True, "pdf_provenance_verified": True,
            "technical_qa_eligible": True,
            "normalization_method": "whitespace_ligatures_hard_hyphens_preserved",
        }
        records.append(record)
        pages.append({**record, "page_text": raw})
    pdf_path = tmp_path / "frozen.pdf"
    with fitz.open() as pdf:
        for page_number in range(1, 31):
            page = pdf.new_page()
            record = next((r for r in records if r["physical_pdf_page"] == page_number), None)
            if record:
                page.insert_text((50, 40), "FOOTER")
                page.insert_text((50, 80), record["source_text"])
        pdf.save(pdf_path)
    for record in [*records, *pages]:
        record["canonical_pdf_sha256"] = sha256_file(pdf_path)
    for folder, rows, page_subset in (
        (baseline, records, pages), (excluded, records[-1:], pages[-1:]),
        (audit, records[:-1], pages[:-1]),
    ):
        folder.mkdir(parents=True)
        for filename in AUDIT_FILES:
            (folder / filename).write_bytes(b"fixture")
        pd.DataFrame(page_subset).to_parquet(folder / "page_text.parquet")
        write_rows(folder / "evidence_passages.jsonl", rows)
        write_rows(folder / "unresolved_passages.jsonl", [])
        write_rows(folder / "markdown_pdf_alignment.jsonl", [
            {**r, "markdown_text": r["source_text"], "markdown_path": "frozen.md",
             "markdown_sha256": "d" * 64, "markdown_block_index": index}
            for index, r in enumerate(rows, 1)
        ])
    pins = {str(folder / name): sha256_file(folder / name)
            for folder in (baseline, excluded) for name in AUDIT_FILES}
    for name in ("data/input/source_manifest.csv", "data/interim/pilot_conversion_results.json",
                 "config/benchmark.yaml"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
        pins[str(path)] = sha256_file(path)
    policy = ScopePolicy(
        policy_id="rel19-reduced-scope-v1", schema_version=1, excluded_fragment=EXCLUDED_FRAGMENT,
        exclusion_reason="Historical 81.25% coverage", baseline_audit=str(baseline),
        exclusion_baseline=str(excluded), pinned_files=pins,
        included_components=[c for c in component_inventory(baseline)
                             if c.source_filename != EXCLUDED_FRAGMENT],
        minimum_coverage=.95, pilot_size=5, minimum_human_reviewers=2,
        review_policy="Two distinct humans approve each question before scaling.",
    )
    policy_path = tmp_path / "policy.json"
    write_json(policy_path, policy.model_dump(mode="json"))
    independent_path = audit / "independent_validation/revalidation_results.json"
    independent_path.parent.mkdir()
    hashes = {name: sha256_file(audit / name) for name in AUDIT_FILES}
    write_json(independent_path, {"passed": True, "failure_counts": {}, "input_sha256": hashes})
    write_json(audit / "scope_validation.json", {
        "policy_sha256": sha256_file(policy_path), "passed": True,
        "included_denominators_and_acceptances_unchanged": True,
        "included_fragments": {"included.docx": {"source_coverage": 1, "markdown_coverage": 1}},
        "audit_hashes": hashes, "independent_validation_sha256": sha256_file(independent_path),
    })
    bundle = tmp_path / "bundle"
    build_bundle(policy_path, audit, bundle)
    return policy_path, bundle, audit, records


def approved_fixture(corpus):
    review = json.loads((corpus.path / "review_template.json").read_text())
    for item in review["reviews"]:
        for index, reviewer in enumerate(item["reviewers"]):
            reviewer.update({
                "reviewer_id": f"unit-test-human-{index}", "reviewed_at": "2026-01-01T10:00:00+00:00",
                "human_attestation": True, "decision": "approve",
                **{key: True for key in REVIEW_CHECKS},
            })
    path = corpus.path.parent / "synthetic-review.json"
    write_json(path, review)
    return path


def test_build_retrieval_graph_and_raw_offsets(scoped):
    policy, bundle, _, records = scoped
    corpus = ScopedCorpus(policy, bundle)
    assert len(corpus.rows) == 6
    assert len(corpus.generate()) == 5
    assert corpus.leakage_controls()["passed"]
    for row in corpus.retrieve("concrete definition"):
        assert row["source_filename"] == "included.docx"
        assert 10 <= row["physical_pdf_page"] <= 15
    assert corpus.graph("definition")[0]["predicate"] == "defined_by"
    pages = json.loads((bundle / "raw_pages.json").read_text())
    for q in corpus.generate():
        row = corpus.select(q["evidence_id"])
        page = next(p for p in pages if p["physical_pdf_page"] == row["physical_pdf_page"])
        assert page["page_text"].startswith("FOOTER\n")
        assert page["page_text"][q["answer_start_offset_page"]:q["answer_end_offset_page"]] == q["answer"]
        assert row["start_offset_page"] == 7
    assert records[-1]["evidence_id"] not in corpus.rows


def test_excluded_source_pages_queries_and_question_injection_rejected(scoped):
    policy, bundle, _, records = scoped
    corpus = ScopedCorpus(policy, bundle)
    for row in (
        records[-1], {**records[0], "physical_pdf_page": 30},
        {**records[0], "source_sha256": records[-1]["source_sha256"]},
        {**records[0], "evidence_spans": [{"physical_pdf_page": 30}]},
    ):
        with pytest.raises(ValueError):
            corpus.scope.require_record(row)
        with pytest.raises(ValueError):
            question_for(corpus.scope, row)
    for query in (EXCLUDED_FRAGMENT.upper(), "Explain clause 7.1.13.26", records[-1]["source_text"]):
        with pytest.raises(ValueError):
            corpus.retrieve(query)
        with pytest.raises(ValueError):
            corpus.graph(query)
    with pytest.raises(ValueError):
        corpus.select(records[-1]["evidence_id"])


def test_scope_pins_and_allowlist_cannot_be_weakened(scoped):
    policy, _, _, _ = scoped
    original = json.loads(policy.read_text())
    weakened = copy.deepcopy(original)
    weakened["included_components"].append({
        **weakened["included_components"][0], "source_filename": EXCLUDED_FRAGMENT,
    })
    policy.write_text(json.dumps(weakened))
    with pytest.raises(ValueError, match="Allowlist"):
        Scope(policy)
    policy.write_text(json.dumps(original))
    Path(original["baseline_audit"], "evidence_passages.jsonl").write_text("tampered\n")
    with pytest.raises(ValueError, match="Pinned"):
        Scope(policy)


def test_no_human_approval_blocks_scaling_and_scoring(scoped):
    policy, bundle, _, _ = scoped
    corpus = ScopedCorpus(policy, bundle)
    with pytest.raises(ValueError, match="Human-reviewed"):
        corpus.generate(6)
    with pytest.raises(ValueError, match="distinct named human"):
        corpus.generate(6, bundle / "review_template.json")
    with pytest.raises(ValueError):
        corpus.score([], bundle / "review_template.json")
    output = bundle.parent / "must-not-exist.json"
    result = CliRunner().invoke(app, [
        "scoped-generate", "--policy", str(policy), "--bundle", str(bundle),
        "--output", str(output), "--count", "6",
    ])
    assert result.exit_code == 1
    assert not output.exists()


def test_synthetic_review_unlocks_candidates_not_gold_and_scoring_is_bound(scoped):
    policy, bundle, _, records = scoped
    corpus = ScopedCorpus(policy, bundle)
    reviews = approved_fixture(corpus)
    assert len(corpus.generate(6, reviews)) == 6
    assert all(not q["gold_ready"] for q in corpus.generate(6, reviews))
    predictions = [
        {key: q[key] for key in ("question_id", "evidence_id", "answer")}
        for q in corpus.generate()
    ]
    assert corpus.score(predictions, reviews)["score"] == 1
    predictions[0]["answer"] = "a wrong answer"
    assert corpus.score(predictions, reviews)["score"] == .8
    predictions[0]["answer"] = records[-1]["source_text"]
    with pytest.raises(ValueError, match="excluded"):
        corpus.score(predictions, reviews)
    predictions[0]["evidence_id"] = records[-1]["evidence_id"]
    with pytest.raises(ValueError, match="Evidence ID"):
        corpus.score(predictions, reviews)
    with pytest.raises(ValueError, match="missing, duplicate"):
        corpus.score(predictions[:-1], reviews)


@pytest.mark.parametrize("mutation", ["duplicate_reviewer", "rejected", "question_changed", "missing"])
def test_review_conflicts_and_stale_bindings_rejected(scoped, mutation):
    policy, bundle, _, _ = scoped
    corpus = ScopedCorpus(policy, bundle)
    path = approved_fixture(corpus)
    value = json.loads(path.read_text())
    item = value["reviews"][0]
    if mutation == "duplicate_reviewer":
        item["reviewers"][1]["reviewer_id"] = item["reviewers"][0]["reviewer_id"].upper()
    elif mutation == "rejected":
        item["reviewers"][1]["decision"] = "reject"
    elif mutation == "question_changed":
        item["question_sha256"] = "0" * 64
    else:
        value["reviews"].pop()
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        corpus.generate(6, path)


@pytest.mark.parametrize("target", ["index", "audit"])
def test_post_validation_tampering_rejected(scoped, target):
    policy, bundle, audit, _ = scoped
    if target == "index":
        with sqlite3.connect(bundle / "index.sqlite") as connection:
            connection.execute("INSERT INTO retrieval VALUES ('EV-excluded', 'excluded text')")
    else:
        with (audit / "evidence_passages.jsonl").open("a") as stream:
            stream.write("{}\n")
    with pytest.raises(ValueError, match="changed"):
        ScopedCorpus(policy, bundle)


def test_quick_review_form_keeps_bindings_pending_and_preserves_bundle(scoped):
    policy, bundle, _, _ = scoped
    before = {p.name: sha256_file(p) for p in bundle.iterdir() if p.is_file()}
    output = bundle.parent / "quick-review.html"
    result = CliRunner().invoke(app, [
        "scoped-review-form", "--policy", str(policy), "--bundle", str(bundle),
        "--output", str(output),
    ])
    assert result.exit_code == 0, result.output
    rendered = output.read_text()
    data = json.loads(re.search(
        r'<script id="review-data" type="application/json">(.*?)</script>', rendered, re.S,
    ).group(1))
    assert data["template"] == json.loads((bundle / "review_template.json").read_text())
    assert data["questions"] == json.loads((bundle / "pilot.json").read_text())["questions"]
    assert all(r["decision"] == "pending"
               for item in data["template"]["reviews"] for r in item["reviewers"])
    assert all(url.startswith("file:///") and "#page=" in url for url in data["pdf_urls"])
    assert len(data["images"]["previews"]) == 5
    assert all(p["evidence_rectangles"] and p["answer_rectangles"]
               for p in data["images"]["previews"])
    assert before == {p.name: sha256_file(p) for p in bundle.iterdir() if p.is_file()}
    protected = CliRunner().invoke(app, [
        "scoped-review-form", "--policy", str(policy), "--bundle", str(bundle),
        "--output", str(bundle / "review.html"),
    ])
    assert protected.exit_code == 1
    assert sha256_file(bundle / "review.html") == before["review.html"]


def test_quick_review_embedded_text_cannot_close_script(scoped):
    from g3pp_benchmark.review_form import render_review_form
    policy, bundle, _, _ = scoped
    corpus = ScopedCorpus(policy, bundle)
    malicious = '</script><script>alert("not executed")</script>'
    corpus.pilot["questions"][0]["question"] = malicious
    rendered = render_review_form(corpus)
    assert malicious not in rendered
    data = json.loads(re.search(
        r'<script id="review-data" type="application/json">(.*?)</script>', rendered, re.S,
    ).group(1))
    assert data["questions"][0]["question"] == malicious


@pytest.mark.skipif(shutil.which("node") is None, reason="Browser script checks require Node.js")
def test_quick_review_javascript_merge_export_matches_python_gate(scoped):
    from g3pp_benchmark.review_form import render_review_form
    policy, bundle, _, _ = scoped
    corpus = ScopedCorpus(policy, bundle)
    rendered = bundle.parent / "javascript-fixture.html"
    rendered.write_text(render_review_form(corpus))
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("review_form_checks.cjs")), str(rendered)],
        check=True, capture_output=True, text=True,
    )
    exported = bundle.parent / "test-only-export.json"
    exported.write_text(result.stdout)
    assert corpus.require_reviews(exported)["passed"]


def test_pdf_highlight_uses_offsets_not_first_text_occurrence():
    from g3pp_benchmark.review_form import span_rectangles
    from g3pp_benchmark.validation.legacy_equations import glyphs
    with fitz.open() as pdf:
        page = pdf.new_page()
        text = "Repeated definition"
        page.insert_text((50, 60), text)
        page.insert_text((50, 160), text)
        raw = page.get_text("text", sort=False)
        start = raw.rindex(text)
        rectangles = span_rectangles(page, raw, glyphs(page), start, start + len(text))
        assert len(rectangles) == 1
        assert rectangles[0][0] == 50
        assert 140 < rectangles[0][1] < 160 < rectangles[0][3]


@pytest.mark.parametrize("field,value", [("start_offset_page", 0), ("page_text_sha256", "0" * 64)])
def test_pdf_preview_refuses_stale_citation(scoped, field, value):
    from g3pp_benchmark.review_form import render_review_form
    policy, bundle, _, _ = scoped
    corpus = ScopedCorpus(policy, bundle)
    corpus.pilot["questions"][0]["citation"][field] = value
    with pytest.raises(ValueError, match="exact frozen page slice"):
        render_review_form(corpus)
