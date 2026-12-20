import copy
import csv
import json
import re
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from g3pp_benchmark.review100 import CHECKS, FIELDS, digest
from g3pp_benchmark.review_server import ConflictError, ReviewStore, make_server
from g3pp_benchmark.utils.hashing import sha256_file


@pytest.fixture
def review_db(tmp_path):
    item = {
        "item_id": "SQLITE-TEST-ONLY", "specification_number": "TEST",
        "question_type": "single-passage", "question": "Synthetic persistence test?",
        "reference_answer": "Fixture answer", "required_answer_facts": [],
        "rubric": {"acceptable_equivalents": "Fixture", "material_errors": "Fixture"},
        "evidence": [], "table_context": None,
    }
    row = dict.fromkeys(FIELDS, "")
    row.update(item_id=item["item_id"], item_sha256=digest(item), overall_verdict="Pending")
    store = ReviewStore(tmp_path / "review.sqlite3", "fixture-hash", [item], [row])
    return store, item, row


def approval(row):
    result = copy.deepcopy(row)
    result.update(overall_verdict="Approved", reviewer_id="fixture-reviewer",
                  review_date="2026-12-13T03:00:00Z")
    result.update(dict.fromkeys(CHECKS, "Pass"))
    return result


def test_commit_survives_restart_and_revocation_removes_approved_record(review_db):
    store, item, row = review_db
    decided = approval(row)
    version = store.save([decided], 0, [item["item_id"]])
    reopened = ReviewStore(store.path, "fixture-hash", [item], [row])
    assert reopened.load() == {"revision": version, "rows": [decided]}
    assert reopened.approved()[0]["reference_answer"] == "Fixture answer"
    assert reopened.approved()[0]["review"] == decided
    reopened.save([row], version, [])
    assert reopened.approved() == []
    with reopened.connect() as db:
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 2
    with pytest.raises(ValueError, match="different drafts"):
        ReviewStore(store.path, "wrong-hash", [item], [row])


def test_invalid_approval_and_stale_tab_cannot_change_database(review_db):
    store, item, row = review_db
    decided = approval(row)
    with pytest.raises(ValueError, match="Personally confirm"):
        store.save([decided], 0, [])
    assert store.load()["revision"] == 0
    decided["evidence_sufficiency"] = "Fail"
    with pytest.raises(ValueError, match="five Pass"):
        store.save([decided], 0, [item["item_id"]])
    decided = approval(row)
    store.save([decided], 0, [item["item_id"]])
    with pytest.raises(ConflictError, match="Another tab"):
        store.save([row], 0, [])
    assert store.load()["rows"] == [decided]


def test_machine_citation_failure_cannot_be_overridden(review_db):
    store, item, row = review_db
    store.prechecks = {item["item_id"]: {
        "checks": {key: {"status": "Fail" if key == "citation_and_screenshot_accuracy" else "Pass"}
                   for key in CHECKS}
    }}
    with pytest.raises(ValueError, match="citation"):
        store.save([approval(row)], 0, [item["item_id"]])
    assert store.approved() == []


def ai_report(item, code="Pass", run_id="test-ai-v1"):
    return {
        "schema_version": 1, "automated_only": True, "run_id": run_id,
        "draft_items_sha256": "fixture-hash", "provenance_checks": {"passed": True},
        "limitations": ["AI-assisted; not human gold"], "items": [{
            "item_id": item["item_id"], "item_sha256": digest(item),
            "checks": {key: {"status": code, "reason": "Synthetic check"} for key in CHECKS},
            "findings": [],
        }],
    }


def test_ai_checks_are_separate_from_human_approval_and_runs_are_immutable(review_db):
    store, item, row = review_db
    report = ai_report(item)
    store.register_ai_report(report)
    assert store.load()["rows"] == [row]
    assert store.approved() == []
    assert store.ai_summary()["all_checks_pass"] == 1
    exported = store.ai_assisted()
    assert exported["records"][0]["reference_answer"] == item["reference_answer"]
    assert exported["records"][0]["validation"]["human_review_status"] == "Pending"
    revision = store.load()["revision"]
    store.register_ai_report(report)
    assert store.load()["revision"] == revision
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 0
    modified = ai_report(item, "Fail")
    with pytest.raises(ValueError, match="immutable"):
        store.register_ai_report(modified)
    modified["run_id"] = "test-ai-v2"
    store.register_ai_report(modified)
    assert store.ai_assisted()["records"] == []
    assert store.ai_assisted()["excluded"][0]["item_id"] == item["item_id"]
    assert store.load()["rows"] == [row]
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM ai_runs").fetchone()[0] == 2


