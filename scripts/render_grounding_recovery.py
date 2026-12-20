"""Render the measured pilot recovery comparison and evidence-backed limitations."""

import csv
import html
import json
from pathlib import Path


def read_csv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def table(rows, fields):
    return (
        "<table><thead><tr>" + "".join(f"<th>{html.escape(k)}</th>" for k in fields)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(f"<td>{html.escape(str(row.get(k, '')))}</td>" for k in fields)
                  + "</tr>" for row in rows)
        + "</tbody></table>"
    )


def main():
    root = Path("data/reports/grounding_recovery")
    comparison = read_csv(root / "coverage_comparison.csv")
    validation = json.loads((root / "validation_results.json").read_text())
    cover = json.loads((root / "cover_chain_traces.json").read_text())
    traces = json.loads((root / "baseline_traces.json").read_text())
    samples = json.loads((root / "new_clause_assignment_samples.json").read_text())
    display = [{
        **row, "before_coverage": f"{100*float(row['before_coverage']):.4f}%",
        "after_coverage": f"{100*float(row['after_coverage']):.4f}%",
    } for row in comparison]
    parts = [
        "<!doctype html><meta charset='utf-8'><title>Grounding recovery comparison</title>",
        "<style>body{font:15px system-ui;margin:2em;max-width:1500px}"
        "table{border-collapse:collapse;margin:1em 0;font-size:13px}"
        "td,th{padding:.4em;border:1px solid #aaa;text-align:left}"
        "pre{white-space:pre-wrap}summary{font-weight:bold;cursor:pointer}</style>",
        "<h1>Grounding recovery comparison - not gold</h1>",
        "<p>Baseline: grounding_occurrence_review. Candidate: grounding_recovery_review. "
        "Only the same three exact-version documents were processed. Other specifications, "
        "question generation and gold generation remain on hold.</p>",
        "<h2>Units, gates and invariants</h2>",
        "<p>Source gate: normalized characters of every nonempty DOCX body paragraph, "
        "including tables and front matter, per specification. Markdown gate: normalized "
        "characters of every visible block per fragment. A paragraph/block contributes "
        "its complete length only when fully accepted for review. Normalization and all "
        "denominators are unchanged. Deficit = max(0, ceil(95*N/100) - accepted characters). "
        "Source-component and aggregate Markdown-specification statistics are diagnostic "
        "breakdowns, not additional gates. No Markdown page number is used as PDF provenance.</p>",
        "<h2>Before and after</h2>",
        table(display, ["gate", "specification_number", "fragment", "eligible_normalized_characters",
                        "before_accepted_characters", "after_accepted_characters",
                        "before_coverage", "after_coverage", "before_deficit", "after_deficit"]),
        "<h2>Verified fixes</h2><ol>"
        "<li>Parse literal Annex A/H identifiers and number-only source-style headings. "
        "No title or clause is invented.</li>"
        "<li>Resolve repeated TOC/body headings using independently anchored neighboring "
        "headings in source order. Keep ambiguous headings unresolved.</li>"
        "<li>Support complete source paragraphs split over two adjacent physical PDF pages, "
        "using separate exact page-local evidence slices. Trim only recognized margin "
        "labels at their verified layout positions; never skip table/body content.</li></ol>",
        "<p>Real split-paragraph checks include TS 38.523-1 s12-s14 source paragraph 6364 "
        "(physical pages 6034/6035) and paragraph 25677 (6443/6444). Their full normalized "
        "source text reconstructs exactly from the two preserved slices.</p>",
        "<h2>Cover, TOC and front matter: distinct failure</h2>",
        "<p>All 1,463 cover Markdown blocks match their corresponding DOCX text. Their "
        "frozen source component occupies physical PDF pages 1-37; no component substitution "
        "was made. Cover/front-matter text has direct PDF support but no numbered clause. "
        "The Contents heading is source style TT, not a numbered clause.</p>",
        table([{"region_and_status": k, **v} for k, v in
               traces["38523-1-j00_cover.docx"]["counts"].items()],
              ["region_and_status", "records", "characters"]),
        "<p>Of 1,426 nonmatching TOC rows, 1,425 (121,489 source-normalized characters) "
        "match only in a diagnostic counterfactual that removes PDF dot leaders. That "
        "normalization is not approved and is not used for acceptance. Page references "
        "printed inside TOC rows are not physical PDF page provenance.</p>",
        "<p>The existing EvidenceRecord clause field is a required string: it permits "
        "an empty string syntactically but not null. The eligibility rule explicitly "
        "requires a verified, nonempty source clause. A verified unnumbered heading "
        "therefore cannot make a record eligible without changing the policy/schema. "
        "No such change was made, and the cover remains in the denominator.</p>",
        table(read_csv(root / "clause_eligibility_limits.csv"), [
            "specification_number", "eligible_normalized_characters",
            "characters_without_source_clause", "maximum_coverage_if_all_other_text_mapped",
        ]),
        "<h2>Table, source-extraction and boundary findings</h2>",
        "<ul><li>TS 38.104 paragraph 17549 contains a w:noBreakHyphen in DOCX: the baseline "
        "extractor produces A.65 while the PDF has A.6-5. Paragraph 29728 contains two "
        "Wingdings w:sym arrows omitted by the baseline extractor. TS 38.523-1 s12-s14 "
        "paragraph 33616 contains three omitted Office Math nodes. These are not "
        "whitespace variants. Repairing the extraction would change the frozen character "
        "denominator, so these records remain rejected in this comparison.</li>"
        "<li>Table first-hit prefix/suffix probes suggested reversed order, but direct "
        "inspection of s12-s14 paragraphs 6001, 10941 and 26599 showed repeated text and "
        "page-split rows, not proof permitting arbitrary table reordering. No reordering "
        "or skipping of adjacent columns was introduced.</li>"
        "<li>s12-s14 paragraph 23137 has an exact full-string occurrence on physical page "
        "6394, outside its baseline verified clause bounds (6387-6393). Partial text "
        "also occurs inside the clause. An out-of-clause repeat is not accepted as the "
        "intended occurrence merely to raise coverage.</li></ul>",
        "<h2>Baseline collisions</h2>",
        "<p>700 rejected source paragraphs account for 35,852 normalized characters: "
        "684 / 35,678 in TS 38.523-1 and 16 / 174 in TS 38.104. Representative conflicts "
        "include a long paragraph and its substring, table-cell identifiers appearing "
        "inside a note, repeated QPSK cells claiming one PDF span, and figure labels "
        "claiming prose. The collision rejection rule was not relaxed.</p>",
        "<h2>Independent validation and changes to previous acceptances</h2>",
        "<p>The only lost acceptance is the four-character step label 35a1, source "
        "paragraph 14646 in the s09-s103 component. Its old span on physical page 4932 "
        "(offsets 2685-2689) was inside the preceding EXCEPTION sentence, not the step-label "
        "occurrence. Recovery of that complete preceding sentence across pages supplied "
        "the missing context and correctly rejected the mislabeled occurrence. No "
        "retained accepted span, clause assignment or heading location changed.</p>",
        "<pre>" + html.escape(json.dumps(validation, indent=2)) + "</pre>",
        "<p>Every accepted source slice and Markdown slice was independently checked "
        "against persisted page text; multi-page source reconstruction, frozen hashes, "
        "unchanged denominators and component identity were checked. Deterministic "
        "stratified newly accepted clause samples were checked against the actual DOCX "
        "heading, its PDF slice and the next source heading boundary. These automated "
        "checks are not human gold approval.</p>",
        '<p><a href="previously_accepted_changes.jsonl">Every previously accepted change</a> | '
        '<a href="acceptance_transitions.csv">Acceptance transitions and characters</a> | '
        '<a href="new_clause_assignment_samples.json">Source/PDF clause-assignment samples</a></p>',
        table(samples, ["source_filename", "source_paragraph_index", "case", "clause",
                        "heading_source_text", "heading_physical_pdf_page",
                        "evidence_span_start", "evidence_span_end", "verified_against_docx_and_pdf"]),
        "<h2>Ranked rejected records and characters</h2>",
        "<p>Recorded reasons are retained verbatim. Markdown diagnostic reasons partition "
        "failures using exact source-text candidates; they do not assert an occurrence "
        "when it remains ambiguous. Ranks are by rejected characters within each gate "
        "group, not by record counts.</p>",
    ]
    for label in ("baseline", "after"):
        failures = read_csv(root / f"{label}_rejections.csv")
        metrics = read_csv(root / f"{label}_gate_metrics.csv")
        parts += [
            f"<details><summary>{label}: all gate units and deficits</summary>",
            table(metrics, list(metrics[0])), "</details>",
            f"<details><summary>{label}: per-specification and per-fragment rejection reasons</summary>",
            table([r for r in failures if r["gate"] in ("source", "markdown")], list(failures[0])),
            "</details>",
        ]
    parts += [
        "<h2>Reproduce</h2><pre>",
        "PYTHONPATH=src python scripts/report_grounding.py --audit data/interim/grounding_occurrence_review "
        "--output NEW_REPORT_DIRECTORY --label baseline\n"
        "PYTHONPATH=src python scripts/report_grounding.py --audit data/interim/grounding_recovery_review "
        "--output NEW_REPORT_DIRECTORY --label after\n"
        "PYTHONPATH=src python scripts/compare_grounding.py --baseline data/interim/grounding_occurrence_review "
        "--candidate data/interim/grounding_recovery_review --output NEW_REPORT_DIRECTORY",
        "</pre><p>All original audits, source documents and PDFs are retained unchanged. "
        "The 95% gates still apply; failed gates remain blockers.</p>",
    ]
    with (root / "recovery_report.html").open("x") as stream:
        stream.write("\n".join(parts))
    assert cover["all_1463_markdown_blocks_exactly_match_corresponding_docx_text"]
    print(root / "recovery_report.html")


if __name__ == "__main__":
    main()
