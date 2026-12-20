"""Independent, source-bound re-evaluation of approved review records."""

import argparse
import csv
import copy
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPConnection
from pathlib import Path

from g3pp_benchmark.review100 import CHECKS, digest, esc
from g3pp_benchmark.review100_precheck import SEMANTIC_CHECKS, load_prechecks
from g3pp_benchmark.scope import read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file

CRITERIA = {
    "question_clarity": "A unique answerable task with explicit entity, release, conditions and scope; no false premise.",
    "reference_answer_correctness": "Every answer claim is entailed by the cited source in context; preserve modality, exceptions, numbers and units.",
    "evidence_sufficiency": "The cited evidence supports the entire answer, including table headers, prerequisites and all required facts; external assumptions are not evidence.",
    "rubric_quality": "Required facts and scoring rules answer the actual question, are supported, and neither omit necessary facts nor demand irrelevant detail.",
}
STATUSES = {"P": "Pass", "F": "Fail", "U": "Unresolved"}
CORRECTION_FIELDS = {"question", "reference_answer", "required_answer_facts", "rubric"}


def prepare(root, output, batches=4):
    root = root.resolve(strict=True)
    if output.exists():
        raise FileExistsError("Choose a fresh audit directory; previous runs are immutable")
    if batches < 1:
        raise ValueError("At least one audit batch is required")
    database = root / "data/reviews/all_600.sqlite3"
    pack = root / "data/reports/human_review_600_v1"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        revision = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
        reviews = [json.loads(row[0]) for row in db.execute(
            "SELECT record FROM reviews WHERE verdict='Approved' ORDER BY item_id"
        )]
        stored = {key: (item_hash, json.loads(payload)) for key, item_hash, payload in
                  db.execute("SELECT item_id,item_sha256,payload FROM items")}
    if not reviews:
        raise ValueError("No approved items to evaluate")
    drafts = {item["item_id"]: item for item in read_rows(pack / "draft_items.jsonl")}
    items = []
    for row in reviews:
        item = drafts[row["item_id"]]
        if stored[row["item_id"]] != (digest(item), item) or row["item_sha256"] != digest(item):
            raise ValueError(f"Stale approved item binding: {row['item_id']}")
        items.append(item)
    output.mkdir(parents=True)
    write_json(output / "approved_reviews.json", {"revision": revision, "rows": reviews})
    files = ["approved_reviews.json"]
    assignments = {}
    for index in range(min(batches, len(items))):
        name = f"batch_{index + 1:02d}.jsonl"
        assigned = items[index::batches]
        with (output / name).open("x", encoding="utf-8") as stream:
            for item in assigned:
                # Omit prior judgments so independent reviewers assess the source, not a Pass label.
                evidence = [{key: value for key, value in entry.items() if key in (
                    "evidence_id", "source_text", "clause", "section_name", "release",
                    "specification_version", "absolute_pdf_path", "source_table_cell",
                    "page_slices", "canonical_source_path", "source_paragraph_index",
                )} for entry in item["evidence"]]
                record = {key: item[key] for key in (
                    "item_id", "question", "reference_answer", "required_answer_facts",
                    "rubric", "specification_number", "release", "version", "question_type",
                )}
                record.update(item_sha256=digest(item), evidence=evidence)
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        files.append(name)
        assignments[name] = [item["item_id"] for item in assigned]
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": str(database), "database_revision": revision,
        "pack": str(pack), "approved_count": len(items),
        "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
        "items": {item["item_id"]: digest(item) for item in items},
        "criteria": CRITERIA, "semantic_checks": list(SEMANTIC_CHECKS),
        "assignments": assignments,
        "files_sha256": {name: sha256_file(output / name) for name in files},
        "limitations": [
            "Independent AI review supplements, but does not replace, human validation.",
            "Reviewers must use Fail or Unresolved when evidence does not justify Pass.",
            "Corrections invalidate the old item-content approval and require fresh human review.",
        ],
    }
    write_json(output / "manifest.json", manifest)
    return manifest


