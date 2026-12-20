"""Extend the 500-additional task without changing the generator pinned by v3.

The adapter injects plans and additional provenance only into this isolated
process, restores both callbacks on exit, and never edits historical modules.
"""

import argparse
import json
import re
from pathlib import Path

from g3pp_benchmark import review500 as engine
from g3pp_benchmark.review100 import safe_record
from g3pp_benchmark.review100_curation import SOURCES
from g3pp_benchmark.review500_curation import plans as original_plans
from g3pp_benchmark.review500_expansion_curation import ENTRIES
from g3pp_benchmark.scope import Scope, read_json, read_rows
from g3pp_benchmark.utils.hashing import sha256_file


def expanded_plans(root):
    wanted = {(SOURCES[s], p) for s, ps, *_ in ENTRIES
              for p in (ps if isinstance(ps, tuple) else (ps,))}
    records = {
        (r["source_filename"], r["source_paragraph_index"]): r
        for r in read_rows(root / "data/interim/reduced_scope_v1/evidence_passages.jsonl")
        if (r["source_filename"], r["source_paragraph_index"]) in wanted
    }
    drafts = original_plans()
    for source, paragraphs, question, kind, answer in ENTRIES:
        paragraphs = paragraphs if isinstance(paragraphs, tuple) else (paragraphs,)
        selected = [records[(SOURCES[source], p)] for p in paragraphs]
        facts = (
            [{"text": answer, "paragraphs": [(source, p) for p in paragraphs]}]
            if answer else [
                {"text": record["source_text"].strip(), "paragraphs": [(source, p)]}
                for p, record in zip(paragraphs, selected)
            ]
        )
        drafts.append({
            "source": source, "question_type": kind, "question": question,
            "facts": facts,
            "context": [], "table": None,
        })
    return drafts


def build(root):
    root = root.resolve(strict=True)
    old_plans, old_context = engine.plans, engine.input_context

    def bound_context(path):
        scope, provenance = old_context(path)
        for source in (Path(__file__), Path(__file__).with_name("review500_expansion_curation.py")):
            provenance["input_paths_sha256"][str(source.resolve())] = sha256_file(source)
        return scope, provenance

    try:
        engine.plans = lambda: expanded_plans(root)
        engine.input_context = bound_context
        pack = engine.build(root)
        summary = read_json(pack / "validation_summary.json")
        count = summary["item_count"]
        summary["limitations"][0] = (
            f"{count} source-grounded Pending drafts were generated from explicitly curated plans; "
            f"the requested 500-item shortfall is {max(0, 500 - count)}. "
            "The specification/type targets were adjusted to available inspected evidence, "
            "not filled with repeated table-cell templates. Semantic acceptance remains unverified."
        )
        (pack / "validation_summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        engine.regenerate(pack)
        engine.validate(pack)
        return pack
    finally:
        engine.plans, engine.input_context = old_plans, old_context


def inspect(root, source, start, stop, limit):
    policy = Scope(root / "config/rel19-reduced-scope-v1.json")
    held = list(read_rows(root / "data/reports/human_review_100_v2/draft_items.jsonl"))
    exclude = engine.Exclusions(held)
    existing = list(read_rows(root / "data/reports/human_review_500_v3/draft_items.jsonl"))
    used = {(e["source_filename"], e["source_paragraph_index"])
            for item in existing for e in item["evidence"]}
    used.update((SOURCES[s], p) for s, ps, *_ in ENTRIES
                for p in (ps if isinstance(ps, tuple) else (ps,)))
    seen, count = set(), 0
    for row in read_rows(root / "data/interim/reduced_scope_v1/evidence_passages.jsonl"):
        p = row["source_paragraph_index"]
        if (row["source_filename"] != SOURCES[source] or not start <= p <= stop
                or row["paragraph_kind"] != "paragraph"
                or (row["source_filename"], p) in used):
            continue
        try:
            safe_record(row, policy)
        except ValueError:
            continue
        if exclude.reasons(row):
            continue
        text = row["source_text"]
        normalized = engine.normalized(text)
        if (normalized in seen or not 85 <= len(text) <= 1500
                or not re.match(r"(The |If |When |For |A |An |In |Upon |Each |Only |Except )", text)
                or text.endswith(":") or re.search(r"\btest\b|\btests\b|\bTable\b", text)):
            continue
        print(f"{p} | {row['clause']} | {text}")
        seen.add(normalized)
        count += 1
        if count >= limit:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("build")
    create.add_argument("--root", type=Path, default=Path.cwd())
    scan = sub.add_parser("inspect")
    scan.add_argument("source", choices=SOURCES)
    scan.add_argument("--root", type=Path, default=Path.cwd())
    scan.add_argument("--start", type=int, default=0)
    scan.add_argument("--stop", type=int, default=10**9)
    scan.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.root))
    else:
        inspect(args.root, args.source, args.start, args.stop, args.limit)


if __name__ == "__main__":
    main()
