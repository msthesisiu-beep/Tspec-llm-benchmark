"""Inventory TSpec fragments and draft exact-version canonical-source requirements."""

import csv
import hashlib
import html
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import fitz
from docx import Document

from g3pp_benchmark.utils.hashing import sha256_file

MANIFEST_DRAFT_COLUMNS = (
    "document_id",
    "release",
    "series",
    "specification_number",
    "specification_version",
    "specification_title",
    "markdown_path",
    "markdown_sha256",
    "expected_source_filename",
    "canonical_source_path",
    "canonical_source_format",
    "canonical_pdf_path",
    "official_archive_url",
    "official_document_url",
    "source_sha256",
    "canonical_pdf_sha256",
    "mapping_status",
    "mapping_notes",
)

REQUIREMENTS_COLUMNS = (
    "document_id",
    "release",
    "series",
    "specification_number",
    "specification_version",
    "specification_title",
    "verified_filename_stem",
    "expected_pdf_filename",
    "expected_docx_filename",
    "required_format",
    "canonical_source_found",
    "canonical_source_path",
    "canonical_source_format",
    "source_sha256",
    "canonical_pdf_sha256",
    "mapping_status",
    "mapping_notes",
)

_FRAGMENT_NAME = re.compile(
    r"^(?P<base>\d{5}(?:-\d+)?-[A-Za-z]\d{2})(?:_(?:cover|s.*))?$",
    re.IGNORECASE,
)
_BASE_NAME = re.compile(
    r"^(?P<number>\d{5})(?:-(?P<part>\d+))?-(?P<revision>[A-Za-z]\d{2})$"
)
_VERSION_HEADER = re.compile(
    r"3GPP\s+(?:TS|TR)\s+(?P<number>\d{2}\.\d{3}(?:-\d+)?)"
    r"\s+V(?P<version>\d+\.\d+\.\d+)",
    re.IGNORECASE,
)
_TITLE_BLOCK = re.compile(
    r"3rd Generation Partnership Project;(?P<body>.*?)\(Release\s+\d+\)",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG = re.compile(r"<[^>]*>")


@dataclass
class Fragment:
    """One Markdown fragment and its filename-derived group identity."""

    path: Path
    filename_base: str | None
    specification_number: str = ""
    markdown_sha256: str = ""
    specification_version: str = ""
    specification_title: str = ""
    metadata_numbers: set[str] = field(default_factory=set)
    metadata_versions: set[str] = field(default_factory=set)
    metadata_titles: set[str] = field(default_factory=set)


@dataclass
class CanonicalMatch:
    """An exact-stem canonical file whose internal identity was inspected."""

    path: Path
    source_format: str
    source_sha256: str
    specification_number: str
    specification_version: str
    identity_error: str = ""


def parse_fragment_filename(filename: str) -> tuple[str, str] | None:
    """Return (specification number, grouping stem) from recognized TSpec filenames."""
    match = _FRAGMENT_NAME.fullmatch(Path(filename).stem)
    if not match:
        return None
    base = match.group("base")
    base_match = _BASE_NAME.fullmatch(base)
    if not base_match:
        return None
    digits = base_match.group("number")
    specification_number = f"{digits[:2]}.{digits[2:]}"
    if base_match.group("part"):
        specification_number += f"-{base_match.group('part')}"
    return specification_number, base


def extract_markdown_metadata(text: str) -> tuple[set[str], set[str], set[str]]:
    """Extract specification number, version, and title only from title-page text."""
    head = text[:40_000]
    matches = list(_VERSION_HEADER.finditer(head))
    numbers = {match.group("number") for match in matches}
    versions = {match.group("version") for match in matches}

    title_match = _TITLE_BLOCK.search(head)
    titles: set[str] = set()
    if title_match:
        body = title_match.group("body")
        body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
        body = re.sub(r"</p\s*>", "\n", body, flags=re.IGNORECASE)
        body = _HTML_TAG.sub("", body)
        lines = [
            " ".join(html.unescape(line).split())
            for line in body.splitlines()
            if " ".join(html.unescape(line).split())
        ]
        group_index = next(
            (
                index
                for index, line in enumerate(lines)
                if "Technical Specification Group Radio Access Network" in line
            ),
            None,
        )
        if group_index is not None:
            title_lines = lines[group_index + 1 :]
            title = " ".join(title_lines).strip(" ;")
            if title:
                titles.add(title)
    return numbers, versions, titles


def build_source_registration(
    tspec_root: Path,
    project_root: Path,
    release: str = "Release 19",
    series: str = "38",
) -> dict[str, int | str]:
    """Create a Markdown-fragment draft and per-version canonical requirements report."""
    tspec_root = tspec_root.resolve()
    project_root = project_root.resolve()
    markdown_root = tspec_root / f"{series}_series"
    if not markdown_root.is_dir():
        raise FileNotFoundError(f"Configured Markdown series directory not found: {markdown_root}")

    fragments = _load_fragments(markdown_root)
    grouped: dict[str, list[Fragment]] = defaultdict(list)
    for fragment in fragments:
        if fragment.filename_base:
            grouped[fragment.filename_base].append(fragment)

    corpus_root = tspec_root.parent if tspec_root.name.startswith("Rel-") else tspec_root
    group_records: dict[str, dict[str, str]] = {}
    conflict_groups: set[str] = set()
    for base, members in grouped.items():
        record, is_conflict = _resolve_group(base, members)
        if is_conflict:
            conflict_groups.add(base)
        group_records[base] = record

    exact_versions: dict[tuple[str, str], list[str]] = defaultdict(list)
    for base, record in group_records.items():
        if record["specification_number"] and record["specification_version"]:
            key = record["specification_number"], record["specification_version"]
            exact_versions[key].append(base)

    canonical_by_base: dict[str, CanonicalMatch | None] = {}
    for base, record in group_records.items():
        if base in conflict_groups or not record["specification_version"]:
            canonical_by_base[base] = None
            continue
        canonical_by_base[base] = _find_exact_canonical(
            corpus_root,
            base,
            record["specification_number"],
            record["specification_version"],
        )

    manifest_path = project_root / "data/input/source_manifest_draft.csv"
    requirements_path = project_root / "data/reports/canonical_document_requirements.csv"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    requirements_path.parent.mkdir(parents=True, exist_ok=True)
    _write_csv(manifest_path, MANIFEST_DRAFT_COLUMNS, _manifest_rows(
        fragments, grouped, group_records, conflict_groups, canonical_by_base, release, series, project_root
    ))
    _write_csv(
        requirements_path,
        REQUIREMENTS_COLUMNS,
        _requirement_rows(
            group_records,
            grouped,
            conflict_groups,
            canonical_by_base,
            release,
            series,
        ),
    )

    markdown_hash_counts = Counter(fragment.markdown_sha256 for fragment in fragments)
    duplicate_fragment_count = sum(count - 1 for count in markdown_hash_counts.values() if count > 1)
    unresolved_filename_count = sum(not fragment.filename_base for fragment in fragments)
    missing_canonical_count = sum(
        canonical_by_base.get(base) is None for base in group_records if base not in conflict_groups
    )
    return {
        "markdown_fragments": len(fragments),
        "unique_specifications": len(
            {record["specification_number"] for record in group_records.values() if record["specification_number"]}
        ),
        "unique_versions": len(exact_versions),
        "duplicate_fragments": duplicate_fragment_count,
        "unresolved_filenames": unresolved_filename_count,
        "conflicting_versions": len(conflict_groups),
        "missing_canonical_documents": missing_canonical_count,
        "unresolved_version_groups": sum(
            not record["specification_version"] for record in group_records.values()
        ),
        "registered_matching_docx": sum(
            match is not None and match.source_format == "docx"
            for match in canonical_by_base.values()
        ),
        "source_manifest_draft": str(manifest_path),
        "canonical_document_requirements": str(requirements_path),
    }


def _load_fragments(markdown_root: Path) -> list[Fragment]:
    fragments: list[Fragment] = []
    for path in sorted(markdown_root.rglob("*.md")):
        parsed = parse_fragment_filename(path.name)
        fragment = Fragment(
            path=path.resolve(),
            filename_base=parsed[1] if parsed else None,
            specification_number=parsed[0] if parsed else "",
            markdown_sha256=sha256_file(path),
        )
        text = path.read_text(encoding="utf-8", errors="replace")
        numbers, versions, titles = extract_markdown_metadata(text)
        fragment.metadata_numbers = numbers
        fragment.metadata_versions = versions
        fragment.metadata_titles = titles
        fragments.append(fragment)
    return fragments


def _resolve_group(base: str, members: list[Fragment]) -> tuple[dict[str, str], bool]:
    filename_numbers = {member.specification_number for member in members if member.specification_number}
    metadata_numbers = set().union(*(member.metadata_numbers for member in members))
    metadata_versions = set().union(*(member.metadata_versions for member in members))
    metadata_titles = set().union(*(member.metadata_titles for member in members))
    conflict = (
        len(filename_numbers) != 1
        or len(metadata_numbers) > 1
        or len(metadata_versions) > 1
        or len(metadata_titles) > 1
        or bool(metadata_numbers and filename_numbers and metadata_numbers != filename_numbers)
    )
    record = {
        "filename_base": base,
        "specification_number": next(iter(filename_numbers)) if len(filename_numbers) == 1 else "",
        "specification_version": (
            next(iter(metadata_versions)) if len(metadata_versions) == 1 else ""
        ),
        "specification_title": next(iter(metadata_titles)) if len(metadata_titles) == 1 else "",
    }
    return record, conflict


def _find_exact_canonical(
    corpus_root: Path,
    filename_base: str,
    specification_number: str,
    specification_version: str,
) -> CanonicalMatch | None:
    if not corpus_root.is_dir():
        return None
    candidates = [
        path
        for extension in (".pdf", ".docx")
        for path in corpus_root.rglob(f"{filename_base}{extension}")
    ]
    for path in sorted(candidates, key=lambda item: (item.suffix.lower() != ".pdf", str(item))):
        source_format = path.suffix.lower().lstrip(".")
        number, version = _extract_canonical_identity(path, source_format)
        if number == specification_number and version == specification_version:
            return CanonicalMatch(
                path=path.resolve(),
                source_format=source_format,
                source_sha256=sha256_file(path),
                specification_number=number,
                specification_version=version,
            )
    return None


def _extract_canonical_identity(path: Path, source_format: str) -> tuple[str, str]:
    if source_format == "pdf":
        with fitz.open(path) as document:
            text = "\n".join(page.get_text("text") for page in document[:3])
    else:
        document = Document(path)
        pieces = [paragraph.text for paragraph in document.paragraphs]
        pieces.extend(
            cell.text
            for table in document.tables
            for row in table.rows
            for cell in row.cells
        )
        text = "\n".join(pieces)
    match = _VERSION_HEADER.search(text[:100_000])
    return (match.group("number"), match.group("version")) if match else ("", "")


def _manifest_rows(
    fragments: list[Fragment],
    grouped: dict[str, list[Fragment]],
    group_records: dict[str, dict[str, str]],
    conflict_groups: set[str],
    canonical_by_base: dict[str, CanonicalMatch | None],
    release: str,
    series: str,
    project_root: Path,
) -> list[dict[str, str]]:
    rows = []
    for fragment in fragments:
        base = fragment.filename_base or fragment.path.stem
        record = group_records.get(base, {})
        canonical = canonical_by_base.get(base)
        conflict = base in conflict_groups
        version = record.get("specification_version", "")
        status = (
            "unresolved_filename"
            if fragment.filename_base is None
            else "version_conflict"
            if conflict
            else "unresolved_version"
            if not version
            else "registered_canonical_source"
            if canonical
            else "missing_canonical_document"
        )
        notes = [
            "Specification/version/title are copied from filename or title-page metadata; "
            "no source URL or canonical path has been inferred. expected_source_filename "
            "is a filename candidate based on the verified fragment stem, not a located source."
        ]
        if not fragment.metadata_versions:
            notes.append("This fragment has no title-page version; group metadata is used.")
        if conflict:
            notes.append("Conflicting filename/title-page metadata in this fragment group.")
        if not canonical and version and not conflict:
            notes.append(
                f"No exact-stem {base}.pdf or {base}.docx with matching embedded version "
                "was found in the supplied TSpec corpus."
            )
        expected = f"{base}.pdf" if fragment.filename_base else ""
        source_path = str(canonical.path) if canonical else ""
        source_format = canonical.source_format if canonical else ""
        source_hash = canonical.source_sha256 if canonical else ""
        canonical_pdf_path = source_path if canonical and canonical.source_format == "pdf" else ""
        canonical_pdf_hash = source_hash if canonical and canonical.source_format == "pdf" else ""
        rows.append(
            {
                "document_id": _draft_document_id(
                    release,
                    record.get("specification_number", ""),
                    version,
                    grouped.get(base, [fragment]),
                ),
                "release": release,
                "series": series,
                "specification_number": record.get("specification_number", ""),
                "specification_version": version,
                "specification_title": record.get("specification_title", ""),
                "markdown_path": _relative_or_absolute(fragment.path, project_root),
                "markdown_sha256": fragment.markdown_sha256,
                "expected_source_filename": expected,
                "canonical_source_path": source_path,
                "canonical_source_format": source_format,
                "canonical_pdf_path": canonical_pdf_path,
                "official_archive_url": "",
                "official_document_url": "",
                "source_sha256": source_hash,
                "canonical_pdf_sha256": canonical_pdf_hash,
                "mapping_status": status,
                "mapping_notes": " ".join(notes),
            }
        )
    return rows


def _requirement_rows(
    group_records: dict[str, dict[str, str]],
    grouped: dict[str, list[Fragment]],
    conflict_groups: set[str],
    canonical_by_base: dict[str, CanonicalMatch | None],
    release: str,
    series: str,
) -> list[dict[str, str]]:
    rows = []
    for base, record in sorted(group_records.items()):
        canonical = canonical_by_base.get(base)
        conflict = base in conflict_groups
        status = (
            "version_conflict"
            if conflict
            else "unresolved_version"
            if not record["specification_version"]
            else "registered_canonical_source"
            if canonical
            else "missing_canonical_document"
        )
        rows.append(
            {
                "document_id": _draft_document_id(
                    release,
                    record["specification_number"],
                    record["specification_version"],
                    grouped[base],
                ),
                "release": release,
                "series": series,
                "specification_number": record["specification_number"],
                "specification_version": record["specification_version"],
                "specification_title": record["specification_title"],
                "verified_filename_stem": base,
                "expected_pdf_filename": f"{base}.pdf",
                "expected_docx_filename": f"{base}.docx",
                "required_format": "PDF preferred; exact-version DOCX acceptable",
                "canonical_source_found": "yes" if canonical else "no",
                "canonical_source_path": str(canonical.path) if canonical else "",
                "canonical_source_format": canonical.source_format if canonical else "",
                "source_sha256": canonical.source_sha256 if canonical else "",
                "canonical_pdf_sha256": (
                    canonical.source_sha256 if canonical and canonical.source_format == "pdf" else ""
                ),
                "mapping_status": status,
                "mapping_notes": (
                    "Expected filenames are based on the verified fragment stem; no matching "
                    "canonical file was found." if not canonical else
                    "Canonical file identity matched embedded specification number and version."
                ),
            }
        )
    return rows


def _draft_document_id(
    release: str,
    specification_number: str,
    version: str,
    fragments: list[Fragment],
) -> str:
    fingerprint = "\x1f".join(
        [release, specification_number, version]
        + sorted(fragment.markdown_sha256 for fragment in fragments)
    )
    return f"DRAFT-DOC-{hashlib.sha256(fingerprint.encode('utf-8')).hexdigest()[:16].upper()}"


def _relative_or_absolute(path: Path, project_root: Path) -> str:
    try:
        return path.relative_to(project_root).as_posix()
    except ValueError:
        return str(path)


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)