def validate_batch(part, assigned, manifest_hash, batch_hash):
    if part["manifest_sha256"] != manifest_hash or part["batch_sha256"] != batch_hash:
        raise ValueError("Audit part is bound to stale inputs")
    if not isinstance(part["reviewer"], str) or not part["reviewer"].strip():
        raise ValueError("An independent reviewer identity is required")
    rows = part["items"]
    if any(not isinstance(row, list) or len(row) != 6 for row in rows):
        raise ValueError("Each item needs four statuses and four reasons")
    expected = {item["item_id"]: item for item in assigned}
    if [row[0] for row in rows] != list(expected):
        raise ValueError("Audit must cover every assigned item exactly once, in order")
    if set(part["evidence_checked"]) != set(expected):
        raise ValueError("Missing or unexpected evidence coverage")
    for row in rows:
        key, statuses, *reasons = row
        if not isinstance(statuses, str) or len(statuses) != 4 or any(s not in STATUSES for s in statuses):
            raise ValueError(f"Invalid semantic status: {key}")
        if any(not isinstance(reason, str) or not reason.strip() for reason in reasons):
            raise ValueError(f"Every check requires a reason: {key}")
        evidence = [entry["evidence_id"] for entry in expected[key]["evidence"]]
        checked = part["evidence_checked"][key]
        if not isinstance(checked, list) or len(checked) != len(evidence) or set(checked) != set(evidence):
            raise ValueError(f"Not all cited evidence was reviewed: {key}")
        if not any(identity in " ".join(reasons) for identity in evidence):
            raise ValueError(f"Reasons must identify decisive source evidence: {key}")
    changes = set()
    for change in part["corrections"]:
        key, field = change["item_id"], change["field"]
        if key not in expected or field not in CORRECTION_FIELDS or (key, field) in changes:
            raise ValueError("Unknown, unsupported or duplicate correction")
        previous = expected[key][field]
        if change["current_value"] != previous:
            raise ValueError(f"Correction does not match frozen content: {key}")
        value = change["new_value"]
        if type(value) is not type(previous) or not value or value == previous:
            raise ValueError(f"Correction must contain a changed, nonempty value of the correct type: {key}")
        if not isinstance(change["reason"], str) or not change["reason"].strip():
            raise ValueError(f"Correction requires evidence-based justification: {key}")
        evidence = {entry["evidence_id"] for entry in expected[key]["evidence"]}
        if not change["evidence_ids"] or not set(change["evidence_ids"]) <= evidence:
            raise ValueError(f"Correction cites missing evidence: {key}")
        changes.add((key, field))
    return rows


def combine_results(manifest, assignments, parts, citations, manifest_hash):
    expected = manifest["items"]
    if set(assignments) != set(manifest["assignments"]) or set(parts) != set(assignments):
        raise ValueError("Every audit batch is required; incomplete audits cannot pass")
    results, corrections, reviewers = [], [], set()
    for name, assigned in assignments.items():
        if [item["item_id"] for item in assigned] != manifest["assignments"][name]:
            raise ValueError("Batch assignment changed")
        if any(expected.get(item["item_id"]) != item["item_sha256"] for item in assigned):
            raise ValueError("Batch item binding changed")
        part = parts[name]
        rows = validate_batch(part, assigned, manifest_hash, manifest["files_sha256"][name])
        if part["reviewer"] in reviewers:
            raise ValueError("Audit batches must have distinct reviewer identities")
        reviewers.add(part["reviewer"])
        for key, statuses, *reasons in rows:
            citation = citations[key]
            if citation["item_sha256"] != expected[key]:
                raise ValueError(f"Citation report is bound to different content: {key}")
            checks = {
                field: {"status": STATUSES[status], "reason": reason}
                for field, status, reason in zip(SEMANTIC_CHECKS, statuses, reasons)
            }
            checks["citation_and_screenshot_accuracy"] = citation["checks"]["citation_and_screenshot_accuracy"]
            values = [checks[field]["status"] for field in CHECKS]
            if any(value not in STATUSES.values() for value in values):
                raise ValueError(f"Invalid citation result: {key}")
            overall = "Fail" if "Fail" in values else "Unresolved" if "Unresolved" in values else "Pass"
            results.append({
                "item_id": key, "item_sha256": expected[key], "reviewer": part["reviewer"],
                "checks": checks, "overall": overall,
                "evidence_ids_checked": part["evidence_checked"][key],
            })
        corrections.extend(part["corrections"])
    if len(results) != manifest["approved_count"] or {row["item_id"] for row in results} != set(expected):
        raise ValueError("Combined audit does not cover the frozen approved set exactly once")
    return {
        "schema_version": 1, "automated_only": True,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "manifest_sha256": manifest_hash, "database_revision": manifest["database_revision"],
        "evaluated_count": len(results), "reviewer_count": len(reviewers),
        "overall_counts": dict(Counter(row["overall"] for row in results)),
        "check_counts": {field: dict(Counter(row["checks"][field]["status"] for row in results)) for field in CHECKS},
        "items": results, "proposed_corrections": corrections,
        "limitations": list(dict.fromkeys(manifest["limitations"] + [
            note for part in parts.values() for note in part["limitations"]
        ])),
        "human_approvals_created": 0, "source_items_modified": 0,
    }


