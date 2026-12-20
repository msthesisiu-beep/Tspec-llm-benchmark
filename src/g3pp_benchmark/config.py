"""Typed configuration loading and path resolution."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ProjectPaths(BaseModel):
    """Input and output paths, resolved relative to the project root."""

    model_config = ConfigDict(extra="forbid")

    tspec_root: Path
    canonical_root: Path
    manifest: Path
    interim_root: Path
    review_root: Path
    gold_root: Path
    reports_root: Path


class BenchmarkSettings(BaseModel):
    """The configurable benchmark scope and pilot settings."""

    model_config = ConfigDict(extra="forbid")

    benchmark_name: str = Field(min_length=1)
    release: str = Field(min_length=1)
    series: list[str] = Field(min_length=1)
    target_gold_questions: int = Field(gt=0)
    target_kg_gold_entities: int = Field(gt=0)
    target_kg_gold_relations: int = Field(gt=0)
    target_gold_graph_paths: int = Field(gt=0)
    minimum_specifications: int = Field(gt=0)
    single_hop_percentage: int = Field(ge=0, le=100)
    multi_hop_percentage: int = Field(ge=0, le=100)
    table_figure_percentage: int = Field(ge=0, le=100)
    minimum_cross_spec_questions: int = Field(ge=0)
    minimum_human_reviewers: int = Field(ge=2)
    random_seed: int
    paths: ProjectPaths
    pilot: dict[str, Any]
    manifest: dict[str, Any]

    @model_validator(mode="after")
    def percentages_total_one_hundred(self) -> "BenchmarkSettings":
        total = (
            self.single_hop_percentage
            + self.multi_hop_percentage
            + self.table_figure_percentage
        )
        if total != 100:
            raise ValueError(f"Question composition percentages must total 100, got {total}.")
        return self


def load_config(config_path: Path) -> tuple[BenchmarkSettings, Path]:
    """Load YAML config and resolve its relative paths against its parent directory."""
    config_path = config_path.resolve()
    try:
        raw: Any = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read configuration {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"Configuration must contain a YAML mapping: {config_path}")

    project_root = config_path.parent.parent
    paths = raw.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("Configuration is missing the 'paths' mapping.")
    raw["paths"] = {
        key: resolve_path(project_root, value) for key, value in paths.items()
    }
    try:
        return BenchmarkSettings.model_validate(raw), project_root
    except ValidationError as exc:
        raise ValueError(f"Invalid configuration {config_path}:\n{exc}") from exc


def resolve_path(project_root: Path, value: str | Path) -> Path:
    """Resolve absolute paths as-is and relative paths against the project root."""
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (project_root / path).resolve()
