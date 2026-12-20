"""Offline additional-question pack with fail-closed held-out exclusions.

Run ``python -m g3pp_benchmark.review500 build --root .``. Regeneration only
renders an existing pack and never replaces its authoritative review.csv.
500 is a requested quota, not an asserted number of verified questions.
"""

import argparse
import copy
import json
import re
import shutil
import unicodedata
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

import fitz
import pandas as pd

from g3pp_benchmark.review100 import (
    CHECKS,
    document,
    esc,
    input_context,
    norm,
    render_images,
    review_rows,
    safe_record,
    source_tables,
    validate as validate_provenance,
    verify_slice,
)
from g3pp_benchmark.review100_single import PageLinks, evidence_card, render_single_page
from g3pp_benchmark.review100_precheck import verify_visuals
from g3pp_benchmark.review100_curation import SOURCES
from g3pp_benchmark.review500_curation import plans
from g3pp_benchmark.scope import Scope, read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file

TARGET_SPECS = {"38.799": 125, "38.523-1": 175, "38.104": 200}
TARGET_TYPES = {
    "single-passage": 200, "table-parameter": 125,
    "procedure-condition": 100, "multi-evidence": 75,
}
EXCLUSION_POLICY = {
    "held_out_status": "Proposed held-out drafts, NOT gold until human approval",
    "roles": "All held-out evidence, including context and alternative support",
    "exact": "Exclude evidence IDs, source paragraph identities, overlapping PDF spans and normalized duplicate source text",
    "normalization": "Original grounding normalization, Unicode NFKC, casefold, whitespace collapse",
    "clauses": "Exclude exact clauses and either-direction dot-delimited clause ancestry within a specification; no ancestry exemptions",
    "semantics": "Explicit source-inspected question plans; reject repeated facts/paraphrases, not just question-string duplicates. Human semantic review still required.",
    "split": "Fact/clause-disjoint curation, NOT document-independent or source-fragment-independent",
    "retrieval": "Do NOT remove supporting documents from the evaluation retrieval corpus",
}


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", norm(text)).casefold().split())


def clause_related(a, b):
    return bool(a and b) and (a == b or a.startswith(b + ".") or b.startswith(a + "."))


class Exclusions:
    def __init__(self, held_out):
        evidence = [e for item in held_out for e in item["evidence"]]
        self.ids = {e["evidence_id"] for e in evidence}
        self.keys = {(e["source_filename"], e["source_paragraph_index"]) for e in evidence}
        self.texts = {normalized(e["source_text"]) for e in evidence}
        self.clauses = {(e["specification_number"], e["clause"]) for e in evidence}
        self.fragments = {e["source_filename"] for e in evidence}
        self.spans = [
            (e["canonical_pdf_sha256"], s["physical_pdf_page"],
             s["start_offset_page"], s["end_offset_page"])
            for e in evidence for s in e["page_slices"]
        ]
        self.facts = {
            normalized(f["text"]) for i in held_out for f in i["required_answer_facts"]
        }
        self.questions = {normalized(i["question"]) for i in held_out}

    def reasons(self, row):
        result = []
        if row["evidence_id"] in self.ids:
            result.append("held_out_evidence_id")
        if (row["source_filename"], row["source_paragraph_index"]) in self.keys:
            result.append("held_out_source_paragraph")
        if normalized(row["source_text"]) in self.texts:
            result.append("held_out_normalized_source_text")
        if any(row["specification_number"] == spec and clause_related(row["clause"], c)
               for spec, c in self.clauses):
            result.append("held_out_exact_or_ancestral_clause")
        for span in row.get("evidence_spans") or row.get("page_slices") or [row]:
            if any(row["canonical_pdf_sha256"] == h
                   and span["physical_pdf_page"] == p
                   and max(span["start_offset_page"], start) < min(span["end_offset_page"], end)
                   for h, p, start, end in self.spans):
                result.append("held_out_overlapping_pdf_span")
                break
        return result


def refs(plan):
    return list(dict.fromkeys(
        plan["context"] + [ref for f in plan["facts"] for ref in f["paragraphs"]]
    ))