def collect(output):
    manifest_path = output / "manifest.json"
    manifest = read_json(manifest_path)
    for name, expected in manifest["files_sha256"].items():
        if sha256_file(output / name) != expected:
            raise ValueError(f"Frozen audit input changed: {name}")
    pack = Path(manifest["pack"])
    if sha256_file(pack / "draft_items.jsonl") != manifest["draft_items_sha256"]:
        raise ValueError("Live drafts changed since the audit snapshot")
    assignments = {name: list(read_rows(output / name)) for name in manifest["assignments"]}
    parts = {name: read_json(output / name.replace(".jsonl", "_results.json")) for name in assignments}
    citations, citation_files = {}, {}
    for source, filename in (
        ("human_review_100_v2", "citations_original100.json"),
        ("human_review_500_v6", "citations_additional500.json"),
    ):
        source_pack = pack.parent / source
        path = output / filename
        report = read_json(path)
        if not report.get("fresh_rendered_page_slices", 0):
            raise ValueError("Fresh citation and screenshot verification is required")
        checked = load_prechecks(path, source_pack, list(read_rows(source_pack / "draft_items.jsonl")))
        if set(checked) & set(citations):
            raise ValueError("Duplicate item in citation reports")
        citations.update(checked)
        citation_files[filename] = sha256_file(path)
    result = combine_results(manifest, assignments, parts, citations, sha256_file(manifest_path))
    result["input_sha256"] = {
        **manifest["files_sha256"], **citation_files,
        **{name.replace(".jsonl", "_results.json"): sha256_file(output / name.replace(".jsonl", "_results.json"))
           for name in assignments},
        "manifest.json": sha256_file(manifest_path),
        str(Path(__file__).resolve()): sha256_file(Path(__file__)),
    }
    for name in ("strict_results.json", "strict_results.csv", "index.html"):
        if (output / name).exists():
            raise FileExistsError("Completed strict results are never overwritten")
    write_json(output / "strict_results.json", result)
    with (output / "strict_results.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["item_id", "overall", *CHECKS, "findings"])
        for item in result["items"]:
            writer.writerow([item["item_id"], item["overall"],
                             *(item["checks"][key]["status"] for key in CHECKS),
                             " | ".join(f"{key}: {value['reason']}" for key, value in item["checks"].items()
                                        if value["status"] != "Pass")])
    rows = []
    for item in sorted(result["items"], key=lambda row: (row["overall"] == "Pass", row["item_id"])):
        details = "".join(f"<dt>{esc(key)}: {esc(check['status'])}</dt><dd>{esc(check['reason'])}</dd>"
                          for key, check in item["checks"].items())
        rows.append(f"<tr><td>{esc(item['item_id'])}</td><td>{esc(item['overall'])}</td>"
                    f"<td><details><summary>Five-check findings</summary><dl>{details}</dl></details></td></tr>")
    html = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Strict approved-question audit</title>'
        '<style>body{font:16px/1.5 system-ui;max-width:1200px;margin:40px auto;padding:20px;color:#203044}'
        'table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ccd6df;padding:12px;text-align:left}'
        'dt{font-weight:bold}dd{margin-bottom:12px}summary{cursor:pointer}</style>'
        f"<h1>Strict audit: {result['evaluated_count']} approved questions</h1>"
        f"<p>{esc(json.dumps(result['overall_counts']))} | Independent reviewers: {result['reviewer_count']}</p>"
        "<p>Automated second review, not new human approval. Unresolved checks do not count as passing. "
        "Corrections are proposals until adjudicated and revalidated; original approvals remain in history.</p>"
        '<p><a href="strict_results.csv">CSV results</a> | <a href="strict_results.json">Full audit and proposed corrections</a></p>'
        "<table><tr><th>Question</th><th>Outcome</th><th>Evidence-based assessment</th></tr>"
        + "".join(rows) + "</table></html>"
    )
    (output / "index.html").write_text(html, encoding="utf-8")
    return result


