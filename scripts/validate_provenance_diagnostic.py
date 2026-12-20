"""Validate immutable diagnostics into a fresh report directory.

Usage: validate_provenance_diagnostic.py AUDIT BASELINE OUTPUT
Exit 1 means validation failures were recorded, not that the report was lost.
"""
import hashlib
import json
import re
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

import fitz
import pandas as pd
from docx import Document
from docx.oxml.ns import qn

from g3pp_benchmark.ingestion.grounding import (
    EXTRACTOR_V1, EXTRACTOR_V2, docx_paragraphs, paragraph_content_v2,
)
from g3pp_benchmark.ingestion.pdf_parser import (
    evidence_body_bounds, detect_printed_page, extract_character_geometry,
)
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.validation.diagnostic import (
    MATH_METHOD, TOC_METHOD, normalized, validate_markdown_source, validate_math_layout,
    validate_reconstruction, validate_slices,
)


def signature(row):
    spans = row.get("evidence_spans") or [row]
    return (row["clause"], tuple(
        (s["physical_pdf_page"], s["start_offset_page"], s["end_offset_page"]) for s in spans
    ))


def source_inventory(path, version, old_version):
    """Map filtered paragraph ordinals through their stable XML body positions."""
    document = Document(path)
    indices, old_indices, structures = {}, {}, {}
    counts = Counter()
    spatial_tags = {qn("m:" + tag) for tag in (
        "sSub", "sSup", "sSubSup", "sPre", "f", "nary", "rad", "acc",
        "bar", "groupChr", "eqArr", "m", "phant", "limLow", "limUpp",
    )}
    for xml_position, node in enumerate(document.element.body.iter(qn("w:p")), 1):
        legacy = "".join(
            "\t" if t.tag == qn("w:tab") else "\n" if t.tag == qn("w:br") else t.text or ""
            for t in node.iter() if t.tag in {qn("w:t"), qn("w:tab"), qn("w:br")}
        ).strip()
        current = paragraph_content_v2(node)["text"]
        for label, text, mapping in (
            ("new", legacy if version == EXTRACTOR_V1 else current, indices),
            ("old", legacy if old_version == EXTRACTOR_V1 else current, old_indices),
        ):
            if text:
                counts[label] += 1
                mapping[counts[label]] = xml_position
        structures[xml_position] = sorted({
            t.tag.split("}")[-1] for t in node.iter()
            if t.tag in spatial_tags
        })
    old_by_xml = {xml: index for index, xml in old_indices.items()}
    return (
        {r["source_paragraph_index"]: r for r in docx_paragraphs(path, version)},
        {index: old_by_xml.get(xml) for index, xml in indices.items()},
        {index: structures[xml] for index, xml in indices.items()},
    )


