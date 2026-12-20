from pathlib import Path

import pytest

from g3pp_benchmark.config import load_config


def test_loads_default_config_and_resolves_project_paths() -> None:
    project_root = Path(__file__).resolve().parents[1]
    settings, loaded_root = load_config(project_root / "config" / "benchmark.yaml")

    assert loaded_root == project_root
    assert settings.target_gold_questions == 500
    assert settings.pilot["target_questions"] == 10
    assert settings.paths.manifest == project_root / "data" / "input" / "source_manifest.csv"


def test_rejects_invalid_question_composition(tmp_path: Path) -> None:
    config = tmp_path / "config" / "benchmark.yaml"
    config.parent.mkdir()
    config.write_text(
        """
benchmark_name: test
release: Release 19
series: ["38"]
target_gold_questions: 1
target_kg_gold_entities: 1
target_kg_gold_relations: 1
target_gold_graph_paths: 1
minimum_specifications: 1
single_hop_percentage: 60
multi_hop_percentage: 30
table_figure_percentage: 5
minimum_cross_spec_questions: 0
minimum_human_reviewers: 2
random_seed: 42
paths: {tspec_root: data, canonical_root: data, manifest: data, interim_root: data, review_root: data, gold_root: data, reports_root: data}
pilot: {target_questions: 1}
manifest: {}
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="must total 100"):
        load_config(config)
