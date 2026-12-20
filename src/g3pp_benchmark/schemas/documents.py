"""Document and page-level provenance schemas."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class DocumentRecord(BaseModel):
    """Verified source-document identity and preserved file hashes."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    release: str
    series: str
    specification_type: str
    specification_number: str
    specification_title: str
    specification_version: str
    source_filename: str
    source_format: str
    local_source_path: Path
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    canonical_pdf_path: Path
    canonical_pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    official_document_url: str
    official_archive_url: str = ""


class PageRecord(BaseModel):
    """Text and page identity extracted from one physical PDF page."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    pdf_page_index: int = Field(ge=0)
    physical_pdf_page: int = Field(ge=1)
    printed_page: str | None = None
    printed_page_detection_method: str | None = None
    page_text: str
    page_text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    canonical_pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
