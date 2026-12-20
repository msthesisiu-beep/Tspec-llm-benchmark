"""Propose, then independently check the three requested legacy-equation samples.

Usage: PYTHONPATH=src python scripts/verify_legacy_samples.py BASELINE NEW_OUTPUT
No production records or historical gates are changed.
"""

import hashlib
import json
import sys
from contextlib import ExitStack
from pathlib import Path

import fitz
import pandas as pd
from docx import Document
from docx.oxml.ns import qn

from g3pp_benchmark.ingestion.grounding import (
    LocatedPage, PageIndex, align_markdown_occurrences, load_verified_manifest,
    normalize_with_offsets, paragraph_content_v2, span_end, span_start,
)
from g3pp_benchmark.ingestion.markdown_blocks import read_markdown_blocks
from g3pp_benchmark.ingestion.pdf_parser import evidence_body_bounds
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.validation.legacy_equations import (
    ImageBlocks, equation_model, equation_region, glyphs, markdown_image_correspondence,
    normalized, partition_evidence, source_object_inventory, split_model,
    validate_equation_structure, xml_hash,
)

FRAGMENT = "38523-1-j00_s07011326-s070114.docx"
SAMPLES = (396, 3601, 7950)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class Inputs:
    def __init__(self, root: Path, baseline: Path, resources: ExitStack):
        self.root, self.baseline = root, baseline
        summary = read_json(baseline / "summary.json")
        if summary["only_sources"] != [FRAGMENT]:
            raise ValueError("The baseline must contain only the requested fragment")
        load_verified_manifest(root / "data/input/source_manifest.csv", root)
        self.records = {}
        for name in ("evidence_passages.jsonl", "unresolved_passages.jsonl"):
            for line in (baseline / name).read_text().splitlines():
                row = json.loads(line)
                if row["source_filename"] != FRAGMENT:
                    raise ValueError("Unexpected source in baseline")
                self.records[row["source_paragraph_index"]] = row
        first = self.records[1]
        self.source = root / first["canonical_source_path"]
        self.frozen_path = root / first["canonical_pdf_path"]
        self.document = Document(self.source)
        self.paragraphs = {
            i: p for i, p in enumerate(
                (p for p in self.document.element.body.iter(qn("w:p"))
                 if paragraph_content_v2(p)["text"]), 1,
            )
        }
        if set(self.paragraphs) != set(self.records):
            raise ValueError("Source paragraph inventory differs from baseline")
        for i, p in self.paragraphs.items():
            if paragraph_content_v2(p)["text"] != self.records[i]["source_text"]:
                raise ValueError("Frozen source text differs from baseline")
        self.markdown_records = [
            json.loads(line) for line in (baseline / "markdown_pdf_alignment.jsonl").read_text().splitlines()
        ]
        self.markdown_path = Path(self.markdown_records[0]["markdown_path"])
        self.trial_directory = root / "data/reports/legacy_equation_trial_v2"
        self.trial = read_json(self.trial_directory / "trial_results.json")
        self.trials = {p["source_paragraph_index"]: p for p in self.trial["paragraph_trials"]}
        full = root / "data/reports/legacy_native_probe_v1/full_context"
        self.render_path = full / FRAGMENT.replace(".docx", ".pdf")
        conversion = read_json(full / "conversion.json")
        self.hashes = {
            str(path): sha256_file(path)
            for path in (self.source, self.frozen_path, self.markdown_path, self.render_path)
        }
        if (self.hashes[str(self.source)] != first["source_sha256"]
                or self.hashes[str(self.frozen_path)] != first["canonical_pdf_sha256"]
                or self.hashes[str(self.markdown_path)] != self.markdown_records[0]["markdown_sha256"]
                or self.hashes[str(self.source)] != conversion["source_sha256"]
                or self.hashes[str(self.render_path)] != conversion["output_pdf_sha256"]):
            raise ValueError("Frozen input or unmodified full-context render hash mismatch")
        self.frozen = resources.enter_context(fitz.open(self.frozen_path))
        self.render = resources.enter_context(fitz.open(self.render_path))
        persisted = pd.read_parquet(baseline / "page_text.parquet").to_dict("records")
        self.first_page = min(p["physical_pdf_page"] for p in persisted)
        if len(self.render) != len(persisted):
            raise ValueError("Full-context page inventory differs")
        pages = []
        for stored in persisted:
            number = stored["physical_pdf_page"]
            page = self.render[number - self.first_page]
            text = page.get_text("text", sort=False)
            if text != stored["page_text"] or text != self.frozen[number - 1].get_text("text", sort=False):
                raise ValueError("Full-context render does not preserve frozen text/offsets")
            if hashlib.sha256(text.encode()).hexdigest() != stored["page_text_sha256"]:
                raise ValueError("Baseline page hash mismatch")
            pages.append(LocatedPage(
                number, stored["printed_page"], text, *normalize_with_offsets(text),
                body_bounds=evidence_body_bounds(page, text),
            ))
        self.index = PageIndex(pages)
        parser = ImageBlocks()
        raw_md = self.markdown_path.read_text()
        parser.feed(raw_md)
        parser.close()
        self.blocks = parser.contextual_blocks()
        if [
            {k: v for k, v in b.items() if k != "images"} for b in self.blocks
        ] != read_markdown_blocks(raw_md):
            raise ValueError("Image capture changed the baseline Markdown block inventory")
        self.baseline_hashes = {
            str(p): sha256_file(p) for p in sorted(baseline.iterdir()) if p.is_file()
        }

    def facts(self, ordinal: int) -> dict:
        source = self.paragraphs[ordinal]
        objects, gaps = source_object_inventory(self.document, source)
        trial = self.trials[ordinal]
        fixture = self.trial_directory / f"paragraph_{ordinal}/isolated.docx"
        if sha256_file(fixture) != trial["isolated_input_sha256"]:
            raise ValueError("Isolated semantic-conversion input changed")
        isolated = Document(fixture)
        p = [p for p in isolated.element.body.iter(qn("w:p")) if paragraph_content_v2(p)["text"]]
        if len(p) != 1 or xml_hash(p[0]) != xml_hash(source):
            raise ValueError("Semantic-conversion fixture is not the exact source paragraph")
        original_objects, original_gaps = source_object_inventory(isolated, p[0])
        if (objects, gaps) != (original_objects, original_gaps):
            raise ValueError("Semantic-conversion payloads/previews differ from frozen source")
        models, derived_hashes = [], {}
        for conversion in trial["conversions"]:
            path = self.root / conversion["path"]
            if sha256_file(path) != conversion["sha256"]:
                raise ValueError("Recorded semantic-conversion output changed")
            derived_hashes[str(path)] = conversion["sha256"]
            document = Document(path)
            paragraphs = [
                p for p in document.element.body.iter(qn("w:p")) if paragraph_content_v2(p)["text"]
            ]
            if len(paragraphs) != 1:
                raise ValueError("Semantic conversion no longer has one paragraph")
            models.append(equation_model(paragraphs[0]))
        if len(models) != 2 or models[0] != models[1]:
            raise ValueError("Semantic conversion differs between independent runs")
        model = models[0]
        if len(model["math_spans"]) == len(objects):
            if list(map(normalized, split_model(model)[0])) != list(map(normalized, gaps)):
                raise ValueError("Conversion altered intervening source prose")
        else:
            if not model["embedded_object_types"]:
                raise ValueError("Conversion lost an object")
            cursor, spans = 0, []
            for gap in gaps[:-1]:
                cursor += len(gap)
                spans.append([cursor, cursor])
            model = {**model, "text": "".join(gaps), "math_spans": spans}
        return {
            "objects": objects, "gaps": gaps, "model": model, "derived_hashes": derived_hashes,
            "source_paragraph_xml_sha256": xml_hash(source),
        }

    def clause(self, ordinal: int):
        row = self.records[ordinal]
        return (
            (row["heading_physical_pdf_page"], row["heading_end_offset_page"]),
            (row["clause_end_physical_pdf_page"], row["clause_end_offset_page"]),
        )

    def anchors(self, ordinal: int) -> list[dict]:
        row, anchors = self.records[ordinal], []
        for direction in (-1, 1):
            i = ordinal + direction
            while i in self.records and self.records[i]["clause"] == row["clause"]:
                candidate = self.records[i]
                if candidate["accepted_for_review"]:
                    found = self.index.locate(candidate["source_text"], bounds=self.clause(ordinal))[1]
                    if len(found) == 1:
                        anchors.append({**found[0], "source_paragraph_index": i})
                        break
                i += direction
        if len(anchors) != 2:
            raise ValueError(f"Paragraph {ordinal} lacks two unique surrounding prose anchors")
        return anchors

    def markdown(self, ordinal: int, facts: dict) -> dict:
        provisional = [
            {**row, "accepted_for_review": row["accepted_for_review"] or i == ordinal}
            for i, row in sorted(self.records.items())
        ]
        aligned = align_markdown_occurrences(self.blocks, provisional)
        candidates = [
            block for block, source in zip(self.blocks, aligned)
            if source and source["source_paragraph_index"] == ordinal
        ]
        if len(candidates) != 1:
            return {"original_verified": False, "derived_verified": False,
                    "errors": ["ambiguous_markdown_occurrence"]}
        block = candidates[0]
        return {
            "markdown_block_index": block["markdown_block_index"],
            "eligible_characters": len(normalized(block["markdown_text"])),
            **markdown_image_correspondence(
                block, facts["objects"], facts["gaps"], self.markdown_path,
                self.trial_directory / "source_derived_markdown",
            ),
        }


