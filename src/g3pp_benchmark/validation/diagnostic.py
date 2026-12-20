"""Read-only checks of saved diagnostic evidence; never relocate an accepted span."""

import hashlib
import re

from g3pp_benchmark.ingestion.grounding import (
    markdown_source_transformations, normalize_layout_with_offsets, normalize_with_offsets,
    split_toc_row, verify_script_layout,
)
from g3pp_benchmark.ingestion.pdf_parser import CharacterGeometry

TOC_METHOD = "toc_row_dot_leader_between_entry_and_page_reference"
MATH_METHOD = "office_math_whitespace_insensitive_within_equation"


def normalized(text: str) -> str:
    return normalize_with_offsets(text)[0]


def validate_markdown_source(record: dict, source: dict) -> list[str]:
    transformations = markdown_source_transformations(record["markdown_text"], source)
    if transformations is None:
        return ["markdown_source_text_mismatch"]
    if record.get("markdown_source_transformations", []) != transformations:
        return ["markdown_source_transformations_mismatch"]
    return []


def validate_math_layout(
    record: dict, source: dict, geometry: dict[int, CharacterGeometry],
) -> list[str]:
    if (record.get("math_layout_verified") is not True
            or record.get("math_layout_method") != "pdf_glyph_script_geometry_v1"
            or record.get("math_scripts") != source.get("math_scripts")
            or not verify_script_layout(source, record, geometry)):
        return ["equation_structure_not_verified_against_pdf_layout"]
    return []


def validate_slices(record: dict, pages: dict) -> list[str]:
    errors = []
    spans = record.get("evidence_spans") or [record]
    previous_page = None
    for span in spans:
        number = span["physical_pdf_page"]
        page = pages.get((record["document_id"], number))
        if page is None:
            errors.append("missing_persisted_page")
            continue
        text = page["page_text"]
        if (hashlib.sha256(text.encode()).hexdigest() != page["page_text_sha256"]
                or span["page_text_sha256"] != page["page_text_sha256"]):
            errors.append("page_hash_mismatch")
        start, end = span["start_offset_page"], span["end_offset_page"]
        if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)):
            errors.append("invalid_offsets")
        elif text[start:end] != span["evidence_text"]:
            errors.append("raw_evidence_mismatch")
        if span["printed_page"] != page["printed_page"]:
            errors.append("printed_page_mismatch")
        if previous_page is not None and number != previous_page + 1:
            errors.append("nonadjacent_cross_page_spans")
        previous_page = number
    if len(spans) > 1:
        first, last = spans[0], spans[-1]
        first_page = pages[(record["document_id"], first["physical_pdf_page"])]
        last_page = pages[(record["document_id"], last["physical_pdf_page"])]
        if (first["end_offset_page"] != len(
                first_page["page_text"][:first_page["body_end_offset"]].rstrip())
                or last["start_offset_page"] != last_page["body_start_offset"]
                + len(last_page["page_text"][last_page["body_start_offset"]:]) -
                len(last_page["page_text"][last_page["body_start_offset"]:].lstrip())):
            errors.append("cross_page_join_not_at_verified_body_boundaries")
        for key in ("physical_pdf_page", "start_offset_page", "end_offset_page", "evidence_text"):
            if record[key] != first[key]:
                errors.append("top_level_span_differs_from_first_slice")
    return sorted(set(errors))


def validate_reconstruction(record: dict) -> list[str]:
    spans = record.get("evidence_spans") or [record]
    evidence = "\n".join(s["evidence_text"] for s in spans)
    source = record["source_text"]
    method = record["normalization_method"]
    if method == TOC_METHOD:
        row = split_toc_row(source)
        if row is None:
            return ["invalid_source_toc_row"]
        entry, reference = row
        pattern = re.escape(entry) + r" ?\.{5,} ?" + re.escape(reference)
        return [] if re.fullmatch(pattern, normalized(evidence)) else ["toc_entry_or_reference_mismatch"]
    if method == MATH_METHOD:
        cursor, pieces = 0, []
        for start, end in record["math_spans"]:
            if not 0 <= cursor <= start < end <= len(source):
                return ["invalid_math_source_offsets"]
            literal = normalized(source[cursor:start])
            if literal:
                pieces.append(re.escape(literal))
            equation = re.sub(r"\s+", "", normalized(source[start:end]))
            pieces.append(r"\s*".join(re.escape(c) for c in equation))
            cursor = end
        literal = normalized(source[cursor:])
        if literal:
            pieces.append(re.escape(literal))
        return [] if re.fullmatch(r"\s*".join(pieces), normalized(evidence)) else [
            "equation_symbol_order_or_literal_text_mismatch"
        ]
    soft = method == "source_supported_soft_hyphen_linebreak"
    if method == "layout_whitespace_around_punctuation":
        return [] if normalize_layout_with_offsets(evidence)[0] == normalize_layout_with_offsets(source)[0] else [
            "source_layout_reconstruction_mismatch"
        ]
    if method not in {
        "source_supported_soft_hyphen_linebreak", "whitespace_ligatures_hard_hyphens_preserved",
        "layout_whitespace_around_punctuation",
    }:
        return ["unapproved_normalization"]
    return [] if normalize_with_offsets(evidence, discretionary_soft_hyphens=soft)[0] == normalized(source) else [
        "source_reconstruction_mismatch"
    ]
