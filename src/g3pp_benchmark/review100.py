"""Offline, single-reviewer verified-subset drafts; no RAG evaluation or auto-approval."""

import argparse
import csv
import hashlib
import html
import json
import random
import re
import shutil
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import fitz
import pandas as pd
from docx import Document
from docx.oxml.ns import qn

from g3pp_benchmark.ingestion.grounding import (
    load_verified_manifest,
    normalize_with_offsets,
    paragraph_content_v2,
)
from g3pp_benchmark.review100_curation import SEED, SOURCES, plans
from g3pp_benchmark.review_form import span_rectangles
from g3pp_benchmark.scope import AUDIT_FILES, Scope, read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.validation.legacy_equations import glyphs

STATUSES = ("Pending", "Approved", "Revise", "Rejected")
CHECKS = (
    "question_clarity",
    "reference_answer_correctness",
    "evidence_sufficiency",
    "citation_and_screenshot_accuracy",
    "rubric_quality",
)
FIELDS = (
    "item_id",
    "item_sha256",
    "reviewer_id",
    "review_date",
    *CHECKS,
    "overall_verdict",
    "reason",
    "suggested_correction",
)
ALTERNATIVES = {
    ("ul", 1773): [("ul", 2765), ("ul", 3608)],
    ("rrc", 694): [("rrc", 973)],
    ("nas", 1767): [("nas", 2119)],
    ("drx", 835): [("drx", 1096), ("drx", 2486)],
}


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def norm(text: str) -> str:
    return normalize_with_offsets(text)[0]


def safe_record(row: dict, scope: Scope) -> None:
    scope.require_record(row)
    if (
        row["specification_number"] not in {"38.799", "38.523-1", "38.104"}
        or row["release"] != "Release 19"
        or row["specification_version"] != "19.0.0"
        or not all(
            row.get(k)
            for k in (
                "accepted_for_review",
                "pdf_provenance_verified",
                "technical_qa_eligible",
                "section_verified_on_pdf",
                "clause",
            )
        )
        or row.get("math_spans")
        or row.get("embedded_object_types")
        or row.get("math_requires_layout_verification")
    ):
        raise ValueError(f"Not independently verified non-equation evidence: {row['evidence_id']}")


def input_context(root: Path) -> tuple[Scope, dict]:
    scope = Scope(root / "config/rel19-reduced-scope-v1.json")
    audit = root / "data/interim/reduced_scope_v1"
    independent = audit / "independent_validation/revalidation_results.json"
    report = read_json(independent)
    if (
        not report["passed"]
        or report["failure_counts"]
        or Path(report["audit"]) != audit
        or not report["historical_gate_verdicts_unchanged"]
    ):
        raise ValueError("Independent audit failed or is bound to a different run")
    for name, expected in report["input_sha256"].items():
        if sha256_file(audit / name) != expected:
            raise ValueError(f"Independent validation is stale: {name}")
    scope_report = read_json(audit / "scope_validation.json")
    if (
        not scope_report["passed"]
        or scope_report["policy_sha256"] != scope.sha256
        or any(v["markdown_coverage"] < 0.95 for v in scope_report["included_fragments"].values())
    ):
        raise ValueError("Reduced-scope audit or policy binding failed")
    inputs = {
        str(p.resolve()): sha256_file(p)
        for p in [
            root / "data/input/source_manifest.csv",
            scope.path,
            independent,
            audit / "scope_validation.json",
            *(audit / n for n in AUDIT_FILES),
            Path(__file__),
            Path(__file__).with_name("review100_curation.py"),
        ]
    }
    return scope, {
        "root": str(root),
        "audit": str(audit),
        "source_run": "alignment_recovery_v3_full",
        "validation_run": "reduced_scope_v1/independent_validation",
        "excluded_fragment": scope.policy.excluded_fragment,
        "excluded_physical_pages": [scope.excluded.first_page, scope.excluded.last_page],
        "input_paths_sha256": inputs,
        "manifest": load_verified_manifest(root / "data/input/source_manifest.csv", root),
        "independent_counts": report["counts"],
        "historical_gate_results_preserved": True,
    }


def verify_slice(page: fitz.Page, persisted: dict, span: dict) -> tuple[str, list]:
    text = persisted["page_text"]
    start, end = span["start_offset_page"], span["end_offset_page"]
    if (
        page.get_text("text", sort=False) != text
        or hashlib.sha256(text.encode("utf-8")).hexdigest() != span["page_text_sha256"]
        or persisted["page_text_sha256"] != span["page_text_sha256"]
        or not 0 <= start < end <= len(text)
        or text[start:end] != span["evidence_text"]
    ):
        raise ValueError("Frozen PDF / persisted raw page / verbatim offset mismatch")
    return text, span_rectangles(page, text, glyphs(page), start, end)