def snapshot(directory):
    return {str(p.resolve()): sha256_file(p) for p in sorted(directory.rglob("*")) if p.is_file()}


def immutable_held_out_file(path, directory):
    relative = path.relative_to(directory)
    return relative.name in {"draft_items.jsonl", "review.csv"} or relative.parts[0] == "images"


def fresh_output(root, requested=None):
    base = root / "data/reports"
    output = requested or base / "human_review_500_v1"
    output = output.resolve()
    if output.parent != base.resolve() or not re.fullmatch(r"human_review_500_v[1-9]\d*", output.name):
        raise ValueError("Only a fresh data/reports/human_review_500_vN directory is writable")
    number = int(output.name.rsplit("v", 1)[1])
    while output.exists():
        number += 1
        output = base / f"human_review_500_v{number}"
    output.mkdir(parents=True, exist_ok=False)
    return output.resolve()


def select(root, scope, exclusion):
    proposed = plans()
    needed = {(SOURCES[s], p) for plan in proposed for s, p in refs(plan)}
    records, rejection, counts, reasons = {}, {}, Counter(), Counter()
    prose_counts = Counter()
    for row in read_rows(root / "data/interim/reduced_scope_v1/evidence_passages.jsonl"):
        key = (row["source_filename"], row["source_paragraph_index"])
        try:
            safe_record(row, scope)
        except ValueError:
            if key in needed:
                rejection[key] = ["not_independently_verified_non_equation"]
            continue
        counts[row["specification_number"]] += 1
        blocked = exclusion.reasons(row)
        reasons.update(blocked)
        if not blocked:
            prose_counts[(row["specification_number"], row["paragraph_kind"])] += 1
        if key in needed:
            if blocked:
                rejection[key] = blocked
            else:
                if key in records:
                    raise ValueError(f"Duplicate source paragraph identity: {key}")
                records[key] = row
    markdown = {}
    ids = {r["evidence_id"] for r in records.values()}
    for block in read_rows(root / "data/interim/reduced_scope_v1/markdown_pdf_alignment.jsonl"):
        if (block.get("evidence_id") in ids and block.get("accepted_for_review")
                and block.get("technical_qa_eligible") and block.get("pdf_provenance_verified")):
            markdown.setdefault(block["evidence_id"], []).append({
                k: block[k] for k in ("markdown_path", "markdown_sha256", "markdown_block_index",
                                     "markdown_element", "markdown_text")
            })
    selected, rejected = [], []
    for plan in proposed:
        failures = []
        for s, p in refs(plan):
            key = (SOURCES[s], p)
            row = records.get(key)
            why = rejection.get(key, ["missing_verified_evidence"]) if row is None else (
                ["missing_verified_markdown"] if row["evidence_id"] not in markdown else []
            )
            if why:
                failures.append({"source_filename": key[0], "paragraph": p, "reasons": why})
        if failures:
            rejected.append({"question": plan["question"], "failures": failures})
        else:
            selected.append(plan)
    used = {(SOURCES[s], p) for plan in selected for s, p in refs(plan)}
    return selected, {k: v for k, v in records.items() if k in used}, markdown, {
        "proposed_curated_plans": len(proposed),
        "selected_curated_plans": len(selected),
        "rejected_curated_plans": rejected,
        "verified_records_before_exclusions_by_spec": dict(counts),
        "exclusion_reason_counts_nonexclusive": dict(reasons),
        "remaining_records_by_spec_and_kind": {
            f"{spec}/{kind}": n for (spec, kind), n in sorted(prose_counts.items())
        },
        "inventory_warning": "Records are paragraphs/cells/headings, NOT questions. Counts do not demonstrate 500 distinct answerable facts.",
    }