def corrected_candidates(items, report, validations):
    originals = {item["item_id"]: item for item in items}
    changed = {}
    for correction in report["proposed_corrections"]:
        key, field = correction["item_id"], correction["field"]
        if originals[key][field] != correction["current_value"]:
            raise ValueError(f"Correction original value changed: {key}")
        candidate = changed.setdefault(key, copy.deepcopy(originals[key]))
        candidate[field] = copy.deepcopy(correction["new_value"])
    expected = {row["item_id"] for row in report["items"] if row["overall"] == "Fail"}
    if set(changed) != expected or set(validations) != expected:
        raise ValueError("Every failed item needs a correction and an explicit re-evaluation")
    results = []
    for key, candidate in changed.items():
        validation = validations[key]
        fields = {field: candidate[field] for field in sorted(CORRECTION_FIELDS)}
        if validation["corrected_item_fields_sha256"] != digest(fields):
            raise ValueError(f"Correction validation is bound to different changes: {key}")
        if validation["status"] not in ("Pass", "Unresolved") or not validation["reason"].strip():
            raise ValueError(f"Invalid correction validation: {key}")
        facts = candidate["required_answer_facts"]
        evidence = {entry["evidence_id"] for entry in candidate["evidence"]}
        if not facts or len({fact["fact_id"] for fact in facts}) != len(facts):
            raise ValueError(f"Missing or duplicate corrected facts: {key}")
        for fact in facts:
            groups = fact["support_groups"]
            if not fact["text"].strip() or not groups or any(not group or not set(group) <= evidence for group in groups):
                raise ValueError(f"Corrected fact has missing evidence support: {key}")
        expected_rubric = [{"fact_id": fact["fact_id"], "required": fact["text"]} for fact in facts]
        if candidate["rubric"]["full_credit"] != expected_rubric:
            raise ValueError(f"Corrected rubric and facts disagree: {key}")
        results.append({
            "item_id": key, "original_item_sha256": digest(originals[key]),
            "corrected_item_sha256": digest(candidate), "item": candidate,
            "semantic_recheck": validation,
            "review_status": "Pending",
            "note": "Separate corrected candidate; original approval does not transfer. Fresh source binding and human review required.",
        })
    return results


