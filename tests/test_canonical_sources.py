import hashlib
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import fitz
from docx import Document
from pydantic import ValidationError

from g3pp_benchmark.ingestion.canonical_sources import (
    ConversionMetadata,
    extract_docx_cover_metadata,
    markdown_pdf_alignment,
    pdf_page_count,
    pdf_page_text_hashes,
    require_verified_source,
    safe_extract_zip,
    verify_archive_hash,
    verify_docx_metadata,
    SourceVerification,
)


def make_docx(path: Path, version: str = "19.0.0", number: str = "38.001",
              doc_type: str = "TS", release: str = "19",
              title: str = "Synthetic system procedure") -> None:
    document = Document()
    table = document.add_table(rows=1, cols=1)
    cell = table.cell(0, 0)
    cell.text = f"3GPP {doc_type} {number} V{version} (2025-03)"
    for line in (
        "3rd Generation Partnership Project;",
        "Technical Specification Group Radio Access Network;",
        "Synthetic technology;",
        title,
        f"(Release {release})",
    ):
        cell.add_paragraph(line)
    document.save(path)


def test_safe_zip_extraction_and_path_traversal_rejection(tmp_path: Path) -> None:
    archive_path = tmp_path / "source.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("source.docx", b"synthetic docx")
        archive.writestr("folder/notes.txt", b"synthetic notes")
    output = tmp_path / "extracted"

    extracted = safe_extract_zip(archive_path, output)

    assert {path.relative_to(output).as_posix() for path in extracted} == {
        "source.docx",
        "folder/notes.txt",
    }
    assert (output / "source.docx").read_bytes() == b"synthetic docx"

    unsafe_archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(unsafe_archive, "w") as archive:
        archive.writestr("../escape.txt", b"outside")
    try:
        safe_extract_zip(unsafe_archive, tmp_path / "unsafe-output")
    except ValueError as exc:
        assert "Unsafe archive member path" in str(exc)
    else:
        raise AssertionError("Path traversal archive member was not rejected.")
    assert not (tmp_path / "escape.txt").exists()


def test_safe_zip_extraction_rejects_executables_and_overwrites(tmp_path: Path) -> None:
    executable_archive = tmp_path / "executable.zip"
    with zipfile.ZipFile(executable_archive, "w") as archive:
        archive.writestr("payload.sh", "echo synthetic")
    try:
        safe_extract_zip(executable_archive, tmp_path / "exec-output")
    except ValueError as exc:
        assert "executable" in str(exc)
    else:
        raise AssertionError("Executable archive content was not rejected.")

    existing_archive = tmp_path / "existing.zip"
    with zipfile.ZipFile(existing_archive, "w") as archive:
        archive.writestr("present.txt", "new")
    destination = tmp_path / "existing-output"
    destination.mkdir()
    (destination / "present.txt").write_text("do not replace", encoding="utf-8")
    try:
        safe_extract_zip(existing_archive, destination)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Existing file was overwritten.")
    assert (destination / "present.txt").read_text(encoding="utf-8") == "do not replace"


def test_archive_hash_verification(tmp_path: Path) -> None:
    archive = tmp_path / "archive.zip"
    archive.write_bytes(b"synthetic archive bytes")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()

    assert verify_archive_hash(archive, digest) == digest
    try:
        verify_archive_hash(archive, "0" * 64)
    except ValueError as exc:
        assert "SHA-256 mismatch" in str(exc)
    else:
        raise AssertionError("Incorrect archive hash was accepted.")


def test_docx_cover_extraction_and_exact_metadata_verification(tmp_path: Path) -> None:
    source = tmp_path / "synthetic.docx"
    make_docx(source)

    metadata = extract_docx_cover_metadata(source)
    result = verify_docx_metadata(
        source, "38.001", "TS", "Synthetic technology; Synthetic system procedure",
        "19.0.0", "Release 19"
    )

    assert metadata.specification_number == "38.001"
    assert metadata.specification_type == "TS"
    assert metadata.specification_title == "Synthetic technology; Synthetic system procedure"
    assert metadata.specification_version == "19.0.0"
    assert metadata.release == "19"
    assert result.verification_status == "verified_exact_match"
    assert require_verified_source(result) is result


def test_unverified_source_cannot_populate_canonical_manifest_fields() -> None:
    unresolved = SourceVerification(
        verification_status="version_mismatch",
        verification_notes="Synthetic version mismatch.",
    )

    try:
        require_verified_source(unresolved)
    except ValueError as exc:
        assert "Only verified_exact_match" in str(exc)
    else:
        raise AssertionError("Unverified source was allowed into canonical manifest fields.")


