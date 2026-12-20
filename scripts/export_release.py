#!/usr/bin/env python3
"""Export the approved review items as a redistributable release.

Writes release/benchmark.jsonl, release/source_manifest.csv and
release/release_stats.json. Specification text (evidence source_text), absolute
local paths and reviewer scratch fields are never exported.
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONVERSION_RECIPE = (
    "LibreOffice headless: soffice --headless --convert-to pdf <docx>; run twice "
    "in isolated profiles and outputs verified identical; PDF pages are 1-based "
    "physical pages; start/end offsets are 0-based character offsets into the "
    "text of that page as extracted from the PDF."
)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def parse_literal(value):
    if isinstance(value, str):
        try:
            return ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return value
    return value


def citation(ev: dict) -> dict:
    slices = parse_literal(ev.get("page_slices")) or []
    table = parse_literal(ev.get("source_table_cell"))
    return {
        "evidence_id": ev["evidence_id"],
        "specification_number": ev["specification_number"],
        "specification_version": ev["specification_version"],
        "clause": ev["clause"],
        "section_name": ev["section_name"],
        "table_cell": table if isinstance(table, dict) else None,
        "source_docx": ev["source_filename"],
        "source_docx_sha256": ev["source_sha256"],
        "source_paragraph_index": int(ev["source_paragraph_index"]),
        "local_pdf_locator": {
            "label": "locally converted PDF; pagination may differ from other conversions",
            "pdf_sha256": ev["canonical_pdf_sha256"],
            "pages": [
                {
                    "physical_pdf_page": s["physical_pdf_page"],
                    "printed_page_label": s.get("printed_page_label"),
                    "start_offset": s["start_offset_page"],
                    "end_offset": s["end_offset_page"],
                }
                for s in slices
            ],
        },
    }


def apply_rewrite(item: dict, rewrite: dict) -> dict:
    texts = {f["fact_id"]: f["text"] for f in rewrite["required_answer_facts"]}
    facts = [{**f, "text": texts[f["fact_id"]]} for f in item["required_answer_facts"]]
    return {**item, "reference_answer": rewrite["reference_answer"], "required_answer_facts": facts}


def export_item(item: dict, rewrite: dict | None = None, reviewed: bool = False) -> dict:
    review = item["review"]
    source_texts = [norm(e["source_text"]) for e in item["evidence"]]
    verbatim = False
    if rewrite:
        item = apply_rewrite(item, rewrite)
    else:
        answer = norm(item["reference_answer"])
        verbatim = any(answer in t or t in answer for t in source_texts)
    status = (
        "verbatim_overlap_needs_rewording" if verbatim
        else ("reworded_approved" if reviewed else "reworded_pending_review") if rewrite else "ok"
    )
    return {
        "item_id": item["item_id"],
        "specification_number": item["specification_number"],
        "release": item["release"],
        "version": item["version"],
        "question_type": item["question_type"],
        "question": item["question"],
        "reference_answer": item["reference_answer"],
        "reference_answer_status": status,
        "required_answer_facts": item["required_answer_facts"],
        "scoring_criteria": {
            "acceptable_equivalents": item["rubric"]["acceptable_equivalents"],
            "material_errors": item["rubric"]["material_errors"],
        },
        "table_context": item.get("table_context"),
        "citations": [citation(e) for e in item["evidence"]],
        "review": {
            "reviewer_id": review["reviewer_id"],
            "review_date": review["review_date"],
            "overall_verdict": review["overall_verdict"],
            "criteria": {
                k: review[k]
                for k in (
                    "question_clarity",
                    "reference_answer_correctness",
                    "evidence_sufficiency",
                    "citation_and_screenshot_accuracy",
                    "rubric_quality",
                )
            },
            "independently_checked": False,
        },
    }


def write_manifest(rows: list[dict], path: Path, tspec_revision: str) -> None:
    fields = [
        "specification_number", "specification_version", "release",
        "specification_title", "official_source_url", "source_docx_sha256",
        "source_archive_sha256", "local_pdf_sha256", "tspec_llm_revision",
        "conversion_recipe",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({
                "specification_number": r["specification_number"],
                "specification_version": r["specification_version"],
                "release": r["release"],
                "specification_title": r["specification_title"],
                "official_source_url": r["official_archive_url"],
                "source_docx_sha256": r["canonical_source_sha256"],
                "source_archive_sha256": r["original_archive_sha256"],
                "local_pdf_sha256": r["canonical_pdf_sha256"],
                "tspec_llm_revision": tspec_revision,
                "conversion_recipe": CONVERSION_RECIPE,
            })


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--approved", default=str(ROOT / "data/reports/approved_600_results.json"))
    p.add_argument("--manifest", default=str(ROOT / "data/input/source_manifest.csv"))
    p.add_argument("--out", default=str(ROOT / "release"))
    p.add_argument("--rewrites", nargs="*", default=[],
                   help="JSONL files of reworded answers; later files override earlier ones")
    p.add_argument("--decisions",
                   help="CSV with item_id,decision. When given, a reworded item is released "
                        "only if its decision is 'approve'; others are left out")
    p.add_argument("--tspec-revision", default="TO_CONFIRM",
                   help="TSpec-LLM Hugging Face commit hash or dataset version used")
    args = p.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    items = json.loads(Path(args.approved).read_text(encoding="utf-8"))["items"]
    rewrites: dict[str, dict] = {}
    for path in args.rewrites:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            rewrites[rec["item_id"]] = rec
    approved_ids = None
    if args.decisions:
        with open(args.decisions, newline="", encoding="utf-8") as fh:
            approved_ids = {r["item_id"] for r in csv.DictReader(fh)
                            if r["decision"].strip().lower() == "approve"}
    exported = []
    for i in items:
        if i["verdict"] != "Approved":
            continue
        rewrite = rewrites.get(i["item_id"])
        if rewrite and approved_ids is not None and i["item_id"] not in approved_ids:
            continue
        exported.append(export_item(i, rewrite, reviewed=approved_ids is not None))
    with (out / "benchmark.jsonl").open("w", encoding="utf-8") as fh:
        for rec in exported:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with open(args.manifest, newline="", encoding="utf-8") as fh:
        manifest = list(csv.DictReader(fh))
    used = {(c["specification_number"], c["specification_version"])
            for r in exported for c in r["citations"]}
    manifest = [m for m in manifest
                if (m["specification_number"], m["specification_version"]) in used]
    write_manifest(manifest, out / "source_manifest.csv", args.tspec_revision)

    stats = {
        "released_questions": len(exported),
        "by_specification": Counter(r["specification_number"] for r in exported),
        "by_question_type": Counter(r["question_type"] for r in exported),
        "reference_answer_status": Counter(r["reference_answer_status"] for r in exported),
        "independently_checked": sum(r["review"]["independently_checked"] for r in exported),
        "single_reviewer_only": sum(not r["review"]["independently_checked"] for r in exported),
        "reviewers": sorted({r["review"]["reviewer_id"] for r in exported}),
    }
    (out / "release_stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
