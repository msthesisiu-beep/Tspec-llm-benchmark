#!/usr/bin/env python3
"""Rebuild evidence passages locally from user-supplied 3GPP source files.

The release does not redistribute specification text. Download the official
archives listed in release/source_manifest.csv, point --sources at the folder
holding the .zip archives or extracted .docx files, and this script verifies
each DOCX hash and writes the cited passages to a local, git-ignored file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from g3pp_benchmark.ingestion.grounding import docx_paragraphs  # noqa: E402


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def index_sources(sources: Path, scratch: Path) -> dict[str, Path]:
    found = {p.name: p for p in sources.rglob("*.docx")}
    for archive in sources.rglob("*.zip"):
        with zipfile.ZipFile(archive) as zf:
            for member in zf.namelist():
                name = Path(member).name
                if name.lower().endswith(".docx") and name not in found:
                    found[name] = Path(zf.extract(member, scratch / archive.stem))
    return found


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sources", required=True, type=Path)
    p.add_argument("--benchmark", type=Path, default=ROOT / "release/benchmark.jsonl")
    p.add_argument("--out", type=Path, default=ROOT / "evidence_local/evidence_passages.jsonl")
    args = p.parse_args()

    items = [json.loads(line) for line in args.benchmark.read_text(encoding="utf-8").splitlines()]
    wanted: dict[str, dict] = {}
    for item in items:
        for c in item["citations"]:
            wanted.setdefault(c["evidence_id"], c)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        files = index_sources(args.sources, Path(tmp))
        paragraphs: dict[str, dict[int, dict]] = {}
        with args.out.open("w", encoding="utf-8") as out:
            for evidence_id, c in sorted(wanted.items()):
                name = c["source_docx"]
                path = files.get(name)
                if path is None:
                    problems.append(f"{evidence_id}: missing source file {name}")
                    continue
                if name not in paragraphs:
                    if sha256(path) != c["source_docx_sha256"]:
                        problems.append(f"{name}: SHA-256 differs from the released manifest")
                        paragraphs[name] = {}
                    else:
                        paragraphs[name] = {r["source_paragraph_index"]: r for r in docx_paragraphs(path)}
                row = paragraphs[name].get(c["source_paragraph_index"])
                if row is None:
                    problems.append(f"{evidence_id}: paragraph {c['source_paragraph_index']} not found in {name}")
                    continue
                if row["clause"] != c["clause"]:
                    problems.append(f"{evidence_id}: clause {row['clause']!r} != released {c['clause']!r}")
                    continue
                out.write(json.dumps({
                    "evidence_id": evidence_id,
                    "specification_number": c["specification_number"],
                    "clause": c["clause"],
                    "source_docx": name,
                    "source_paragraph_index": c["source_paragraph_index"],
                    "source_text": row["source_text"],
                }, ensure_ascii=False) + "\n")

    rebuilt = len(wanted) - len({q.split(":")[0] for q in problems if ":" in q and q.startswith("EV-")})
    print(f"rebuilt {rebuilt}/{len(wanted)} evidence passages -> {args.out}")
    for line in problems:
        print("PROBLEM:", line, file=sys.stderr)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
