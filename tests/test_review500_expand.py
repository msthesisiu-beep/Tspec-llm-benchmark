import json
import shutil
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from g3pp_benchmark import review500_expand as expansion


@pytest.fixture
def workdir():
    path = Path(f".review500-expansion-test-{uuid4().hex}")
    path.mkdir()
    try:
        yield path.resolve()
    finally:
        shutil.rmtree(path)


def test_build_updates_only_new_summary_then_regenerates_and_validates(workdir, monkeypatch):
    previous = workdir / "data/reports/human_review_500_v5"
    previous.mkdir(parents=True)
    old_summary = previous / "validation_summary.json"
    old_summary.write_text('{"preserved": true}\n', encoding="utf-8")
    pack = workdir / "data/reports/human_review_500_v6"
    events = []
    old_plans = expansion.engine.plans
    old_context = expansion.engine.input_context
    original_summary = {
        "item_count": 500, "shortfall": 0,
        "limitations": ["Original shortfall wording", "Human review remains Pending"],
        "automated_validation": {"provenance_checked": True},
    }

    def build(root):
        assert root == workdir
        assert expansion.engine.plans is not old_plans
        pack.mkdir()
        (pack / "validation_summary.json").write_text(json.dumps(original_summary))
        (pack / "review.csv").write_text("Pending\n")
        return pack

    def regenerate(path):
        assert path == pack
        summary = json.loads((path / "validation_summary.json").read_text())
        assert "500 source-grounded Pending" in summary["limitations"][0]
        assert "shortfall is 0" in summary["limitations"][0]
        assert summary["limitations"][1:] == original_summary["limitations"][1:]
        assert summary["automated_validation"] == original_summary["automated_validation"]
        events.append("regenerate")

    monkeypatch.setattr(expansion.engine, "build", build)
    monkeypatch.setattr(expansion.engine, "regenerate", regenerate)
    monkeypatch.setattr(expansion.engine, "validate", lambda path: events.append("validate"))
    assert expansion.build(workdir) == pack
    assert events == ["regenerate", "validate"]
    assert old_summary.read_text() == '{"preserved": true}\n'
    assert (pack / "review.csv").read_text() == "Pending\n"
    assert expansion.engine.plans is old_plans
    assert expansion.engine.input_context is old_context


def test_build_restores_callbacks_if_final_validation_fails(workdir, monkeypatch):
    old_plans = expansion.engine.plans
    old_context = expansion.engine.input_context
    pack = workdir / "human_review_500_v6"
    pack.mkdir()
    (pack / "validation_summary.json").write_text(
        json.dumps({"item_count": 499, "limitations": ["Original wording"]})
    )
    monkeypatch.setattr(expansion.engine, "build", lambda root: pack)
    monkeypatch.setattr(expansion.engine, "regenerate", Mock())
    monkeypatch.setattr(
        expansion.engine, "validate", Mock(side_effect=ValueError("Validation failed"))
    )
    with pytest.raises(ValueError, match="Validation failed"):
        expansion.build(workdir)
    assert "shortfall is 1" in json.loads(
        (pack / "validation_summary.json").read_text()
    )["limitations"][0]
    assert expansion.engine.plans is old_plans
    assert expansion.engine.input_context is old_context