def test_ai_export_excludes_uncertainty_human_failures_and_stale_bindings(review_db):
    store, item, row = review_db
    with pytest.raises(ValueError, match="No completed"):
        store.ai_assisted()
    report = ai_report(item, "Unresolved")
    store.register_ai_report(report)
    assert store.ai_assisted()["records"] == []
    report = ai_report(item, run_id="test-ai-v2")
    store.register_ai_report(report)
    human = {**row, "question_clarity": "Fail"}
    store.save([human], store.load()["revision"], [])
    assert store.ai_assisted()["records"] == []
    assert "Human review" in store.ai_assisted()["excluded"][0]["reasons"][0]
    report["draft_items_sha256"] = "wrong"
    with pytest.raises(ValueError, match="different drafts"):
        store.register_ai_report(report)
    report = ai_report(item, run_id="test-ai-v3")
    report["items"][0]["item_sha256"] = "wrong"
    with pytest.raises(ValueError, match="stale"):
        store.register_ai_report(report)


def test_http_sqlite_save_authorization_export_and_pdf_range(review_db, tmp_path):
    store, item, row = review_db
    store.register_ai_report(ai_report(item))
    server = make_server(tmp_path, store, store.prechecks, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base) as response:
            html = response.read().decode()
        payload = json.loads(re.search(
            r'<script id="review-data" type="application/json">(.*?)</script>', html
        )[1])
        assert payload["database"]["path"] == str(store.path)
        assert payload["database"]["ai_run"]["all_checks_pass"] == 1
        assert payload["rows"][0]["overall_verdict"] == "Pending"
        assert "Export AI-verified auxiliary records" in html
        with urlopen(base + "/ai_assisted_records.jsonl") as response:
            assert json.loads(response.read())["validation"]["human_review_status"] == "Pending"
        body = json.dumps({"rows": [approval(row)], "revision": payload["database"]["revision"],
                           "confirmed": [item["item_id"]]}).encode()
        headers = {"Content-Type": "application/json",
                   "X-Review-Token": payload["database"]["token"], "Origin": base}
        with pytest.raises(HTTPError) as failure:
            urlopen(Request(base + "/api/reviews", body, headers={**headers, "Origin": "https://other.test"}))
        assert failure.value.code == 403
        assert store.approved() == []
        with urlopen(Request(base + "/api/reviews", body, headers=headers)) as response:
            assert json.load(response)["saved"] is True
        with urlopen(base + "/approved_records.jsonl") as response:
            assert json.loads(response.read())["review"]["overall_verdict"] == "Approved"
        with urlopen(base + "/review.csv") as response:
            assert b"fixture-reviewer" in response.read()
        with pytest.raises(HTTPError) as failure:
            urlopen(Request(base + "/api/reviews", body, headers=headers))
        assert failure.value.code == 409
        with pytest.raises(HTTPError) as failure:
            urlopen(base + "/review.sqlite3")
        assert failure.value.code == 404
        (tmp_path / "images").mkdir()
        (tmp_path / "images/fixture.png").write_bytes(b"fixture-image")
        with urlopen(Request(base + "/images/fixture.png", headers={"Range": "bytes=0-2"})) as response:
            assert response.status == 206
            assert response.read() == b"fix"
        with pytest.raises(HTTPError) as failure:
            urlopen(base + "/images/%2e%2e/%2e%2e/private")
        assert failure.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_auxiliary_export_is_bound_versioned_and_does_not_approve(review_db, tmp_path):
    from g3pp_benchmark.review_ai import export

    _, item, row = review_db
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "draft_items.jsonl").write_text(json.dumps(item) + "\n")
    with (pack / "review.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerow(row)
    source = tmp_path / "source.txt"
    source.write_text("Fixture source")
    report = ai_report(item)
    report["draft_items_sha256"] = sha256_file(pack / "draft_items.jsonl")
    report["input_sha256"] = {str(source): sha256_file(source)}
    audit = tmp_path / "audit.json"
    audit.write_text(json.dumps(report))
    output, database = tmp_path / "auxiliary-v1", tmp_path / "auxiliary.sqlite3"
    manifest = export(pack, database, audit, output)
    assert manifest["included_count"] == 1
    assert manifest["human_approvals_created"] == 0
    saved = json.loads((output / "ai_assisted_items.jsonl").read_text())
    assert saved["validation"]["human_review_status"] == "Pending"
    assert saved["evidence"] == item["evidence"]
    with pytest.raises(FileExistsError):
        export(pack, database, audit, output)
    source.write_text("Changed source")
    with pytest.raises(ValueError, match="input changed"):
        export(pack, database, audit, tmp_path / "auxiliary-v2")
    assert not (tmp_path / "auxiliary-v2").exists()


def test_semantic_merge_rejects_missing_duplicate_or_stale_decisions(review_db, tmp_path):
    from g3pp_benchmark.review_ai import verify
    from g3pp_benchmark.review100_precheck import SEMANTIC_CHECKS

    _, item, _ = review_db
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "draft_items.jsonl").write_text(json.dumps(item) + "\n")
    source = {
        "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
        "check_order": list(SEMANTIC_CHECKS), "limitations": [], "items": [],
    }
    part = tmp_path / "part.json"
    part.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="exactly once"):
        verify(pack, [part], tmp_path / "missing")
    source["items"] = [[item["item_id"], "PPPP", "clear", "supported", "complete", "scoped"]] * 2
    part.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="exactly once"):
        verify(pack, [part], tmp_path / "duplicate")
    source["items"] = source["items"][:1]
    source["draft_items_sha256"] = "stale"
    part.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="not bound"):
        verify(pack, [part], tmp_path / "stale")


