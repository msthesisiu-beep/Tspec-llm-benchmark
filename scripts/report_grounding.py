"""Reproduce gate accounting without changing an immutable grounding audit."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from g3pp_benchmark.ingestion.grounding import normalize_with_offsets


def normalized_length(text):
    return len(normalize_with_offsets(text)[0])


def write_csv(path, records):
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def report(audit: Path, output: Path, label: str):
    summary = json.loads((audit / "summary.json").read_text())
    records = pd.read_parquet(audit / "paragraph_provenance.parquet")
    records["normalized_characters"] = records.source_text.map(normalized_length)
    counts = defaultdict(lambda: [0, 0, 0, 0])
    failures = defaultdict(lambda: [0, 0])
    source_index = defaultdict(lambda: defaultdict(set))

    def tally(gate, spec, fragment, accepted, characters, reason, diagnosis):
        key = (gate, spec, fragment)
        totals = counts[key]
        totals[0] += 1
        totals[1] += characters
        totals[2] += int(accepted)
        totals[3] += characters if accepted else 0
        if not accepted:
            count = failures[(*key, reason, diagnosis)]
            count[0] += 1
            count[1] += characters

    for row in records.to_dict("records"):
        text = normalize_with_offsets(row["source_text"])[0]
        source_index[row["source_filename"]][text].add(
            "accepted" if row["accepted_for_review"] else row["rejection_reason"]
        )
        for gate, fragment in (("source", ""), ("source_component", row["source_filename"])):
            tally(gate, row["specification_number"], fragment, row["accepted_for_review"],
                  row["normalized_characters"], row["rejection_reason"], row["rejection_reason"])
    with (audit / "markdown_pdf_alignment.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            text = normalize_with_offsets(row["markdown_text"])[0]
            reasons = source_index[row["source_filename"]].get(text, set())
            diagnosis = (
                "no_exact_docx_paragraph" if not reasons else
                "source_" + next(iter(reasons)) if len(reasons) == 1 and "accepted" not in reasons
                else "markdown_occurrence_ambiguous_or_reused"
            )
            for gate, fragment in (("markdown", Path(row["markdown_path"]).name), ("markdown_spec", "")):
                tally(gate, row["specification_number"], fragment, row["accepted_for_review"],
                      len(text), row["rejection_reason"], diagnosis)
    metrics = []
    for (gate, spec, fragment), (n, chars, accepted, accepted_chars) in sorted(counts.items()):
        metrics.append(dict(
            gate=gate, specification_number=spec, fragment=fragment, eligible_records=n,
            eligible_normalized_characters=chars, accepted_records=accepted,
            accepted_normalized_characters=accepted_chars, rejected_records=n-accepted,
            rejected_normalized_characters=chars-accepted_chars,
            coverage=accepted_chars/chars if chars else 0,
            character_deficit_to_95=max(0, (95*chars+99)//100-accepted_chars),
        ))
    for row in summary["documents"]:
        measured = counts["source", row["specification_number"], ""]
        assert measured[1] == row["eligible_characters"]
        assert measured[3] == row["accepted_characters"]
    for row in summary["markdown_fragments"]:
        measured = counts["markdown", row["specification_number"], row["markdown_filename"]]
        assert measured[1] == row["eligible_characters"]
        assert measured[3] == row["accepted_characters"]
    ranked = []
    ranks = defaultdict(int)
    for key, (n, chars) in sorted(failures.items(), key=lambda item: (item[0][:3], -item[1][1])):
        gate, spec, fragment, reason, diagnosis = key
        ranks[key[:3]] += 1
        ranked.append(dict(
            gate=gate, specification_number=spec, fragment=fragment,
            rank_by_rejected_characters=ranks[key[:3]], rejection_reason=reason,
            diagnostic_reason=diagnosis, rejected_records=n,
            rejected_normalized_characters=chars, gate_denominator_characters=counts[key[:3]][1],
        ))
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / f"{label}_gate_metrics.csv", metrics)
    write_csv(output / f"{label}_rejections.csv", ranked)
    print(json.dumps({"label": label, "gate_groups": len(metrics), "rejection_groups": len(ranked)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    report(args.audit, args.output, args.label)
