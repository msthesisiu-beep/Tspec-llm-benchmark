"""Fail-closed helpers for the scoped legacy-equation experiment, not production acceptance."""

import copy
import hashlib
import re
from pathlib import Path

import fitz
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree

from g3pp_benchmark.ingestion.grounding import (
    normalize_with_offsets, paragraph_content_v2, verify_script_layout,
)
from g3pp_benchmark.ingestion.markdown_blocks import VisibleBlocks
from g3pp_benchmark.ingestion.pdf_parser import extract_character_geometry


def normalized(text: str) -> str:
    return normalize_with_offsets(text)[0]


def xml_hash(node) -> str:
    return hashlib.sha256(etree.tostring(node, method="c14n", exclusive=True)).hexdigest()


def source_object_inventory(document, paragraph) -> tuple[list[dict], list[str]]:
    clone = copy.deepcopy(paragraph)
    objects = []
    marker = "LEGACYEQUATIONBOUNDARY"
    if marker in paragraph_content_v2(paragraph)["text"]:
        raise ValueError("Source contains reserved equation delimiter")
    for i, obj in enumerate(paragraph.iter(qn("w:object"))):
        ole = list(obj.iter("{urn:schemas-microsoft-com:office:office}OLEObject"))
        previews = list(obj.iter("{urn:schemas-microsoft-com:vml}imagedata"))
        if len(ole) != 1 or len(previews) != 1:
            raise ValueError("Object must have exactly one OLE payload and one preview")
        payload = document.part.rels[ole[0].get(qn("r:id"))]
        image = document.part.rels[previews[0].get(qn("r:id"))]
        if payload.is_external or image.is_external:
            raise ValueError("External object/preview relationship")
        objects.append({
            "object_index": i, "prog_id": ole[0].get("ProgID"),
            "object_part": str(payload.target_part.partname),
            "object_sha256": hashlib.sha256(payload.target_part.blob).hexdigest(),
            "preview_part": str(image.target_part.partname),
            "preview_sha256": hashlib.sha256(image.target_part.blob).hexdigest(),
            "object_xml_sha256": xml_hash(obj),
        })
    for i, obj in enumerate(list(clone.iter(qn("w:object")))):
        text = OxmlElement("w:t")
        text.text = f"{marker}{i}END"
        obj.getparent().replace(obj, text)
    gaps = re.split(marker + r"\d+END", paragraph_content_v2(clone)["text"])
    if len(gaps) != len(objects) + 1:
        raise ValueError("Incomplete source object inventory")
    return objects, gaps


def equation_model(paragraph) -> dict:
    """Expand only explicitly linear OMML fractions; stacked fractions remain unsupported."""
    clone = copy.deepcopy(paragraph)
    linear_count = 0
    for fraction in list(clone.iter(qn("m:f"))):
        kind = fraction.find("./" + qn("m:fPr") + "/" + qn("m:type"))
        numerator, denominator = fraction.find(qn("m:num")), fraction.find(qn("m:den"))
        if kind is None or kind.get(qn("m:val")) != "lin":
            continue
        if numerator is None or denominator is None or not len(numerator) or not len(denominator):
            raise ValueError("Empty linear fraction")
        if any(child.tag != qn("m:r") for part in (numerator, denominator) for child in part):
            raise ValueError("Nested linear fraction operands are unsupported")
        slash = OxmlElement("m:r")
        text = OxmlElement("m:t")
        text.text = "/"
        slash.append(text)
        parent = fraction.getparent()
        position = parent.index(fraction)
        for child in [*list(numerator), slash, *list(denominator)]:
            parent.insert(position, copy.deepcopy(child))
            position += 1
        parent.remove(fraction)
        linear_count += 1
    content = paragraph_content_v2(clone)
    return {
        **content, "source_text": content["text"], "linear_fraction_count": linear_count,
        "equation_xml_sha256": [xml_hash(m) for m in paragraph.iter(qn("m:oMath"))],
    }


def split_model(model: dict) -> tuple[list[str], list[dict]]:
    text, cursor, gaps, equations = model["text"], 0, [], []
    for start, end in model["math_spans"]:
        gaps.append(text[cursor:start])
        scripts = []
        for script in model["math_scripts"]:
            keys = ("base_start", "base_end", "script_start", "script_end")
            if all(start <= script[key] <= end for key in keys):
                scripts.append({
                    "kind": script["kind"], **{key: script[key] - start for key in keys},
                })
        equations.append({
            "source_text": text[start:end], "math_scripts": scripts,
            "math_layout_supported": model["math_layout_supported"],
            "math_unsupported": model["math_unsupported"], "embedded_object_types": [],
        })
        cursor = end
    gaps.append(text[cursor:])
    return gaps, equations


