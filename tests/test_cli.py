import json
from pathlib import Path

from typer.testing import CliRunner

from g3pp_benchmark.cli import app


def test_dry_run_reports_missing_inputs_without_writing(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    import yaml
    config = yaml.safe_load((project_root / "config/benchmark.yaml").read_text())
    for key in config["paths"]:
        config["paths"][key] = str(tmp_path / key)
    test_config = tmp_path / "config" / "benchmark.yaml"
    test_config.parent.mkdir()
    test_config.write_text(yaml.safe_dump(config))
    before = sorted(tmp_path.rglob("*"))
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["dry-run", "--config", str(test_config)],
    )

    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report["dry_run"] is True
    assert report["writes_performed"] == []
    assert sorted(tmp_path.rglob("*")) == before
    assert report["input_status"]["tspec_root"]["configured_release_series_file_count"] == 0
    assert report["input_status"]["canonical_root"]["canonical_pdf_count"] == 0
    assert "canonical_pdfs" in report["missing_prerequisites"]
    assert "manifest_rows" in report["missing_prerequisites"]
    assert report["ready_for_ingestion"] is False
