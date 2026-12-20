"""Page-local evidence localization with no semantic-similarity fallback."""

import hashlib

from g3pp_benchmark.schemas.documents import PageRecord
from g3pp_benchmark.schemas.evidence import EvidenceRecord
from g3pp_benchmark.utils.text_normalization import (
    locate_normalized_span,
    normalize_evidence_text,
)


class EvidenceValidationError(ValueError):
    """Evidence provenance failed an exact or permitted normalized check."""


def locate_evidence_text(evidence_text: str, page_text: str) -> tuple[int, int] | None:
    """Locate evidence by exact text, then whitespace/ligature-normalized text."""
    exact_start = page_text.find(evidence_text)
    if exact_start >= 0:
        return exact_start, exact_start + len(evidence_text)
    return locate_normalized_span(evidence_text, page_text)


def validate_evidence_record(evidence: EvidenceRecord, page: PageRecord) -> None:
    """Raise when the evidence identity, page hash, text, or offsets do not match."""
    if evidence.document_id != page.document_id:
        raise EvidenceValidationError("Evidence and page document IDs differ.")
    if evidence.physical_pdf_page != page.physical_pdf_page:
        raise EvidenceValidationError("Evidence points to a different physical PDF page.")
    actual_hash = hashlib.sha256(page.page_text.encode("utf-8")).hexdigest()
    if evidence.page_text_sha256 != page.page_text_sha256 or actual_hash != page.page_text_sha256:
        raise EvidenceValidationError("Evidence page-text hash does not match the extracted page.")

    start, end = evidence.start_offset_page, evidence.end_offset_page
    if not 0 <= start < end <= len(page.page_text):
        raise EvidenceValidationError("Evidence offsets are outside the page text or empty.")
    if normalize_evidence_text(page.page_text[start:end]) != normalize_evidence_text(evidence.evidence_text):
        raise EvidenceValidationError("Evidence offsets do not identify the stated evidence text.")
    if normalize_evidence_text(evidence.evidence_text) != evidence.normalized_text:
        raise EvidenceValidationError("normalized_text does not match the permitted normalization.")