def source_tables(root: Path, records: dict) -> dict:
    result = {}
    for filename in sorted({r["source_filename"] for r in records.values()}):
        row = next(r for r in records.values() if r["source_filename"] == filename)
        document = Document(root / row["canonical_source_path"])
        nodes, index = {}, 0
        for node in document.element.body.iter(qn("w:p")):
            content = paragraph_content_v2(node)
            if not content["text"]:
                continue
            index += 1
            nodes[node] = index
            key = (filename, index)
            if key in records and content["text"] != records[key]["source_text"]:
                raise ValueError(f"Frozen source paragraph changed: {key}")
        table_number = 0
        for table in document.element.body.iter(qn("w:tbl")):
            table_number += 1
            previous = table.getprevious()
            while previous is not None and previous not in nodes:
                previous = previous.getprevious()
            caption = nodes.get(previous)
            for ri, tr in enumerate(table.findall(qn("w:tr")), 1):
                for ci, tc in enumerate(tr.findall(qn("w:tc")), 1):
                    for node in tc.iter(qn("w:p")):
                        if node in nodes:
                            result[(filename, nodes[node])] = {
                                "docx_table_ordinal": table_number,
                                "xml_row": ri,
                                "xml_cell": ci,
                                "preceding_paragraph": caption,
                                "column_note": "XML cell ordinal; merged cells retain source structure",
                            }
    return result


def render_images(
    page: fitz.Page, boxes: list, directory: Path, key: str, context_boxes: dict | None = None
) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    full = directory / f"{key}-page.png"
    highlighted = directory / f"{key}-highlight.png"
    crop = directory / f"{key}-crop.png"
    matrix = fitz.Matrix(2, 2)
    page.get_pixmap(matrix=matrix, alpha=False).save(full)
    annotations = []
    context_boxes = context_boxes or {}
    surrounding = [box for group in context_boxes.values() for box in group]
    for box in surrounding:
        annot = page.add_rect_annot(fitz.Rect(box) * page.derotation_matrix)
        annot.set_colors(stroke=(0, 0.4, 0.8))
        annot.set_opacity(0.65)
        annot.update()
        annotations.append(annot)
    for box in boxes:
        annot = page.add_rect_annot(fitz.Rect(box) * page.derotation_matrix)
        annot.set_colors(stroke=(1, 0.5, 0), fill=(1, 0.8, 0))
        annot.set_opacity(0.25)
        annot.update()
        annotations.append(annot)
    region = fitz.Rect(boxes[0])
    for box in [*boxes[1:], *surrounding]:
        region |= fitz.Rect(box)
    clip = fitz.Rect(region.x0 - 25, region.y0 - 55, region.x1 + 25, region.y1 + 55) & page.rect
    page.get_pixmap(matrix=matrix, alpha=False).save(highlighted)
    page.get_pixmap(matrix=matrix, clip=clip, alpha=False).save(crop)
    for annot in annotations:
        page.delete_annot(annot)
    return {
        "full_page": full.name,
        "highlighted_page": highlighted.name,
        "crop": crop.name,
        "highlight_boxes": boxes,
        "context_highlight_boxes": context_boxes,
        "crop_bounds": list(clip),
        "coordinate_system": "rotated physical PDF page points; origin top-left; 72 points/inch",
        "render_dpi": 144,
        "page_bounds": list(page.rect),
    }


def review_rows(pack: Path, items: list[dict], *, create: bool = False) -> list[dict]:
    path = pack / "review.csv"
    if create:
        with path.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(
                {
                    "item_id": i["item_id"],
                    "item_sha256": digest(i),
                    "overall_verdict": "Pending",
                }
                for i in items
            )
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or []) != FIELDS:
            raise ValueError("Review CSV columns changed")
        rows = list(reader)
    expected = {i["item_id"]: digest(i) for i in items}
    if len(rows) != len(expected) or {r["item_id"] for r in rows} != set(expected):
        raise ValueError("Review CSV has missing, duplicate or unknown item IDs")
    for row in rows:
        if row["item_sha256"] != expected[row["item_id"]] or row["overall_verdict"] not in STATUSES:
            raise ValueError("Review is stale or has an invalid verdict")
    return rows


