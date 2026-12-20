import csv
import json
from pathlib import Path

import pytest

from g3pp_benchmark.review100 import FIELDS, digest
from g3pp_benchmark.review500 import (
    Exclusions, clause_related, fresh_output, immutable_held_out_file, normalized,
    regenerate, validate_reviews,
)


def evidence(**changes):
    row = {
        "evidence_id": "context", "source_filename": "source.docx",
        "source_paragraph_index": 4, "source_text": "The UE shall stop T3520.",
        "specification_number": "38.523-1", "clause": "9.1.1",
        "canonical_pdf_sha256": "pdf",
        "page_slices": [{"physical_pdf_page": 12, "start_offset_page": 20,
                         "end_offset_page": 50}],
    }
    row.update(changes)
    return row


def held():
    return [{
        "question": "Which timer is stopped?",
        "required_answer_facts": [{"text": "Stop T3520."}],
        "evidence": [evidence(), evidence(evidence_id="alternative", source_paragraph_index=8)],
    }]


def candidate(**changes):
    return evidence(evidence_id="new", source_paragraph_index=12, source_text="A new fact.",
                    clause="9.2", page_slices=[{"physical_pdf_page": 14,
                    "start_offset_page": 10, "end_offset_page": 30}], **changes)


@pytest.mark.parametrize(("left", "right", "expected"), [
    ("4.1", "4.1", True), ("4.1", "4.1.2", True), ("4.1.2", "4.1", True),
    ("4.1", "4.10", False), ("4.1", "4.1a", False), ("", "4.1", False),
])
def test_clause_exclusion_respects_components(left, right, expected):
    assert clause_related(left, right) is expected


def test_context_and_alternative_evidence_are_excluded():
    policy = Exclusions(held())
    assert {"context", "alternative"} <= policy.ids
    assert "held_out_source_paragraph" in policy.reasons(evidence(evidence_id="renamed"))


def test_duplicate_text_is_case_unicode_and_whitespace_normalized():
    policy = Exclusions(held())
    row = candidate()
    row["source_text"] = "ＴＨＥ   UE\nSHALL stop T3520."
    assert "held_out_normalized_source_text" in policy.reasons(row)
    assert normalized("ﬁeld") == normalized("field")


def test_overlap_uses_pdf_page_and_half_open_offsets():
    policy = Exclusions(held())
    row = candidate()
    row["page_slices"] = [{"physical_pdf_page": 12, "start_offset_page": 49,
                           "end_offset_page": 60}]
    assert "held_out_overlapping_pdf_span" in policy.reasons(row)
    row["page_slices"][0]["start_offset_page"] = 50
    assert "held_out_overlapping_pdf_span" not in policy.reasons(row)
    row["page_slices"][0]["start_offset_page"] = 30
    row["canonical_pdf_sha256"] = "another_pdf"
    assert "held_out_overlapping_pdf_span" not in policy.reasons(row)


def test_same_numbered_clause_in_different_spec_does_not_leak():
    row = candidate()
    row.update(clause="9.1.1.2", specification_number="38.104")
    assert not Exclusions(held()).reasons(row)


def test_both_ancestor_directions_are_excluded():
    for clause in ("9.1", "9.1.1.2"):
        row = candidate()
        row["clause"] = clause
        assert "held_out_exact_or_ancestral_clause" in Exclusions(held()).reasons(row)


def test_review_rejects_fabricated_approval_and_multiple_reviewers():
    row = dict.fromkeys(FIELDS, "")
    row.update(overall_verdict="Approved", reviewer_id="reviewer", review_date="2026-12-13")
    with pytest.raises(ValueError, match="Approval requires"):
        validate_reviews([row])
    row["overall_verdict"] = "Revise"
    second = {**row, "reviewer_id": "other"}
    with pytest.raises(ValueError, match="Only one"):
        validate_reviews([row, second])


@pytest.fixture
def workdir():
    # No OS temporary directories: fixtures live only in the new report namespace.
    root = Path(__file__).resolve().parents[1]
    path = root / "data/reports/human_review_500_v1" / ".test_review500"
    path.mkdir(parents=True, exist_ok=False)
    yield path
    import shutil
    shutil.rmtree(path)


def test_fresh_output_never_overwrites_existing_pack(workdir):
    base = workdir / "data/reports"
    first = base / "human_review_500_v1"
    first.mkdir(parents=True)
    (first / "review.csv").write_text("human decision", encoding="utf-8")
    output = fresh_output(workdir)
    assert output.name == "human_review_500_v2"
    assert (first / "review.csv").read_text() == "human decision"
    with pytest.raises(ValueError, match="Only a fresh"):
        fresh_output(workdir, base / "human_review_100_v2")


def test_regeneration_preserves_single_reviewer_decisions(workdir):
    pack = workdir / "human_review_500_v9"
    (pack / "items").mkdir(parents=True)
    item = {
        "item_id": "human_review_500_v9-R19-001",
        "specification_number": "38.799", "question_type": "single-passage",
        "question": "A bounded technical question?", "reference_answer": "A fact.",
        "required_answer_facts": [{"fact_id": "F1", "text": "A fact.", "support_groups": []}],
        "rubric": {"acceptable_equivalents": "Faithful paraphrases", "material_errors": "Wrong fact"},
        "evidence": [], "table_context": None,
    }
    (pack / "draft_items.jsonl").write_text(json.dumps(item) + "\n")
    (pack / "validation_summary.json").write_text(json.dumps({"shortfall": 499, "limitations": []}))
    row = dict.fromkeys(FIELDS, "")
    row.update(item_id=item["item_id"], item_sha256=digest(item),
               overall_verdict="Revise", reviewer_id="human", review_date="2026-12-13",
               reason="Need narrower wording")
    with (pack / "review.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerow(row)
    before = (pack / "review.csv").read_bytes()
    regenerate(pack)
    regenerate(pack)
    assert (pack / "review.csv").read_bytes() == before
    assert "Revise" in (pack / "all_questions.html").read_text()
    assert "document-independent" in (pack / "index.html").read_text()


def test_regeneration_refuses_current100_before_reading_or_writing(workdir):
    with pytest.raises(ValueError, match="Only additional"):
        regenerate(workdir / "human_review_100_v2")


def test_parent_audit_updates_are_distinct_from_held_out_payload_changes():
    pack = Path("/project/data/reports/human_review_100_v2")
    assert immutable_held_out_file(pack / "draft_items.jsonl", pack)
    assert immutable_held_out_file(pack / "review.csv", pack)
    assert immutable_held_out_file(pack / "images/item/crop.png", pack)
    assert not immutable_held_out_file(pack / "semantic_decisions_v1.json", pack)
