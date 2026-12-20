"""Versioned AI audit and auxiliary export, separate from human gold."""

import argparse
import json
import tempfile
from pathlib import Path

from g3pp_benchmark import review100_single
from g3pp_benchmark.review100 import digest, review_rows
from g3pp_benchmark.review100_precheck import (
    SEMANTIC_CHECKS,
    bind_semantic_decisions,
    load_prechecks,
    run_precheck,
)
from g3pp_benchmark.review_server import ReviewStore
from g3pp_benchmark.scope import read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file

REVIEW_UI = Path(review100_single.__file__).resolve()


def verify_grounding(pack, semantic, output, allow_updated_review_ui=False):
    if not allow_updated_review_ui:
        return run_precheck(pack, semantic, output)
    wrapper_hash = sha256_file(Path(__file__))
    baseline = read_json(pack / "validation_summary.json")
    changed = []
    for name, expected in baseline["input_paths_sha256"].items():
        actual = sha256_file(Path(name))
        if actual != expected:
            if Path(name).resolve() != REVIEW_UI:
                raise ValueError(f"Only review UI code may be revalidated; frozen input changed: {name}")
            changed.append({"path": name, "baseline_sha256": expected, "revalidated_sha256": actual})
    if not changed:
        return run_precheck(pack, semantic, output)
    if output.exists():
        raise FileExistsError("Completed audit reports are never overwritten")
    with tempfile.TemporaryDirectory(prefix="review-ai-code-revalidation-") as directory:
        temporary = Path(directory).resolve()
        staged_pack = temporary / "pack"
        staged_pack.mkdir()
        for source in pack.iterdir():
            if source.name != "validation_summary.json":
                (staged_pack / source.name).symlink_to(source)
        for entry in changed:
            baseline["input_paths_sha256"][entry["path"]] = entry["revalidated_sha256"]
        write_json(staged_pack / "validation_summary.json", baseline)
        report = run_precheck(staged_pack, semantic, temporary / output.name)
        rebound = {}
        for name, expected in report["input_sha256"].items():
            path = Path(name)
            rebound[str(pack / path.relative_to(staged_pack)) if path.is_relative_to(staged_pack) else name] = expected
        rebound[str(pack / "validation_summary.json")] = sha256_file(pack / "validation_summary.json")
        rebound[str(Path(__file__).resolve())] = wrapper_hash
        report["input_sha256"] = rebound
        report["versioned_code_revalidation"] = {
            "reason": "Explicitly revalidate changed review UI code; source, drafts, images and historical manifest unchanged.",
            "changes": changed,
        }
        for name, expected in rebound.items():
            if sha256_file(Path(name)) != expected:
                raise ValueError(f"Revalidated input changed during verification: {name}")
        write_json(output, report)
    return report


def verify(pack, decisions, output, allow_updated_review_ui=False):
    pack = pack.resolve(strict=True)
    draft_hash = sha256_file(pack / "draft_items.jsonl")
    merged = {
        "draft_items_sha256": draft_hash, "check_order": list(SEMANTIC_CHECKS),
        "limitations": [
            "AI-assisted audit, not human approval or proof of complete scientific correctness.",
            "All five checks must pass for the auxiliary export; unresolved checks are excluded.",
            "The original100 and these drafts share source fragments; this is not document-independent.",
            "Do not index QA answers into held-out retrieval corpora or report AI-assisted labels as human gold.",
        ],
        "items": [],
        "audit_part_sha256": {},
    }
    for path in decisions:
        source = read_json(path)
        if source["draft_items_sha256"] != draft_hash or source["check_order"] != list(SEMANTIC_CHECKS):
            raise ValueError(f"Semantic audit is not bound to these drafts: {path}")
        merged["items"].extend(source["items"])
        merged["limitations"].extend(source["limitations"])
        merged["audit_part_sha256"][str(path.resolve())] = sha256_file(path)
    merged["limitations"] = list(dict.fromkeys(merged["limitations"]))
    expected = {i["item_id"] for i in read_rows(pack / "draft_items.jsonl")}
    if len(merged["items"]) != len(expected) or {r[0] for r in merged["items"]} != expected:
        raise ValueError("Audit parts must cover every draft exactly once")
    for row in merged["items"]:
        if len(row) != 6 or len(row[1]) != 4 or any(c not in "PFU" for c in row[1]):
            raise ValueError("Invalid semantic status row")
        if any(not isinstance(reason, str) or not reason.strip() for reason in row[2:]):
            raise ValueError("Every check requires a source-grounded reason")
    output.mkdir(parents=True, exist_ok=True)
    files = [output / name for name in (
        "semantic_decisions.json", "semantic_bound.json", f"{output.name}_prechecks.json"
    )]
    if any(p.exists() for p in files):
        raise FileExistsError("Keep prior audits intact; choose a fresh audit directory")
    write_json(files[0], merged)
    bind_semantic_decisions(pack, files[0], files[1])
    # Preserve each audit part as an independently hash-bound input as well.
    bound = read_json(files[1])
    bound["input_sha256"].update(merged["audit_part_sha256"])
    files[1].write_text(json.dumps(bound, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return verify_grounding(pack, files[1], files[2], allow_updated_review_ui)


def export(pack, database, prechecks, output):
    pack = pack.resolve(strict=True)
    if output.exists():
        raise FileExistsError("Auxiliary export versions are never overwritten")
    items = list(read_rows(pack / "draft_items.jsonl"))
    checks = load_prechecks(prechecks, pack, items)
    report = read_json(prechecks)
    store = ReviewStore(database, sha256_file(pack / "draft_items.jsonl"),
                        items, review_rows(pack, items), checks)
    store.register_ai_report(report)
    result = store.ai_assisted()
    output.mkdir(parents=True, exist_ok=False)
    for key, name in (("records", "ai_assisted_items.jsonl"), ("excluded", "excluded_items.jsonl")):
        with (output / name).open("x", encoding="utf-8") as stream:
            for row in result[key]:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    manifest = {
        "dataset_role": "AI-verified auxiliary; not human gold",
        "run_id": result["run_id"], "pack_path": str(pack),
        "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
        "precheck_path": str(prechecks.resolve()), "precheck_sha256": sha256_file(prechecks),
        "report_content_sha256": digest(report),
        "database_path": str(store.path), "database_revision": result["database_revision"],
        "included_count": len(result["records"]), "excluded_count": len(result["excluded"]),
        "human_approvals_created": 0,
        "limitations": report["limitations"],
        "files_sha256": {name: sha256_file(output / name)
                         for name in ("ai_assisted_items.jsonl", "excluded_items.jsonl")},
    }
    write_json(output / "manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("verify")
    audit.add_argument("--pack", type=Path, required=True)
    audit.add_argument("--decisions", type=Path, nargs="+", required=True)
    audit.add_argument("--output", type=Path, required=True)
    audit.add_argument("--allow-updated-review-ui", action="store_true",
                       help="Record a versioned UI-only code revalidation; never relax frozen source hashes")
    auxiliary = commands.add_parser("export")
    auxiliary.add_argument("--pack", type=Path, required=True)
    auxiliary.add_argument("--database", type=Path, required=True)
    auxiliary.add_argument("--prechecks", type=Path, required=True)
    auxiliary.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "verify":
        result = verify(args.pack, args.decisions, args.output, args.allow_updated_review_ui)
        print(json.dumps({key: result[key] for key in ("run_id", "counts", "all_checks_pass")}, indent=2))
    else:
        print(json.dumps(export(args.pack, args.database, args.prechecks, args.output), indent=2))


if __name__ == "__main__":
    main()