def partition_evidence(model: dict, evidence: str, start: int) -> tuple[list[dict], list[dict]]:
    """Return exact raw-page offsets for every prose gap and every equation."""
    gaps, equations = split_model(model)
    pieces = []
    for i, gap in enumerate(gaps):
        pieces.append(f"(?P<prose_{i}>" + re.escape(normalized(gap)) + ")")
        if i < len(equations):
            chars = re.sub(r"\s+", "", normalized(equations[i]["source_text"]))
            pieces.append(f"(?P<equation_{i}>" + r"\s*".join(map(re.escape, chars)) + ")")
    text, starts, ends = normalize_with_offsets(evidence)
    match = re.fullmatch(r"\s*".join(pieces), text)
    if match is None:
        raise ValueError("Complete paragraph does not reconstruct from ordered equations and prose")

    def span(name: str) -> dict:
        a, b = match.span(name)
        lo = starts[a] if a < len(starts) else len(evidence)
        hi = ends[b - 1] if b > a else lo
        return {
            "start_offset_page": start + lo, "end_offset_page": start + hi,
            "evidence_text": evidence[lo:hi],
        }

    return (
        [span(f"prose_{i}") for i in range(len(gaps))],
        [span(f"equation_{i}") for i in range(len(equations))],
    )


def glyphs(page: fitz.Page) -> dict[int, dict]:
    offset, parts, result = 0, [], {}
    for block in page.get_text("rawdict", flags=fitz.TEXTFLAGS_TEXT, sort=False)["blocks"]:
        for line in block.get("lines", []):
            for run in line["spans"]:
                for char in run["chars"]:
                    result[offset] = {
                        "text": char["c"], "bbox": list(char["bbox"]),
                        "baseline": char["origin"][1], "size": run["size"], "font": run["font"],
                    }
                    offset += len(char["c"])
                    parts.append(char["c"])
            offset += 1
            parts.append("\n")
    if "".join(parts) != page.get_text("text", sort=False):
        raise ValueError("Glyph offsets differ from frozen page text")
    return result


def equation_region(page: fitz.Page, span: dict) -> dict:
    selected = {
        i: g for i, g in glyphs(page).items()
        if span["start_offset_page"] <= i < span["end_offset_page"] and not g["text"].isspace()
    }
    if not selected:
        raise ValueError("Equation has no addressable PDF glyphs")
    rect = fitz.Rect(next(iter(selected.values()))["bbox"])
    for g in selected.values():
        rect |= fitz.Rect(g["bbox"])
    return {"bbox": list(rect), "glyph_offsets": list(selected)}