def build(root: Path, output: Path) -> Path:
    scope, provenance = input_context(root)
    audit = Path(provenance["audit"])
    drafts = plans()
    keys = {
        (SOURCES[s], p)
        for d in drafts
        for s, p in d["context"] + [ref for f in d["facts"] for ref in f["paragraphs"]]
    }
    keys.update((SOURCES[s], p) for refs in ALTERNATIVES.values() for s, p in refs)
    records = {}
    for row in read_rows(audit / "evidence_passages.jsonl"):
        key = (row["source_filename"], row["source_paragraph_index"])
        if key in keys:
            safe_record(row, scope)
            if key in records:
                raise ValueError(f"Duplicate source paragraph identity: {key}")
            records[key] = row
    if keys - records.keys():
        raise ValueError(f"Curated paragraphs lack verified evidence: {keys - records.keys()}")
    markdown = {}
    ids = {r["evidence_id"] for r in records.values()}
    for block in read_rows(audit / "markdown_pdf_alignment.jsonl"):
        if (
            block.get("evidence_id") in ids
            and block.get("accepted_for_review")
            and block.get("technical_qa_eligible")
            and block.get("pdf_provenance_verified")
        ):
            markdown.setdefault(block["evidence_id"], []).append(
                {
                    k: block[k]
                    for k in (
                        "markdown_path",
                        "markdown_sha256",
                        "markdown_block_index",
                        "markdown_element",
                        "markdown_text",
                    )
                }
            )
    if ids - markdown.keys():
        raise ValueError(
            f"Evidence lacks a verified Markdown representation: {ids - markdown.keys()}"
        )
    page_frame = pd.read_parquet(audit / "page_text.parquet")
    needed_pages = {
        (r["canonical_pdf_sha256"], s["physical_pdf_page"])
        for r in records.values()
        for s in (r.get("evidence_spans") or [r])
    }
    pages = {
        (r["canonical_pdf_sha256"], r["physical_pdf_page"]): r
        for r in page_frame.to_dict("records")
        if (r["canonical_pdf_sha256"], r["physical_pdf_page"]) in needed_pages
    }
    del page_frame
    tables = source_tables(root, records)
    if output.exists():
        output = output.with_name(
            output.name + "_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        )
    output.mkdir(parents=True)
    (output / "items").mkdir()
    items, counter = [], Counter()
    with ExitStack() as stack:
        pdfs = {}

        def get(ref):
            return records[(SOURCES[ref[0]], ref[1])]

        for draft in drafts:
            first = get(draft["facts"][0]["paragraphs"][0])
            spec = first["specification_number"]
            counter[spec] += 1
            item_id = f"R19-{spec.replace('.', '')}-{counter[spec]:03}"
            context = [get(ref)["evidence_id"] for ref in draft["context"]]
            selected = {get(ref)["evidence_id"]: get(ref) for ref in draft["context"]}
            facts = []
            for fact in draft["facts"]:
                group = [get(ref)["evidence_id"] for ref in fact["paragraphs"]]
                for ref in fact["paragraphs"]:
                    selected[get(ref)["evidence_id"]] = get(ref)
                text = fact["text"] or get(fact["paragraphs"][0])["source_text"].strip()
                text = re.sub(r"^(?:with|when|then)\s*\{\s*|^[-\u2013]\s*", "", text).rstrip(" }")
                groups = [list(dict.fromkeys(group + context))]
                if len(fact["paragraphs"]) == 1 and not context:
                    for ref in ALTERNATIVES.get(tuple(fact["paragraphs"][0]), []):
                        alt = get(ref)
                        if norm(alt["source_text"]) != norm(text):
                            raise ValueError("Alternative is not the same complete proposition")
                        selected[alt["evidence_id"]] = alt
                        groups.append([alt["evidence_id"]])
                for sentence in re.split(r"(?<=[.;])\s+(?=[A-Z])", text):
                    facts.append(
                        {
                            "fact_id": f"F{len(facts) + 1}",
                            "text": sentence,
                            "support_groups": groups,
                            "support_semantics": "OR across groups; AND between evidence IDs within each group",
                        }
                    )
            citations = []
            table_page_context = {}
            for record in selected.values():
                pdf_path = (root / record["canonical_pdf_path"]).resolve(strict=True)
                if str(pdf_path) not in pdfs:
                    if sha256_file(pdf_path) != record["canonical_pdf_sha256"]:
                        raise ValueError("PDF manifest hash mismatch")
                    pdfs[str(pdf_path)] = stack.enter_context(fitz.open(pdf_path))
                pdf = pdfs[str(pdf_path)]
                slices = []
                for n, span in enumerate(record.get("evidence_spans") or [record], 1):
                    physical = span["physical_pdf_page"]
                    if not 1 <= physical <= len(pdf):
                        raise ValueError("Physical PDF page out of bounds")
                    persisted = pages[(record["canonical_pdf_sha256"], physical)]
                    page = pdf[physical - 1]
                    _, boxes = verify_slice(page, persisted, span)
                    page_key = (record["canonical_pdf_sha256"], physical)
                    if draft["table"] and page_key not in table_page_context:
                        context_boxes = {}
                        for other in selected.values():
                            for other_span in other.get("evidence_spans") or [other]:
                                if (
                                    other["canonical_pdf_sha256"],
                                    other_span["physical_pdf_page"],
                                ) == page_key:
                                    _, other_boxes = verify_slice(page, persisted, other_span)
                                    context_boxes[other["evidence_id"]] = other_boxes
                        table_page_context[page_key] = context_boxes
                    context_boxes = {
                        eid: rects
                        for eid, rects in table_page_context.get(page_key, {}).items()
                        if eid != record["evidence_id"]
                    }
                    image = render_images(
                        page,
                        boxes,
                        output / "images" / item_id,
                        record["evidence_id"] + f"-{n}",
                        context_boxes,
                    )
                    for k in ("full_page", "highlighted_page", "crop"):
                        image[k] = str(Path("images") / item_id / image[k])
                    slices.append(
                        {
                            **{
                                k: span[k]
                                for k in (
                                    "physical_pdf_page",
                                    "start_offset_page",
                                    "end_offset_page",
                                    "page_text_sha256",
                                    "evidence_text",
                                )
                            },
                            "printed_page_label": persisted["printed_page"] or "",
                            "absolute_pdf_path": str(pdf_path),
                            "pdf_page_uri": pdf_path.as_uri() + f"#page={physical}",
                            "images": image,
                        }
                    )
                citation = {
                    k: record[k]
                    for k in (
                        "evidence_id",
                        "specification_number",
                        "specification_title",
                        "release",
                        "specification_version",
                        "source_filename",
                        "source_sha256",
                        "source_paragraph_index",
                        "source_text",
                        "canonical_source_path",
                        "canonical_pdf_path",
                        "canonical_pdf_sha256",
                        "official_archive_url",
                        "official_document_url",
                        "clause",
                        "section_name",
                        "mapping_method",
                        "candidate_occurrences",
                        "heading_physical_pdf_page",
                        "heading_start_offset_page",
                        "heading_end_offset_page",
                        "heading_evidence_text",
                    )
                }
                citation.update(
                    absolute_pdf_path=str(pdf_path),
                    canonical_pdf_filename=pdf_path.name,
                    page_slices=slices,
                    markdown_representations=markdown[record["evidence_id"]],
                    visual_location_method="independently validated clause/neighbor occurrence and exact PDF glyph offsets",
                    source_table_cell=tables.get(
                        (record["source_filename"], record["source_paragraph_index"])
                    ),
                )
                citations.append(citation)
            table = draft["table"]
            if table:
                source = SOURCES[draft["source"]]
                value_cells = [tables[(source, p)] for p in table["cell_value"]]
                for role in ("row_key", "column_header", "footnotes"):
                    for p in table[role]:
                        if (
                            tables[(source, p)]["docx_table_ordinal"]
                            != value_cells[0]["docx_table_ordinal"]
                        ):
                            raise ValueError("Table context belongs to a different source table")
                if any(c["preceding_paragraph"] != table["caption"] for c in value_cells):
                    raise ValueError("Table caption does not precede the cited table")
                table = {
                    role: [
                        get((draft["source"], p))["evidence_id"]
                        for p in ([value] if isinstance(value, int) else value)
                    ]
                    for role, value in table.items()
                }
                table["footnote_disposition"] = (
                    "All applicable notes are cited"
                    if table["footnotes"]
                    else "No applicable note for the selected cells in the inspected source table"
                )
            items.append(
                {
                    "item_id": item_id,
                    "specification_number": spec,
                    "release": "Release 19",
                    "version": "19.0.0",
                    "question_type": draft["question_type"],
                    "question": f"According to {first['specification_type']} {spec} V19.0.0: {draft['question']}",
                    "reference_answer": "\n".join(f["text"] for f in facts),
                    "required_answer_facts": facts,
                    "rubric": {
                        "full_credit": [
                            {"fact_id": f["fact_id"], "required": f["text"]} for f in facts
                        ],
                        "acceptable_equivalents": "Faithful paraphrases; expanded acronyms; exactly equivalent units with correct conversion. Preserve every scope condition, bound, exception and may/shall distinction.",
                        "material_errors": "Missing any listed fact; swapped UL/DL, entity or condition; wrong sign, threshold, unit or inequality; treating study proposals as mandated behavior; unsupported claims.",
                    },
                    "retrieval_relevance": {
                        "all_curated_relevant_evidence_ids": sorted(selected),
                        "context_evidence_ids": context,
                        "completeness": "Curated qrels, not an exhaustive corpus relevance assessment. Joint and alternative support is specified per fact.",
                    },
                    "evidence": citations,
                    "table_context": table,
                    "revision_flags": [],
                    "initial_review_status": "Pending",
                }
            )
    random.Random(SEED).shuffle(items)
    with (output / "draft_items.jsonl").open("x", encoding="utf-8") as stream:
        for item in items:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    review_rows(output, items, create=True)
    summary = {
        **provenance,
        "schema_version": 1,
        "pack_id": output.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "selection": "Explicit source-inspected question plans stratified by spec/type; fixed-seed presentation shuffle. Excludes equations, TOCs, covers and unverified passages; not a representative random corpus sample.",
        "review_design": "Single human reviewer, every item pending; no inter-rater statistics",
        "item_count": len(items),
        "by_specification": dict(counter),
        "by_question_type": dict(Counter(i["question_type"] for i in items)),
        "target_by_specification": {"38.799": 25, "38.523-1": 35, "38.104": 40},
        "target_by_question_type": {
            "single-passage": 40,
            "table-parameter": 25,
            "procedure-condition": 20,
            "multi-evidence": 15,
        },
        "table_items": sum(i["table_context"] is not None for i in items),
        "parameter_lookup_items": sum(
            i["question_type"] == "table-parameter" and i["table_context"] is None for i in items
        ),
        "draft_items_sha256": sha256_file(output / "draft_items.jsonl"),
        "image_sha256": {
            str(p.relative_to(output)): sha256_file(p)
            for p in sorted((output / "images").rglob("*.png"))
        },
        "flagged_for_revision": [],
        "curation_replacements": [
            "Unverified n78/n46 UL/DL cells were rejected before drafting; replaced with independently verified transmitter OFF power-density parameters.",
            "Transient timing rubric preserves the strict shorter-than-10-microseconds requirement; ATG exception retained for time alignment error.",
        ],
        "shortfall": max(0, 100 - len(items)),
        "preview": "Not yet performed",
        "human_approval_count": 0,
        "rag_evaluation_performed": False,
    }
    write_json(output / "validation_summary.json", summary)
    regenerate(output)
    validate(output)
    return output


def esc(value) -> str:
    return html.escape(str(value), quote=True)


STYLE = """body{font:16px/1.55 system-ui;color:#203044;background:#f2f5f8;margin:2rem}
main{max-width:1500px;margin:auto}article,section{background:white;padding:1rem;margin:1rem 0;border:1px solid #ccd6df;border-radius:8px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f7;padding:1rem}
img{max-width:100%;height:auto}a{color:#075985}table{border-collapse:collapse;width:100%}
td,th{text-align:left;padding:.6rem;border-bottom:1px solid #ccd6df}input,select{font:inherit;padding:.5rem;margin:.3rem}
.side{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:1rem}.path{overflow-wrap:anywhere;user-select:all}
code{overflow-wrap:anywhere}.preview{overflow:auto;max-height:800px}.preview img{width:100%}
.preview.zoom img{width:200%;max-width:none}button{font:inherit;padding:.4rem .7rem;cursor:pointer}
.notice{background:#fff3cd;padding:1rem}.muted{color:#526173}@media(max-width:800px){.side{display:block}body{margin:.6rem}}
"""


def document(title: str, body: str, script: str = "") -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{esc(title)}</title><style>{STYLE}</style></head>"
        f"<body><main>{body}</main><script>{script}</script></body></html>"
    )