def propose(inputs: Inputs, ordinal: int) -> dict:
    facts, anchors = inputs.facts(ordinal), inputs.anchors(ordinal)
    model = facts["model"]
    bounds = (span_end(anchors[0]), span_start(anchors[1]))
    matches = (
        inputs.index.locate(model["text"], bounds=bounds)[1] if model["embedded_object_types"]
        else inputs.index.locate_math(model["text"], model["math_spans"], bounds)
    )
    result = {
        "source_paragraph_index": ordinal, "clause": inputs.records[ordinal]["clause"],
        "clause_bounds": inputs.clause(ordinal), "context_anchors": anchors,
        "candidate_count": len(matches), "source_paragraph_xml_sha256": facts["source_paragraph_xml_sha256"],
        "derived_hashes": facts["derived_hashes"], "objects": [],
        "markdown": inputs.markdown(ordinal, facts),
    }
    if len(matches) != 1:
        return {**result, "proposal_error": "no_unique_complete_paragraph"}
    span = matches[0]
    page = inputs.render[span["physical_pdf_page"] - inputs.first_page]
    prose, equations = partition_evidence(model, span["evidence_text"], span["start_offset_page"])
    result.update(
        paragraph_span=span, surrounding_text_spans=prose,
        explicitly_linear_fractions=model["linear_fraction_count"],
    )
    object_models = split_model(model)[1]
    for obj, equation, semantic in zip(facts["objects"], equations, object_models):
        record = {
            **obj, **equation, "physical_pdf_page": span["physical_pdf_page"],
            "structure_model": semantic,
            "derived_equation_xml_sha256": (
                model["equation_xml_sha256"][obj["object_index"]]
                if not model["embedded_object_types"] else None
            ),
        }
        if equation["evidence_text"].strip():
            record.update(equation_region(page, equation))
        else:
            left, right = prose[obj["object_index"]], prose[obj["object_index"] + 1]
            chars = glyphs(page)
            before = [g for i, g in chars.items()
                      if left["start_offset_page"] <= i < left["end_offset_page"] and not g["text"].isspace()]
            after = [g for i, g in chars.items()
                     if right["start_offset_page"] <= i < right["end_offset_page"] and not g["text"].isspace()]
            images = []
            if before and after:
                for image in page.get_image_info(xrefs=True):
                    box = fitz.Rect(image["bbox"])
                    if (before[-1]["bbox"][0] < (box.x0 + box.x1) / 2 < after[0]["bbox"][0]
                            and box.y0 <= before[-1]["baseline"] <= box.y1 + before[-1]["size"]):
                        images.append(image)
            record["raster_candidates"] = len(images)
            if len(images) == 1:
                image = images[0]
                record.update(bbox=list(image["bbox"]), full_context_image_xref=image["xref"])
        result["objects"].append(record)
    return result


