import hashlib

import pytest

from g3pp_benchmark.schemas.documents import PageRecord
from g3pp_benchmark.schemas.evidence import EvidenceRecord
from g3pp_benchmark.utils.text_normalization import (
    locate_normalized_span,
    normalize_evidence_text,
)
from g3pp_benchmark.validation.evidence_validator import (
    EvidenceValidationError,
    locate_evidence_text,
    validate_evidence_record,
)


def page_record(text: str) -> PageRecord:
    return PageRecord(
        document_id="DOC-synthetic",
        pdf_page_index=0,
        physical_pdf_page=1,
        page_text=text,
        page_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        canonical_pdf_sha256="a" * 64,
    )


def evidence_record(text: str, page: PageRecord, offsets: tuple[int, int]) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id="EV-synthetic",
        document_id=page.document_id,
        specification_number="38.999",
        specification_version="19.0.0",
        release="Release 19",
        clause="1",
        physical_pdf_page=page.physical_pdf_page,
        evidence_text=text,
        normalized_text=normalize_evidence_text(text),
        start_offset_page=offsets[0],
        end_offset_page=offsets[1],
        source_filename="synthetic.pdf",
        official_document_url="https://example.invalid/synthetic",
        source_sha256="b" * 64,
        page_text_sha256=page.page_text_sha256,
    )


def test_exact_evidence_span_is_located_and_validated() -> None:
    source_text = "A synthetic source statement."
    page = page_record(source_text)
    evidence = evidence_record(source_text, page, (0, len(source_text)))

    validate_evidence_record(evidence, page)


def test_whitespace_and_ligature_variants_are_allowed() -> None:
    page_text = "A ﬁxed\r\nsynthetic value."
    evidence_text = "A fixed synthetic value."
    page = page_record(page_text)
    offsets = locate_evidence_text(evidence_text, page_text)

    assert offsets is not None
    assert offsets == (0, len(page_text))
    validate_evidence_record(evidence_record(evidence_text, page, offsets), page)
    assert locate_normalized_span("fixed synthetic", page_text) == (
        page_text.index("ﬁ"),
        page_text.index("value.") - 1,
    )


def test_semantic_only_match_and_wrong_offsets_are_rejected() -> None:
    page_text = "The synthetic procedure starts after condition A."
    page = page_record(page_text)
    paraphrase = "Condition A starts the synthetic procedure."
    assert locate_evidence_text(paraphrase, page_text) is None

    wrong_offsets = evidence_record("synthetic procedure", page, (0, 19))
    with pytest.raises(EvidenceValidationError, match="offsets"):
        validate_evidence_record(wrong_offsets, page)


def test_recorded_second_occurrence_is_valid():
    text = "The timer expires.\nOther text.\nThe timer expires."
    page = page_record(text)
    start = text.rindex("The timer expires.")
    validate_evidence_record(evidence_record("The timer expires.", page, (start, len(text))), page)


@pytest.mark.parametrize("start,end", [(0, 100), (10, 3), (4, 4)])
def test_recorded_offset_bounds_are_enforced(start, end):
    page = page_record("The timer expires.")
    record = evidence_record("The timer expires.", page, (start, end))
    with pytest.raises(EvidenceValidationError, match="offsets"):
        validate_evidence_record(record, page)


def test_page_hash_is_recomputed_not_just_compared_to_evidence_hash():
    page = page_record("The timer expires.")
    record = evidence_record(page.page_text, page, (0, len(page.page_text)))
    page.page_text = "The timer changes."
    with pytest.raises(EvidenceValidationError, match="hash"):
        validate_evidence_record(record, page)
