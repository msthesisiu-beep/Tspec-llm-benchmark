"""Command-line entry point for validation and reproducible pipeline stages."""

import json
import csv
import sqlite3
from pathlib import Path
from typing import Annotated

import typer

from g3pp_benchmark import __version__
from g3pp_benchmark.config import load_config
from g3pp_benchmark.ingestion.manifest import (
    load_manifest,
    validate_manifest_files,
)
from g3pp_benchmark.ingestion.source_registration import build_source_registration

app = typer.Typer(no_args_is_help=True, help="Build and validate grounded 3GPP benchmarks.")


def manifest_readiness(manifest: Path, root: Path) -> tuple[int, list[str]]:
    """Dispatch legacy and acquisition schemas without silently coercing records."""
    from g3pp_benchmark.ingestion.grounding import load_verified_manifest
    try:
        with manifest.open(encoding="utf-8-sig", newline="") as stream:
            headers = next(csv.reader(stream), [])
        if "canonical_source_sha256" in headers:
            return len(load_verified_manifest(manifest, root)), []
        rows, errors = load_manifest(manifest)
        errors.extend(validate_manifest_files(rows, root))
        return len(rows), errors
    except (OSError, ValueError, KeyError) as exc:
        return 0, [str(exc)]


@app.command("validate-manifest")
def validate_manifest_command(
    manifest: Annotated[Path, typer.Option(help="Curator-maintained source_manifest.csv")],
    project_root: Annotated[
        Path,
        typer.Option(help="Root used to resolve relative paths in manifest rows."),
    ] = Path.cwd(),
) -> None:
    """Validate manifest schema, metadata values, URLs, and local file paths."""
    count, errors = manifest_readiness(manifest, project_root.resolve())
    result = {
        "manifest": str(manifest.resolve()),
        "valid_rows": count,
        "errors": errors,
        "status": "pass" if not errors else "fail",
    }
    typer.echo(json.dumps(result, indent=2))
    if errors:
        raise typer.Exit(code=1)


@app.command("dry-run")
def dry_run(
    config: Annotated[Path, typer.Option(help="Benchmark YAML configuration.")],
) -> None:
    """Report input readiness without writing files or changing source data."""
    try:
        settings, project_root = load_config(config)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc

    paths = settings.paths
    release_directory = f"Rel-{settings.release.removeprefix('Release ')}"
    tspec_files: list[Path] = []
    for series in settings.series:
        release_root = (
            paths.tspec_root
            if paths.tspec_root.name == release_directory
            else paths.tspec_root / release_directory
        )
        series_directory = release_root / f"{series}_series"
        if series_directory.is_dir():
            tspec_files.extend(
                path
                for path in series_directory.rglob("*")
                if path.is_file() and path.suffix.lower() in {".md", ".docx", ".pdf"}
            )
    canonical_pdfs = (
        [
            path
            for path in paths.canonical_root.rglob("*")
            if path.is_file() and path.suffix.lower() == ".pdf"
        ]
        if paths.canonical_root.is_dir()
        else []
    )
    input_status = {
        "tspec_root": {
            "path": str(paths.tspec_root),
            "exists": paths.tspec_root.is_dir(),
            "configured_release_series_file_count": len(tspec_files),
        },
        "canonical_root": {
            "path": str(paths.canonical_root),
            "exists": paths.canonical_root.is_dir(),
            "canonical_pdf_count": len(canonical_pdfs),
        },
        "manifest": {"path": str(paths.manifest), "exists": paths.manifest.is_file()},
    }
    manifest_rows = 0
    manifest_errors: list[str] = []
    if paths.manifest.is_file():
        manifest_rows, manifest_errors = manifest_readiness(paths.manifest, project_root)

    missing = [name for name, state in input_status.items() if not state["exists"]]
    if not tspec_files:
        missing.append("configured_tspec_release_series_files")
    if not canonical_pdfs:
        missing.append("canonical_pdfs")
    if manifest_rows == 0:
        missing.append("manifest_rows")
    result = {
        "project_version": __version__,
        "benchmark_name": settings.benchmark_name,
        "release": settings.release,
        "series": settings.series,
        "configured_question_target": settings.target_gold_questions,
        "pilot_question_target": settings.pilot.get("target_questions"),
        "input_status": input_status,
        "manifest_rows": manifest_rows,
        "manifest_errors": manifest_errors,
        "missing_prerequisites": missing,
        "ready_for_ingestion": not missing and not manifest_errors,
        "ready_for_gold": False,
        "gold_gate": "Source readiness is not alignment, claim validation, or human approval.",
        "dry_run": True,
        "writes_performed": [],
    }
    typer.echo(json.dumps(result, indent=2))


