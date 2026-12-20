from pathlib import Path

import fitz

from g3pp_benchmark.ingestion.clause_parser import (
    map_offsets_to_clause,
    parse_clause_headings,
)
from g3pp_benchmark.ingestion.page_mapping import (
    align_markdown_fragment,
    extract_document_page_rows,
)
from g3pp_benchmark.ingestion.pdf_parser import extract_pdf_pages


def test_extracts_physical_pages_and_footer_page_label(tmp_path: Path) -> None:
    pdf_path = tmp_path / "synthetic.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Synthetic heading")
    page.insert_text((72, 800), "17")
    document.new_page().insert_text((72, 72), "Second synthetic page")
    document.save(pdf_path)
    document.close()

    pages = extract_pdf_pages(pdf_path, "DOC-synthetic")

    assert len(pages) == 2
    assert pages[0].pdf_page_index == 0
    assert pages[0].physical_pdf_page == 1
    assert pages[0].printed_page == "17"
    assert pages[0].page_text_sha256
    assert pages[1].pdf_page_index == 1
    assert pages[1].physical_pdf_page == 2
    assert pages[1].printed_page is None


def test_page_record_preserves_grounding_extraction_order(tmp_path: Path):
    path = tmp_path / "out-of-order.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 300), "First stored paragraph.")
    page.insert_text((72, 100), "Second stored paragraph.")
    raw = page.get_text("text", sort=False)
    assert raw != page.get_text("text", sort=True)
    pdf.save(path)
    pdf.close()
    records = extract_pdf_pages(path, "DOC-test")
    assert records[0].page_text == raw


def test_maps_evidence_offsets_to_detected_clause() -> None:
    text = "5 General\nA synthetic statement.\n5.1 Scope\nAnother statement."
    headings = parse_clause_headings(text)

    clause = map_offsets_to_clause(text.index("Another"), headings)

    assert [(heading.clause, heading.title) for heading in headings] == [
        ("5", "General"),
        ("5.1", "Scope"),
    ]
    assert clause is not None
    assert clause.clause == "5.1"


def test_extracts_physical_pages_and_aligns_markdown_to_exact_pdf_text(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "synthetic-pilot.pdf"
    document = fitz.open()
    first = document.new_page()
    first.insert_text((72, 72), "1 Scope")
    first.insert_text((72, 110), "Synthetic opening statement.")
    first.insert_text((72, 800), "1")
    second = document.new_page()
    second.insert_text((72, 72), "Synthetic exact text identifies the second page.")
    second.insert_text((72, 800), "2")
    document.save(pdf_path)
    document.close()
    markdown_path = tmp_path / "synthetic.md"
    markdown_path.write_text(
        "<p>Synthetic exact text identifies the second page.</p>",
        encoding="utf-8",
    )

    pages, clause_rows = extract_document_page_rows(
        pdf_path, "DOC-synthetic", "38.001", "19.0.0", "Release 19"
    )
    alignment = align_markdown_fragment(
        markdown_path,
        pages[1:],
        "38.001",
        "19.0.0",
        "Release 19",
        physical_page_offset=1,
    )

    assert [page.physical_pdf_page for page in pages] == [1, 2]
    assert pages[0].printed_page == "1"
    assert pages[1].printed_page == "2"
    assert clause_rows[0]["clause"] == "1"
    assert alignment["mapping_confidence"] == 1.0
    assert alignment["matched_physical_pdf_pages"] == [2]
    assert alignment["mapping_method"] == "exact_normalized_six_token_shingles"