def validate(inputs: Inputs, saved: dict) -> dict:
    ordinal = saved["source_paragraph_index"]
    facts, errors = inputs.facts(ordinal), []
    model = facts["model"]
    if saved.get("proposal_error"):
        return {"source_paragraph_index": ordinal, "pdf_source_verified": False,
                "accepted_for_review": False, "errors": [saved["proposal_error"]]}
    anchors = inputs.anchors(ordinal)
    if (saved["context_anchors"] != anchors
            or saved["clause_bounds"] != [list(bound) for bound in inputs.clause(ordinal)]
            or saved["source_paragraph_xml_sha256"] != facts["source_paragraph_xml_sha256"]
            or saved["derived_hashes"] != facts["derived_hashes"]):
        errors.append("source_identity_or_unique_context_mismatch")
    span = saved["paragraph_span"]
    bounds = (span_end(anchors[0]), span_start(anchors[1]))
    candidates = (
        inputs.index.locate(model["text"], bounds=bounds)[1] if model["embedded_object_types"]
        else inputs.index.locate_math(model["text"], model["math_spans"], bounds)
    )
    if (saved["candidate_count"] != 1 or len(candidates) != 1
            or span != candidates[0]):
        errors.append("paragraph_not_independently_unique_at_saved_offsets")
    if (span_start(span) < span_end(anchors[0]) or span_end(span) > span_start(anchors[1])
            or span_start(span) < inputs.clause(ordinal)[0] or span_end(span) > inputs.clause(ordinal)[1]):
        errors.append("paragraph_outside_unique_context_or_clause")
    page = inputs.frozen[span["physical_pdf_page"] - 1]
    render = inputs.render[span["physical_pdf_page"] - inputs.first_page]
    raw = page.get_text("text", sort=False)
    if (raw[span["start_offset_page"]:span["end_offset_page"]] != span["evidence_text"]
            or hashlib.sha256(raw.encode()).hexdigest() != span["page_text_sha256"]):
        errors.append("frozen_paragraph_offsets_or_hash_mismatch")
    prose, equation_spans = partition_evidence(model, span["evidence_text"], span["start_offset_page"])
    if prose != saved["surrounding_text_spans"]:
        errors.append("surrounding_text_offsets_mismatch")
    if saved["explicitly_linear_fractions"] != model["linear_fraction_count"]:
        errors.append("linear_fraction_source_model_mismatch")
    if len(saved["objects"]) != len(facts["objects"]):
        errors.append("incomplete_object_inventory")
    _, models = split_model(model)
    object_results = []
    frozen_glyphs, render_glyphs = glyphs(page), glyphs(render)
    for expected, equation, semantic, obj in zip(
        facts["objects"], equation_spans, models, saved["objects"],
    ):
        problems = []
        if (any(obj.get(k) != v for k, v in expected.items())
                or any(obj.get(k) != v for k, v in equation.items())
                or obj.get("physical_pdf_page") != span["physical_pdf_page"]
                or obj.get("structure_model") != semantic
                or obj.get("derived_equation_xml_sha256") != (
                    model["equation_xml_sha256"][expected["object_index"]]
                    if not model["embedded_object_types"] else None
                )):
            problems.append("object_identity_order_or_offsets_mismatch")
        if model["embedded_object_types"]:
            problems.append("raster_equation_structure_not_verified")
            matching = [i for i in page.get_image_info(xrefs=True) if list(i["bbox"]) == obj.get("bbox")]
            if len(matching) != 1:
                problems.append("frozen_image_region_not_unique")
        else:
            problems.extend(validate_equation_structure(semantic, obj, page))
            for offset in obj.get("glyph_offsets", []):
                if frozen_glyphs.get(offset) != render_glyphs.get(offset):
                    problems.append("full_context_to_frozen_glyph_mismatch")
        object_results.append({
            "object_index": expected["object_index"], "verified": not problems,
            "errors": sorted(set(problems)),
        })
    errors.extend(e for result in object_results for e in result["errors"])
    markdown = inputs.markdown(ordinal, facts)
    if saved["markdown"] != markdown:
        errors.append("markdown_correspondence_record_mismatch")
    source_verified = not errors and len(object_results) == len(facts["objects"])
    return {
        "source_paragraph_index": ordinal, "pdf_source_verified": source_verified,
        "object_results": object_results, "errors": sorted(set(errors)), "markdown": markdown,
        "accepted_for_review": source_verified and markdown["original_verified"],
        "acceptance_blockers": ([] if markdown["original_verified"] else [
            "original_markdown_images_missing_or_not_verified",
        ]) + sorted(set(errors)),
    }