def validate_reviews(rows):
    reviewers = set()
    for row in rows:
        if any(row[k] not in {"", "Pass", "Fail"} for k in CHECKS):
            raise ValueError("Invalid review check")
        if row["overall_verdict"] != "Pending":
            if not row["reviewer_id"].strip() or not row["review_date"]:
                raise ValueError("Human decisions require reviewer identity and date")
            datetime.fromisoformat(row["review_date"].replace("Z", "+00:00"))
            reviewers.add(row["reviewer_id"].strip())
        if row["overall_verdict"] == "Approved" and (
            any(row[k] != "Pass" for k in CHECKS) or row["suggested_correction"].strip()
        ):
            raise ValueError("Approval requires all checks and no unresolved correction")
    if len(reviewers) > 1:
        raise ValueError("Only one human reviewer is supported")


def regenerate(pack):
    if not re.fullmatch(r"human_review_500_v[1-9]\d*", pack.name):
        raise ValueError("Only additional review500 packs may be regenerated")
    items = list(read_rows(pack / "draft_items.jsonl"))
    rows = review_rows(pack, items)
    validate_reviews(rows)
    before = sha256_file(pack / "review.csv")
    summary = read_json(pack / "validation_summary.json")
    (pack / "all_questions.html").write_text(render_single_page(items, rows), encoding="utf-8")
    links = []
    for item in items:
        identity = item["item_id"]
        body = (f'<a href="../all_questions.html#{esc(identity)}">Review this item side by side</a>'
                f"<h1>{esc(item['question'])}</h1><h2>Reference answer</h2>"
                f"<pre>{esc(item['reference_answer'])}</pre>"
                "<p>Pending human validation; this is not an approved benchmark item.</p>"
                f"<pre>{esc(json.dumps(item['required_answer_facts'], indent=2))}</pre>"
                f"<pre>{esc(json.dumps(item['rubric'], indent=2))}</pre>")
        for original in item["evidence"]:
            evidence = copy.deepcopy(original)
            for span in evidence["page_slices"]:
                for name in ("full_page", "highlighted_page", "crop"):
                    span["images"][name] = "../" + span["images"][name]
            body += evidence_card(item, evidence)
        (pack / "items" / f"{identity}.html").write_text(
            document(identity, body), encoding="utf-8"
        )
        links.append(f'<li><a href="items/{esc(identity)}.html">{esc(item["question"])}</a></li>')
    body = (
        f"<h1>Additional verified-source draft subset: {len(items)} / 500 requested</h1>"
        f"<p>Shortfall: {summary['shortfall']}. All items require human review.</p>"
        "<p>Proposed held-out current100 is not gold until approved. This is NOT a document-"
        "independent or source-fragment-independent split. Retrieval documents remain unchanged.</p>"
        '<p><a href="all_questions.html">All questions: side-by-side human review</a> | '
        '<a href="review.csv">Review CSV</a> | <a href="draft_items.jsonl">Draft JSONL</a> | '
        '<a href="validation_summary.json">Validation</a> | '
        '<a href="selection_metadata.json">Selection and exclusions</a></p>'
        f"<pre>{esc(json.dumps(summary['limitations'], indent=2))}</pre><ol>"
        + "".join(links) + "</ol>"
    )
    (pack / "index.html").write_text(document(pack.name, body), encoding="utf-8")
    if sha256_file(pack / "review.csv") != before:
        raise ValueError("Regeneration changed human decisions")