@app.command("register-sources")
def register_sources(
    config: Annotated[Path, typer.Option(help="Benchmark YAML configuration.")],
) -> None:
    """Inventory TSpec fragments and draft canonical-source requirements only."""
    try:
        settings, project_root = load_config(config)
        summary = build_source_registration(
            settings.paths.tspec_root,
            project_root,
            release=settings.release,
            series=settings.series[0],
        )
    except (OSError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(summary, indent=2))


@app.command("audit-grounding")
def audit_grounding(
    output: Annotated[Path, typer.Option(help="New output directory; never overwritten.")],
    project_root: Annotated[Path, typer.Option()] = Path.cwd(),
    provenance_diagnostic: Annotated[bool, typer.Option(
        "--provenance-diagnostic",
        help="Measure PDF provenance without clause eligibility; never gold.",
    )] = False,
    extractor: Annotated[str, typer.Option(
        help="docx-extractor-v1 or docx-extractor-v2.",
    )] = "docx-extractor-v2",
    math_matching: Annotated[bool, typer.Option(
        "--math-matching",
        help="Enable fail-closed equation matching for flat text.",
    )] = False,
) -> None:
    """Revalidate the frozen pilot and emit paragraph-level provenance for review."""
    from g3pp_benchmark.ingestion.grounding import rebuild_grounding
    try:
        summary = rebuild_grounding(
            project_root, output.resolve(), provenance_diagnostic=provenance_diagnostic,
            extractor=extractor, math_matching=math_matching,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(f"Grounding audit failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(summary, indent=2))
    if not summary["source_coverage_passed"] or summary["markdown_alignment_gate"] != "pass":
        raise typer.Exit(1)


@app.command("create-scope-policy")
def create_scope_policy(
    baseline: Annotated[Path, typer.Option(help="Historical full-pilot audit.")],
    exclusion_baseline: Annotated[Path, typer.Option(help="Historical failing-fragment audit.")],
    output: Annotated[Path, typer.Option(help="New versioned policy JSON; never overwritten.")],
    project_root: Annotated[Path, typer.Option()] = Path.cwd(),
) -> None:
    """Pin a reduced-scope allowlist while retaining the original failed verdict."""
    from g3pp_benchmark.scope import create_policy
    try:
        result = create_policy(project_root, baseline, exclusion_baseline, output)
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(f"Scope policy failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps({
        "policy": str(output.resolve()), "included_components": len(result["included_components"]),
        "excluded_fragment": result["excluded_fragment"], "pilot_size": result["pilot_size"],
        "minimum_human_reviewers": result["minimum_human_reviewers"],
    }, indent=2))


@app.command("audit-reduced-scope")
def audit_reduced_scope(
    policy: Annotated[Path, typer.Option(help="Versioned reduced-scope policy.")],
    output: Annotated[Path, typer.Option(help="New audit directory.")],
    project_root: Annotated[Path, typer.Option()] = Path.cwd(),
) -> None:
    """Reaudit included fragments and independently verify every accepted span."""
    from g3pp_benchmark.reduced import run_audit
    try:
        result = run_audit(project_root, policy, output)
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(f"Reduced audit failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps({
        "output": str(output.resolve()), "passed": result["passed"],
        "included_fragments": len(result["included_fragments"]),
        "original_markdown_gate": result["original_markdown_gate"],
        "reduced_markdown_gate": result["reduced_markdown_gate"],
    }, indent=2))


