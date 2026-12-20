"""Safe archive handling and exact metadata verification for canonical sources."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import BadZipFile, ZipFile

import fitz
from docx import Document
from pydantic import BaseModel, ConfigDict, Field

from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.utils.text_normalization import normalize_evidence_text

_HEADER = re.compile(
    r"3GPP\s+(?P<doc_type>TS|TR)\s+(?P<number>\d{2}\.\d{3}(?:-\d+)?)"
    r"\s+V(?P<version>\d+\.\d+\.\d+)",
    re.IGNORECASE,
)
_RELEASE = re.compile(
    r"^\s*\(?\s*Release\s+(?P<release>\d+)\s*\)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_EXECUTABLE_EXTENSIONS = {
    ".app",
    ".bat",
    ".bin",
    ".class",
    ".cmd",
    ".com",
    ".dll",
    ".dylib",
    ".exe",
    ".jar",
    ".js",
    ".jse",
    ".msi",
    ".ps1",
    ".py",
    ".scr",
    ".sh",
    ".so",
    ".vbs",
    ".wsf",
}


class DocxMetadata(BaseModel):
    """Cover/title-page metadata extracted from a source DOCX."""

    model_config = ConfigDict(extra="forbid")

    specification_number: str = ""
    specification_type: str = ""
    specification_title: str = ""
    specification_version: str = ""
    release: str = ""


class SourceVerification(BaseModel):
    """Comparison of internal source metadata with the expected version record."""

    model_config = ConfigDict(extra="forbid")

    verification_status: str
    metadata: DocxMetadata | None = None
    verification_notes: str


class ConversionMetadata(BaseModel):
    """Recorded provenance for one DOCX-to-PDF conversion."""

    model_config = ConfigDict(extra="forbid")

    conversion_tool: str
    conversion_tool_version: str
    operating_system: str
    conversion_command: list[str]
    conversion_timestamp: datetime
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    pdf_page_count: int = Field(gt=0)


class _VisibleTextParser(HTMLParser):
    """Collect human-readable HTML text while ignoring styles and scripts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_tags: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"head", "style", "script"}:
            self._ignored_tags.append(tag.lower())

    def handle_endtag(self, tag: str) -> None:
        if self._ignored_tags and self._ignored_tags[-1] == tag.lower():
            self._ignored_tags.pop()
        if not self._ignored_tags and tag.lower() in {
            "br",
            "div",
            "h1",
            "h2",
            "h3",
            "li",
            "p",
            "tr",
            "td",
            "th",
        }:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_tags:
            self.parts.append(data)


def verify_archive_hash(archive_path: Path, expected_sha256: str) -> str:
    """Hash the downloaded archive and reject an expected-digest mismatch."""
    actual = sha256_file(archive_path)
    if actual.lower() != expected_sha256.lower():
        raise ValueError(
            f"Archive SHA-256 mismatch for {archive_path}: "
            f"expected {expected_sha256}, got {actual}"
        )
    return actual


def safe_extract_zip(archive_path: Path, destination: Path) -> list[Path]:
    """Safely extract a ZIP without traversal, symlink, executable, or overwrite risks."""
    destination = destination.resolve()
    try:
        with ZipFile(archive_path) as archive:
            members = archive.infolist()
            destinations: list[tuple[object, Path]] = []
            seen: set[Path] = set()
            for member in members:
                normalized_name = member.filename.replace("\\", "/")
                posix_name = PurePosixPath(normalized_name)
                windows_name = PureWindowsPath(member.filename)
                if (
                    not normalized_name
                    or posix_name.is_absolute()
                    or windows_name.is_absolute()
                    or windows_name.drive
                    or ".." in posix_name.parts
                ):
                    raise ValueError(f"Unsafe archive member path: {member.filename!r}")

                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError(f"Archive symlinks are not permitted: {member.filename!r}")
                member_path = destination.joinpath(*posix_name.parts).resolve()
                if member_path != destination and destination not in member_path.parents:
                    raise ValueError(f"Archive member escapes extraction root: {member.filename!r}")
                if Path(member.filename).suffix.lower() in _EXECUTABLE_EXTENSIONS:
                    raise ValueError(f"Unexpected executable content: {member.filename!r}")
                if member_path in seen:
                    raise ValueError(f"Duplicate archive member path: {member.filename!r}")
                seen.add(member_path)
                destinations.append((member, member_path))

            existing = [path for member, path in destinations if not member.is_dir() and path.exists()]
            if existing:
                raise FileExistsError(f"Refusing to overwrite extracted file: {existing[0]}")

            extracted: list[Path] = []
            for member, member_path in destinations:
                if member.is_dir():
                    member_path.mkdir(parents=True, exist_ok=True)
                    continue
                member_path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, member_path.open("xb") as target:
                    shutil.copyfileobj(source, target)
                extracted.append(member_path)
            return extracted
    except BadZipFile as exc:
        raise ValueError(f"Invalid ZIP archive: {archive_path}") from exc


