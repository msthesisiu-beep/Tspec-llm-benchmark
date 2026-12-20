"""Trace baseline failures to preserved component-local text, without accepting them."""

import json
import re
import sys
from pathlib import Path

import pandas as pd

from g3pp_benchmark.ingestion.grounding import LocatedPage, PageIndex, normalize_with_offsets


def cover_chains():
    root = Path("data/interim/grounding_occurrence_review")
    directory = Path("data/reports/grounding_recovery")
    traces = json.loads((directory / "baseline_traces.json").read_text())["38523-1-j00_cover.docx"]
    selected = {r["source_paragraph_index"]: r for r in traces["records"]}
    pages = pd.read_parquet(root / "page_text.parquet")
    cover_pages = pages[pages.source_filename == "38523-1-j00_cover.docx"]
    # Counterfactual diagnostic only: leaders are NOT an approved normalization.
    without_leaders = [
        normalize_with_offsets(re.sub(r"\.{2,}", " ", text))[0]
        for text in cover_pages.page_text
    ]
    leader_only_records = leader_only_characters = 0
    for row in traces["records"]:
        if row["region"] == "table_of_contents" and row["exact_match_status"] == "unmapped":
            needle = normalize_with_offsets(row["source_text"])[0]
            if any(needle in text for text in without_leaders):
                leader_only_records += 1
                leader_only_characters += row["characters"]
    chains = []
    examples = {1, 3, 9, 18, 25, 26, 27, 100, 1463}
    with (root / "markdown_pdf_alignment.jsonl").open() as stream:
        for line in stream:
            block = json.loads(line)
            if block["source_filename"] != "38523-1-j00_cover.docx":
                continue
            number = block["markdown_block_index"]
            source = selected[number]
            assert normalize_with_offsets(block["markdown_text"])[0] == normalize_with_offsets(source["source_text"])[0]
            if number not in examples:
                continue
            for occurrence in source["exact_occurrences"]:
                assert 1 <= occurrence["physical_pdf_page"] <= 37
            chains.append({
                "markdown_path": block["markdown_path"], "markdown_sha256": block["markdown_sha256"],
                "markdown_block_index": number, "markdown_text": block["markdown_text"],
                "canonical_source_path": block["canonical_source_path"],
                "source_sha256": block["source_sha256"],
                "canonical_pdf_path": block["canonical_pdf_path"],
                "canonical_pdf_sha256": block["canonical_pdf_sha256"],
                "source_trace": source, "wrong_component_mapping": False,
                "eligible": True, "accepted": False,
            })
    result = {
        "all_1463_markdown_blocks_exactly_match_corresponding_docx_text": True,
        "component_physical_pages": [1, 37],
        "clause_schema": "required string; empty string is syntactically allowed, null is not",
        "eligibility": "requires verified nonempty source clause; unnumbered headings alone cannot pass",
        "counterfactual_leader_removal_not_used_for_acceptance": {
            "records": leader_only_records, "normalized_source_characters": leader_only_characters,
        },
        "representative_chains": chains,
    }
    with (directory / "cover_chain_traces.json").open("x") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False)
    print(json.dumps({k: v for k, v in result.items() if k != "representative_chains"}, indent=2))


