"""Canonical PDF page extraction and exact-text Markdown alignment."""

from pathlib import Path
from typing import Any

from g3pp_benchmark.ingestion.clause_parser import parse_clause_headings
from g3pp_benchmark.ingestion.pdf_parser import extract_pdf_pages
from g3pp_benchmark.schemas.documents import PageRecord
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.ingestion.canonical_sources import markdown_pdf_alignment


def extract_document_page_rows(
    pdf_path: Path,
    document_id: str,
    specification_number: str,
    specification_version: str,
    release: str,
) -> tuple[list[PageRecord], list[dict[str, Any]]]:
    """Extract canonical pages and create explicit clause-to-page associations."""
    pages = extract_pdf_pages(pdf_path, document_id)
    if [page.physical_pdf_page for page in pages] != list(range(1, len(pages) + 1)):
        raise ValueError(f"Non-contiguous physical PDF page numbering: {pdf_path}")

    clause_rows: list[dict[str, Any]] = []
    current_clause = ""
    current_title = ""
    for page in pages:
        headings = parse_clause_headings(page.page_text)
        if headings:
            for heading in headings:
                clause_rows.append(
                    _clause_row(
                        page,
                        specification_number,
                        specification_version,
                        release,
                        heading.clause,
                        heading.title,
                        "heading_on_page",
                        1.0,
                    )
                )
            current_clause = headings[-1].clause
            current_title = headings[-1].title
        elif current_clause:
            clause_rows.append(
                _clause_row(
                    page,
                    specification_number,
                    specification_version,
                    release,
                    current_clause,
                    current_title,
                    "preceding_heading_carry_forward",
                    0.95,
                )
            )
    return pages, clause_rows


def align_markdown_fragment(
    markdown_path: Path,
    pages: list[PageRecord],
    specification_number: str,
    specification_version: str,
    release: str,
    physical_page_offset: int = 0,
) -> dict[str, Any]:
    """Map one fragment only through exact normalized six-token text sequences."""
    if not pages:
        raise ValueError(f"No canonical PDF pages supplied for {markdown_path}")
    result = markdown_pdf_alignment(
        markdown_path.read_text(encoding="utf-8", errors="replace"),
        [page.page_text for page in pages],
    )
    local_pages = result["matched_pages"]
    physical_pages = [int(page) + physical_page_offset for page in local_pages]
    return {
        "markdown_path": str(markdown_path.resolve()),
        "markdown_sha256": sha256_file(markdown_path),
        "specification_number": specification_number,
        "specification_version": specification_version,
        "release": release,
        "mapping_method": result["mapping_method"],
        "mapping_confidence": result["alignment_rate"],
        "alignment_rate": result["alignment_rate"],
        "matched_characters": result["matched_characters"],
        "eligible_characters": result["eligible_characters"],
        "matched_physical_pdf_pages": physical_pages,
        "status": result["status"],
    }


def _clause_row(
    page: PageRecord,
    specification_number: str,
    specification_version: str,
    release: str,
    clause: str,
    clause_title: str,
    mapping_method: str,
    confidence: float,
) -> dict[str, Any]:
    return {
        "document_id": page.document_id,
        "specification_number": specification_number,
        "specification_version": specification_version,
        "release": release,
        "clause": clause,
        "clause_title": clause_title,
        "physical_pdf_page": page.physical_pdf_page,
        "printed_page": page.printed_page,
        "mapping_method": mapping_method,
        "mapping_confidence": confidence,
        "page_text_sha256": page.page_text_sha256,
        "canonical_pdf_sha256": page.canonical_pdf_sha256,
    }
