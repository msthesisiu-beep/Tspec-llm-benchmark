"""Run the extractor/matcher matrix on the two affected targets into fresh directories."""
import json
import sys
from pathlib import Path

from g3pp_benchmark.ingestion.grounding import EXTRACTOR_V1, EXTRACTOR_V2, rebuild_grounding

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"38.104": "38104-j00.docx", "s07011326": "38523-1-j00_s07011326-s070114.docx"}
MATRIX = {
    "A_v1_baseline": (EXTRACTOR_V1, False),
    "B_v2_baseline_matcher": (EXTRACTOR_V2, False),
    "C_v2_math_matcher": (EXTRACTOR_V2, True),
}

if __name__ == "__main__":
    base = ROOT / sys.argv[1]
    out = {}
    for label, (extractor, math) in MATRIX.items():
        for tname, source in TARGETS.items():
            key = f"{label}/{tname}"
            summary = rebuild_grounding(
                ROOT, base / label / tname, provenance_diagnostic=True,
                extractor=extractor, math_matching=math, only_sources={source},
            )
            out[key] = {"documents": summary["documents"], "fragments": summary["markdown_fragments"]}
            print(key, flush=True)
    (base / "matrix.json").write_text(json.dumps(out, indent=2))
