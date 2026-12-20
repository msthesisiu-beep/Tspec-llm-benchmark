"""Page-aware extraction from frozen canonical PDFs."""

import re
from dataclasses import dataclass
from pathlib import Path

import fitz

from g3pp_benchmark.schemas.documents import PageRecord
from g3pp_benchmark.utils.hashing import sha256_file

_PRINTED_PAGE = re.compile(r"(?:\d{1,4}|[ivxlcdm]{1,8})", re.IGNORECASE)


@dataclass(frozen=True)
class CharacterGeometry:
    left: float
    right: float
    baseline: float
    size: float


def extract_character_geometry(page: fitz.Page) -> dict[int, CharacterGeometry]:
    """Index glyphs only when raw extraction exactly reproduces the canonical offset space."""
    parts = []
    geometry = {}
    offset = 0
    for block in page.get_text("rawdict", flags=fitz.TEXTFLAGS_TEXT, sort=False)["blocks"]:
        for line in block.get("lines", []):
            horizontal = tuple(line["dir"]) == (1.0, 0.0)
            for span in line["spans"]:
                for char in span["chars"]:
                    text = char["c"]
                    if horizontal:
                        for position in range(offset, offset + len(text)):
                            geometry[position] = CharacterGeometry(
                                char["bbox"][0], char["bbox"][2], char["origin"][1], span["size"],
                            )
                    parts.append(text)
                    offset += len(text)
            parts.append("\n")
            offset += 1
    if "".join(parts) != extract_evidence_page_text(page):
        raise ValueError(f"Glyph extraction differs from canonical page text on page {page.number + 1}")
    return geometry


def extract_pdf_pages(pdf_path: Path, document_id: str) -> list[PageRecord]:
    """Extract canonical PDF text page-by-page, preserving physical page identity."""
    pdf_path = pdf_path.resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Canonical PDF does not exist: {pdf_path}")

    pdf_hash = sha256_file(pdf_path)
    page_records: list[PageRecord] = []
    try:
        with fitz.open(pdf_path) as document:
            if document.is_encrypted:
                raise ValueError(f"Canonical PDF is encrypted and cannot be extracted: {pdf_path}")
            for page_index, page in enumerate(document):
                page_text = extract_evidence_page_text(page)
                printed_page = detect_printed_page(page)
                page_records.append(
                    PageRecord(
                        document_id=document_id,
                        pdf_page_index=page_index,
                        physical_pdf_page=page_index + 1,
                        printed_page=printed_page,
                        printed_page_detection_method=(
                            "isolated_margin_label" if printed_page is not None else None
                        ),
                        page_text=page_text,
                        page_text_sha256=sha256_file_from_text(page_text),
                        canonical_pdf_sha256=pdf_hash,
                    )
                )
    except (fitz.FileDataError, fitz.FileNotFoundError) as exc:
        raise ValueError(f"Cannot parse canonical PDF {pdf_path}: {exc}") from exc
    return page_records


def extract_evidence_page_text(page: fitz.Page) -> str:
    """Canonical offset space; sorted extraction is only for conversion stability."""
    return page.get_text("text", sort=False)


def evidence_body_bounds(page: fitz.Page, text: str) -> tuple[int, int]:
    """Trim only recognized margin labels at the edges of the stored text."""
    label = re.compile(
        r"(?:3GPP|Release \d+|\d{1,5}|"
        r"3GPP (?:TS|TR) \d{2}\.\d{3}(?:-\d+)? V\d+\.\d+\.\d+(?: \(\d{4}-\d{2}\))?)"
    )
    margins = set()
    cursor = 0
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            _, y0, _, y1 = line["bbox"]
            value = "".join(span["text"] for span in line["spans"]).strip()
            offset = text.find(value, cursor) if value else -1
            if offset < 0:
                continue
            cursor = offset + len(value)
            line_start = text.rfind("\n", 0, offset) + 1
            line_end = text.find("\n", cursor)
            if line_end < 0:
                line_end = len(text)
            if (y1 <= page.rect.height * .08 or y0 >= page.rect.height * .88) and label.fullmatch(value):
                if text[line_start:line_end].strip() == value:
                    margins.add(line_start)
    lines = text.splitlines(keepends=True)
    start, end = 0, len(text)
    while lines and (not lines[0].strip() or start in margins):
        start += len(lines.pop(0))
    while lines and (not lines[-1].strip() or end-len(lines[-1]) in margins):
        end -= len(lines.pop())
    return start, max(start, end)


def detect_printed_page(page: fitz.Page) -> str | None:
    """Return a unique isolated margin label; never substitute physical numbering."""
    candidates: set[str] = set()
    page_height = page.rect.height
    page_dict = page.get_text("dict")
    for block in page_dict.get("blocks", []):
        if "lines" not in block:
            continue
        for line in block["lines"]:
            x0, y0, x1, y1 = line["bbox"]
            top_centered = y1 <= page_height * 0.08 and (
                page.rect.width * 0.35 <= (x0 + x1) / 2 <= page.rect.width * 0.65
            )
            if not top_centered and y0 < page_height * 0.88:
                continue
            value = "".join(span["text"] for span in line["spans"]).strip()
            if _PRINTED_PAGE.fullmatch(value):
                candidates.add(value)
    return next(iter(candidates)) if len(candidates) == 1 else None


def sha256_file_from_text(text: str) -> str:
    """Hash the exact UTF-8 page text returned by PyMuPDF."""
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()