def validate_equation_structure(model: dict, span: dict, page: fitz.Page) -> list[str]:
    errors = []
    if model["math_unsupported"] or not model["math_layout_supported"]:
        return ["unsupported_equation_structure"]
    text = page.get_text("text", sort=False)
    a, b = span["start_offset_page"], span["end_offset_page"]
    if not (0 <= a < b <= len(text)) or text[a:b] != span["evidence_text"]:
        return ["equation_raw_offsets_mismatch"]
    source, offsets, _ = normalize_with_offsets(model["source_text"])
    actual, starts, _ = normalize_with_offsets(span["evidence_text"])
    expected_chars = [(c, p) for c, p in zip(source, offsets) if not c.isspace()]
    actual_chars = [(c, a + p) for c, p in zip(actual, starts) if not c.isspace()]
    if [c for c, _ in expected_chars] != [c for c, _ in actual_chars]:
        return ["equation_symbols_or_order_mismatch"]
    raw_glyphs = glyphs(page)
    if any(p not in raw_glyphs for _, p in actual_chars):
        return ["equation_glyph_missing"]
    mapped = {s: raw_glyphs[p] for (_, s), (_, p) in zip(expected_chars, actual_chars)}
    if model["math_scripts"] and not verify_script_layout(
        model, span, extract_character_geometry(page),
    ):
        errors.append("equation_script_geometry_mismatch")
    region = equation_region(page, span)
    if any(span.get(key) != region[key] for key in ("bbox", "glyph_offsets")):
        errors.append("equation_region_mismatch")
    rect = fitz.Rect(region["bbox"])
    for i, g in raw_glyphs.items():
        if g["text"].isspace() or i in region["glyph_offsets"]:
            continue
        box = fitz.Rect(g["bbox"])
        if rect.contains((box.tl + box.br) / 2):
            errors.append("extra_glyph_in_equation_region")
            break
    if any(rect.intersects(fitz.Rect(image["bbox"])) for image in page.get_image_info()):
        errors.append("unverified_image_in_equation_region")
    if any(rect.intersects(d["rect"]) for d in page.get_drawings()):
        errors.append("unverified_drawing_in_equation_region")
    script_offsets = {
        i for script in model["math_scripts"]
        for i in range(script["script_start"], script["script_end"])
    }
    principal = [mapped[p] for _, p in expected_chars if p not in script_offsets]
    if not principal:
        return sorted(set(errors + ["equation_has_no_principal_baseline"]))
    size = max(g["size"] for g in principal)
    baseline = sum(g["baseline"] for g in principal) / len(principal)
    if (any(abs(g["baseline"] - baseline) > .25 * size for g in principal)
            or any(right["bbox"][0] <= left["bbox"][0]
                   for left, right in zip(principal, principal[1:]))):
        errors.append("principal_equation_layout_mismatch")
    for i, (char, offset) in enumerate(expected_chars):
        if char != "/":
            continue
        if i == 0 or i + 1 == len(expected_chars):
            errors.append("linear_fraction_missing_operand")
            continue
        triple = [mapped[expected_chars[j][1]] for j in (i - 1, i, i + 1)]
        size = max(g["size"] for g in triple)
        if (max(g["baseline"] for g in triple) - min(g["baseline"] for g in triple) > .15 * size
                or min(g["size"] for g in triple) < .8 * size
                or not triple[0]["bbox"][0] < triple[1]["bbox"][0] < triple[2]["bbox"][0]):
            errors.append("linear_fraction_not_inline")
    if source.startswith("⌈") and source.endswith("⌉"):
        left, right = mapped[expected_chars[0][1]], mapped[expected_chars[-1][1]]
        inside = [mapped[p] for _, p in expected_chars[1:-1]]
        # Font ascent/descent boxes are not ink extents. Check delimiter identity,
        # flanking order and the principal baseline, not containment of script boxes.
        if (any(left["bbox"][0] >= g["bbox"][0] or right["bbox"][0] <= g["bbox"][0]
                for g in inside)
                or any(abs(g["baseline"] - baseline) > .1 * size or g["size"] < .8 * size
                       for g in (left, right))):
            errors.append("ceiling_delimiter_geometry_mismatch")
    return sorted(set(errors))


class ImageBlocks(VisibleBlocks):
    """Capture image slots without changing the baseline's visible block inventory."""

    def handle_starttag(self, tag, attrs):
        if tag == "img" and not self.ignored and self.stack:
            _, parts, context = self.stack[-1]
            context.setdefault("_images", []).append({
                "src": dict(attrs).get("src"),
                "text_offset": len("".join(parts)),
            })
        super().handle_starttag(tag, attrs)

    def emit(self, tag, parts, context):
        raw = "".join(parts)
        leading = len(raw) - len(raw.lstrip())
        images = context.pop("_images", [])
        count = len(self.blocks)
        super().emit(tag, parts, context)
        if len(self.blocks) > count:
            self.blocks[-1]["images"] = [
                {**image, "text_offset": image["text_offset"] - leading} for image in images
            ]


def markdown_image_correspondence(
    block: dict, objects: list[dict], gaps: list[str], markdown_path: Path,
    derived_directory: Path,
) -> dict:
    images, errors, assets = block.get("images", []), [], []
    if len(images) != len(objects):
        return {"original_verified": False, "derived_verified": False,
                "errors": ["markdown_image_count_mismatch"], "assets": []}
    cursor, md_gaps = 0, []
    for image, obj in zip(images, objects):
        offset = image["text_offset"]
        md_gaps.append(block["markdown_text"][cursor:offset])
        cursor = offset
        expected = "./media/" + Path(obj["preview_part"]).name
        if image["src"] != expected:
            errors.append("markdown_image_source_object_mismatch")
            continue
        entry = {**image, "object_index": obj["object_index"], "preview_sha256": obj["preview_sha256"]}
        for key, directory in (("original", markdown_path.parent), ("derived", derived_directory)):
            path = directory / expected
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            entry[key + "_sha256"] = actual
            entry[key + "_matches_source"] = actual == obj["preview_sha256"]
        assets.append(entry)
    md_gaps.append(block["markdown_text"][cursor:])
    if list(map(normalized, gaps)) != list(map(normalized, md_gaps)):
        errors.append("markdown_intervening_prose_or_object_order_mismatch")
    return {
        "original_verified": not errors and all(a["original_matches_source"] for a in assets),
        "derived_verified": not errors and all(a["derived_matches_source"] for a in assets),
        "errors": errors, "assets": assets,
        "media_policy": "reconstructed assets never stand in for missing original Markdown images",
    }
