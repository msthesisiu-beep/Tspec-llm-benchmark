import csv
from pathlib import Path

from g3pp_benchmark.ingestion.source_registration import (
    build_source_registration,
    extract_markdown_metadata,
    parse_fragment_filename,
)


def title_page(version: str, title: str = "Synthetic radio procedure") -> str:
    return f"""<!DOCTYPE html>
<table><tr><th>3GPP TS 38.001 V{version} (2025-03)</th></tr>
<tr><td><p>3rd Generation Partnership Project;</p>
<p>Technical Specification Group Radio Access Network;</p>
<p>NR;</p><p>{title}</p><p>(Release 19)</p></td></tr></table>"""


def test_parses_filename_number_and_fragment_group() -> None:
    assert parse_fragment_filename("38101-1-j10_s0505-0505A02.md") == (
        "38.101-1",
        "38101-1-j10",
    )
    assert parse_fragment_filename("38104-j00.md") == ("38.104", "38104-j00")
    assert parse_fragment_filename("unrecognized.md") is None


def test_extracts_only_explicit_title_page_version_metadata() -> None:
    numbers, versions, titles = extract_markdown_metadata(title_page("19.2.3"))

    assert numbers == {"38.001"}
    assert versions == {"19.2.3"}
    assert titles == {"NR; Synthetic radio procedure"}
    assert extract_markdown_metadata("# no verified document header")[1] == set()


def test_groups_fragments_and_detects_conflicting_versions(tmp_path: Path) -> None:
    project_root = tmp_path / "benchmark"
    tspec_root = tmp_path / "Rel-19"
    series_root = tspec_root / "38_series"
    series_root.mkdir(parents=True)

    (series_root / "38001-j00_cover.md").write_text(
        title_page("19.0.0"), encoding="utf-8"
    )
    (series_root / "38001-j00_s1.md").write_text(
        "Synthetic fragment without document metadata.", encoding="utf-8"
    )

    summary = build_source_registration(tspec_root, project_root)
    manifest_path = Path(str(summary["source_manifest_draft"]))
    requirement_path = Path(str(summary["canonical_document_requirements"]))
    manifest_rows = list(csv.DictReader(manifest_path.open(encoding="utf-8")))
    requirement_rows = list(csv.DictReader(requirement_path.open(encoding="utf-8")))

    assert summary["markdown_fragments"] == 2
    assert summary["unique_specifications"] == 1
    assert summary["unique_versions"] == 1
    assert {row["document_id"] for row in manifest_rows} == {
        requirement_rows[0]["document_id"]
    }
    assert {row["specification_version"] for row in manifest_rows} == {"19.0.0"}

    (series_root / "38001-j00_s1.md").write_text(
        title_page("19.1.0", "Conflicting synthetic title"), encoding="utf-8"
    )
    conflict_summary = build_source_registration(tspec_root, project_root)
    conflict_rows = list(
        csv.DictReader(Path(str(conflict_summary["source_manifest_draft"])).open(encoding="utf-8"))
    )
    assert conflict_summary["conflicting_versions"] == 1
    assert all(row["mapping_status"] == "version_conflict" for row in conflict_rows)
    assert all(not row["specification_version"] for row in conflict_rows)
