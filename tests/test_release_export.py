import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_item(answer, source):
    return {
        "item_id": "X-1", "specification_number": "38.104", "release": "Release 19",
        "version": "19.0.0", "question_type": "single-passage", "question": "q",
        "reference_answer": answer, "required_answer_facts": [],
        "rubric": {"acceptable_equivalents": "a", "material_errors": "m"},
        "table_context": None,
        "review": {"reviewer_id": "r", "review_date": "d", "overall_verdict": "Approved",
                   "question_clarity": "Pass", "reference_answer_correctness": "Pass",
                   "evidence_sufficiency": "Pass", "citation_and_screenshot_accuracy": "Pass",
                   "rubric_quality": "Pass"},
        "evidence": [{
            "evidence_id": "EV-1", "specification_number": "38.104",
            "specification_version": "19.0.0", "clause": "3.1", "section_name": "Definitions",
            "source_filename": "f.docx", "source_sha256": "s", "source_paragraph_index": "5",
            "source_text": source, "canonical_pdf_sha256": "p", "source_table_cell": "None",
            "page_slices": "[{'physical_pdf_page': 2, 'start_offset_page': 1, 'end_offset_page': 9}]",
        }],
    }


def test_export_drops_spec_text_and_flags_verbatim_answers():
    export = load("export_release")
    verbatim = export.export_item(make_item("The  RF bandwidth.", "the rf bandwidth."))
    reworded = export.export_item(make_item("Radio span used by carriers.", "the rf bandwidth."))
    assert verbatim["reference_answer_status"] == "verbatim_overlap_needs_rewording"
    assert reworded["reference_answer_status"] == "ok"
    assert "source_text" not in json.dumps(verbatim)
    assert verbatim["citations"][0]["local_pdf_locator"]["pages"][0]["physical_pdf_page"] == 2
    assert verbatim["citations"][0]["table_cell"] is None


def test_release_benchmark_is_consistent():
    path = ROOT / "release" / "benchmark.jsonl"
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len({i["item_id"] for i in items}) == len(items)
    assert all(i["citations"] and i["review"]["overall_verdict"] == "Approved" for i in items)


def test_decisions_gate_reworded_items(tmp_path):
    export = load("export_release")
    item = make_item("The  RF bandwidth.", "the rf bandwidth.")
    rewrite = {"reference_answer": "New.", "required_answer_facts": []}
    assert export.export_item(item, rewrite)["reference_answer_status"] == "reworded_pending_review"
    assert export.export_item(item, rewrite, reviewed=True)["reference_answer_status"] == "reworded_approved"
