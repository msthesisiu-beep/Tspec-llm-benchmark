#!/usr/bin/env python3
"""Build a local evidence-review packet for reworded benchmark answers.

Outputs (default data/review/rewrite/): review_packet.html (original vs reworded
text beside the cited evidence, high-risk items first) and decisions.csv (fill
the `decision` column with approve, hold or reject). The packet contains
specification text; keep it local.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PRIORITY = [
    "human_review_500_v6-R19-273",
    "human_review_500_v6-R19-478",
]


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def longest_run(text: str, source: str) -> int:
    a, s = tokens(text), tokens(source)
    positions: dict[str, list[int]] = {}
    for j, w in enumerate(s):
        positions.setdefault(w, []).append(j)
    best = 0
    for i, w in enumerate(a):
        for j in positions.get(w, []):
            k = 0
            while i + k < len(a) and j + k < len(s) and a[i + k] == s[j + k]:
                k += 1
            best = max(best, k)
    return best


def esc(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--approved", default=str(ROOT / "data/reports/approved_600_results.json"))
    p.add_argument("--rewrites", default=str(ROOT / "data/review/rewrite/rewrites_v2.jsonl"))
    p.add_argument("--priority-ids", nargs="*", default=[],
                   help="extra item IDs to review first")
    p.add_argument("--copy-threshold", type=int, default=14)
    p.add_argument("--out", default=str(ROOT / "data/review/rewrite"))
    args = p.parse_args()

    items = {i["item_id"]: i for i in json.loads(Path(args.approved).read_text(encoding="utf-8"))["items"]}
    rewrites = {}
    for line in Path(args.rewrites).read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        rewrites[rec["item_id"]] = rec

    rows = []
    for item_id, rw in rewrites.items():
        item = items[item_id]
        evidence = " ".join(e["source_text"] for e in item["evidence"])
        copied = max(
            [longest_run(rw["reference_answer"], evidence)]
            + [longest_run(f["text"], evidence) for f in rw["required_answer_facts"]]
        )
        reasons = []
        if item_id in DEFAULT_PRIORITY or item_id in args.priority_ids:
            reasons.append("flagged")
        if copied >= args.copy_threshold:
            reasons.append(f"copied run {copied}")
        rows.append((item_id, item, rw, reasons, copied))
    rows.sort(key=lambda r: (not r[3], r[0]))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "decisions.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["item_id", "priority", "decision", "note"])
        for item_id, _, _, reasons, _ in rows:
            w.writerow([item_id, "high" if reasons else "normal", "", ""])

    parts = ["<meta charset='utf-8'><title>Rewrite review</title><style>"
             "body{font-family:sans-serif;max-width:1300px;margin:auto}"
             "section{border:1px solid #888;margin:1em 0;padding:.6em}"
             ".c{display:grid;grid-template-columns:1fr 1fr 1fr;gap:1em}"
             ".h{background:#fde8e8}.b{font-size:.9em}h4{margin:.2em 0}</style>"
             f"<h1>Reworded answers: {len(rows)} items</h1>"
             f"<p>High-risk first ({sum(bool(r[3]) for r in rows)}). Record decisions in decisions.csv.</p>"]
    for n, (item_id, item, rw, reasons, _) in enumerate(rows, 1):
        facts = "".join(
            f"<p><b>{esc(o['fact_id'])}</b> old: {esc(o['text'])}<br><b>new:</b> {esc(rw_f['text'])}"
            f"<br><i>support: {esc(json.dumps(o['support_groups']))}</i></p>"
            for o, rw_f in zip(item["required_answer_facts"], rw["required_answer_facts"])
        )
        ev = "".join(
            f"<p><b>{esc(e['evidence_id'])}</b> clause {esc(e['clause'])} "
            f"{esc(e['section_name'])}"
            f"{' [table cell]' if e['source_table_cell'] not in (None, 'None') else ''}"
            f"<br>{esc(e['source_text'])}</p>"
            for e in item["evidence"]
        )
        cls = " class='h'" if reasons else ""
        parts.append(
            f"<section{cls}><h3>{n}. {esc(item_id)} ({esc(item['question_type'])}) "
            f"{esc('; '.join(reasons))}</h3><p><b>Q:</b> {esc(item['question'])}</p>"
            f"<div class='c'><div class='b'><h4>Original answer</h4>{esc(item['reference_answer'])}</div>"
            f"<div class='b'><h4>Reworded answer</h4>{esc(rw['reference_answer'])}<h4>Facts</h4>{facts}</div>"
            f"<div class='b'><h4>Cited evidence ({len(item['evidence'])})</h4>{ev}</div></div></section>"
        )
    (out / "review_packet.html").write_text("".join(parts), encoding="utf-8")
    print(f"{len(rows)} items, {sum(bool(r[3]) for r in rows)} high-risk -> {out}")


if __name__ == "__main__":
    main()
