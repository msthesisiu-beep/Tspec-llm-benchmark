"""Local reduced-scope workflow. Automation never supplies human gold approval."""

import os
import subprocess
import sys
from pathlib import Path

from g3pp_benchmark.ingestion.grounding import rebuild_grounding
from g3pp_benchmark.scope import AUDIT_FILES, Scope, audit_metrics, read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file


def run_audit(root: Path, policy_path: Path, output: Path) -> dict:
    root, output = root.resolve(), output.resolve()
    scope = Scope(policy_path)
    if root != scope.root:
        raise ValueError("Project root differs from the pinned policy manifest")
    summary = rebuild_grounding(
        root, output, provenance_diagnostic=True, math_matching=True,
        only_sources=set(scope.components),
    )
    write_json(output / "scope_policy.json", scope.policy.model_dump(mode="json"))
    validation = output / "independent_validation"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root / "src") + os.pathsep + environment.get("PYTHONPATH", "")
    completed = subprocess.run([
        sys.executable, str(root / "scripts/validate_provenance_diagnostic.py"),
        str(output), scope.policy.baseline_audit, str(validation),
    ], cwd=root, env=environment, check=False)
    if completed.returncode:
        raise ValueError(f"Independent validation failed; inspect {validation}")
    independent = read_json(validation / "revalidation_results.json")
    before, after = audit_metrics(Path(scope.policy.baseline_audit)), audit_metrics(output)
    if set(after) != set(scope.components):
        raise ValueError("Fresh audit inventory differs from policy allowlist")
    if any(after[name] != before[name] for name in after):
        raise ValueError("Included-fragment denominators or accepted evidence changed")
    for name in ("evidence_passages.jsonl", "unresolved_passages.jsonl", "markdown_pdf_alignment.jsonl"):
        for row in read_rows(output / name):
            if row["source_filename"] not in scope.components:
                raise ValueError("Excluded source leaked into reduced audit")
            if row["accepted_for_review"]:
                scope.require_record(row)
    coverage_passed = all(
        min(r["source_coverage"], r["markdown_coverage"]) >= scope.policy.minimum_coverage
        for r in after.values()
    )
    scope.verify_pins()
    scope.verify_frozen_inputs()
    result = {
        "policy_path": str(scope.path), "policy_sha256": scope.sha256,
        "label": "reduced-scope benchmark preparation; not the original corpus verdict",
        "passed": coverage_passed and independent["passed"],
        "included_fragments": after, "excluded_fragment": scope.policy.excluded_fragment,
        "excluded_content_records_in_audit": 0,
        "included_denominators_and_acceptances_unchanged": True,
        "original_markdown_gate": read_json(Path(scope.policy.baseline_audit) / "summary.json")[
            "markdown_alignment_gate"
        ],
        "reduced_markdown_gate": summary["markdown_alignment_gate"],
        "verified_physical_pages": independent["counts"]["pages_checked_against_frozen_pdf"],
        "minimum_coverage": scope.policy.minimum_coverage,
        "audit_hashes": {name: sha256_file(output / name) for name in AUDIT_FILES},
        "independent_validation_sha256": sha256_file(validation / "revalidation_results.json"),
        "historical_inputs_and_results_unchanged": True, "gold_ready": False,
    }
    write_json(output / "scope_validation.json", result)
    if not result["passed"]:
        raise ValueError("Reduced-scope coverage or independent validation failed")
    return result
