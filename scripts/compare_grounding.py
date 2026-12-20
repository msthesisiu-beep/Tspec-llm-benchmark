"""Validate every recovered evidence slice and compare immutable pilot runs."""

import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from g3pp_benchmark.ingestion.grounding import (
    docx_paragraphs, normalize_with_offsets, span_end, span_start,
)
from g3pp_benchmark.schemas.documents import PageRecord
from g3pp_benchmark.schemas.evidence import EvidenceRecord
from g3pp_benchmark.utils.text_normalization import normalize_evidence_text
from g3pp_benchmark.validation.evidence_validator import validate_evidence_record
from report_grounding import write_csv


def read_jsonl(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


def page_records(audit):
    columns = ["document_id", "pdf_page_index", "physical_pdf_page", "printed_page",
               "page_text", "page_text_sha256", "canonical_pdf_sha256", "source_filename"]
    result, components = {}, {}
    for row in pd.read_parquet(audit / "page_text.parquet", columns=columns).to_dict("records"):
        name = row.pop("source_filename")
        record = PageRecord(**row)
        assert record.pdf_page_index + 1 == record.physical_pdf_page
        assert hashlib.sha256(record.page_text.encode()).hexdigest() == record.page_text_sha256
        key = record.document_id, record.physical_pdf_page
        result[key] = record
        components[key] = name
    return result, components


def main(baseline, candidate, output):
    output.mkdir(parents=True, exist_ok=True)
    before = json.loads((baseline / "summary.json").read_text())
    after = json.loads((candidate / "summary.json").read_text())
    for key in ("manifest_sha256", "conversion_record_sha256", "minimum_coverage"):
        assert before[key] == after[key], key
    comparisons = []
    for scope, field, identifier, coverage in (
        ("source", "documents", "specification_number", "source_character_coverage"),
        ("markdown", "markdown_fragments", "markdown_filename", "coverage"),
    ):
        old = {r[identifier]: r for r in before[field]}
        for row in after[field]:
            previous = old[row[identifier]]
            assert previous["eligible_characters"] == row["eligible_characters"]
            denominator = row["eligible_characters"]
            threshold = (95*denominator+99)//100
            comparisons.append(dict(
                gate=scope, specification_number=row["specification_number"],
                fragment=row.get("markdown_filename", ""),
                eligible_normalized_characters=denominator,
                before_accepted_characters=previous["accepted_characters"],
                after_accepted_characters=row["accepted_characters"],
                before_coverage=previous[coverage], after_coverage=row[coverage],
                before_deficit=max(0, threshold-previous["accepted_characters"]),
                after_deficit=max(0, threshold-row["accepted_characters"]),
            ))
    pages, components = page_records(candidate)
    prior_pages, prior_components = page_records(baseline)
    assert components == prior_components
    assert pages.keys() == prior_pages.keys()
    for key, page in pages.items():
        assert page.page_text_sha256 == prior_pages[key].page_text_sha256
        assert page.canonical_pdf_sha256 == prior_pages[key].canonical_pdf_sha256
    del prior_pages

    old = {}
    for path in ("evidence_passages.jsonl", "unresolved_passages.jsonl"):
        for row in read_jsonl(baseline / path):
            old[row["evidence_id"]] = {
                k: row.get(k) for k in (
                    "accepted_for_review", "rejection_reason", "clause", "section_name",
                    "physical_pdf_page", "start_offset_page", "end_offset_page",
                    "heading_physical_pdf_page", "heading_start_offset_page",
                )
            }
    counts = Counter()
    transitions = defaultdict(lambda: [0, 0])
    rng = random.Random(42)
    samples = {}
    sample_counts = Counter()
    accepted_lookup = {}
    missing_clause_characters = Counter()
    changed_path = output / "previously_accepted_changes.jsonl"
    with changed_path.open("x") as changes:
        for name in ("evidence_passages.jsonl", "unresolved_passages.jsonl"):
            for row in read_jsonl(candidate / name):
                previous = old.pop(row["evidence_id"])
                characters = len(normalize_with_offsets(row["source_text"])[0])
                if not row["clause"]:
                    missing_clause_characters[row["specification_number"]] += characters
                was, accepted = previous["accepted_for_review"], row["accepted_for_review"]
                status = "retained" if was and accepted else (
                    "newly_accepted" if accepted else "newly_rejected" if was else "still_rejected"
                )
                counts[status] += 1
                transition = transitions[(row["specification_number"], status,
                                          previous["rejection_reason"], row["rejection_reason"])]
                transition[0] += 1
                transition[1] += characters
                if accepted:
                    parts = row.get("evidence_spans") or [row]
                    for piece in parts:
                        page = pages[row["document_id"], piece["physical_pdf_page"]]
                        assert components[row["document_id"], piece["physical_pdf_page"]] == row["source_filename"]
                        combined = {**row, **piece}
                        evidence = EvidenceRecord(**{
                            key: combined[key] for key in EvidenceRecord.model_fields if key in combined
                        }, normalized_text=normalize_evidence_text(piece["evidence_text"]))
                        validate_evidence_record(evidence, page)
                        counts["validated_slices"] += 1
                    soft = row["normalization_method"] == "source_supported_soft_hyphen_linebreak"
                    assert normalize_with_offsets("\n".join(p["evidence_text"] for p in parts),
                                                  discretionary_soft_hyphens=soft)[0] == normalize_with_offsets(row["source_text"])[0]
                    if len(parts) > 1:
                        counts["multi_page_paragraphs"] += 1
                        assert parts[1]["physical_pdf_page"] == parts[0]["physical_pdf_page"] + 1
                    assert span_start(row) >= (row["heading_physical_pdf_page"], row["heading_start_offset_page"])
                    assert span_end(row) <= (row["clause_end_physical_pdf_page"], row["clause_end_offset_page"])
                    accepted_lookup[row["evidence_id"]] = (
                        row["occurrence_id"], row["source_filename"], row["source_paragraph_index"],
                        row["clause"], [(s["physical_pdf_page"], s["start_offset_page"],
                                        s["end_offset_page"]) for s in parts],
                    )
                differing = [
                    k for k in ("clause", "section_name", "physical_pdf_page", "start_offset_page",
                                "end_offset_page", "heading_physical_pdf_page", "heading_start_offset_page")
                    if previous[k] != row.get(k)
                ]
                if was and (not accepted or differing or row.get("evidence_spans")):
                    counts["previously_accepted_changed"] += 1
                    changes.write(json.dumps({
                        "evidence_id": row["evidence_id"], "source_filename": row["source_filename"],
                        "source_paragraph_index": row["source_paragraph_index"], "characters": characters,
                        "changed_fields": differing, "before": previous,
                        "after": {k: row.get(k) for k in (*previous.keys(), "evidence_spans")},
                    }) + "\n")
                    if accepted:
                        counts["retained_offset_changes"] += int(any(
                            k in differing for k in ("physical_pdf_page", "start_offset_page", "end_offset_page")
                        ))
                        counts["retained_clause_changes"] += int("clause" in differing)
                        counts["retained_heading_changes"] += int(any(
                            k in differing for k in ("heading_physical_pdf_page", "heading_start_offset_page")
                        ))
                if accepted and not was:
                    group = (row["source_filename"], previous["rejection_reason"],
                             "multi_page" if row.get("evidence_spans") else
                             "annex" if row["clause"][0].isalpha() else "numbered")
                    sample_counts[group] += 1
                    if group not in samples or rng.randrange(sample_counts[group]) == 0:
                        samples[group] = row
    assert not old
    for row in read_jsonl(candidate / "markdown_pdf_alignment.jsonl"):
        if not row["accepted_for_review"]:
            continue
        parts = row.get("evidence_spans") or [row]
        assert accepted_lookup[row["evidence_id"]] == (
            row["occurrence_id"], row["source_filename"], row["source_paragraph_index"], row["clause"],
            [(s["physical_pdf_page"], s["start_offset_page"], s["end_offset_page"]) for s in parts],
        )
        for piece in parts:
            combined = {**row, **piece}
            evidence = EvidenceRecord(**{
                key: combined[key] for key in EvidenceRecord.model_fields if key in combined
            }, normalized_text=normalize_evidence_text(piece["evidence_text"]))
            validate_evidence_record(evidence, pages[row["document_id"], piece["physical_pdf_page"]])
            counts["validated_markdown_slices"] += 1
        soft = row["normalization_method"] == "source_supported_soft_hyphen_linebreak"
        assert normalize_with_offsets("\n".join(p["evidence_text"] for p in parts),
                                      discretionary_soft_hyphens=soft)[0] == normalize_with_offsets(row["markdown_text"])[0]
        counts["validated_markdown_blocks"] += 1
    source_cache = {}
    audited = []
    for group, row in sorted(samples.items()):
        path = row["canonical_source_path"]
        if path not in source_cache:
            source_cache[path] = docx_paragraphs(Path(path))
        paragraphs = source_cache[path]
        actual = paragraphs[row["source_paragraph_index"]-1]
        heading = paragraphs[row["heading_source_paragraph_index"]-1]
        assert actual["source_text"] == row["source_text"]
        assert actual["clause"] == row["clause"] == heading["clause"]
        assert heading["paragraph_kind"] == "heading"
        page = pages[row["document_id"], row["heading_physical_pdf_page"]]
        heading_slice = page.page_text[row["heading_start_offset_page"]:row["heading_end_offset_page"]]
        assert heading_slice == row["heading_evidence_text"]
        assert normalize_with_offsets(heading_slice, discretionary_soft_hyphens=True)[0] == normalize_with_offsets(heading["source_text"], discretionary_soft_hyphens=True)[0]
        next_heading = next((p for p in paragraphs[row["heading_source_paragraph_index"]:]
                             if p["paragraph_kind"] == "heading"), None)
        upper = pages[row["document_id"], row["clause_end_physical_pdf_page"]]
        if next_heading:
            tail = upper.page_text[row["clause_end_offset_page"]:]
            assert normalize_with_offsets(tail, discretionary_soft_hyphens=True)[0].startswith(
                normalize_with_offsets(next_heading["source_text"], discretionary_soft_hyphens=True)[0]
            )
        else:
            assert row["clause_end_offset_page"] == len(upper.page_text)
        audited.append({
            "source_filename": row["source_filename"], "source_sha256": row["source_sha256"],
            "source_paragraph_index": row["source_paragraph_index"],
            "baseline_rejection_reason": group[1], "case": group[2],
            "clause": row["clause"], "section_name": row["section_name"],
            "heading_source_paragraph_index": row["heading_source_paragraph_index"],
            "heading_source_text": heading["source_text"],
            "heading_physical_pdf_page": row["heading_physical_pdf_page"],
            "heading_start_offset_page": row["heading_start_offset_page"],
            "heading_end_offset_page": row["heading_end_offset_page"],
            "evidence_span_start": span_start(row), "evidence_span_end": span_end(row),
            "next_source_heading": next_heading["source_text"] if next_heading else None,
            "verified_against_docx_and_pdf": True,
        })
    write_csv(output / "coverage_comparison.csv", comparisons)
    write_csv(output / "clause_eligibility_limits.csv", [
        dict(
            specification_number=row["specification_number"],
            eligible_normalized_characters=row["eligible_characters"],
            characters_without_source_clause=missing_clause_characters[row["specification_number"]],
            maximum_coverage_if_all_other_text_mapped=(
                1-missing_clause_characters[row["specification_number"]]/row["eligible_characters"]
            ),
        ) for row in after["documents"]
    ])
    write_csv(output / "acceptance_transitions.csv", [
        dict(specification_number=k[0], transition=k[1], before_reason=k[2], after_reason=k[3],
             records=v[0], normalized_characters=v[1]) for k, v in sorted(transitions.items())
    ])
    with (output / "new_clause_assignment_samples.json").open("x") as stream:
        json.dump(audited, stream, indent=2)
    result = dict(counts)
    result.update(persisted_pages=len(pages), audited_new_clause_assignments=len(audited),
                  frozen_hashes_unchanged=True, denominators_unchanged=True)
    with (output / "validation_results.json").open("x") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    main(args.baseline, args.candidate, args.output)