def validate_footer(inputs: Inputs) -> dict:
    row = inputs.records[9078]
    number = row["physical_pdf_page"]
    page = inputs.frozen[number - 1]
    raw = page.get_text("text", sort=False)
    bounds = evidence_body_bounds(page, raw)
    footers = [
        {"text": value, "bbox": list(line["bbox"])}
        for block in page.get_text("dict")["blocks"] for line in block.get("lines", [])
        if (value := "".join(s["text"] for s in line["spans"]).strip()) == "3GPP"
        and line["bbox"][1] >= page.rect.height * .88
    ]
    if len(footers) != 1 or raw[:bounds[0]] != "3GPP\n":
        raise ValueError("Paragraph 9078 footer is not uniquely margin-confirmed")
    matches = inputs.index.locate(row["source_text"], bounds=inputs.clause(9078))[1]
    if (len(matches) != 1 or span_start(matches[0]) != span_start(row)
            or span_end(matches[0]) != span_end(row)
            or not bounds[0] <= row["start_offset_page"] < row["end_offset_page"] <= bounds[1]
            or raw[row["start_offset_page"]:row["end_offset_page"]] != row["evidence_text"]):
        raise ValueError("Paragraph 9078 changed its accepted evidence")
    return {
        "source_paragraph_index": 9078, "physical_pdf_page": number,
        "already_accepted_in_baseline": row["accepted_for_review"],
        "new_acceptance": False, "normalization_method": row["normalization_method"],
        "margin_footer": {**footers[0], "start_offset_page": 0, "end_offset_page": 4},
        "page_height": page.rect.height, "matching_view_body_bounds": list(bounds),
        "raw_page_text_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        "raw_page_text_and_offsets_retained": True,
        "paragraph_start_offset_page": row["start_offset_page"],
        "paragraph_end_offset_page": row["end_offset_page"],
        "evidence_text": row["evidence_text"],
        "footer_excluded_only_from_body_matching_view": "3GPP" not in raw[bounds[0]:bounds[1]],
    }