def stage_corrections(output):
    report = read_json(output / "strict_results.json")
    manifest = read_json(output / "manifest.json")
    if sha256_file(output / "manifest.json") != report["manifest_sha256"]:
        raise ValueError("Audit manifest changed")
    evaluator = str(Path(__file__).resolve())
    for name, expected in report["input_sha256"].items():
        if name == evaluator:
            continue
        if sha256_file(output / name) != expected:
            raise ValueError(f"Strict audit input changed: {name}")
    drafts = Path(manifest["pack"]) / "draft_items.jsonl"
    if sha256_file(drafts) != manifest["draft_items_sha256"]:
        raise ValueError("Frozen drafts changed")
    validations, validation_hashes = {}, {}
    for name in manifest["assignments"]:
        path = output / name.replace(".jsonl", "_correction_validation.json")
        validation = read_json(path)
        original = output / name.replace(".jsonl", "_results.json")
        part = read_json(original)
        if validation["original_report_sha256"] != sha256_file(original) or validation["reviewer"] != part["reviewer"]:
            raise ValueError("Correction re-evaluation does not match its reviewer report")
        expected = {row[0] for row in part["items"] if "F" in row[1]}
        rows = validation["items"]
        if len(rows) != len(expected) or {row["item_id"] for row in rows} != expected:
            raise ValueError("Correction re-evaluation must cover all failed items")
        validations.update({row["item_id"]: row for row in rows})
        validation_hashes[path.name] = sha256_file(path)
    candidates = corrected_candidates(list(read_rows(drafts)), report, validations)
    destination = output / "corrected_candidates.jsonl"
    if destination.exists():
        raise FileExistsError("Corrected candidates are immutable; choose a new audit version")
    with destination.open("x", encoding="utf-8") as stream:
        for row in candidates:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    result = {
        "strict_results_sha256": sha256_file(output / "strict_results.json"),
        "corrected_candidates_sha256": sha256_file(destination),
        "validation_sha256": validation_hashes,
        "candidate_count": len(candidates),
        "semantic_recheck_counts": dict(Counter(row["semantic_recheck"]["status"] for row in candidates)),
        "human_approvals_created": 0,
        "evaluator_versions": {
            "collection_sha256": report["input_sha256"][evaluator],
            "correction_staging_sha256": sha256_file(Path(__file__)),
            "note": "Collector and correction staging may be different code revisions; all bound audit data is rechecked unchanged.",
        },
        "note": "Corrections staged separately; existing frozen evidence and human history are not overwritten.",
    }
    write_json(output / "correction_manifest.json", result)
    changes = []
    for row in candidates:
        modifications = [change for change in report["proposed_corrections"] if change["item_id"] == row["item_id"]]
        details = "".join(
            f"<h3>{esc(change['field'])}</h3><p>{esc(change['reason'])}</p>"
            f"<h4>Before</h4><pre>{esc(json.dumps(change['current_value'], indent=2))}</pre>"
            f"<h4>Corrected candidate</h4><pre>{esc(json.dumps(change['new_value'], indent=2))}</pre>"
            for change in modifications
        )
        changes.append(
            f"<article id=\"{esc(row['item_id'])}\"><h2>{esc(row['item_id'])}</h2>"
            f"<p>Semantic recheck: {esc(row['semantic_recheck']['status'])}. Human review: Pending.</p>"
            f"<p>{esc(row['semantic_recheck']['reason'])}</p>{details}</article>"
        )
    (output / "corrections.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Corrected question candidates</title>'
        '<style>body{font:16px/1.5 system-ui;max-width:1100px;margin:40px auto;padding:20px}'
        'article{border-top:2px solid #ccd6df;margin-top:30px}pre{white-space:pre-wrap;background:#eef3f7;padding:16px}</style>'
        "<h1>Traceable corrected candidates</h1><p>Original approved content remains unchanged. "
        "These corrections need fresh source binding and personal approval before benchmark use.</p>"
        '<p><a href="index.html">Full strict audit</a> | <a href="corrected_candidates.jsonl">Download corrected candidates</a></p>'
        + "".join(changes) + "</html>", encoding="utf-8",
    )
    return result


def recheck_rows(current, snapshot, report):
    previous = {row["item_id"]: row for row in snapshot["rows"]}
    live = {row["item_id"]: row for row in current["rows"]}
    if current["revision"] != snapshot["revision"] or any(live.get(key) != row for key, row in previous.items()):
        raise ValueError("Reviews changed since the audit snapshot; reconcile before changing approval status")
    rows = copy.deepcopy(current["rows"])
    outcomes = {row["item_id"]: row for row in report["items"]}
    for row in rows:
        finding = outcomes.get(row["item_id"])
        if finding is None or finding["overall"] == "Pass":
            continue
        reasons = "; ".join(f"{key}: {check['reason']}" for key, check in finding["checks"].items()
                            if check["status"] != "Pass")
        row.update(
            overall_verdict="Pending", reviewer_id="", review_date="",
            reason=(row["reason"] + "\n" if row["reason"] else "") +
            "Strict automated re-evaluation (not a human decision): " + reasons +
            " Original approval and annotator remain in review history.",
            suggested_correction=(
                f"Review the separate corrected candidate at /strict-audit/corrections.html#{row['item_id']}. "
                "Revalidate its source evidence and personally approve a new content version."
                if finding["overall"] == "Fail" else
                "Resolve the unverified printed document page label before restoring strict approval. "
                "Physical PDF targets, offsets and screenshots passed fresh checks."
            ),
        )
        row.update(dict.fromkeys(CHECKS, ""))
    return rows