def extract_docx_cover_metadata(docx_path: Path) -> DocxMetadata:
    """Read document-visible text and extract the 3GPP cover-page identity."""
    document = Document(docx_path)
    text_parts = [paragraph.text for paragraph in document.paragraphs]
    text_parts.extend(
        cell.text
        for table in document.tables
        for row in table.rows
        for cell in row.cells
    )
    for section in document.sections:
        text_parts.extend(paragraph.text for paragraph in section.header.paragraphs)
        text_parts.extend(paragraph.text for paragraph in section.footer.paragraphs)
        text_parts.extend(
            cell.text
            for table in section.header.tables + section.footer.tables
            for row in table.rows
            for cell in row.cells
        )
    visible_text = "\n".join(text_parts).replace("\xa0", " ")
    header_match = _HEADER.search(visible_text)
    release_match = _RELEASE.search(visible_text)
    title = _extract_title(visible_text)
    return DocxMetadata(
        specification_number=header_match.group("number") if header_match else "",
        specification_type=header_match.group("doc_type").upper() if header_match else "",
        specification_title=title,
        specification_version=header_match.group("version") if header_match else "",
        release=release_match.group("release") if release_match else "",
    )


def verify_docx_metadata(
    docx_path: Path,
    expected_specification_number: str,
    expected_specification_type: str,
    expected_title: str | None,
    expected_version: str,
    expected_release: str,
) -> SourceVerification:
    """Verify DOCX cover metadata against an exact specification-version record."""
    try:
        metadata = extract_docx_cover_metadata(docx_path)
    except (OSError, ValueError, KeyError) as exc:
        return SourceVerification(
            verification_status="unreadable_source",
            verification_notes=f"Could not read DOCX cover metadata: {exc}",
        )

    if not metadata.specification_number or not metadata.specification_version:
        return SourceVerification(
            verification_status="unreadable_source",
            metadata=metadata,
            verification_notes="Cover/title content lacks specification number or version.",
        )
    if (
        metadata.specification_number != expected_specification_number
        or metadata.specification_type != expected_specification_type.upper()
        or (
            expected_title is not None
            and normalize_evidence_text(metadata.specification_title).casefold()
            != normalize_evidence_text(expected_title).casefold()
        )
    ):
        return SourceVerification(
            verification_status="specification_mismatch",
            metadata=metadata,
            verification_notes="Specification number, type, or full title differs from expectation.",
        )
    if metadata.specification_version != expected_version:
        return SourceVerification(
            verification_status="version_mismatch",
            metadata=metadata,
            verification_notes=(
                f"Expected V{expected_version}; cover states V{metadata.specification_version}."
            ),
        )
    if metadata.release != expected_release.removeprefix("Release "):
        return SourceVerification(
            verification_status="release_mismatch",
            metadata=metadata,
            verification_notes=(
                f"Expected Release {expected_release.removeprefix('Release ')}; "
                f"cover states Release {metadata.release or 'unknown'}."
            ),
        )
    return SourceVerification(
        verification_status="verified_exact_match",
        metadata=metadata,
        verification_notes="Cover metadata exactly matches specification, title, version, and release.",
    )


def require_verified_source(verification: SourceVerification) -> SourceVerification:
    """Prevent unverified source metadata from being promoted into the manifest."""
    if verification.verification_status != "verified_exact_match" or verification.metadata is None:
        raise ValueError(
            "Only verified_exact_match source records may populate canonical manifest fields."
        )
    return verification


