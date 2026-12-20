"""Content-bound machine recommendations, never human review or approval."""

import argparse
import hashlib
import json
import shutil
import tempfile
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import fitz

from g3pp_benchmark.ingestion.pdf_parser import detect_printed_page
from g3pp_benchmark.review100 import (
    CHECKS,
    digest,
    render_images,
    safe_record,
    source_tables,
    validate,
)
from g3pp_benchmark.scope import Scope, read_json, read_rows
from g3pp_benchmark.utils.hashing import sha256_file

SEMANTIC_CHECKS = tuple(k for k in CHECKS if k != "citation_and_screenshot_accuracy")
RESULTS = {"Pass", "Fail", "Unresolved"}


def bind_semantic_decisions(pack: Path, decisions: Path, output: Path) -> None:
    source = read_json(decisions)
    if source["draft_items_sha256"] != sha256_file(pack / "draft_items.jsonl"):
        raise ValueError("Semantic decisions are bound to different drafts")
    if source["check_order"] != list(SEMANTIC_CHECKS):
        raise ValueError("Semantic decision check order changed")
    items = list(read_rows(pack / "draft_items.jsonl"))
    by_id = {i["item_id"]: i for i in items}
    statuses = {"P": "Pass", "F": "Fail", "U": "Unresolved"}
    entries = []
    for identity, codes, *reasons in source["items"]:
        if (
            identity not in by_id or len(codes) != 4 or len(reasons) != 4
            or any(code not in statuses for code in codes)
        ):
            raise ValueError("Invalid semantic decision row")
        item = by_id[identity]
        checks = {
            key: {"status": statuses[code], "reason": reason}
            for key, code, reason in zip(SEMANTIC_CHECKS, codes, reasons, strict=True)
        }
        entries.append({
            "item_id": identity,
            "item_sha256": digest(item),
            "checks": checks,
            "findings": [c["reason"] for c in checks.values() if c["status"] != "Pass"],
            "evidence_ids_checked": [e["evidence_id"] for e in item["evidence"]],
        })
    report = {
        "schema_version": 1,
        "reviewer_kind": "AI-assisted semantic audit, not human validation",
        "draft_items_sha256": source["draft_items_sha256"],
        "input_sha256": {str(decisions.resolve()): sha256_file(decisions)},
        "limitations": source["limitations"],
        "items": entries,
    }
    check_entries(report, items, SEMANTIC_CHECKS)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def check_entries(report: dict, items: list[dict], keys: tuple) -> dict:
    expected = {i["item_id"]: digest(i) for i in items}
    entries = report["items"]
    if (
        len(entries) != len(expected)
        or {r["item_id"] for r in entries} != set(expected)
        or any(r["item_sha256"] != expected[r["item_id"]] for r in entries)
    ):
        raise ValueError("Precheck has missing, duplicate, unknown or stale items")
    for row in entries:
        if set(row["checks"]) != set(keys):
            raise ValueError(f"Incomplete precheck fields: {row['item_id']}")
        for result in row["checks"].values():
            if result["status"] not in RESULTS or not result["reason"].strip():
                raise ValueError(f"Invalid precheck status or missing reason: {row['item_id']}")
    return {r["item_id"]: r for r in entries}


def load_prechecks(path: Path, pack: Path, items: list[dict]) -> dict:
    report = read_json(path)
    if report["schema_version"] != 1 or report["automated_only"] is not True:
        raise ValueError("Expected an automated-only precheck report")
    if report["draft_items_sha256"] != sha256_file(pack / "draft_items.jsonl"):
        raise ValueError("Precheck draft binding is stale")
    for name, expected in report["input_sha256"].items():
        if sha256_file(Path(name)) != expected:
            raise ValueError(f"Precheck input changed: {name}")
    if report["provenance_checks"]["passed"] is not True:
        raise ValueError("Precheck provenance gates did not pass")
    return check_entries(report, items, CHECKS)


def validate_without_changes(pack: Path) -> dict:
    # The legacy validator writes its summary; isolate that write from historical results.
    with tempfile.TemporaryDirectory(prefix="review100-validate-") as name:
        temporary = Path(name)
        for source in pack.iterdir():
            if source.name == "validation_summary.json":
                shutil.copyfile(source, temporary / source.name)
            else:
                (temporary / source.name).symlink_to(source)
        return validate(temporary)


def image_signature(path: Path) -> tuple:
    pix = fitz.Pixmap(str(path))
    return pix.width, pix.height, pix.n, hashlib.sha256(pix.samples).hexdigest()


def verify_visuals(page: fitz.Page, span: dict, pack: Path, temporary: Path) -> list[str]:
    image = span["images"]
    rendered = render_images(
        page, image["highlight_boxes"], temporary, "check", image["context_highlight_boxes"]
    )
    failures = []
    for key in ("full_page", "highlighted_page", "crop"):
        if image_signature(temporary / rendered[key]) != image_signature(pack / image[key]):
            failures.append(f"{key} does not match a fresh rendering of the cited page")
    for key in ("crop_bounds", "page_bounds", "coordinate_system", "render_dpi"):
        if rendered[key] != image[key]:
            failures.append(f"Incorrect screenshot {key}")
    printed = detect_printed_page(page) or ""
    if printed != span["printed_page_label"]:
        failures.append("Stored document page label disagrees with the unique margin label")
    return failures


