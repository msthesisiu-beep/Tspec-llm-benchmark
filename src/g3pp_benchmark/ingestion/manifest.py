"""Strict loading and validation for the curator-maintained source manifest."""

import csv
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

REQUIRED_COLUMNS = (
    "document_id",
    "release",
    "series",
    "specification_type",
    "specification_number",
    "specification_title",
    "specification_version",
    "source_filename",
    "source_format",
    "local_source_path",
    "official_document_url",
    "official_archive_url",
    "publication_date",
    "canonical_pdf_path",
    "notes",
)

OPTIONAL_VALUE_COLUMNS = {"official_archive_url", "publication_date", "notes"}
ALLOWED_FORMATS = {"pdf", "docx", "md", "markdown"}


class SourceManifestRow(BaseModel):
    """One exact source-document record with curator-provided metadata."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_id: str
    release: str
    series: str
    specification_type: str
    specification_number: str
    specification_title: str
    specification_version: str
    source_filename: str
    source_format: str
    local_source_path: str
    official_document_url: str
    official_archive_url: str = ""
    publication_date: str = ""
    canonical_pdf_path: str
    notes: str = ""

    @field_validator(
        "document_id",
        "release",
        "series",
        "specification_type",
        "specification_number",
        "specification_title",
        "specification_version",
        "source_filename",
        "local_source_path",
        "official_document_url",
        "canonical_pdf_path",
    )
    @classmethod
    def required_values_must_not_be_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("source_format")
    @classmethod
    def supported_format(cls, value: str) -> str:
        normalized = value.lower().lstrip(".")
        if normalized not in ALLOWED_FORMATS:
            raise ValueError(f"unsupported source format {value!r}")
        return normalized

    @field_validator("official_document_url", "official_archive_url")
    @classmethod
    def valid_http_url(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("must be an absolute http(s) URL from the verified manifest")
        return value


def load_manifest(
    manifest_path: Path,
    required_columns: tuple[str, ...] = REQUIRED_COLUMNS,
) -> tuple[list[SourceManifestRow], list[str]]:
    """Load rows and return row-level diagnostics without repairing any values."""
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_file():
        return [], [f"Manifest file does not exist: {manifest_path}"]

    try:
        with manifest_path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            missing = [column for column in required_columns if column not in headers]
            if missing:
                return [], [f"Missing required columns: {', '.join(missing)}"]

            rows: list[SourceManifestRow] = []
            errors: list[str] = []
            for line_number, raw in enumerate(reader, start=2):
                if raw is None or not any((value or "").strip() for value in raw.values()):
                    errors.append(f"Line {line_number}: blank manifest row.")
                    continue
                try:
                    row = SourceManifestRow.model_validate(raw)
                except ValidationError as exc:
                    errors.append(f"Line {line_number}: {exc.errors()}")
                    continue
                rows.append(row)
            if not rows and not errors:
                errors.append("Manifest contains a header but no source-document rows.")
            return rows, errors
    except (OSError, UnicodeError, csv.Error) as exc:
        return [], [f"Cannot read manifest {manifest_path}: {exc}"]


def validate_manifest_files(
    rows: list[SourceManifestRow], project_root: Path
) -> list[str]:
    """Check declared local source and canonical PDF paths without modifying them."""
    errors: list[str] = []
    for row_number, row in enumerate(rows, start=2):
        source = resolve_manifest_path(row.local_source_path, project_root)
        canonical = resolve_manifest_path(row.canonical_pdf_path, project_root)
        if not source.is_file():
            errors.append(f"Manifest row {row_number}: source file missing: {source}")
        if not canonical.is_file():
            errors.append(f"Manifest row {row_number}: canonical PDF missing: {canonical}")
        elif canonical.suffix.lower() != ".pdf":
            errors.append(
                f"Manifest row {row_number}: canonical_pdf_path is not a PDF: {canonical}"
            )
    return errors


def resolve_manifest_path(value: str, project_root: Path) -> Path:
    """Resolve curator paths relative to the benchmark project root."""
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (project_root / path).resolve()
