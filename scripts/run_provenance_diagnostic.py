"""Measure PDF provenance separately from technical QA eligibility (diagnostic, not gold).

Usage: run_provenance_diagnostic.py <output_dir> [baseline_audit_dir]
The original 95% gate verdicts are copied from the baseline summary unchanged.
"""
import html
import json
import sys
from pathlib import Path

import pandas as pd

from g3pp_benchmark.ingestion.grounding import normalize_with_offsets, rebuild_grounding


def main():
    root = Path.cwd()
    output = Path(sys.argv[1])
    baseline = Path(sys.argv[2] if len(sys.argv) > 2 else "data/interim/grounding_recovery_review")
    if not (output / "summary.json").exists():
        rebuild_grounding(root, output, provenance_diagnostic=True)
    original = json.loads((baseline / "summary.json").read_text())
    para = pd.read_parquet(
        output / "paragraph_provenance.parquet",
        columns=["specification_number", "source_filename", "source_style", "source_text", "clause",
                 "pdf_provenance_verified", "technical_qa_eligible", "match_status",
                 "normalization_method", "source_paragraph_index"],
    )
    para["chars"] = para.source_text.map(lambda t: len(normalize_with_offsets(t)[0]))
    para["toc"] = para.source_style.fillna("").str.lower().str.startswith("toc")
    para["leader"] = para.normalization_method.eq("toc_row_dot_leader_between_entry_and_page_reference")
    para["has_clause"] = para.clause.fillna("") != ""
    prior = pd.read_parquet(
        baseline / "paragraph_provenance.parquet",
        columns=["source_filename", "source_paragraph_index", "accepted_for_review",
                 "physical_pdf_page", "start_offset_page", "end_offset_page", "clause"],
    )
    new = pd.read_parquet(
        output / "paragraph_provenance.parquet",
        columns=["source_filename", "source_paragraph_index", "pdf_provenance_verified",
                 "physical_pdf_page", "start_offset_page", "end_offset_page", "clause"],
    )
    joined = prior[prior.accepted_for_review].merge(
        new, on=["source_filename", "source_paragraph_index"], suffixes=("_old", "_new"))
    cols = ["physical_pdf_page", "start_offset_page", "end_offset_page"]
    changed = int((~(
        joined.pdf_provenance_verified & (joined.clause_old == joined.clause_new)
        & (joined[[c + "_old" for c in cols]].to_numpy() == joined[[c + "_new" for c in cols]].to_numpy()).all(axis=1)
    )).sum())
    lost = int(len(prior[prior.accepted_for_review]) - len(joined[joined.pdf_provenance_verified]))

    def agg(frame):
        return {
            "paragraphs": len(frame), "characters": int(frame.chars.sum()),
            "pdf_provenance_paragraphs": int(frame.pdf_provenance_verified.sum()),
            "pdf_provenance_characters": int(frame.chars[frame.pdf_provenance_verified].sum()),
            "technical_qa_eligible_paragraphs": int(frame.technical_qa_eligible.sum()),
            "technical_qa_eligible_characters": int(frame.chars[frame.technical_qa_eligible].sum()),
            "provenance_without_clause_paragraphs": int((frame.pdf_provenance_verified & ~frame.has_clause).sum()),
            "provenance_without_clause_characters": int(frame.chars[frame.pdf_provenance_verified & ~frame.has_clause].sum()),
            "provenance_toc_paragraphs": int((frame.pdf_provenance_verified & frame.toc).sum()),
            "provenance_toc_characters": int(frame.chars[frame.pdf_provenance_verified & frame.toc].sum()),
            "leader_rule_paragraphs": int(frame.leader.sum()),
            "leader_rule_characters": int(frame.chars[frame.leader].sum()),
        }

    per_spec = {s: agg(f) for s, f in para.groupby("specification_number")}
    for value in per_spec.values():
        value["provenance_coverage"] = value["pdf_provenance_characters"] / value["characters"]
    cover = para[para.source_filename.str.contains("cover")]
    cover_result = agg(cover)
    prior_cover = prior[prior.source_filename.str.contains("cover")].accepted_for_review.sum()

    blocks = pd.read_json(output / "markdown_pdf_alignment.jsonl", lines=True)
    blocks["markdown_filename"] = blocks.markdown_path.map(lambda p: Path(p).name)
    blocks["chars"] = blocks.markdown_text.map(lambda t: len(normalize_with_offsets(t)[0]))
    fragments = []
    for (spec, name), f in blocks.groupby(["specification_number", "markdown_filename"], sort=False):
        total = int(f.chars.sum())
        prov = int(f.chars[f.pdf_provenance_verified.fillna(False).astype(bool)].sum())
        qa = f.technical_qa_eligible.fillna(False).astype(bool)
        fragments.append({
            "specification_number": spec, "markdown_filename": name, "blocks": len(f),
            "characters": total,
            "pdf_provenance_blocks": int(f.pdf_provenance_verified.fillna(False).astype(bool).sum()),
            "pdf_provenance_characters": prov, "pdf_provenance_coverage": prov / total,
            "technical_qa_eligible_blocks": int(qa.sum()),
            "technical_qa_eligible_characters": int(f.chars[qa].sum()),
        })
    result = {
        "diagnostic_only": True, "not_gold": True, "output_directory": str(output),
        "definitions": {
            "pdf_provenance": "unique exact (whitespace/ligature/source-supported soft-hyphen) occurrence "
                              "inside verified heading bounds; clause not required; no source-span collision",
            "technical_qa_eligible": "pdf_provenance AND nonempty verified source clause AND not TOC-style",
            "toc_dot_leader_rule": "TOC-style source rows before the first verified heading, inside the verified "
                                   "PDF region between the unique 'Contents' title and the first verified heading. "
                                   "Entry and trailing page reference are matched literally; only a run of 5+ dots "
                                   "between them is tolerated; ambiguous matches are rejected; raw PDF text, "
                                   "physical pages and offsets are preserved.",
        },
        "original_gate_verdicts_unchanged": {
            "source_coverage_passed": original["source_coverage_passed"],
            "markdown_alignment_gate": original["markdown_alignment_gate"],
            "gold_ready": original["gold_ready"],
            "source": {d["specification_number"]: d["source_character_coverage"] for d in original["documents"]},
        },
        "per_specification": per_spec,
        "per_markdown_fragment": fragments,
        "ts_38_523_1_cover": {
            **cover_result, "baseline_accepted_paragraphs": int(prior_cover),
            "characters_recovered_by_toc_dot_leader_rule": cover_result["leader_rule_characters"],
        },
        "regression_vs_baseline": {
            "previously_accepted_records": int(prior.accepted_for_review.sum()),
            "previously_accepted_now_changed_or_lost": changed, "lost": lost,
        },
    }
    (output / "provenance_diagnostic.json").write_text(json.dumps(result, indent=2) + "\n")
    pd.DataFrame(fragments).to_csv(output / "provenance_by_fragment.csv", index=False)
    pd.DataFrame.from_dict(per_spec, orient="index").to_csv(output / "provenance_by_specification.csv")
    def rows(items):
        return "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in item.values()) + "</tr>"
            for item in items
        )

    def head(items):
        return "<tr>" + "".join(f"<th>{k}</th>" for k in items[0]) + "</tr>"
    spec_rows = [{"specification": k, **v} for k, v in per_spec.items()]
    (output / "provenance_diagnostic_report.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>PDF provenance vs technical QA eligibility</title>"
        "<style>body{font:14px system-ui;margin:2em}table{border-collapse:collapse}td,th{border:1px solid #aaa;padding:.3em}</style>"
        "<h1>PDF provenance vs technical QA eligibility - diagnostic, not gold</h1>"
        "<p>Original gate verdicts are unchanged (source gate failed, Markdown gate failed, gold_ready false).</p>"
        f"<pre>{html.escape(json.dumps(result['definitions'], indent=2))}</pre>"
        f"<h2>Per specification</h2><table>{head(spec_rows)}{rows(spec_rows)}</table>"
        f"<h2>Per Markdown fragment</h2><table>{head(fragments)}{rows(fragments)}</table>"
        f"<h2>TS 38.523-1 cover</h2><pre>{html.escape(json.dumps(result['ts_38_523_1_cover'], indent=2))}</pre>"
        f"<h2>Regression vs baseline</h2><pre>{html.escape(json.dumps(result['regression_vs_baseline'], indent=2))}</pre>",
        encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("per_specification", "ts_38_523_1_cover", "regression_vs_baseline")}, indent=2))


if __name__ == "__main__":
    main()