def test_metadata_mismatch_rejects_specification_version_and_release(tmp_path: Path) -> None:
    source = tmp_path / "synthetic.docx"
    make_docx(source)

    spec_mismatch = verify_docx_metadata(
        source, "38.002", "TS", "Synthetic technology; Synthetic system procedure",
        "19.0.0", "Release 19"
    )
    version_mismatch = verify_docx_metadata(
        source, "38.001", "TS", "Synthetic technology; Synthetic system procedure",
        "19.1.0", "Release 19"
    )
    release_path = tmp_path / "release-mismatch.docx"
    make_docx(release_path, release="18")
    release_mismatch = verify_docx_metadata(
        release_path, "38.001", "TS", "Synthetic technology; Synthetic system procedure",
        "19.0.0", "Release 19"
    )

    assert spec_mismatch.verification_status == "specification_mismatch"
    assert version_mismatch.verification_status == "version_mismatch"
    assert release_mismatch.verification_status == "release_mismatch"


def test_docx_running_header_verifies_section_fragment_without_cover_title(
    tmp_path: Path,
) -> None:
    source = tmp_path / "section.docx"
    document = Document()
    document.sections[0].header.paragraphs[0].text = (
        "3GPP TS 38.001 V19.0.0 (2025-03)"
    )
    document.sections[0].header.add_paragraph("Release 19")
    document.add_paragraph("Synthetic section content.")
    document.save(source)

    result = verify_docx_metadata(
        source, "38.001", "TS", None, "19.0.0", "Release 19"
    )

    assert result.verification_status == "verified_exact_match"
    assert result.metadata is not None
    assert result.metadata.specification_title == ""


def test_conversion_metadata_schema_records_required_fields(tmp_path: Path) -> None:
    source_hash = "a" * 64
    pdf_hash = "b" * 64
    metadata = ConversionMetadata(
        conversion_tool="/Applications/LibreOffice.app/Contents/MacOS/soffice",
        conversion_tool_version="LibreOffice 24.2",
        operating_system="posix; Darwin synthetic",
        conversion_command=["soffice", "--headless", "--convert-to", "pdf"],
        conversion_timestamp=datetime.now(timezone.utc),
        source_sha256=source_hash,
        output_pdf_sha256=pdf_hash,
        pdf_page_count=1,
    )

    assert metadata.source_sha256 == source_hash
    assert metadata.output_pdf_sha256 == pdf_hash
    assert metadata.pdf_page_count == 1
    try:
        ConversionMetadata(
            conversion_tool="soffice",
            conversion_tool_version="",
            operating_system="",
            conversion_command=[],
            conversion_timestamp=datetime.now(timezone.utc),
            source_sha256="bad",
            output_pdf_sha256=pdf_hash,
            pdf_page_count=0,
        )
    except ValidationError:
        pass
    else:
        raise AssertionError("Invalid conversion provenance was accepted.")


def test_pdf_page_count_and_page_text_hash_stability(tmp_path: Path) -> None:
    pdf_path = tmp_path / "synthetic.pdf"
    document = fitz.open()
    document.new_page().insert_text((72, 72), "Synthetic page one")
    document.new_page().insert_text((72, 72), "Synthetic page two")
    document.save(pdf_path)
    document.close()

    assert pdf_page_count(pdf_path) == 2
    hashes = pdf_page_text_hashes(pdf_path)
    assert len(hashes) == 2
    assert hashes == pdf_page_text_hashes(pdf_path)
    assert all(len(value) == 64 for value in hashes)


def test_markdown_pdf_alignment_requires_exact_normalized_text() -> None:
    markdown = "<p>A synthetic phrase is split across a line-<br/>break.</p>"
    pages = ["A synthetic phrase is split across a linebreak."]

    aligned = markdown_pdf_alignment(markdown, pages)
    unrelated = markdown_pdf_alignment(
        "<p>The source describes a synthetic process.</p>",
        ["A process described by a synthetic source."],
    )

    assert aligned["alignment_rate"] == 1.0
    assert aligned["matched_pages"] == [1]
    assert aligned["mapping_method"] == "exact_normalized_six_token_shingles"
    assert unrelated["alignment_rate"] < 1.0
    assert unrelated["matched_pages"] == []