def regenerate(pack: Path) -> None:
    summary = read_json(pack / "validation_summary.json")
    if sha256_file(pack / "draft_items.jsonl") != summary["draft_items_sha256"]:
        raise ValueError("Draft changed: create a new draft run; do not reuse review decisions")
    items = list(read_rows(pack / "draft_items.jsonl"))
    before = sha256_file(pack / "review.csv")
    reviews = {r["item_id"]: r for r in review_rows(pack, items)}
    rows = []
    for position, item in enumerate(items):
        identity = item["item_id"]
        review = reviews[identity]
        nav = '<a href="../index.html">Back to Index</a>'
        if position:
            nav += f' | <a href="{items[position - 1]["item_id"]}.html">Previous</a>'
        if position + 1 < len(items):
            nav += f' | <a href="{items[position + 1]["item_id"]}.html">Next</a>'
        body = f"{nav}<h1>{identity}</h1><p>{esc(item['question_type'])} | {esc(review['overall_verdict'])}</p>"
        body += '<p class="notice">Single-reviewer draft, not gold. Edit the matching review.csv row; regenerate to display your saved decision. This HTML does not save decisions.</p>'
        body += f"<section><h2>Question</h2><p>{esc(item['question'])}</p><h2>Reference answer</h2><pre>{esc(item['reference_answer'])}</pre>"
        body += "<h2>Required facts / full-credit rubric</h2><ol>"
        for fact in item["required_answer_facts"]:
            body += f"<li><b>{fact['fact_id']}</b>: {esc(fact['text'])}<p>Support (OR groups; AND within each group): "
            body += (
                " OR ".join(
                    " + ".join(f'<a href="#{e}">{e}</a>' for e in g) for g in fact["support_groups"]
                )
                + "</p></li>"
            )
        body += (
            "</ol><p>" + esc(item["rubric"]["acceptable_equivalents"]) + "</p><p>Material errors: "
        )
        body += esc(item["rubric"]["material_errors"]) + "</p></section>"
        if item["table_context"]:
            body += "<section><h2>Table cell and interpretation context</h2><dl>"
            by_id = {e["evidence_id"]: e for e in item["evidence"]}
            for role in ("caption", "row_key", "column_header", "cell_value", "footnotes"):
                body += f"<dt><b>{esc(role.replace('_', ' '))}</b></dt><dd>"
                body += (
                    "; ".join(
                        f'<a href="#{eid}">{esc(by_id[eid]["source_text"])}</a>'
                        for eid in item["table_context"][role]
                    )
                    or "None applicable"
                )
                body += "</dd>"
            body += "</dl></section>"
        body += (
            "<section><h2>Your CSV review</h2><pre>"
            + esc(json.dumps(review, indent=2))
            + "</pre></section>"
        )
        for evidence in item["evidence"]:
            eid = evidence["evidence_id"]
            supported = [
                f["fact_id"]
                for f in item["required_answer_facts"]
                if any(eid in group for group in f["support_groups"])
            ]
            body += f'<article id="{eid}"><h2>{eid}</h2><p>{esc(evidence["source_filename"])}; clause {esc(evidence["clause"])}: {esc(evidence["section_name"])}</p>'
            body += f"<p>Supports: {esc(', '.join(supported))}</p><p>PDF SHA-256: <code>{evidence['canonical_pdf_sha256']}</code></p>"
            official = evidence["official_document_url"] or evidence["official_archive_url"]
            label = (
                "Official 3GPP archive"
                if urlsplit(official).path.lower().endswith(".zip")
                else "Official 3GPP source"
            )
            body += f'<p><a href="{esc(official)}">{label}</a> (internet required; screenshots work offline)</p>'
            for span in evidence["page_slices"]:
                page = span["physical_pdf_page"]
                uri = esc(span["pdf_page_uri"])
                image = span["images"]
                body += f'<div class="side"><div><h3>Physical PDF page {page} | Printed label: {esc(span["printed_page_label"]) or "unknown"}</h3>'
                body += f"<p>Raw offsets [{span['start_offset_page']}, {span['end_offset_page']})</p><pre>{esc(span['evidence_text'])}</pre>"
                body += f"<p>Persisted UTF-8 page-text SHA-256: <code>{span['page_text_sha256']}</code></p>"
                body += f'<p class="path">{esc(span["absolute_pdf_path"])}</p><p><a href="{uri}">Open {esc(evidence["canonical_pdf_filename"])} at physical page {page}</a></p>'
                body += "<p>If your viewer ignores the page jump, enter the physical page number above, not a printed label.</p>"
                body += (
                    "<details><summary>Highlight geometry and source location</summary><pre>"
                    + esc(
                        json.dumps(
                            {
                                "image": image,
                                "table_cell": evidence["source_table_cell"],
                                "location_method": evidence["visual_location_method"],
                            },
                            indent=2,
                        )
                    )
                    + "</pre></details></div><div>"
                )
                body += '<p>Amber: this exact citation. Blue: other cited table context on this page.</p><button type="button" class="zoom-toggle" aria-pressed="false">Zoom 2x</button><div class="preview">'
                body += f'<a href="{uri}"><img loading="lazy" src="../{image["crop"]}" alt="Highlighted crop of physical PDF page {page}"></a>'
                body += f'<details><summary>Highlighted full page {page}</summary><a href="{uri}"><img loading="lazy" src="../{image["highlighted_page"]}" alt="Highlighted full physical PDF page {page}"></a></details>'
                body += f'<details><summary>Unannotated full page {page}</summary><a href="{uri}"><img loading="lazy" src="../{image["full_page"]}" alt="Unmodified full physical PDF page {page}"></a></details></div></div></div>'
            body += "</article>"
        body += nav
        zoom_script = """document.querySelectorAll('.zoom-toggle').forEach(b=>b.addEventListener('click',()=>{const active=b.nextElementSibling.classList.toggle('zoom');b.textContent=active?'Fit width':'Zoom 2x';b.setAttribute('aria-pressed',String(active))}));"""
        (pack / "items" / f"{identity}.html").write_text(
            document(identity, body, zoom_script), encoding="utf-8"
        )
        rows.append(
            f'<tr data-spec="{item["specification_number"]}" data-type="{item["question_type"]}" data-status="{review["overall_verdict"]}">'
            f'<td><a href="items/{identity}.html">{identity}</a></td><td>{item["specification_number"]}</td>'
            f"<td>{item['question_type']}</td><td>{review['overall_verdict']}</td><td>{esc(item['question'])}</td></tr>"
        )
    controls = '<label>Search <input id="search" type="search"></label>'
    for field, values in (
        ("spec", sorted({i["specification_number"] for i in items})),
        ("type", sorted({i["question_type"] for i in items})),
        ("status", STATUSES),
    ):
        controls += (
            f'<label>{field} <select id="{field}"><option value="">All</option>'
            + "".join(f"<option>{esc(v)}</option>" for v in values)
            + "</select></label>"
        )
    counts = {s: sum(r["overall_verdict"] == s for r in reviews.values()) for s in STATUSES}
    body = (
        f"<h1>Release 19: {len(items)}-item review pack</h1><p>Pack ID: {esc(summary['pack_id'])}</p>"
        '<p class="notice">Verified-subset pilot, not a passed full-corpus benchmark. All judgments belong to one human reviewer. No RAG configurations evaluated.</p>'
        f"<p>Total: {len(items)} | {esc(' | '.join(f'{s}: {n}' for s, n in counts.items()))}</p>"
        '<p>Edit <a href="review.csv">review.csv</a>, using Pass/Fail for the five quality checks and Pending/Approved/Revise/Rejected for the verdict. Include reviewer ID and ISO date. Regenerate HTML without changing the CSV. Only approved, complete rows can be frozen.</p>'
        '<p><a href="draft_items.jsonl">Draft JSONL</a> | <a href="validation_summary.json">Validation summary</a></p>'
        f'{controls}<p id="shown"></p><table><thead><tr><th>Item ID</th><th>Specification</th><th>Type</th><th>Status</th><th>Question</th></tr></thead><tbody>'
        + "".join(rows)
        + "</tbody></table>"
    )
    script = """const rows=[...document.querySelectorAll('tbody tr')];
function filter(){let n=0;for(const r of rows){r.hidden= !r.textContent.toLowerCase().includes(document.getElementById('search').value.toLowerCase()) || ['spec','type','status'].some(k=>document.getElementById(k).value && document.getElementById(k).value!==r.dataset[k]);if(!r.hidden)n++}document.getElementById('shown').textContent=n+' items shown'}
document.querySelectorAll('input,select').forEach(e=>e.addEventListener('input',filter));filter();"""
    (pack / "index.html").write_text(
        document("Release 19 human review", body, script), encoding="utf-8"
    )
    if sha256_file(pack / "review.csv") != before:
        raise ValueError("Regeneration changed the authoritative review CSV")


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for key, value in attrs if key in {"href", "src"} and value)