@app.command("build-scoped-pilot")
def build_scoped_pilot(
    policy: Annotated[Path, typer.Option()],
    audit: Annotated[Path, typer.Option(help="Fresh, independently validated reduced audit.")],
    output: Annotated[Path, typer.Option(help="New bundle directory.")],
) -> None:
    """Build a definition-only retrieval/KG index and five pending-review questions."""
    from g3pp_benchmark.scoped_pipeline import build_bundle
    try:
        result = build_bundle(policy, audit, output)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Scoped pilot failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@app.command("scoped-retrieve")
def scoped_retrieve(
    policy: Annotated[Path, typer.Option()],
    bundle: Annotated[Path, typer.Option()],
    query: Annotated[str, typer.Option()],
    graph: Annotated[bool, typer.Option(help="Return grounded definition KG edges.")] = False,
    limit: Annotated[int, typer.Option()] = 5,
) -> None:
    """Retrieve only hash-pinned, allowlisted evidence; preserve frozen page coordinates."""
    from g3pp_benchmark.scoped_pipeline import ScopedCorpus
    try:
        corpus = ScopedCorpus(policy, bundle)
        result = corpus.graph(query, limit) if graph else corpus.retrieve(query, limit)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Scoped retrieval rejected: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command("scoped-review-form")
def scoped_review_form(
    policy: Annotated[Path, typer.Option()],
    bundle: Annotated[Path, typer.Option()],
    output: Annotated[Path, typer.Option(help="New standalone HTML; existing files are protected.")],
) -> None:
    """Create an offline quick-review form without changing the frozen bundle."""
    from g3pp_benchmark.review_form import render_review_form
    from g3pp_benchmark.scoped_pipeline import ScopedCorpus
    try:
        rendered = render_review_form(ScopedCorpus(policy, bundle))
        with output.open("x", encoding="utf-8") as stream:
            stream.write(rendered)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Review form failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Created {output.resolve()}; all review decisions remain pending.")


@app.command("scoped-generate")
def scoped_generate(
    policy: Annotated[Path, typer.Option()],
    bundle: Annotated[Path, typer.Option()],
    output: Annotated[Path, typer.Option(help="New candidate JSON file.")],
    count: Annotated[int, typer.Option()] = 5,
    reviews: Annotated[Path | None, typer.Option(help="Human decisions required beyond five.")] = None,
) -> None:
    """Export deterministic candidates; scale only after both humans approve the pilot."""
    from g3pp_benchmark.scope import write_json
    from g3pp_benchmark.scoped_pipeline import ScopedCorpus
    try:
        corpus = ScopedCorpus(policy, bundle)
        questions = corpus.generate(count, reviews)
        write_json(output, {"policy_sha256": corpus.scope.sha256, "questions": questions,
                            "gold_ready": False})
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Scoped generation rejected: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Wrote {len(questions)} candidates; no automatic gold promotion.")


@app.command("scoped-check-review")
def scoped_check_review(
    policy: Annotated[Path, typer.Option()],
    bundle: Annotated[Path, typer.Option()],
    reviews: Annotated[Path, typer.Option()],
) -> None:
    """Validate real human decisions without generating or scoring additional questions."""
    from g3pp_benchmark.scoped_pipeline import ScopedCorpus
    try:
        result = ScopedCorpus(policy, bundle).require_reviews(reviews)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Review gate rejected: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@app.command("scoped-score")
def scoped_score(
    policy: Annotated[Path, typer.Option()],
    bundle: Annotated[Path, typer.Option()],
    reviews: Annotated[Path, typer.Option()],
    predictions: Annotated[Path, typer.Option(help="JSON list of question_id, answer, evidence_id.")],
    output: Annotated[Path, typer.Option(help="New scoring report.")],
) -> None:
    """Score only the five human-approved questions and their bound evidence."""
    from g3pp_benchmark.scope import read_json, write_json
    from g3pp_benchmark.scoped_pipeline import ScopedCorpus
    try:
        result = ScopedCorpus(policy, bundle).score(read_json(predictions), reviews)
        write_json(output, result)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        typer.echo(f"Scoped scoring rejected: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


def main() -> None:
    """Run the CLI."""
    app()


if __name__ == "__main__":
    main()
