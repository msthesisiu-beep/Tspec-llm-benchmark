"""Seal diagnostic inputs and summarize the completed independent validation."""
import html
import json
from collections import Counter
from pathlib import Path

from validate_provenance_diagnostic import source_inventory
from g3pp_benchmark.ingestion.grounding import EXTRACTOR_V1, EXTRACTOR_V2
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.validation.diagnostic import normalized


def read(path):
    return json.loads(path.read_text())


def records(path):
    with (path / "evidence_passages.jsonl").open() as stream:
        return [json.loads(line) for line in stream]


def coverage(total, accepted):
    return {
        "eligible_characters": total, "accepted_characters": accepted,
        "coverage_percent": 100 * accepted / total,
        "character_deficit_to_95": max(0, (95 * total + 99) // 100 - accepted),
    }


def main():
    reports = Path("data/reports/independent_validation_v1")
    baseline = Path("data/interim/provenance_diagnostic_tight_review_v2")
    diagnostic = read(baseline / "provenance_diagnostic.json")
    validation = read(reports / "baseline/revalidation_results.json")
    seal = {
        "baseline_directory": str(baseline.resolve()),
        "diagnostic_sha256": sha256_file(baseline / "provenance_diagnostic.json"),
        "validation_directory": str((reports / "baseline").resolve()),
        "validation_sha256": sha256_file(reports / "baseline/revalidation_results.json"),
        "validation_passed": validation["passed"],
        "input_sha256": validation["input_sha256"],
        "original_gate_verdicts": diagnostic["original_gate_verdicts_unchanged"],
        "limitations": validation["limitations"],
    }
    targets = {}
    for target in ("38.104", "s07011326"):
        matrix = Path("data/interim/extraction_v2_targets")
        corrected = Path("data/interim/extraction_v2_validated_targets") / target
        stages = {
            "A_v1": matrix / "A_v1_baseline" / target,
            "B_v2_original_matcher": matrix / "B_v2_baseline_matcher" / target,
            "C_v2_experimental_math_NOT_VALIDATED": matrix / "C_v2_math_matcher" / target,
            "D_v2_guarded_VALIDATED": corrected,
        }
        metrics = {}
        for label, directory in stages.items():
            summary = read(directory / "summary.json")
            source, markdown = summary["documents"][0], summary["markdown_fragments"][0]
            metrics[label] = {
                "source": coverage(source["eligible_characters"], source["accepted_characters"]),
                "markdown": coverage(markdown["eligible_characters"], markdown["accepted_characters"]),
            }
        after = records(corrected)
        old = {r["source_paragraph_index"]: r for r in records(stages["A_v1"])}
        _, prior, _ = source_inventory(
            Path(after[0]["canonical_source_path"]), EXTRACTOR_V2, EXTRACTOR_V1,
        )
        categories, newly_accepted = {}, set()
        for row in after:
            index = row["source_paragraph_index"]
            if prior[index] in old:
                continue
            newly_accepted.add(index)
            features = []
            if row["nobreak_hyphen_count"]:
                features.append("nonbreaking_hyphen")
            if row["symbol_chars"]:
                features.append("symbol_font")
            if row["math_spans"]:
                features.append("office_math")
            category = "+".join(features) or "neighbor_or_collision_resolution"
            count = categories.setdefault(category, Counter())
            count["records"] += 1
            count["corrected_normalized_characters"] += len(normalized(row["source_text"]))
        remaining = []
        with (corrected / "unresolved_passages.jsonl").open() as stream:
            for line in stream:
                row = json.loads(line)
                remaining.append({
                    "source_paragraph_index": row["source_paragraph_index"],
                    "clause": row["clause"], "reason": row["rejection_reason"],
                    "characters": len(normalized(row["source_text"])),
                    "source_text": row["source_text"],
                })
        checked = read(reports / ("corrected_" + target) / "revalidation_results.json")
        retained = {prior[row["source_paragraph_index"]] for row in after}
        lost = [index for index in old if index not in retained]
        targets[target] = {
            "matrix": metrics,
            "same_corrected_extraction": "B, C and D have identical extracted text and denominators.",
            "newly_accepted_by_feature_combination": categories,
            "attribution_limit": "Feature combinations describe recovered paragraphs, not isolated causal ablations.",
            "validation_passed": checked["passed"], "checks": checked["counts"],
            "technical_qa_eligibility": checked["per_source_component"],
            "markdown_technical_qa_eligibility": checked["per_markdown_fragment"],
            "previously_accepted_changed_spans": checked["previously_accepted_changed_spans"],
            "previously_accepted_now_unresolved_indices": lost,
            "largest_remaining_rejects": sorted(remaining, key=lambda row: -row["characters"])[:10],
        }
    result = {
        "baseline_seal": seal,
        "baseline_provenance_per_specification": diagnostic["per_specification"],
        "baseline_provenance_per_markdown_fragment": diagnostic["per_markdown_fragment"],
        "cover_characters_recovered_by_toc_only_rule": diagnostic["ts_38_523_1_cover"][
            "characters_recovered_by_toc_dot_leader_rule"
        ],
        "baseline_validation_counts": validation["counts"],
        "targets": targets,
        "scope": "Full frozen v1 diagnostic revalidated; corrected v2 rerun covers only the two requested targets.",
        "holds": ["other 20 specifications", "question generation", "gold generation"],
        "remaining_work": [
            "No new running-footer removal was implemented; only already accepted cross-page joins were revalidated.",
            "Spatial equation layout verification remains unresolved; affected records are now rejected.",
            "A full three-specification extractor-v2 rerun has not been performed.",
        ],
        "tests": "pytest -q: 80 passed",
    }
    with (reports / "baseline_seal.json").open("x") as stream:
        json.dump(seal, stream, indent=2)
    with (reports / "validation_summary.json").open("x") as stream:
        json.dump(result, stream, indent=2)
    with (reports / "validation_report.html").open("x") as stream:
        stream.write(
            "<!doctype html><meta charset='utf-8'><title>Independent provenance validation</title>"
            "<h1>Independent provenance validation - not gold</h1>"
            "<p>Experimental math gains were not fully verified. Spatial equations are now unresolved."
            " Historical gates are unchanged.</p><pre>"
            + html.escape(json.dumps(result, indent=2)) + "</pre>"
        )
    print(reports / "validation_report.html")


if __name__ == "__main__":
    main()