def validate(pack: Path) -> dict:
    summary = read_json(pack / "validation_summary.json")
    items = list(read_rows(pack / "draft_items.jsonl"))
    if len({i["item_id"] for i in items}) != len(items):
        raise ValueError("Duplicate item IDs")
    if len({i["question"] for i in items}) != len(items):
        raise ValueError("Duplicate questions")
    if sha256_file(pack / "draft_items.jsonl") != summary["draft_items_sha256"]:
        raise ValueError("Draft integrity mismatch")
    for path, expected in summary["input_paths_sha256"].items():
        if sha256_file(Path(path)) != expected:
            raise ValueError(f"Frozen run input changed: {path}")
    for name, expected in summary["image_sha256"].items():
        if sha256_file(pack / name) != expected:
            raise ValueError(f"Screenshot changed: {name}")
    review_rows(pack, items)
    frame = pd.read_parquet(Path(summary["audit"]) / "page_text.parquet")
    pages = {
        (r["canonical_pdf_sha256"], r["physical_pdf_page"]): r for r in frame.to_dict("records")
    }
    scope = Scope(Path(summary["root"]) / "config/rel19-reduced-scope-v1.json")
    count = 0
    with ExitStack() as stack:
        pdfs = {}
        for item in items:
            ids = {e["evidence_id"] for e in item["evidence"]}
            by_id = {e["evidence_id"]: e for e in item["evidence"]}
            if not item["required_answer_facts"]:
                raise ValueError("Item has no required answer facts")
            for fact in item["required_answer_facts"]:
                if not fact["support_groups"] or any(
                    not group or not set(group) <= ids for group in fact["support_groups"]
                ):
                    raise ValueError("Answer fact lacks evidence")
            if item["question_type"] == "multi-evidence" and len(ids) < 2:
                raise ValueError("Multi-evidence item has only one passage")
            for evidence in item["evidence"]:
                filename = evidence["source_filename"]
                if filename not in scope.components:
                    raise ValueError("Excluded or unknown source leaked into review pack")
                component = scope.components[filename]
                path = Path(evidence["absolute_pdf_path"])
                if str(path) not in pdfs:
                    if sha256_file(path) != evidence["canonical_pdf_sha256"]:
                        raise ValueError("PDF hash changed")
                    pdfs[str(path)] = stack.enter_context(fitz.open(path))
                pdf = pdfs[str(path)]
                for span in evidence["page_slices"]:
                    physical = span["physical_pdf_page"]
                    if not component.first_page <= physical <= component.last_page:
                        raise ValueError("Citation crosses the allowed fragment page bounds")
                    if (
                        span["pdf_page_uri"]
                        != path.resolve(strict=True).as_uri() + f"#page={physical}"
                    ):
                        raise ValueError("Incorrect existing-PDF page URI")
                    _, boxes = verify_slice(
                        pdf[physical - 1], pages[(evidence["canonical_pdf_sha256"], physical)], span
                    )
                    if boxes != span["images"]["highlight_boxes"]:
                        raise ValueError("Screenshot highlights do not match exact evidence glyphs")
                    for eid, context_boxes in span["images"]["context_highlight_boxes"].items():
                        if eid not in by_id:
                            raise ValueError("Table highlight has uncited context")
                        matching = [
                            s
                            for s in by_id[eid]["page_slices"]
                            if s["physical_pdf_page"] == physical
                            and s["absolute_pdf_path"] == str(path)
                        ]
                        if len(matching) != 1:
                            raise ValueError("Table context highlight has an ambiguous page")
                        _, expected = verify_slice(
                            pdf[physical - 1],
                            pages[(evidence["canonical_pdf_sha256"], physical)],
                            matching[0],
                        )
                        if context_boxes != expected:
                            raise ValueError(
                                "Table context highlight disagrees with evidence offsets"
                            )
                    pix = fitz.Pixmap(str(pack / span["images"]["full_page"]))
                    rect = pdf[physical - 1].rect
                    if abs(pix.width - rect.width * 2) > 1 or abs(pix.height - rect.height * 2) > 1:
                        raise ValueError("Full-page screenshot resolution/page size mismatch")
                    count += 1
            if item["table_context"]:
                for field in ("caption", "row_key", "column_header", "cell_value"):
                    if (
                        not item["table_context"][field]
                        or not set(item["table_context"][field]) <= ids
                    ):
                        raise ValueError("Table interpretation context is incomplete")
    links = 0
    for page in [pack / "index.html", *sorted((pack / "items").glob("*.html"))]:
        parser = LinkParser()
        parser.feed(page.read_text(encoding="utf-8"))
        for link in parser.links:
            parsed = urlsplit(link)
            if parsed.scheme in {"https", "http"} or not parsed.path:
                continue
            target = (
                Path(unquote(parsed.path))
                if parsed.scheme == "file"
                else page.parent / unquote(parsed.path)
            )
            if not target.exists():
                raise ValueError(f"Broken local link in {page}: {link}")
            links += 1
    summary["automated_validation"] = {
        "passed": True,
        "page_local_slices_checked": count,
        "local_links_checked": links,
        "unique_item_ids": True,
        "fact_support_complete": True,
        "pdf_hashes_pages_raw_offsets_and_glyph_boxes": True,
        "table_context_complete": True,
        "excluded_fragment_absent": True,
        "csv_preserved_by_regeneration": True,
    }
    (pack / "validation_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary["automated_validation"]


def export_approved(pack: Path, destination: Path, version: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", version):
        raise ValueError("Supply an explicit simple held-out version identifier")
    validate(pack)
    items = list(read_rows(pack / "draft_items.jsonl"))
    rows = review_rows(pack, items)
    approved = [r for r in rows if r["overall_verdict"] == "Approved"]
    if not approved:
        raise ValueError("No human-approved items; no held-out export created")
    if any(row["overall_verdict"] == "Pending" for row in rows):
        raise ValueError("Finish reviewing every item before freezing the held-out set")
    for row in approved:
        if (
            not row["reviewer_id"].strip()
            or not row["review_date"].strip()
            or any(row[k] != "Pass" for k in CHECKS)
            or row["suggested_correction"].strip()
        ):
            raise ValueError(
                "Approval needs identity/date, five Pass checks and no pending correction"
            )
        datetime.fromisoformat(row["review_date"])
    if len({r["reviewer_id"].strip() for r in approved}) != 1:
        raise ValueError("This pack is a single-reviewer validation design")
    selected_ids = {r["item_id"] for r in approved}
    selected = [i for i in items if i["item_id"] in selected_ids]
    if any(i["revision_flags"] for i in selected):
        raise ValueError("Flagged drafts must be revised in a fresh run before export")
    destination.mkdir(parents=True, exist_ok=False)
    output = destination / "held_out.jsonl"
    with output.open("x", encoding="utf-8") as stream:
        for item in selected:
            stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    image_hashes = {}
    for item in selected:
        for evidence in item["evidence"]:
            for span in evidence["page_slices"]:
                for key in ("full_page", "highlighted_page", "crop"):
                    relative = span["images"][key]
                    target = destination / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(pack / relative, target)
                    image_hashes[relative] = sha256_file(target)
    write_json(
        destination / "freeze_manifest.json",
        {
            "version": version,
            "review_design": "single-reviewer human validation",
            "source_pack": str(pack.resolve()),
            "source_draft_sha256": sha256_file(pack / "draft_items.jsonl"),
            "review_csv_sha256": sha256_file(pack / "review.csv"),
            "review_decisions": approved,
            "held_out_sha256": sha256_file(output),
            "item_count": len(selected),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "evidence_images_root": ".",
            "image_sha256": image_hashes,
            "rag_evaluation_performed": False,
        },
    )
    for p in destination.rglob("*"):
        if p.is_file():
            p.chmod(0o444)
    destination.chmod(0o555)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("build")
    create.add_argument("--root", type=Path, default=Path.cwd())
    create.add_argument("--output", type=Path, default=Path("data/reports/human_review_100"))
    for name in ("regenerate", "validate", "export"):
        command = sub.add_parser(name)
        command.add_argument("--pack", type=Path, required=True)
        if name == "export":
            command.add_argument("--output", type=Path, required=True)
            command.add_argument("--version", required=True)
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.root.resolve(), args.output.resolve()))
    elif args.command == "regenerate":
        regenerate(args.pack.resolve())
        print(validate(args.pack.resolve()))
    elif args.command == "validate":
        print(validate(args.pack.resolve()))
    else:
        export_approved(args.pack.resolve(), args.output.resolve(), args.version)
        print(args.output.resolve())


if __name__ == "__main__":
    main()