def run_precheck(pack: Path, semantic: Path, output: Path) -> dict:
    pack, semantic, output = pack.resolve(), semantic.resolve(), output.resolve()
    if output.exists():
        raise FileExistsError(f"Keep historical prechecks; choose a fresh output: {output}")
    summary = read_json(pack / "validation_summary.json")
    items = list(read_rows(pack / "draft_items.jsonl"))
    opinions = read_json(semantic)
    draft_hash = sha256_file(pack / "draft_items.jsonl")
    if opinions["draft_items_sha256"] != draft_hash:
        raise ValueError("Semantic audit is bound to different drafts")
    semantic_rows = check_entries(opinions, items, SEMANTIC_CHECKS)
    for item in items:
        if set(semantic_rows[item["item_id"]]["evidence_ids_checked"]) != {
            e["evidence_id"] for e in item["evidence"]
        }:
            raise ValueError(f"Semantic audit omitted cited evidence: {item['item_id']}")

    inputs = {
        **summary["input_paths_sha256"],
        **opinions.get("input_sha256", {}),
        str(pack / "draft_items.jsonl"): draft_hash,
        str(semantic): sha256_file(semantic),
        str(Path(__file__).resolve()): sha256_file(Path(__file__)),
        **{str(pack / name): value for name, value in summary["image_sha256"].items()},
    }
    originals = {name: sha256_file(pack / name) for name in (
        "review.csv", "draft_items.jsonl", "validation_summary.json"
    )}
    provenance = validate_without_changes(pack)
    scope = Scope(Path(summary["root"]) / "config/rel19-reduced-scope-v1.json")
    selected = {e["evidence_id"] for i in items for e in i["evidence"]}
    records = {}
    for row in read_rows(Path(summary["audit"]) / "evidence_passages.jsonl"):
        if row["evidence_id"] in selected:
            safe_record(row, scope)
            if row["evidence_id"] in records:
                raise ValueError("Ambiguous baseline evidence ID")
            records[row["evidence_id"]] = row
    if set(records) != selected:
        raise ValueError("Citation missing from the independently validated baseline")
    table_locations = source_tables(
        Path(summary["root"]),
        {(r["source_filename"], r["source_paragraph_index"]): r for r in records.values()},
    )
    results, slices = [], 0
    with ExitStack() as stack, tempfile.TemporaryDirectory(prefix="review100-render-") as name:
        temporary = Path(name)
        pdfs = {}
        for item in items:
            failures, unknown = [], False
            for evidence in item["evidence"]:
                record = records[evidence["evidence_id"]]
                for key in (
                    "source_filename", "source_paragraph_index", "source_text", "clause",
                    "section_name", "source_sha256", "canonical_pdf_sha256", "mapping_method",
                    "candidate_occurrences", "heading_physical_pdf_page",
                    "heading_start_offset_page", "heading_end_offset_page", "heading_evidence_text",
                ):
                    if evidence[key] != record[key]:
                        raise ValueError(f"Citation changed from validated baseline: {key}")
                source = Path(summary["root"]) / evidence["canonical_source_path"]
                inputs[str(source)] = evidence["source_sha256"]
                key = (evidence["source_filename"], evidence["source_paragraph_index"])
                if evidence["source_table_cell"] != table_locations.get(key):
                    raise ValueError("Source table cell identity changed")
                path = evidence["absolute_pdf_path"]
                inputs[path] = evidence["canonical_pdf_sha256"]
                if path not in pdfs:
                    pdfs[path] = stack.enter_context(fitz.open(path))
                pdf = pdfs[path]
                heading = pdf[evidence["heading_physical_pdf_page"] - 1].get_text("text", sort=False)
                if heading[
                    evidence["heading_start_offset_page"]:evidence["heading_end_offset_page"]
                ] != evidence["heading_evidence_text"]:
                    raise ValueError("Verified clause heading offsets no longer match")
                for span in evidence["page_slices"]:
                    page = pdf[span["physical_pdf_page"] - 1]
                    failures.extend(
                        f"{evidence['evidence_id']}: {f}"
                        for f in verify_visuals(page, span, pack, temporary)
                    )
                    unknown |= not bool(span["printed_page_label"])
                    slices += 1
            opinion = semantic_rows[item["item_id"]]
            checks = dict(opinion["checks"])
            checks["citation_and_screenshot_accuracy"] = {
                "status": "Fail" if failures else "Unresolved" if unknown else "Pass",
                "reason": "; ".join(failures) if failures else (
                    "Hashes, raw offsets, clause headings, source table cells and all three "
                    "fresh screenshot renders agree. "
                    + ("At least one printed document page label is unverified."
                       if unknown else "Printed document page labels match unique margin labels.")
                ),
            }
            results.append({
                "item_id": item["item_id"],
                "item_sha256": digest(item),
                "checks": checks,
                "findings": [*opinion["findings"], *failures],
            })
    for name, expected in inputs.items():
        if sha256_file(Path(name)) != expected:
            raise ValueError(f"Precheck input changed: {name}")
    for name, expected in originals.items():
        if sha256_file(pack / name) != expected:
            raise ValueError(f"Precheck modified a protected file: {name}")
    counts = {key: dict(Counter(r["checks"][key]["status"] for r in results)) for key in CHECKS}
    report = {
        "schema_version": 1,
        "automated_only": True,
        "run_id": output.stem,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "draft_items_sha256": draft_hash,
        "input_sha256": inputs,
        "provenance_checks": provenance,
        "fresh_rendered_page_slices": slices,
        "counts": counts,
        "all_checks_pass": sum(all(c["status"] == "Pass" for c in r["checks"].values()) for r in results),
        "limitations": [
            "Machine recommendations, not human validation or approval.",
            "Semantic checks are an AI-assisted source-context review, not a proof of correctness.",
            "Matching screenshots supplement source and offset checks; pixels alone are insufficient.",
            *opinions["limitations"],
        ],
        "items": results,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--semantic", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_precheck(args.pack, args.semantic, args.output)
    print(json.dumps({k: result[k] for k in ("run_id", "counts", "all_checks_pass")}, indent=2))


if __name__ == "__main__":
    main()