def quarantine(output, port):
    report_path = output / "strict_results.json"
    report = read_json(report_path)
    correction_manifest = read_json(output / "correction_manifest.json")
    if correction_manifest["strict_results_sha256"] != sha256_file(report_path):
        raise ValueError("Correction manifest and strict audit disagree")
    manifest = read_json(output / "manifest.json")
    if report["manifest_sha256"] != sha256_file(output / "manifest.json"):
        raise ValueError("Strict audit manifest changed")
    snapshot_path = output / "approved_reviews.json"
    if sha256_file(snapshot_path) != manifest["files_sha256"]["approved_reviews.json"]:
        raise ValueError("Frozen approval snapshot changed")
    def request(path, body=None, headers=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=60)) as connection:
            connection.request("POST" if body is not None else "GET", path, body=body, headers=headers or {})
            response = connection.getresponse()
            content = response.read().decode("utf-8")
            if response.status != 200:
                raise ValueError(f"Local review API returned {response.status}: {content[:500]}")
            return content

    current = json.loads(request("/api/reviews"))
    rows = recheck_rows(current, read_json(snapshot_path), report)
    html = request("/")
    match = re.search(r'<script id="review-data" type="application/json">(.*?)</script>', html, re.S)
    if match is None:
        raise ValueError("Review page does not expose its standard local save configuration")
    config = json.loads(match[1])["database"]
    if Path(config["path"]).resolve() != Path(manifest["database"]).resolve():
        raise ValueError("The running website is using a different review database")
    backup = output / "before_quarantine.sqlite3"
    if backup.exists() or (output / "quarantine_result.json").exists():
        raise FileExistsError("Quarantine has already been attempted; inspect its recorded state")
    with closing(sqlite3.connect(Path(manifest["database"]).as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(backup)) as target:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Approval backup failed its integrity check")
    result = json.loads(request(
        "/api/reviews",
        headers={"Content-Type": "application/json", "X-Review-Token": config["token"]},
        body=json.dumps({"rows": rows, "revision": current["revision"], "confirmed": []}).encode(),
    ))
    if result.get("saved") is not True:
        raise ValueError("The review server did not confirm the quarantine save")
    result.update(
        quarantined_ids=[row["item_id"] for row in report["items"] if row["overall"] != "Pass"],
        previous_revision=current["revision"], strict_results_sha256=sha256_file(report_path),
        note="Automated reset to Pending; no human rejection or new approval created. Original decisions retained in history.",
    )
    write_json(output / "quarantine_result.json", result)
    persisted = json.loads(request("/api/reviews"))
    if persisted["rows"] != rows or persisted["revision"] != result["revision"]:
        raise ValueError("Quarantine saved, but subsequent reviews changed; inspect before further action")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("prepare")
    command.add_argument("--root", type=Path, default=Path("."))
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--batches", type=int, default=4)
    command = commands.add_parser("collect")
    command.add_argument("--output", type=Path, required=True)
    command = commands.add_parser("stage-corrections")
    command.add_argument("--output", type=Path, required=True)
    command = commands.add_parser("quarantine")
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare(args.root, args.output, args.batches)
        print(json.dumps({"approved_count": result["approved_count"],
                          "batch_counts": {k: len(v) for k, v in result["assignments"].items()}}))
    elif args.command == "collect":
        result = collect(args.output)
        print(json.dumps({"evaluated_count": result["evaluated_count"],
                          "overall_counts": result["overall_counts"]}))
    elif args.command == "stage-corrections":
        print(json.dumps(stage_corrections(args.output)))
    else:
        print(json.dumps(quarantine(args.output, args.port)))


if __name__ == "__main__":
    main()