def main():
    baseline, output = map(Path, sys.argv[1:])
    root = Path(__file__).resolve().parents[1]
    output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as resources:
        inputs = Inputs(root, baseline, resources)
        proposals = [propose(inputs, i) for i in SAMPLES]
        (output / "candidates.json").write_text(json.dumps({
            "diagnostic_only": True, "baseline": str(baseline.resolve()),
            "input_hashes": inputs.hashes, "baseline_hashes": inputs.baseline_hashes,
            "samples": proposals,
        }, indent=2) + "\n")
    with ExitStack() as resources:
        independently_loaded = Inputs(root, baseline, resources)
        saved = read_json(output / "candidates.json")
        if (saved["input_hashes"] != independently_loaded.hashes
                or saved["baseline_hashes"] != independently_loaded.baseline_hashes):
            raise ValueError("Inputs changed between proposal and independent validation")
        results = [validate(independently_loaded, row) for row in saved["samples"]]
        footer = validate_footer(independently_loaded)
        for path, expected in {**saved["input_hashes"], **saved["baseline_hashes"]}.items():
            if sha256_file(Path(path)) != expected:
                raise ValueError("Frozen inputs or baseline changed during validation")
        result = {
            "diagnostic_only": True, "gold_ready": False, "samples": results,
            "baseline": str(baseline.resolve()), "frozen_inputs_and_baseline_unchanged": True,
            "new_original_markdown_characters_verified": sum(
                r["markdown"]["eligible_characters"] for r in results if r["accepted_for_review"]
            ),
            "fragment_scaling_authorized_by_sample_validation": all(
                r["accepted_for_review"] for r in results
            ),
            "code_sha256": {
                str(path): sha256_file(path) for path in (
                    Path(__file__), root / "src/g3pp_benchmark/validation/legacy_equations.py",
                )
            },
        }
        (output / "validation.json").write_text(json.dumps(result, indent=2) + "\n")
        (output / "footer_validation.json").write_text(
            json.dumps(footer, indent=2) + "\n",
        )
        print(json.dumps({
            "output": str(output),
            "samples": [
                {k: r[k] for k in (
                    "source_paragraph_index", "pdf_source_verified", "accepted_for_review", "errors",
                )} for r in results
            ],
            "original_markdown_characters_recovered": result["new_original_markdown_characters_verified"],
        }, indent=2))


if __name__ == "__main__":
    main()