def main():
    root = Path("data/interim/grounding_occurrence_review")
    output = Path("data/reports/grounding_recovery/baseline_traces.json")
    records = pd.read_parquet(root / "paragraph_provenance.parquet")
    pages = pd.read_parquet(root / "page_text.parquet")
    traces = {}
    for name in ("38523-1-j00_cover.docx", "38104-j00.docx",
                 "38523-1-j00_s12-s14.docx", "38799-j00.docx"):
        source = records[records.source_filename == name].copy()
        source["characters"] = source.source_text.map(lambda t: len(normalize_with_offsets(t)[0]))
        component = pages[pages.source_filename == name]
        located = [
            LocatedPage(int(r.physical_pdf_page), r.printed_page, r.page_text,
                        *normalize_with_offsets(r.page_text))
            for r in component.itertuples()
        ]
        index = PageIndex(located)
        selected = source[
            (~source.accepted_for_review) & (source.rejection_reason == "unmapped_within_clause")
        ].sort_values("characters", ascending=False).head(12)
        if "_cover" in name:
            selected = source
        results = []
        stats = {}
        for row in selected.to_dict("records"):
            text = row["source_text"]
            status, matches = index.locate(text)
            region = (
                "table_of_contents" if row["source_style"].lower().startswith("toc") else
                "contents_heading" if text == "Contents" else
                "cover" if row["source_paragraph_index"] <= 9 and "_cover" in name else
                "front_matter" if "_cover" in name else "body"
            )
            key = region + ":" + status
            stat = stats.setdefault(key, {"records": 0, "characters": 0})
            stat["records"] += 1
            stat["characters"] += row["characters"]
            # Prefix/suffix hits are diagnostic only, never evidence for the full paragraph.
            normalized = normalize_with_offsets(text)[0]
            words = normalized.split()
            probes = [normalized] if len(words) < 12 else [
                " ".join(words[:8]), " ".join(words[len(words)//2:len(words)//2+8]),
                " ".join(words[-8:]),
            ]
            hits = []
            for probe in probes:
                for page in located:
                    start = page.normalized.find(probe)
                    if start >= 0:
                        a, b = page.starts[start], page.ends[start+len(probe)-1]
                        hits.append(dict(
                            probe=probe, physical_pdf_page=page.number,
                            start_offset_page=int(a), end_offset_page=int(b),
                            page_text_excerpt=page.text[max(0,a-50):min(len(page.text),b+80)],
                        ))
                        if len(hits) >= 8:
                            break
            results.append(dict(
                source_paragraph_index=row["source_paragraph_index"],
                source_style=row["source_style"], paragraph_kind=row["paragraph_kind"],
                source_text=text, characters=row["characters"], region=region,
                clause=row["clause"], section_name=row["section_name"],
                heading_physical_pdf_page=row["heading_physical_pdf_page"],
                clause_end_physical_pdf_page=row["clause_end_physical_pdf_page"],
                exact_match_status=status, exact_occurrences=matches,
                diagnostic_partial_hits=hits,
            ))
        traces[name] = {
            "component_pdf_pages": [int(component.physical_pdf_page.min()),
                                    int(component.physical_pdf_page.max())],
            "counts": stats, "records": results,
        }
        print(name, json.dumps(stats))
        if "_cover" not in name:
            for row in results[:5]:
                print(row["source_paragraph_index"], row["characters"], row["clause"],
                      row["exact_match_status"],
                      [h["physical_pdf_page"] for h in row["diagnostic_partial_hits"]])
    collisions = records[records.rejection_reason == "source_span_collision"].copy()
    collisions["characters"] = collisions.source_text.map(lambda t: len(normalize_with_offsets(t)[0]))
    traces["collisions"] = {
        "counts": collisions.groupby("specification_number").characters.agg(["size", "sum"]).to_dict("index"),
        "samples": [],
    }
    for name, group in collisions.groupby("source_filename"):
        for row in group.sort_values("characters", ascending=False).head(1).to_dict("records"):
            partners = group[
                (group.physical_pdf_page == row["physical_pdf_page"])
                & (group.start_offset_page < row["end_offset_page"])
                & (group.end_offset_page > row["start_offset_page"])
            ]
            traces["collisions"]["samples"].append(partners[[
                "source_filename", "source_paragraph_index", "source_text", "paragraph_kind",
                "clause", "physical_pdf_page", "start_offset_page", "end_offset_page",
                "characters",
            ]].to_dict("records"))
    with output.open("x") as stream:
        json.dump(traces, stream, indent=2, ensure_ascii=False)
    print(output)


if __name__ == "__main__":
    if sys.argv[1:] == ["--cover-chains-only"]:
        cover_chains()
    else:
        main()