def find_libreoffice() -> Path | None:
    """Find a LibreOffice executable on PATH or in common macOS application locations."""
    executable = shutil.which("soffice") or shutil.which("libreoffice")
    if executable:
        return Path(executable).resolve()
    for candidate in (
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
        Path("/opt/homebrew/bin/soffice"),
        Path("/usr/local/bin/soffice"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    return None


def convert_docx_to_pdf(
    docx_path: Path,
    output_directory: Path,
    libreoffice_path: Path | None = None,
) -> tuple[Path, ConversionMetadata]:
    """Convert one verified DOCX with an isolated LibreOffice profile and record provenance."""
    executable = libreoffice_path or find_libreoffice()
    if executable is None:
        raise FileNotFoundError("LibreOffice executable not found.")
    executable = executable.resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    expected_pdf = output_directory / f"{docx_path.stem}.pdf"
    if expected_pdf.exists():
        raise FileExistsError(f"Refusing to overwrite converted PDF: {expected_pdf}")

    with tempfile.TemporaryDirectory(prefix="g3pp-lo-profile-") as profile_dir:
        profile_uri = Path(profile_dir).resolve().as_uri()
        command = [
            str(executable),
            f"-env:UserInstallation={profile_uri}",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(output_directory.resolve()),
            str(docx_path.resolve()),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            f"LibreOffice conversion failed ({completed.returncode}): "
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    if not expected_pdf.is_file():
        raise RuntimeError(f"LibreOffice did not create the expected PDF: {expected_pdf}")

    version_run = subprocess.run(
        [str(executable), "--version"], capture_output=True, text=True, check=False
    )
    if version_run.returncode != 0:
        raise RuntimeError(f"Cannot determine LibreOffice version: {version_run.stderr.strip()}")
    version = version_run.stdout.strip() or version_run.stderr.strip()
    page_count = pdf_page_count(expected_pdf)
    metadata = ConversionMetadata(
        conversion_tool=str(executable),
        conversion_tool_version=version,
        operating_system=f"{os.name}; {os.uname().sysname} {os.uname().release}",
        conversion_command=command,
        conversion_timestamp=datetime.now(timezone.utc),
        source_sha256=sha256_file(docx_path),
        output_pdf_sha256=sha256_file(expected_pdf),
        pdf_page_count=page_count,
    )
    return expected_pdf, metadata


def pdf_page_count(pdf_path: Path) -> int:
    """Return a validated physical page count for a PDF."""
    with fitz.open(pdf_path) as document:
        if document.is_encrypted:
            raise ValueError(f"PDF is encrypted: {pdf_path}")
        if len(document) == 0:
            raise ValueError(f"PDF has no pages: {pdf_path}")
        return len(document)


def pdf_page_text_hashes(pdf_path: Path) -> list[str]:
    """Hash extracted page text for cross-conversion stability checks."""
    hashes = []
    with fitz.open(pdf_path) as document:
        for page in document:
            normalized = normalize_evidence_text(page.get_text("text", sort=True))
            hashes.append(hashlib.sha256(normalized.encode("utf-8")).hexdigest())
    return hashes


def markdown_pdf_alignment(markdown_text: str, page_texts: list[str]) -> dict[str, object]:
    """Measure exact normalized six-token shingles and identify supporting PDF pages."""
    visible_markdown = _html_visible_text(markdown_text)
    normalized_markdown = _normalize_for_alignment(visible_markdown)
    normalized_pages = [_normalize_for_alignment(page_text) for page_text in page_texts]
    tokens = list(re.finditer(r"\w+", normalized_markdown, flags=re.UNICODE))
    if len(tokens) < 6:
        return {
            "alignment_rate": 0.0,
            "matched_characters": 0,
            "eligible_characters": sum(len(token.group()) for token in tokens),
            "matched_pages": [],
            "mapping_method": "exact_normalized_six_token_shingles",
            "status": "ineligible_fewer_than_six_tokens",
        }

    page_shingles: dict[str, int] = {}
    for physical_page, page_text in enumerate(normalized_pages, start=1):
        page_tokens = list(re.finditer(r"\w+", page_text, flags=re.UNICODE))
        for start in range(max(0, len(page_tokens) - 5)):
            end = start + 5
            phrase = page_text[page_tokens[start].start() : page_tokens[end].end()]
            page_shingles.setdefault(phrase, physical_page)

    covered_tokens: set[int] = set()
    matching_pages: set[int] = set()
    for start in range(len(tokens) - 5):
        end = start + 5
        phrase = normalized_markdown[tokens[start].start() : tokens[end].end()]
        physical_page = page_shingles.get(phrase)
        if physical_page is None:
            continue
        covered_tokens.update(range(start, end + 1))
        matching_pages.add(physical_page)

    eligible_characters = sum(len(token.group()) for token in tokens)
    matched_characters = sum(len(tokens[index].group()) for index in covered_tokens)
    return {
        "alignment_rate": (
            matched_characters / eligible_characters if eligible_characters else 0.0
        ),
        "matched_characters": matched_characters,
        "eligible_characters": eligible_characters,
        "matched_pages": sorted(matching_pages),
        "mapping_method": "exact_normalized_six_token_shingles",
        "status": "matched" if matched_characters else "unmapped",
    }


def _extract_title(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    group_index = next(
        (
            index
            for index, line in enumerate(lines)
            if "Technical Specification Group Radio Access Network" in line
        ),
        None,
    )
    if group_index is None:
        return ""
    title_lines: list[str] = []
    for line in lines[group_index + 1 :]:
        if _RELEASE.search(line):
            break
        title_lines.append(line)
    return " ".join(title_lines).strip(" ;")


def _html_visible_text(markdown_text: str) -> str:
    parser = _VisibleTextParser()
    parser.feed(markdown_text)
    parser.close()
    return unescape("".join(parser.parts))


def _normalize_for_alignment(text: str) -> str:
    text = text.replace("\u00ad", "")
    text = re.sub(r"(?<=\w)-[ \t]*\r?\n[ \t]*(?=\w)", "", text)
    return normalize_evidence_text(text)


def _contains_exact_normalized_span(needle: str, haystack: str) -> bool:
    if not needle or len(needle) < 12:
        return False
    for start in range(0, len(needle), 80):
        chunk = needle[start : start + 160]
        if len(chunk) >= 12 and chunk in haystack:
            return True
    return False
