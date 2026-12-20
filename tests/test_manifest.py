import csv
from pathlib import Path

from g3pp_benchmark.ingestion.manifest import (
    REQUIRED_COLUMNS,
    load_manifest,
    validate_manifest_files,
)


def valid_row(source: Path, canonical: Path) -> dict[str, str]:
    return {
        "document_id": "DOC-fixture",
        "release": "Release 19",
        "series": "38",
        "specification_type": "TS",
        "specification_number": "38.999",
        "specification_title": "Synthetic test specification",
        "specification_version": "19.0.0",
        "source_filename": source.name,
        "source_format": "md",
        "local_source_path": str(source),
        "official_document_url": "https://example.invalid/spec",
        "official_archive_url": "",
        "publication_date": "",
        "canonical_pdf_path": str(canonical),
        "notes": "",
    }


def write_manifest(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REQUIRED_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_loads_valid_manifest_and_checks_files(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    canonical = tmp_path / "source.pdf"
    source.write_text("Synthetic specification content.", encoding="utf-8")
    canonical.write_bytes(b"%PDF-synthetic")
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [valid_row(source, canonical)])

    rows, errors = load_manifest(manifest)

    assert len(rows) == 1
    assert errors == []
    assert validate_manifest_files(rows, tmp_path) == []


def test_rejects_missing_columns_and_empty_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("document_id,release\n", encoding="utf-8")

    rows, errors = load_manifest(manifest)

    assert rows == []
    assert errors[0].startswith("Missing required columns:")

    manifest.write_text(",".join(REQUIRED_COLUMNS) + "\n", encoding="utf-8")
    rows, errors = load_manifest(manifest)
    assert rows == []
    assert errors == ["Manifest contains a header but no source-document rows."]


def test_rejects_blank_required_values_invalid_url_and_missing_pdf(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text("Synthetic test only.", encoding="utf-8")
    row = valid_row(source, tmp_path / "missing.pdf")
    row["specification_version"] = " "
    row["official_document_url"] = "not-a-url"
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [row])

    rows, errors = load_manifest(manifest)

    assert rows == []
    assert len(errors) == 1
    assert "specification_version" in errors[0]
    assert "official_document_url" in errors[0]