def build(root, output=None):
    root = root.resolve(strict=True)
    held_path = root / "data/reports/human_review_100_v2/draft_items.jsonl"
    held = list(read_rows(held_path))
    held_snapshot = snapshot(held_path.parent)
    exclusion = Exclusions(held)
    scope, provenance = input_context(root)
    selected, records, markdown, selection = select(root, scope, exclusion)
    if not selected:
        raise ValueError("No source-inspected plan survives provenance and held-out exclusions")
    tables = source_tables(root, records)
    frozen = provenance["input_paths_sha256"]
    for path in [Path(__file__), Path(__file__).with_name("review500_curation.py"),
                 Path(__file__).with_name("review100_single.py"),
                 Path(__file__).with_name("review100_precheck.py"), held_path]:
        frozen[str(path.resolve())] = sha256_file(path)
    for record in records.values():
        for field, sha in (("canonical_source_path", "source_sha256"),
                           ("canonical_pdf_path", "canonical_pdf_sha256")):
            path = (root / record[field]).resolve(strict=True)
            if sha256_file(path) != record[sha]:
                raise ValueError(f"Frozen source hash mismatch: {path}")
            frozen[str(path)] = record[sha]
        for block in markdown[record["evidence_id"]]:
            path = (root / block["markdown_path"]).resolve(strict=True)
            if sha256_file(path) != block["markdown_sha256"]:
                raise ValueError(f"Frozen Markdown hash mismatch: {path}")
            frozen[str(path)] = block["markdown_sha256"]
    needed_pages = {(r["canonical_pdf_sha256"], s["physical_pdf_page"])
                    for r in records.values() for s in r.get("evidence_spans") or [r]}
    frame = pd.read_parquet(Path(provenance["audit"]) / "page_text.parquet")
    pages = {(r["canonical_pdf_sha256"], r["physical_pdf_page"]): r
             for r in frame.to_dict("records")
             if (r["canonical_pdf_sha256"], r["physical_pdf_page"]) in needed_pages}
    del frame
    pack = fresh_output(root, output)
    (pack / "items").mkdir()
    items = []
    with ExitStack() as stack:
        pdfs = {}
        for number, plan in enumerate(selected, 1):
            identity = f"{pack.name}-R19-{number:03}"
            selected_records = [records[(SOURCES[s], p)] for s, p in refs(plan)]
            by_ref = {(s, p): records[(SOURCES[s], p)]["evidence_id"] for s, p in refs(plan)}
            context = [by_ref[ref] for ref in plan["context"]]
            facts = [{
                "fact_id": f"F{n}", "text": f["text"],
                "support_groups": [list(dict.fromkeys(
                    [by_ref[ref] for ref in f["paragraphs"]] + context
                ))],
                "support_semantics": "OR across groups; AND between evidence IDs within each group",
            } for n, f in enumerate(plan["facts"], 1)]
            citations = []
            for record in selected_records:
                path = (root / record["canonical_pdf_path"]).resolve(strict=True)
                if str(path) not in pdfs:
                    pdfs[str(path)] = stack.enter_context(fitz.open(path))
                pdf = pdfs[str(path)]
                slices = []
                for n, span in enumerate(record.get("evidence_spans") or [record], 1):
                    physical = span["physical_pdf_page"]
                    page = pdf[physical - 1]
                    persisted = pages[(record["canonical_pdf_sha256"], physical)]
                    _, boxes = verify_slice(page, persisted, span)
                    context_boxes = {}
                    if plan["table"]:
                        for other in selected_records:
                            if other["evidence_id"] == record["evidence_id"]:
                                continue
                            for other_span in other.get("evidence_spans") or [other]:
                                if (other["canonical_pdf_sha256"] == record["canonical_pdf_sha256"]
                                        and other_span["physical_pdf_page"] == physical):
                                    _, rects = verify_slice(page, persisted, other_span)
                                    context_boxes[other["evidence_id"]] = rects
                    image = render_images(page, boxes, pack / "images" / identity,
                                          record["evidence_id"] + f"-{n}", context_boxes)
                    for key in ("full_page", "highlighted_page", "crop"):
                        image[key] = str(Path("images") / identity / image[key])
                    slices.append({
                        **{k: span[k] for k in (
                            "physical_pdf_page", "start_offset_page", "end_offset_page",
                            "page_text_sha256", "evidence_text")},
                        "printed_page_label": persisted["printed_page"] or "",
                        "absolute_pdf_path": str(path),
                        "pdf_page_uri": path.as_uri() + f"#page={physical}",
                        "images": image,
                    })
                citation = {k: record[k] for k in (
                    "evidence_id", "specification_number", "specification_title", "release",
                    "specification_version", "source_filename", "source_sha256",
                    "source_paragraph_index", "source_text", "canonical_source_path",
                    "canonical_pdf_path", "canonical_pdf_sha256", "official_archive_url",
                    "official_document_url", "clause", "section_name", "mapping_method",
                    "candidate_occurrences", "heading_physical_pdf_page",
                    "heading_start_offset_page", "heading_end_offset_page", "heading_evidence_text",
                )}
                citation.update(
                    absolute_pdf_path=str(path), canonical_pdf_filename=path.name,
                    page_slices=slices, markdown_representations=markdown[record["evidence_id"]],
                    source_table_cell=tables.get(
                        (record["source_filename"], record["source_paragraph_index"])),
                    visual_location_method="Independent clause/neighbor anchoring and exact raw PDF glyph offsets",
                )
                citations.append(citation)
            table = None
            if plan["table"]:
                table = {role: [by_ref[(plan["source"], p)] for p in ps]
                         for role, ps in plan["table"].items()}
                table["footnote_disposition"] = "No applicable notes in the selected inspected table"
            first = selected_records[0]
            items.append({
                "item_id": identity, "specification_number": first["specification_number"],
                "release": "Release 19", "version": "19.0.0",
                "question_type": plan["question_type"],
                "question": (f"According to {first['specification_type']} "
                             f"{first['specification_number']} V19.0.0: {plan['question']}"),
                "reference_answer": "\n".join(f["text"] for f in facts),
                "required_answer_facts": facts,
                "rubric": {
                    "full_credit": [{"fact_id": f["fact_id"], "required": f["text"]} for f in facts],
                    "acceptable_equivalents": "Faithful paraphrases or expanded acronyms; exactly equivalent units. Preserve every scope condition, exception, inequality and may/shall distinction.",
                    "material_errors": "Missing required facts; swapped entities, modes, units or conditions; treating a study option as mandated behaviour; importing unsupported external-spec details.",
                },
                "retrieval_relevance": {
                    "all_curated_relevant_evidence_ids": sorted(e["evidence_id"] for e in citations),
                    "context_evidence_ids": context,
                    "completeness": "Curated support only, not exhaustive qrels. Source documents stay in retrieval corpus.",
                },
                "evidence": citations, "table_context": table, "revision_flags": [],
                "initial_review_status": "Pending",
            })
            print(f"Rendered {number}/{len(selected)}", flush=True)
    with (pack / "draft_items.jsonl").open("x", encoding="utf-8") as stream:
        for item in items:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    review_rows(pack, items, create=True)
    spec_counts = dict(Counter(i["specification_number"] for i in items))
    type_counts = dict(Counter(i["question_type"] for i in items))
    selection.update(
        exclusion_policy=EXCLUSION_POLICY,
        held_out_path=str(held_path), held_out_sha256=sha256_file(held_path),
        held_out_existing_file_sha256=held_snapshot,
        unavoidable_shared_source_fragments=sorted(
            {e["source_filename"] for i in items for e in i["evidence"]} & exclusion.fragments),
        semantic_curation="Explicitly inspected candidate source text and all 100 held-out questions. Conservative rejection of repeated architecture definitions, L2TP exclusion, WAB broadcast changes and unresolved procedural/table context.",
    )
    write_json(pack / "selection_metadata.json", selection)
    summary = {
        **provenance, "schema_version": 1, "pack_id": pack.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "requested_count": 500, "item_count": len(items), "shortfall": 500 - len(items),
        "by_specification": spec_counts, "by_question_type": type_counts,
        "target_by_specification": TARGET_SPECS, "target_by_question_type": TARGET_TYPES,
        "shortfall_by_specification": {s: n - spec_counts.get(s, 0) for s, n in TARGET_SPECS.items()},
        "shortfall_by_question_type": {t: n - type_counts.get(t, 0) for t, n in TARGET_TYPES.items()},
        "selection_metadata_sha256": sha256_file(pack / "selection_metadata.json"),
        "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
        "image_sha256": {str(p.relative_to(pack)): sha256_file(p)
                         for p in sorted((pack / "images").rglob("*.png"))},
        "limitations": [
            "500 defensible new questions were not established. Quotas are targets, not a verified yield.",
            "Only explicitly source-inspected plans are emitted. Remaining inventories need manual grouping of complete table headers, merged cells, captions, footnotes and procedure branches; isolated cells are not QA.",
            "TR 38.799 is especially limited: only about 80 unused chapter-4/5 prose paragraphs survive current100 clause exclusion before further semantic and Markdown checks.",
            "All eligible source fragments already appear in current100. This is not document-independent; exact evidence, source text and clause ancestry are excluded instead.",
            "Mechanical provenance and support-graph checks do not certify natural-language entailment or human acceptance. Every draft remains Pending.",
            "No RAG configuration was evaluated; no human reviews or approvals were generated.",
            "Unknown printed document-page labels are displayed as unknown, never inferred; physical PDF targets remain exact.",
        ],
        "review_design": "Single human reviewer; fresh CSV all Pending and five checks blank",
        "human_approval_count": 0, "rag_evaluation_performed": False,
        "retrieval_corpus_changed": False,
    }
    write_json(pack / "validation_summary.json", summary)
    regenerate(pack)
    validate(pack)
    return pack


