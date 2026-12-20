"""Classify in-clause unmapped paragraphs by the verified source-vs-PDF difference (diagnostic)."""
import collections
import difflib
import json
import sys
from pathlib import Path

import pandas as pd

from g3pp_benchmark.ingestion.grounding import normalize_with_offsets


def classify(t, n):
    sm = difflib.SequenceMatcher(None, t, n, autojunk=False)
    m = sm.find_longest_match(0, len(t), 0, len(n))
    if m.size < 12:
        return "no_anchor", ""
    lo = max(0, m.b - m.a - 10)
    window = n[lo:m.b - m.a + int(len(t) * 1.4) + 10]
    ops = difflib.SequenceMatcher(None, t, window, autojunk=False).get_opcodes()
    inner = [o for o in ops if o[0] != "equal" and o[1] > 0 and o[2] < len(t)]
    kinds = collections.Counter()
    if len(inner) > 8:
        return "diagram_or_table_text_reordered_or_many_differences", json.dumps({"differences": len(inner)})
    for tag, a1, a2, b1, b2 in inner:
        src, pdf = t[a1:a2], window[b1:b2]
        if tag == "insert" and set(pdf) <= {"-"}:
            kinds["hyphen_in_pdf_missing_from_docx"] += 1
        elif any("\ue000" <= c <= "\uf8ff" for c in pdf) and not src.strip():
            kinds["symbol_font_character_in_pdf_missing_from_docx"] += 1
        elif tag == "insert" and not pdf.strip():
            kinds["whitespace_only_difference"] += 1
        elif tag == "insert" and len(pdf) <= 80:
            kinds["equation_or_inline_object_in_pdf_missing_from_docx"] += 1
        else:
            kinds["other_layout_difference"] += 1
    if not inner:
        return "head_or_tail_only(boundary/page-split)", ""
    order = ["hyphen_in_pdf_missing_from_docx", "symbol_font_character_in_pdf_missing_from_docx",
             "equation_or_inline_object_in_pdf_missing_from_docx", "whitespace_only_difference",
             "other_layout_difference"]
    return next(k for k in order if k in kinds), json.dumps(kinds)


def main():
    audit = Path(sys.argv[1])
    spec = sys.argv[2]
    comp = sys.argv[3] if len(sys.argv) > 3 else None
    d = pd.read_parquet(audit / "paragraph_provenance.parquet", columns=[
        "specification_number", "source_filename", "source_paragraph_index", "source_text", "clause",
        "match_status", "heading_physical_pdf_page", "clause_end_physical_pdf_page", "source_style"])
    x = d[(d.specification_number == spec) & (d.match_status == "unmapped_within_clause")]
    if comp:
        x = x[x.source_filename.str.contains(comp)]
    pg = pd.read_parquet(audit / "page_text.parquet", columns=["specification_number", "source_filename", "physical_pdf_page", "page_text"])
    pg = pg[(pg.specification_number == spec) & (not comp or pg.source_filename.str.contains(comp))]
    norm = {r.physical_pdf_page: normalize_with_offsets(r.page_text)[0] for r in pg.itertuples()}
    nums = sorted(norm)
    out = collections.defaultdict(lambda: [0, 0, []])
    for r in x.itertuples():
        t = normalize_with_offsets(r.source_text)[0]
        lo = int(r.heading_physical_pdf_page) if r.heading_physical_pdf_page == r.heading_physical_pdf_page else nums[0]
        hi = int(r.clause_end_physical_pdf_page) if r.clause_end_physical_pdf_page == r.clause_end_physical_pdf_page else nums[-1]
        pages = [p for p in nums if lo <= p <= hi]
        hit = [p for p in nums if t in norm[p]]
        if hit and not [p for p in hit if lo <= p <= hi]:
            cat, detail = "exact_text_on_page_outside_verified_clause_bounds", ""
        elif hit:
            cat, detail = "exact_text_inside_bounds_but_boundary_or_collision_check", ""
        else:
            joined = " ".join(norm[p] for p in pages)
            cat, detail = classify(t, joined) if joined else ("no_pages_in_bounds", "")
            if cat.startswith("head_or_tail") and any(t in norm[a] + " " + norm[b] for a, b in zip(pages, pages[1:])):
                cat = "exact_text_spans_two_pages_unmatched"
        rec = out[cat]
        rec[0] += 1
        rec[1] += len(t)
        rec[2].append((len(t), r.source_paragraph_index, r.clause, t[:120], detail))
    result = []
    for cat, (count, chars, items) in sorted(out.items(), key=lambda kv: -kv[1][1]):
        items.sort(reverse=True)
        result.append({"cause": cat, "paragraphs": count, "characters": chars,
                       "examples": [{"paragraph": i[1], "clause": i[2], "characters": i[0], "text": i[3]} for i in items[:3]]})
    name = f"unmapped_causes_{spec}{'_' + comp if comp else ''}.json"
    Path('data/reports/provenance_diagnostic', name).write_text(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
