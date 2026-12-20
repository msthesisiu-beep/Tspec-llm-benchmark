import copy

import pytest

from g3pp_benchmark.review100 import CHECKS, digest
from g3pp_benchmark.review_strict import combine_results, corrected_candidates, recheck_rows


@pytest.fixture
def audit():
    item = {
        "item_id": "TEST-1", "item_sha256": "content-hash",
        "question": "When is the fixture permitted?", "reference_answer": "Only after registration.",
        "required_answer_facts": [], "rubric": {},
        "evidence": [{"evidence_id": "EV-1", "source_text": "Only after registration."}],
    }
    manifest = {
        "items": {"TEST-1": "content-hash"}, "approved_count": 1,
        "assignments": {"batch_01.jsonl": ["TEST-1"]},
        "files_sha256": {"batch_01.jsonl": "batch-hash"},
        "database_revision": 5, "limitations": [],
    }
    part = {
        "manifest_sha256": "manifest-hash", "batch_sha256": "batch-hash",
        "reviewer": "independent-1", "items": [[
            "TEST-1", "PPPP", "The registration condition is explicit.",
            'EV-1 states "Only after registration."', "EV-1 covers the whole answer.",
            "The required condition is scored without extra requirements.",
        ]],
        "evidence_checked": {"TEST-1": ["EV-1"]}, "corrections": [], "limitations": [],
    }
    citations = {"TEST-1": {
        "item_sha256": "content-hash",
        "checks": {"citation_and_screenshot_accuracy": {
            "status": "Pass", "reason": "Fresh offsets and screenshots agree.",
        }},
    }}
    return manifest, {"batch_01.jsonl": [item]}, {"batch_01.jsonl": part}, citations, "manifest-hash"


def test_unresolved_citation_cannot_be_promoted_by_semantic_passes(audit):
    audit[3]["TEST-1"]["checks"]["citation_and_screenshot_accuracy"]["status"] = "Unresolved"
    before = copy.deepcopy(audit)
    result = combine_results(*audit)
    assert result["overall_counts"] == {"Unresolved": 1}
    assert result["items"][0]["checks"]["reference_answer_correctness"]["status"] == "Pass"
    assert result["human_approvals_created"] == 0
    assert audit == before


@pytest.mark.parametrize("defect", ["missing_batch", "duplicate_item", "stale_batch", "missing_evidence"])
def test_incomplete_or_stale_reviews_fail_closed(audit, defect):
    parts = audit[2]
    part = parts["batch_01.jsonl"]
    if defect == "missing_batch":
        parts.clear()
    elif defect == "duplicate_item":
        part["items"].append(copy.deepcopy(part["items"][0]))
    elif defect == "stale_batch":
        part["batch_sha256"] = "old-source"
    else:
        part["evidence_checked"]["TEST-1"] = []
    with pytest.raises(ValueError):
        combine_results(*audit)


def test_confirmed_semantic_error_overrides_other_passes_and_preserves_correction(audit):
    part = audit[2]["batch_01.jsonl"]
    part["items"][0][1] = "PFPP"
    part["corrections"] = [{
        "item_id": "TEST-1", "field": "reference_answer",
        "current_value": "Only after registration.", "new_value": "After successful registration.",
        "reason": "Synthetic correction supported by EV-1.", "evidence_ids": ["EV-1"],
    }]
    result = combine_results(*audit)
    assert result["overall_counts"] == {"Fail": 1}
    assert result["proposed_corrections"] == part["corrections"]
    part["corrections"][0]["current_value"] = "Unrelated old content"
    with pytest.raises(ValueError, match="frozen content"):
        combine_results(*audit)


def test_stale_citation_binding_blocks_completed_semantic_review(audit):
    audit[3]["TEST-1"]["item_sha256"] = "other-draft"
    with pytest.raises(ValueError, match="different content"):
        combine_results(*audit)


def test_corrections_are_separate_pending_candidates_with_consistent_rubric(audit):
    item = copy.deepcopy(audit[1]["batch_01.jsonl"][0])
    item["required_answer_facts"] = [
        {"fact_id": "F1", "text": "Only after registration.", "support_groups": [["EV-1"]]}
    ]
    item["rubric"] = {"full_credit": [{"fact_id": "F1", "required": "Only after registration."}]}
    changed_fields = {key: item[key] for key in ("question", "reference_answer", "required_answer_facts", "rubric")}
    changed_fields["question"] = "Under the fixture registration rule, when is it permitted?"
    report = {
        "items": [{"item_id": "TEST-1", "overall": "Fail"}],
        "proposed_corrections": [{
            "item_id": "TEST-1", "field": "question", "current_value": item["question"],
            "new_value": changed_fields["question"],
        }],
    }
    validations = {"TEST-1": {"corrected_item_fields_sha256": digest(changed_fields),
                              "status": "Pass", "reason": "The source scope is now explicit."}}
    before = copy.deepcopy(item)
    result = corrected_candidates([item], report, validations)
    assert item == before
    assert result[0]["review_status"] == "Pending"
    assert result[0]["corrected_item_sha256"] != result[0]["original_item_sha256"]
    item["rubric"]["full_credit"][0]["required"] = "Different requirement"
    changed_fields["rubric"] = item["rubric"]
    validations["TEST-1"]["corrected_item_fields_sha256"] = digest(changed_fields)
    with pytest.raises(ValueError, match="rubric and facts"):
        corrected_candidates([item], report, validations)


def test_quarantine_preserves_passing_reviews_and_does_not_impersonate_annotator(audit):
    report = combine_results(*audit)
    report["items"][0]["overall"] = "Fail"
    report["items"][0]["checks"]["rubric_quality"]["status"] = "Fail"
    row = {"item_id": "TEST-1", "reviewer_id": "Human", "review_date": "2026-12-18",
           "overall_verdict": "Approved", "reason": "Original note", "suggested_correction": "",
           **dict.fromkeys(CHECKS, "Pass")}
    other = {**row, "item_id": "PASS-2"}
    snapshot = {"revision": 5, "rows": [row, other]}
    current = copy.deepcopy(snapshot)
    rows = recheck_rows(current, snapshot, report)
    assert current == snapshot
    assert rows[1] == other
    assert rows[0]["overall_verdict"] == "Pending"
    assert rows[0]["reviewer_id"] == rows[0]["review_date"] == ""
    assert rows[0]["reason"].startswith("Original note\nStrict automated")
    assert rows[0]["suggested_correction"]
    current["revision"] += 1
    with pytest.raises(ValueError, match="changed"):
        recheck_rows(current, snapshot, report)
