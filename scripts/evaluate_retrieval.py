#!/usr/bin/env python3
"""Score retrieval predictions against the released benchmark.

Predictions are JSONL, one object per question:
  {"item_id": "R19-38104-001",
   "retrieved": [{"specification_number": "38.104", "clause": "3.1"}, ...]}
Each retrieved entry is ranked best-first. Clause is the primary evidence
locator; entries may also carry "evidence_id" for exact passage matching.
Reported: clause-level and evidence-level Recall@k and MRR.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def clause_key(entry: dict) -> tuple[str, str]:
    return entry["specification_number"], entry["clause"]


def score(gold: set, ranked: list, ks: list[int]) -> dict:
    hit_ranks = [i + 1 for i, r in enumerate(ranked) if r in gold]
    out = {f"recall@{k}": len({r for r in ranked[:k] if r in gold}) / len(gold) for k in ks}
    out["mrr"] = 1 / hit_ranks[0] if hit_ranks else 0.0
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--predictions", required=True, type=Path)
    p.add_argument("--benchmark", type=Path, default=ROOT / "release/benchmark.jsonl")
    p.add_argument("--k", type=int, nargs="+", default=[1, 3, 5, 10])
    p.add_argument("--out", type=Path)
    args = p.parse_args()

    gold = {}
    for line in args.benchmark.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        gold[item["item_id"]] = item["citations"]
    preds = {}
    for line in args.predictions.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        preds[rec["item_id"]] = rec.get("retrieved", [])

    totals: dict[str, dict[str, float]] = {"clause": {}, "evidence": {}}
    for item_id, citations in gold.items():
        retrieved = preds.get(item_id, [])
        levels = {
            "clause": (
                {clause_key(c) for c in citations},
                [clause_key(r) for r in retrieved if "clause" in r],
            ),
            "evidence": (
                {c["evidence_id"] for c in citations},
                [r["evidence_id"] for r in retrieved if "evidence_id" in r],
            ),
        }
        for level, (g, ranked) in levels.items():
            for metric, value in score(g, ranked, args.k).items():
                totals[level][metric] = totals[level].get(metric, 0.0) + value

    n = len(gold)
    report = {
        "questions": n,
        "answered": sum(1 for i in gold if i in preds),
        **{level: {m: round(v / n, 4) for m, v in metrics.items()} for level, metrics in totals.items()},
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
