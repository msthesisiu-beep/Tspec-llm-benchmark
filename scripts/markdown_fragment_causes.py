"""Attribute unaccepted Markdown characters in one fragment to source-paragraph statuses (diagnostic)."""
import json
import sys
from pathlib import Path
import pandas as pd
from g3pp_benchmark.ingestion.grounding import normalize_with_offsets

audit, fragment = Path(sys.argv[1]), sys.argv[2]
blocks = []
with (audit / "markdown_pdf_alignment.jsonl").open() as stream:
    for line in stream:
        if fragment in line:
            row = json.loads(line)
            if Path(row["markdown_path"]).name.startswith("38523-1-j00_" + fragment):
                blocks.append({k: row[k] for k in ("markdown_block_index", "markdown_text", "accepted_for_review", "source_filename")})
df = pd.DataFrame(blocks)
src = pd.read_parquet(audit / "paragraph_provenance.parquet", columns=[
    "source_filename", "source_paragraph_index", "source_text", "match_status", "candidate_occurrences", "clause"])
src = src[src.source_filename == df.source_filename.iloc[0]]
src["key"] = src.source_text.map(lambda t: normalize_with_offsets(t)[0])
by_key = src.groupby("key").agg(statuses=("match_status", lambda s: sorted(set(s))), n=("key", "size"))
df["key"] = df.markdown_text.map(lambda t: normalize_with_offsets(t)[0])
df["chars"] = df.key.str.len()
total = int(df.chars.sum())
accepted = int(df.chars[df.accepted_for_review].sum())
rej = df[~df.accepted_for_review].copy()
def cause(row):
    if row.key not in by_key.index:
        return "markdown_block_has_no_identical_source_paragraph"
    st = by_key.loc[row.key].statuses
    return "source:" + "+".join(st)
rej["cause"] = rej.apply(cause, axis=1)
summary = rej.groupby("cause").agg(blocks=("chars", "size"), characters=("chars", "sum")).sort_values("characters", ascending=False)
need = -(-95 * total // 100)
print(json.dumps({"fragment": fragment, "total": total, "accepted": accepted, "coverage": accepted / total,
                  "deficit_to_95": max(0, need - accepted)}))
print(summary.to_string())
Path("data/reports/provenance_diagnostic", f"markdown_causes_{fragment}.csv").write_text(summary.to_csv())