def test_ui_code_revalidation_preserves_baseline_and_rejects_source_changes(tmp_path, monkeypatch):
    from g3pp_benchmark import review_ai

    pack = tmp_path / "pack"
    pack.mkdir()
    ui, source = tmp_path / "review100_single.py", tmp_path / "frozen.pdf"
    ui.write_text("old UI")
    source.write_bytes(b"frozen fixture PDF")
    (pack / "draft_items.jsonl").write_text("fixture\n")
    baseline = {"input_paths_sha256": {str(ui): sha256_file(ui), str(source): sha256_file(source)}}
    manifest = pack / "validation_summary.json"
    manifest.write_text(json.dumps(baseline))
    before = manifest.read_bytes()
    ui.write_text("new UI")
    monkeypatch.setattr(review_ai, "REVIEW_UI", ui)

    def verifier(staged, semantic, output):
        current = json.loads((staged / "validation_summary.json").read_text())
        assert current["input_paths_sha256"][str(ui)] == sha256_file(ui)
        return {"input_sha256": {
            **current["input_paths_sha256"],
            str(staged / "draft_items.jsonl"): sha256_file(staged / "draft_items.jsonl"),
        }}

    monkeypatch.setattr(review_ai, "run_precheck", verifier)
    output = tmp_path / "completed.json"
    result = review_ai.verify_grounding(pack, tmp_path / "semantic.json", output, True)
    assert manifest.read_bytes() == before
    assert str(pack / "draft_items.jsonl") in result["input_sha256"]
    assert result["versioned_code_revalidation"]["changes"][0]["baseline_sha256"] == baseline["input_paths_sha256"][str(ui)]
    assert all(Path(name).exists() for name in result["input_sha256"])
    source.write_bytes(b"changed source")
    with pytest.raises(ValueError, match="frozen input changed"):
        review_ai.verify_grounding(pack, tmp_path / "semantic.json", tmp_path / "other.json", True)
    assert manifest.read_bytes() == before