def validate(pack):
    if not re.fullmatch(r"human_review_500_v[1-9]\d*", pack.name):
        raise ValueError("Only additional review500 packs may be validated")
    summary = read_json(pack / "validation_summary.json")
    selection = read_json(pack / "selection_metadata.json")
    if sha256_file(pack / "selection_metadata.json") != summary["selection_metadata_sha256"]:
        raise ValueError("Selection metadata changed")
    root = Path(summary["root"])
    held_path = Path(selection["held_out_path"])
    if sha256_file(held_path) != selection["held_out_sha256"]:
        raise ValueError("Held-out baseline changed")
    exclusion = Exclusions(list(read_rows(held_path)))
    items = list(read_rows(pack / "draft_items.jsonl"))
    validate_reviews(review_rows(pack, items))
    questions, facts = set(), set()
    selected_ids = {e["evidence_id"] for i in items for e in i["evidence"]}
    originals = {r["evidence_id"]: r for r in read_rows(
        Path(summary["audit"]) / "evidence_passages.jsonl") if r["evidence_id"] in selected_ids}
    source_records = {(r["source_filename"], r["source_paragraph_index"]): r
                      for r in originals.values()}
    table_locations = source_tables(root, source_records)
    scope = Scope(root / "config/rel19-reduced-scope-v1.json")
    for item in items:
        q = normalized(item["question"])
        if q in questions or q in exclusion.questions:
            raise ValueError("Duplicate question")
        questions.add(q)
        for fact in item["required_answer_facts"]:
            text = normalized(fact["text"])
            if text in facts or text in exclusion.facts:
                raise ValueError("Duplicate answer fact")
            facts.add(text)
        by_id = {e["evidence_id"]: e for e in item["evidence"]}
        for evidence in item["evidence"]:
            original = originals[evidence["evidence_id"]]
            safe_record(original, scope)
            if exclusion.reasons(original):
                raise ValueError(f"Held-out leakage: {exclusion.reasons(original)}")
            for key in (
                "source_filename", "source_paragraph_index", "source_text", "source_sha256",
                "clause", "section_name", "canonical_source_path", "canonical_pdf_path",
                "canonical_pdf_sha256", "official_archive_url", "heading_physical_pdf_page",
                "heading_start_offset_page", "heading_end_offset_page", "heading_evidence_text",
            ):
                if evidence[key] != original[key]:
                    raise ValueError(f"Frozen evidence mismatch: {key}")
            key = (evidence["source_filename"], evidence["source_paragraph_index"])
            if evidence["source_table_cell"] != table_locations.get(key):
                raise ValueError("Wrong original DOCX table position")
            with fitz.open(evidence["absolute_pdf_path"]) as pdf:
                heading = pdf[evidence["heading_physical_pdf_page"] - 1].get_text("text", sort=False)
                if heading[evidence["heading_start_offset_page"]:
                           evidence["heading_end_offset_page"]] != evidence["heading_evidence_text"]:
                    raise ValueError("Wrong source clause heading anchor")
        if item["table_context"]:
            table = item["table_context"]
            values = [by_id[eid]["source_table_cell"] for eid in table["cell_value"]]
            ordinal = values[0]["docx_table_ordinal"]
            caption = by_id[table["caption"][0]]["source_paragraph_index"]
            if any(v["docx_table_ordinal"] != ordinal or v["preceding_paragraph"] != caption
                   for v in values):
                raise ValueError("Wrong table caption or mixed value tables")
            for role in ("row_key", "column_header", "footnotes"):
                if any(by_id[eid]["source_table_cell"]["docx_table_ordinal"] != ordinal
                       for eid in table[role]):
                    raise ValueError("Wrong table interpretation context")
    base = validate_provenance(pack)
    links = 0
    for page in [pack / "index.html", pack / "all_questions.html", *(pack / "items").glob("*.html")]:
        parser = PageLinks()
        parser.feed(page.read_text(encoding="utf-8"))
        for link in parser.links:
            parts = urlsplit(link)
            if parts.scheme in {"http", "https"}:
                continue
            if not parts.path:
                if parts.fragment and unquote(parts.fragment) not in parser.ids:
                    raise ValueError("Broken in-page evidence link")
                continue
            target = Path(unquote(parts.path)) if parts.scheme == "file" else page.parent / unquote(parts.path)
            if not target.exists():
                raise ValueError(f"Broken local link: {link}")
            links += 1
    changed = [p for p, sha in selection["held_out_existing_file_sha256"].items()
               if not Path(p).is_file() or sha256_file(Path(p)) != sha]
    immutable_changed = [
        p for p in changed if immutable_held_out_file(Path(p), held_path.parent)
    ]
    if immutable_changed:
        raise ValueError(f"Existing current100 draft/reviews/images changed: {immutable_changed}")
    visual_count = verify_renderings(pack, items)
    summary = read_json(pack / "validation_summary.json")
    summary["automated_validation"] = {
        **base, "all_html_local_links_checked": links, "source_paragraphs_checked": len(originals),
        "exact_evidence_text_clause_ancestry_and_span_leaks": 0,
        "normalized_question_and_answer_fact_duplicates": 0,
        "original_docx_paragraph_and_table_positions_verified": True,
        "original_inputs_and_current100_draft_reviews_images_unchanged": True,
        "all_existing_current100_files_unchanged": not changed,
        "concurrent_current100_audit_metadata_changes": changed,
        "fresh_rendering_pixel_and_printed_page_checks": visual_count,
        "unknown_printed_page_labels": sum(
            not s["printed_page_label"]
            for item in items for e in item["evidence"] for s in e["page_slices"]
        ),
        "support_graph_verified_not_semantic_approval": True,
        "human_semantic_review": "Pending for every draft; no machine approval",
        "document_independent_split": False,
    }
    (pack / "validation_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary["automated_validation"]


def verify_renderings(pack, items):
    scratch = pack / ".visual-verification"
    scratch.mkdir(exist_ok=False)
    count = 0
    try:
        with ExitStack() as stack:
            pdfs = {}
            for item in items:
                for evidence in item["evidence"]:
                    path = evidence["absolute_pdf_path"]
                    if path not in pdfs:
                        pdfs[path] = stack.enter_context(fitz.open(path))
                    for span in evidence["page_slices"]:
                        failures = verify_visuals(
                            pdfs[path][span["physical_pdf_page"] - 1], span, pack, scratch
                        )
                        if failures:
                            raise ValueError(f"Screenshot verification failed: {failures}")
                        count += 1
    finally:
        shutil.rmtree(scratch)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("build")
    create.add_argument("--root", type=Path, default=Path.cwd())
    create.add_argument("--output", type=Path)
    for name in ("regenerate", "validate"):
        command = sub.add_parser(name)
        command.add_argument("--pack", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.root, args.output))
    else:
        pack = args.pack.resolve(strict=True)
        if args.command == "regenerate":
            regenerate(pack)
        print(json.dumps(validate(pack), indent=2))


if __name__ == "__main__":
    main()
