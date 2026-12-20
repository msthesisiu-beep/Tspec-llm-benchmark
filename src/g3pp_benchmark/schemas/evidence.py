"""Page-local evidence records and exact provenance metadata."""

from pydantic import BaseModel, ConfigDict, Field


class EvidenceRecord(BaseModel):
    """An evidence span locatable on one page of a pinned canonical PDF."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    document_id: str
    specification_number: str
    specification_version: str
    release: str
    clause: str
    clause_title: str = ""
    physical_pdf_page: int = Field(ge=1)
    printed_page: str | None = None
    evidence_text: str = Field(min_length=1)
    normalized_text: str
    start_offset_page: int = Field(ge=0)
    end_offset_page: int = Field(gt=0)
    source_filename: str
    official_document_url: str
    official_archive_url: str = ""
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    page_text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