def validate(audit: Path, baseline: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    summary = json.loads((audit / "summary.json").read_text())
    prior_summary = json.loads((baseline / "summary.json").read_text())
    version = summary.get("extractor_version", EXTRACTOR_V1)
    old_version = prior_summary.get("extractor_version", EXTRACTOR_V1)
    pages = {}
    counts, failures, metrics, fragments = Counter(), Counter(), {}, {}
    accepted_sources, source_cache, old_records = {}, {}, {}
    source_bounds, toc_regions = {}, {}
    changed, samples = [], []
    with (baseline / "evidence_passages.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            old_records[row["source_filename"], row["source_paragraph_index"]] = signature(row)
    headings = {}
    for row in pd.read_parquet(audit / "clause_page_map.parquet").to_dict("records"):
        headings[row["source_filename"], row["source_paragraph_index"]] = row

    with ExitStack() as resources:
        issue_stream = resources.enter_context((output / "failures.jsonl").open("x"))
        pdfs = {}
        glyph_pages = {}

        def issue(kind, record, reasons):
            if reasons:
                failures.update(set(reasons))
                issue_stream.write(json.dumps({
                    "kind": kind, "source_filename": record.get("source_filename"),
                    "source_paragraph_index": record.get("source_paragraph_index"),
                    "physical_pdf_page": record.get("physical_pdf_page"),
                    "reasons": sorted(set(reasons)),
                }) + "\n")

        for page in pd.read_parquet(audit / "page_text.parquet").to_dict("records"):
            key = page["document_id"], page["physical_pdf_page"]
            reasons = []
            path = page["canonical_pdf_path"]
            if path not in pdfs:
                if sha256_file(Path(path)) != page["canonical_pdf_sha256"]:
                    raise ValueError(f"Frozen PDF hash mismatch: {path}")
                pdfs[path] = resources.enter_context(fitz.open(path))
            physical = pdfs[path][page["physical_pdf_page"] - 1]
            if physical.get_text("text", sort=False) != page["page_text"]:
                reasons.append("persisted_text_differs_from_frozen_pdf")
            if hashlib.sha256(page["page_text"].encode()).hexdigest() != page["page_text_sha256"]:
                reasons.append("persisted_page_hash_mismatch")
            if evidence_body_bounds(physical, page["page_text"]) != (
                page["body_start_offset"], page["body_end_offset"],
            ):
                reasons.append("persisted_margin_bounds_differ_from_layout")
            if detect_printed_page(physical) != page["printed_page"]:
                reasons.append("persisted_printed_page_differs_from_layout")
            issue("page", page, reasons)
            pages[key] = page
            counts["pages_checked_against_frozen_pdf"] += 1

        with (audit / "evidence_passages.jsonl").open() as stream:
            for line in stream:
                row = json.loads(line)
                filename, index = row["source_filename"], row["source_paragraph_index"]
                if filename not in source_cache:
                    path = Path(row["canonical_source_path"])
                    if sha256_file(path) != row["source_sha256"]:
                        raise ValueError(f"Frozen DOCX hash mismatch: {path}")
                    source_cache[filename] = source_inventory(path, version, old_version)
                    extracted = source_cache[filename][0]
                    previous, active, following, upcoming = {}, None, {}, None
                    for i, r in extracted.items():
                        if r["paragraph_kind"] == "heading":
                            active = i
                        previous[i] = active
                    for i in reversed(extracted):
                        following[i] = upcoming
                        if extracted[i]["paragraph_kind"] == "heading":
                            upcoming = i
                    source_bounds[filename] = previous, following
                    component_pages = [p for p in pages.values() if p["source_filename"] == filename]
                    upper = (
                        (headings[filename, upcoming]["heading_physical_pdf_page"],
                         headings[filename, upcoming]["heading_start_offset_page"])
                        if upcoming is not None else
                        (component_pages[-1]["physical_pdf_page"], len(component_pages[-1]["page_text"]))
                    )
                    contents = [
                        (p["physical_pdf_page"], match.end())
                        for p in component_pages
                        for match in re.finditer(r"(?<!\w)Contents(?!\w)", p["page_text"])
                        if upper[0] is not None and (p["physical_pdf_page"], match.end()) <= upper
                    ]
                    toc_regions[filename] = (contents[0], upper) if len(contents) == 1 else None
                sources, old_indices, structures = source_cache[filename]
                source = sources[index]
                errors = validate_slices(row, pages) + validate_reconstruction(row)
                if (source["source_text"], source["clause"], source["section_name"]) != (
                    row["source_text"], row["clause"], row["section_name"],
                ):
                    errors.append("source_text_or_clause_differs_from_docx")
                if version == EXTRACTOR_V2 and source["math_spans"] != row.get("math_spans", []):
                    errors.append("source_math_spans_differ_from_docx")
                if version == EXTRACTOR_V2 and structures[index]:
                    key = row["document_id"], row["physical_pdf_page"]
                    if key not in glyph_pages:
                        glyph_pages[key] = extract_character_geometry(
                            pdfs[row["canonical_pdf_path"]][row["physical_pdf_page"] - 1],
                        )
                    errors.extend(validate_math_layout(row, source, glyph_pages[key]))
                if version == EXTRACTOR_V2 and source["math_unsupported"]:
                    errors.append("unsupported_math_accepted")
                if version == EXTRACTOR_V2 and source["embedded_object_types"]:
                    errors.append("embedded_object_not_verified_against_pdf_layout")
                spans = row.get("evidence_spans") or [row]
                first = spans[0]["physical_pdf_page"], spans[0]["start_offset_page"]
                last = spans[-1]["physical_pdf_page"], spans[-1]["end_offset_page"]
                hp = row.get("heading_source_paragraph_index")
                if hp is not None:
                    heading = headings.get((filename, hp))
                    if heading is None or heading["clause"] != row["clause"]:
                        errors.append("heading_clause_mismatch")
                    else:
                        page = pages[row["document_id"], row["heading_physical_pdf_page"]]
                        lo, hi = row["heading_start_offset_page"], row["heading_end_offset_page"]
                        if not 0 <= lo < hi <= len(page["page_text"]) or (
                            page["page_text"][lo:hi] != row["heading_evidence_text"]
                        ) or normalized(row["heading_evidence_text"]) != normalized(sources[hp]["source_text"]):
                            errors.append("heading_evidence_not_supported")
                        lower = (row["heading_physical_pdf_page"], lo if hp == index else hi)
                        if first < lower:
                            errors.append("span_before_source_heading")
                        expected_heading = source_bounds[filename][0][index]
                        if expected_heading != hp:
                            errors.append("assigned_heading_is_not_source_predecessor")
                elif row["clause"]:
                    errors.append("clause_without_heading")
                if last > (row["clause_end_physical_pdf_page"], row["clause_end_offset_page"]):
                    errors.append("span_after_clause_boundary")
                following = source_bounds[filename][1][index]
                if following is not None:
                    next_heading = headings[filename, following]
                    upper = (
                        next_heading["heading_physical_pdf_page"],
                        next_heading["heading_start_offset_page"],
                    )
                    if upper != (row["clause_end_physical_pdf_page"], row["clause_end_offset_page"]):
                        errors.append("clause_boundary_differs_from_next_source_heading")
                if any(pages[row["document_id"], s["physical_pdf_page"]]["source_filename"] != filename
                       for s in spans):
                    errors.append("cross_component_evidence")
                is_toc = source["source_style"].lower().startswith("toc")
                if row["normalization_method"] == TOC_METHOD and not is_toc:
                        errors.append("leader_rule_on_non_toc_source")
                if is_toc and hp is None:
                    region = toc_regions[filename]
                    if region is None or first < region[0] or last > region[1]:
                        errors.append("toc_span_outside_independently_verified_region")
                    else:
                        target = normalized("\n".join(s["evidence_text"] for s in spans))
                        occurrences = 0
                        for p in pages.values():
                            number = p["physical_pdf_page"]
                            if p["source_filename"] != filename or not region[0][0] <= number <= region[1][0]:
                                continue
                            lo = region[0][1] if number == region[0][0] else 0
                            hi = region[1][1] if number == region[1][0] else len(p["page_text"])
                            occurrences += normalized(p["page_text"][lo:hi]).count(target)
                        if occurrences != 1:
                            errors.append("ambiguous_toc_evidence")
                old_key = filename, old_indices.get(index)
                newly_accepted = old_key not in old_records
                if newly_accepted:
                    counts["newly_accepted_records"] += 1
                    counts["newly_accepted_characters"] += len(normalized(row["source_text"]))
                    if errors:
                        counts["newly_accepted_with_validation_failures"] += 1
                    if len(samples) < 12 or (row.get("evidence_spans") and len(samples) < 20):
                        samples.append({
                            "source_filename": filename, "source_paragraph_index": index,
                            "clause": row["clause"], "section_name": row["section_name"],
                            "heading_source_paragraph_index": hp,
                            "heading_evidence_text": row.get("heading_evidence_text"),
                            "evidence_spans": spans, "failures": sorted(set(errors)),
                        })
                elif old_records[old_key] != signature(row):
                    changed.append({
                        "source_filename": filename, "old_index": old_key[1], "new_index": index,
                        "old_signature": old_records[old_key], "new_signature": signature(row),
                    })
                counts["accepted_source_records_checked"] += 1
                counts["source_slices_checked"] += len(spans)
                counts["cross_page_records_checked"] += int(len(spans) > 1)
                counts["math_matcher_records_checked"] += row["normalization_method"] == MATH_METHOD
                counts["script_layout_records_checked"] += bool(row.get("math_layout_verified"))
                chars = len(normalized(row["source_text"]))
                metric = metrics.setdefault(filename, Counter())
                metric["accepted_records"] += 1
                metric["accepted_characters"] += chars
                metric["validation_failure_records"] += bool(errors)
                metric["validation_failure_characters"] += chars if errors else 0
                metric["technical_qa_eligible_records_reported"] += row["technical_qa_eligible"]
                metric["technical_qa_eligible_records_validated"] += bool(row["technical_qa_eligible"] and not errors)
                metric["toc_leader_characters_validated"] += chars if not errors and row["normalization_method"] == TOC_METHOD else 0
                issue("source", row, errors)
                accepted_sources[row["evidence_id"]] = (
                    source, signature(row), bool(errors),
                )

        with (audit / "markdown_pdf_alignment.jsonl").open() as stream:
            for line in stream:
                row = json.loads(line)
                metric = fragments.setdefault(Path(row["markdown_path"]).name, Counter())
                chars = len(normalized(row["markdown_text"]))
                metric["eligible_characters"] += chars
                metric["blocks"] += 1
                if not row["accepted_for_review"]:
                    continue
                errors = validate_slices(row, pages)
                source = accepted_sources.get(row["evidence_id"])
                if source is None:
                    errors.append("markdown_missing_accepted_source")
                else:
                    errors.extend(validate_markdown_source(row, source[0]))
                    if signature(row) != source[1]:
                        errors.append("markdown_source_occurrence_mismatch")
                    if source[2]:
                        errors.append("markdown_source_failed_validation")
                metric["accepted_characters"] += chars
                metric["validation_failure_characters"] += chars if errors else 0
                metric["technical_qa_eligible_blocks_reported"] += bool(row["technical_qa_eligible"])
                metric["technical_qa_eligible_blocks_validated"] += bool(row["technical_qa_eligible"] and not errors)
                issue("markdown", row, errors)
                counts["accepted_markdown_blocks_checked"] += 1

    for entry in summary["markdown_fragments"]:
        metric = fragments[entry["markdown_filename"]]
        metric["character_deficit_to_95_reported"] = max(
            0, (95 * metric["eligible_characters"] + 99) // 100 - metric["accepted_characters"],
        )
    input_names = [
        "summary.json", "page_text.parquet", "paragraph_provenance.parquet",
        "clause_page_map.parquet", "evidence_passages.jsonl", "markdown_pdf_alignment.jsonl",
    ]
    result = {
        "passed": not failures, "audit": str(audit.resolve()), "baseline": str(baseline.resolve()),
        "extractor_version": version, "baseline_extractor_version": old_version,
        "input_sha256": {name: sha256_file(audit / name) for name in input_names},
        "counts": counts, "failure_counts": failures,
        "per_source_component": metrics, "per_markdown_fragment": fragments,
        "previously_accepted_changed_spans": changed, "new_clause_assignment_samples": samples,
        "historical_gate_verdicts_unchanged": True, "gold_ready": False,
        "limitations": [
            "Simple scripts require glyph baseline/size/position verification; fractions and other spatial structures remain unsupported.",
            "DOCX text is re-extracted with the recorded extractor; structure flags are inspected independently in XML.",
            "Margin layout is rechecked with the existing layout detector; no new footer removal is introduced.",
        ],
    }
    (output / "revalidation_results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"output": str(output), "passed": result["passed"], "counts": counts,
                      "failures": failures}, indent=2))
    return result


if __name__ == "__main__":
    result = validate(*(Path(value) for value in sys.argv[1:4]))
    sys.exit(0 if result["passed"] else 1)
