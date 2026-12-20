"""Rebuild auditable paragraph provenance from frozen DOCX/PDF artifacts."""

import csv
import hashlib
import html
import json
import re
from contextlib import ExitStack
from array import array
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import fitz
import pandas as pd
from docx import Document
from docx.oxml.ns import qn

from g3pp_benchmark.ingestion.pdf_parser import (
    CharacterGeometry, detect_printed_page, extract_character_geometry,
    extract_evidence_page_text, evidence_body_bounds,
)
from g3pp_benchmark.ingestion.markdown_blocks import read_markdown_blocks
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.utils.text_normalization import normalize_evidence_text

HASH = re.compile(r"[a-f0-9]{64}")
HEADER = re.compile(r"3GPP\s+(TS|TR)\s+(\d{2}\.\d{3}(?:-\d+)?)\s+V(\d+\.\d+\.\d+)")
CLAUSE = re.compile(r"^((?:\d+|[A-Z])(?:\.\d+[A-Za-z]?)*[A-Za-z]?)\s+(.+)$")
CLAUSE_NUMBER = re.compile(r"(?:\d+|[A-Z])(?:\.\d+[A-Za-z]?)*[A-Za-z]?")
ANNEX = re.compile(r"^Annex ([A-Z])(?:\s*\([^)]*\))?\s*:\s*(.*)$", re.IGNORECASE)
LIGATURES = str.maketrans({
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
    "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st",
})


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_with_offsets(
    text: str, *, discretionary_soft_hyphens: bool = False,
) -> tuple[str, array, array]:
    """Preserve hard hyphens; optional removal requires a soft-hyphen line break."""
    chars: list[str] = []
    starts = array("I")
    ends = array("I")
    skipped = set()
    for match in re.finditer(r"(?<=\w)[-\u00ad][ \t]*\r?\n[ \t]*(?=\w)", text):
        start = match.start()
        if text[start] != "\u00ad" or not discretionary_soft_hyphens:
            start += 1
        skipped.update(range(start, match.end()))
    for offset, char in enumerate(text):
        if offset in skipped:
            continue
        if char.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                starts.append(offset)
                ends.append(offset + 1)
            elif chars:
                ends[-1] = offset + 1
        else:
            for expanded in char.translate(LIGATURES):
                chars.append(expanded)
                starts.append(offset)
                ends.append(offset + 1)
    if chars and chars[-1] == " ":
        chars.pop()
        starts.pop()
        ends.pop()
    return "".join(chars), starts, ends


def normalize_layout_with_offsets(text: str) -> tuple[str, array, array]:
    """Matching view: ignore layout-added whitespace beside punctuation, preserve raw offsets."""
    normalized, starts, ends = normalize_with_offsets(text)
    chars: list[str] = []
    layout_starts: array = array("I")
    layout_ends: array = array("I")
    punctuation = set("–—-*/+=()[]{}:,;")
    for pos, char in enumerate(normalized):
        if char == " " and pos > 0 and pos + 1 < len(normalized):
            previous = normalized[pos - 1]
            following = normalized[pos + 1]
            if previous in punctuation or following in punctuation:
                continue
        chars.append(char)
        layout_starts.append(starts[pos])
        layout_ends.append(ends[pos])
    return "".join(chars), layout_starts, layout_ends


@dataclass
class LocatedPage:
    number: int
    printed_page: str | None
    text: str
    normalized: str
    starts: array
    ends: array
    body_bounds: tuple[int, int] | None = None


TOC_LEADER = r" ?\.{5,} ?"
TOC_REFERENCE = re.compile(r"^(?:\d{1,4}|[ivxlcdm]{1,8})$", re.IGNORECASE)


def split_toc_row(text: str) -> tuple[str, str] | None:
    """Split a source TOC row into its entry and trailing page reference."""
    parts = text.rsplit("\t", 1)
    if len(parts) != 2:
        return None
    entry = normalize_with_offsets(parts[0])[0]
    reference = parts[1].strip()
    return (entry, reference) if entry and TOC_REFERENCE.match(reference) else None


class PageIndex:
    """Exact full-passage matching, rejecting ambiguous page occurrences."""

    def __init__(
        self, pages: list[LocatedPage],
        geometry_provider: Callable[[int], dict[int, CharacterGeometry]] | None = None,
    ):
        self.pages = pages
        self.geometry_provider = geometry_provider
        self.geometry_cache: dict[int, dict[int, CharacterGeometry]] = {}
        self.index: dict[str, set[int]] = defaultdict(set)
        self.short_index: dict[str, set[int]] = defaultdict(set)
        self.page_hashes = {page.number: digest_text(page.text) for page in pages}
        self.soft_pages: dict[int, LocatedPage] = {}
        self.layout_pages: dict[int, LocatedPage] = {}
        self.soft_index: dict[str, set[int]] = defaultdict(set)
        self.boundary_cache: dict[int, tuple[str, str, array, array]] = {}
        for index, page in enumerate(pages):
            layout, layout_starts, layout_ends = normalize_layout_with_offsets(page.text)
            self.layout_pages[index] = LocatedPage(
                page.number, page.printed_page, page.text, layout, layout_starts, layout_ends,
                body_bounds=page.body_bounds,
            )
            words = list(re.finditer(r"\w+", page.normalized))
            for pos, word in enumerate(words):
                self.short_index[word.group()].add(index)
                if pos + 1 < len(words):
                    self.short_index[page.normalized[word.start():words[pos + 1].end()]].add(index)
            for pos in range(len(words) - 2):
                phrase = page.normalized[words[pos].start():words[pos + 2].end()]
                self.index[phrase].add(index)
            if re.search(r"\u00ad[ \t]*\r?\n", page.text):
                normalized, starts, ends = normalize_with_offsets(
                    page.text, discretionary_soft_hyphens=True,
                )
                alternate = LocatedPage(page.number, page.printed_page, page.text, normalized, starts, ends)
                self.soft_pages[index] = alternate
                words = list(re.finditer(r"\w+", normalized))
                for pos in range(len(words) - 2):
                    self.soft_index[normalized[words[pos].start():words[pos + 2].end()]].add(index)

    def locate(
        self, text: str, allowed_pages: set[int] | None = None,
        bounds: tuple[tuple[int, int], tuple[int, int]] | None = None,
    ) -> tuple[str, list[dict]]:
        matches = self._matches(text, allowed_pages, bounds, soft=False)
        if not matches and self.soft_pages:
            # A discretionary PDF marker plus the exact unhyphenated source text
            # supports removal; an ordinary ASCII hyphen never does.
            matches = self._matches(text, allowed_pages, bounds, soft=True)
        if not matches:
            matches = self._matches_layout(text, allowed_pages, bounds)
        if len(matches) == 1:
            return "exact_normalized_unique", matches
        return ("ambiguous_multiple_occurrences" if matches else "unmapped"), matches

    def verify_math_layout(self, source: dict, span: dict) -> bool:
        if self.geometry_provider is None or span.get("evidence_spans"):
            return False
        number = span["physical_pdf_page"]
        if number not in self.geometry_cache:
            self.geometry_cache[number] = self.geometry_provider(number)
        return verify_script_layout(source, span, self.geometry_cache[number])

    def _matches(
        self, text: str, allowed_pages: set[int] | None,
        bounds: tuple[tuple[int, int], tuple[int, int]] | None, *, soft: bool,
    ) -> list[dict]:
        target = normalize_with_offsets(text)[0]
        words = list(re.finditer(r"\w+", target))
        if not target:
            return []
        if len(words) >= 3:
            key = target[words[0].start():words[2].end()]
            candidates = (self.soft_index if soft else self.index).get(key, set())
        else:
            key = target[words[0].start():words[-1].end()] if words else target
            candidates = (
                set(self.soft_pages) if soft else self.short_index.get(key, set())
                if words else set(range(len(self.pages)))
            )
        matches = []
        for index in sorted(candidates):
            page = self.soft_pages[index] if soft else self.pages[index]
            if allowed_pages is not None and page.number not in allowed_pages:
                continue
            if bounds and not bounds[0][0] <= page.number <= bounds[1][0]:
                continue
            cursor = 0
            while True:
                start = page.normalized.find(target, cursor)
                if start < 0:
                    break
                end = start + len(target)
                if (
                    start and (page.normalized[start - 1].isalnum()
                               or page.normalized[start - 1] in "_-") and target[0].isalnum()
                    or end < len(page.normalized) and (
                        page.normalized[end].isalnum() or page.normalized[end] in "_-"
                    )
                    and target[-1].isalnum()
                    or target[0].isdigit() and start and page.normalized[start - 1] in ".+"
                    or target[-1].isdigit() and re.match(r"\.\d", page.normalized[end:end + 2])
                ):
                    cursor = start + 1
                    continue
                raw_start, raw_end = page.starts[start], page.ends[end - 1]
                if bounds and (
                    (page.number, raw_start) < bounds[0] or (page.number, raw_end) > bounds[1]
                ):
                    cursor = start + 1
                    continue
                span = page.text[raw_start:raw_end]
                # Prevent partial ligature matches or other non-reversible localization.
                if normalize_with_offsets(span, discretionary_soft_hyphens=soft)[0] == target:
                    matches.append({
                        "physical_pdf_page": page.number,
                        "printed_page": page.printed_page,
                        "start_offset_page": raw_start,
                        "end_offset_page": raw_end,
                        "evidence_text": span,
                        "page_text_sha256": self.page_hashes[page.number],
                        "normalization_method": (
                            "source_supported_soft_hyphen_linebreak" if soft
                            else "whitespace_ligatures_hard_hyphens_preserved"
                        ),
                    })
                cursor = start + 1
        return matches

    def _matches_layout(
        self, text: str, allowed_pages: set[int] | None,
        bounds: tuple[tuple[int, int], tuple[int, int]] | None,
    ) -> list[dict]:
        target, _, _ = normalize_layout_with_offsets(text)
        matches = []
        for index, page in self.layout_pages.items():
            if allowed_pages is not None and page.number not in allowed_pages:
                continue
            if bounds and not bounds[0][0] <= page.number <= bounds[1][0]:
                continue
            cursor = 0
            while True:
                start = page.normalized.find(target, cursor)
                if start < 0:
                    break
                end = start + len(target)
                if (
                    start and (page.normalized[start - 1].isalnum()
                               or page.normalized[start - 1] in "_-") and target[0].isalnum()
                    or end < len(page.normalized) and (
                        page.normalized[end].isalnum() or page.normalized[end] in "_-"
                    ) and target[-1].isalnum()
                    or target[0].isdigit() and start and page.normalized[start - 1] in ".+"
                    or target[-1].isdigit() and re.match(r"\.\d", page.normalized[end:end + 2])
                ):
                    cursor = start + 1
                    continue
                raw_start, raw_end = page.starts[start], page.ends[end - 1]
                if bounds and (
                    (page.number, raw_start) < bounds[0] or (page.number, raw_end) > bounds[1]
                ):
                    cursor = start + 1
                    continue
                span = page.text[raw_start:raw_end]
                span_layout, _, _ = normalize_layout_with_offsets(span)
                if span_layout == target:
                    matches.append({
                        "physical_pdf_page": page.number,
                        "printed_page": page.printed_page,
                        "start_offset_page": raw_start,
                        "end_offset_page": raw_end,
                        "evidence_text": span,
                        "page_text_sha256": self.page_hashes[page.number],
                        "normalization_method": "layout_whitespace_around_punctuation",
                    })
                cursor = start + 1
        return matches

    def locate_toc_row(
        self, entry: str, reference: str, bounds: tuple[tuple[int, int], tuple[int, int]],
    ) -> list[dict]:
        """Match a PDF TOC row whose only difference is a leader between entry and reference.

        The entry and reference are matched literally; the leader run (five or
        more dots) is allowed only at that junction, so literal ellipses and
        dots inside the entry are never normalized.
        """
        pattern = re.compile(
            r"(?<![\w.+-])" + re.escape(entry) + TOC_LEADER + re.escape(reference) + r"(?![\w.])",
            re.IGNORECASE if reference.isalpha() else 0,
        )
        matches = []
        for page in self.pages:
            if not bounds[0][0] <= page.number <= bounds[1][0]:
                continue
            for found in pattern.finditer(page.normalized):
                raw_start, raw_end = page.starts[found.start()], page.ends[found.end() - 1]
                if (page.number, raw_start) < bounds[0] or (page.number, raw_end) > bounds[1]:
                    continue
                span = page.text[raw_start:raw_end]
                if normalize_with_offsets(span)[0] != found.group():
                    continue
                matches.append({
                    "physical_pdf_page": page.number, "printed_page": page.printed_page,
                    "start_offset_page": raw_start, "end_offset_page": raw_end,
                    "evidence_text": span, "page_text_sha256": self.page_hashes[page.number],
                    "normalization_method": "toc_row_dot_leader_between_entry_and_page_reference",
                    "toc_entry": entry, "toc_page_reference": reference,
                })
        return matches

    def locate_math(
        self, text: str, math_spans: list[list[int]],
        bounds: tuple[tuple[int, int], tuple[int, int]],
    ) -> list[dict]:
        """Match a paragraph with Office Math; whitespace may differ only inside equations.

        Every non-whitespace symbol of each equation must appear in source order
        in the PDF, so a missing or re-ordered symbol leaves the paragraph unresolved.
        """
        pieces: list[tuple[str, str]] = []
        cursor = 0
        for start, end in sorted(map(tuple, math_spans)):
            if start < cursor:
                continue
            pieces.append(("lit", text[cursor:start]))
            pieces.append(("math", text[start:end]))
            cursor = end
        pieces.append(("lit", text[cursor:]))
        regex = []
        for kind, value in pieces:
            normalized = normalize_with_offsets(value)[0]
            if kind == "math":
                chars = re.sub(r"\s+", "", normalized)
                if chars:
                    regex.append(r"\s*" + r"\s*".join(re.escape(c) for c in chars) + r"\s*")
            elif normalized.strip():
                regex.append(r"\s*" + re.escape(normalized.strip()) + r"\s*")
            elif normalized:
                regex.append(r"\s*")
        pattern = "".join(regex)
        pattern = re.sub(r"(?:\\s\*){2,}", r"\\s*", pattern).removeprefix(r"\s*").removesuffix(r"\s*")
        if not pattern:
            return []
        expected = re.sub(r"\s+", "", normalize_with_offsets(text)[0])
        compiled = re.compile(pattern)
        matches = []
        for page in self.pages:
            if not bounds[0][0] <= page.number <= bounds[1][0]:
                continue
            cursor = 0
            while (found := compiled.search(page.normalized, cursor)):
                cursor = found.start() + 1
                value = found.group()
                before = page.normalized[found.start() - 1] if found.start() else ""
                after = page.normalized[found.end()] if found.end() < len(page.normalized) else ""
                if (before.isalnum() and value[0].isalnum()) or (after.isalnum() and value[-1].isalnum()):
                    continue
                raw_start, raw_end = page.starts[found.start()], page.ends[found.end() - 1]
                if (page.number, raw_start) < bounds[0] or (page.number, raw_end) > bounds[1]:
                    continue
                span = page.text[raw_start:raw_end]
                if (normalize_with_offsets(span)[0] != value
                        or re.sub(r"\s+", "", value) != expected):
                    continue
                matches.append({
                    "physical_pdf_page": page.number, "printed_page": page.printed_page,
                    "start_offset_page": raw_start, "end_offset_page": raw_end,
                    "evidence_text": span, "page_text_sha256": self.page_hashes[page.number],
                    "normalization_method": "office_math_whitespace_insensitive_within_equation",
                })
        return matches

    def locate_across_pages(
        self, text: str, bounds: tuple[tuple[int, int], tuple[int, int]],
    ) -> list[dict]:
        """Match a whole passage across two adjacent pages, preserving both slices."""
        target = normalize_with_offsets(text)[0]
        if not target:
            return []
        matches = []
        for pos in range(len(self.pages) - 1):
            first, second = self.pages[pos:pos+2]
            if (second.number != first.number + 1 or first.number < bounds[0][0]
                    or second.number > bounds[1][0]):
                continue
            a, b = first.body_bounds or (0, len(first.text))
            c, d = second.body_bounds or (0, len(second.text))
            while b > a and first.text[b-1].isspace():
                b -= 1
            while c < d and second.text[c].isspace():
                c += 1
            if a == b or c == d:
                continue
            if pos not in self.boundary_cache:
                joined = first.text[a:b] + "\n" + second.text[c:d]
                self.boundary_cache[pos] = (joined, *normalize_with_offsets(joined))
            joined, normalized, starts, ends = self.boundary_cache[pos]
            cursor = 0
            while (start := normalized.find(target, cursor)) >= 0:
                cursor = start + 1
                end = start + len(target)
                raw_start, raw_end = starts[start], ends[end-1]
                boundary = b-a
                if not raw_start < boundary < raw_end-1:
                    continue
                offsets = [(first, a+raw_start, b), (second, c, c+raw_end-boundary-1)]
                spans = [{
                    "physical_pdf_page": page.number, "printed_page": page.printed_page,
                    "start_offset_page": lo, "end_offset_page": hi,
                    "evidence_text": page.text[lo:hi],
                    "page_text_sha256": self.page_hashes[page.number],
                    "normalization_method": "whitespace_ligatures_hard_hyphens_preserved",
                } for page, lo, hi in offsets]
                if (span_start(spans[0]) < bounds[0] or span_end(spans[-1]) > bounds[1]
                        or normalize_with_offsets("\n".join(s["evidence_text"] for s in spans))[0] != target):
                    continue
                # A substring of an identifier is not a complete source passage.
                if (start and normalized[start-1].isalnum() and target[0].isalnum()
                        or end < len(normalized) and normalized[end].isalnum() and target[-1].isalnum()):
                    continue
                matches.append({
                    **spans[0], "evidence_spans": spans,
                    "span_join_method": "adjacent_pages_exact_source_with_verified_margin_trimming",
                })
        return matches


def anchor_heading(index: PageIndex, paragraphs: list[dict], position: int) -> dict | None:
    """Disambiguate a heading with unique following body text on the same PDF page."""
    heading = paragraphs[position]
    status, spans = index.locate(heading["source_text"])
    if status == "exact_normalized_unique":
        return spans[0]
    for following in paragraphs[position + 1:position + 21]:
        if following["paragraph_kind"] == "heading":
            break
        status, anchors = index.locate(following["source_text"])
        if status != "exact_normalized_unique":
            continue
        anchor = anchors[0]
        _, candidates = index.locate(heading["source_text"], {anchor["physical_pdf_page"]})
        preceding = [s for s in candidates if s["end_offset_page"] <= anchor["start_offset_page"]]
        if len(preceding) == 1:
            return {
                **preceding[0],
                "anchor_body_start_offset_page": anchor["start_offset_page"],
                "anchor_body_evidence_text": anchor["evidence_text"],
                "anchor_method": "heading_plus_unique_following_paragraph_same_pdf_page",
            }
    return None


def span_start(span: dict) -> tuple[int, int]:
    if span.get("evidence_spans"):
        span = span["evidence_spans"][0]
    return span["physical_pdf_page"], span["start_offset_page"]


def span_end(span: dict) -> tuple[int, int]:
    if span.get("evidence_spans"):
        span = span["evidence_spans"][-1]
    return span["physical_pdf_page"], span["end_offset_page"]


def verify_script_layout(
    source: dict, span: dict, geometry: dict[int, CharacterGeometry],
) -> bool:
    """Verify simple right-hand sub/superscripts, never fractions or flattened equations."""
    if (not source.get("math_layout_supported") or not source.get("math_scripts")
            or source.get("math_unsupported") or source.get("embedded_object_types")
            or span.get("evidence_spans")):
        return False
    text, starts, _ = normalize_with_offsets(source["source_text"])
    evidence, evidence_starts, _ = normalize_with_offsets(span["evidence_text"])
    left = [(c, offset) for c, offset in zip(text, starts) if not c.isspace()]
    right = [(c, offset) for c, offset in zip(evidence, evidence_starts) if not c.isspace()]
    if [c for c, _ in left] != [c for c, _ in right]:
        return False
    mapped = [
        (source_offset, geometry.get(span["start_offset_page"] + pdf_offset))
        for (_, source_offset), (_, pdf_offset) in zip(left, right)
    ]
    for script in source["math_scripts"]:
        base = [g for i, g in mapped if script["base_start"] <= i < script["base_end"]]
        raised = [g for i, g in mapped if script["script_start"] <= i < script["script_end"]]
        if not base or not raised or any(g is None for g in base + raised):
            return False
        base_size = max(g.size for g in base if g is not None)
        baseline_glyphs = [g for g in base if g is not None and g.size >= .95 * base_size]
        baseline = sum(g.baseline for g in baseline_glyphs) / len(baseline_glyphs)
        if any(abs(g.baseline - baseline) > .05 * base_size for g in baseline_glyphs):
            return False
        direction = 1 if script["kind"] == "subscript" else -1
        if script["kind"] not in {"subscript", "superscript"}:
            return False
        for glyph in raised:
            if glyph is None or not (
                .4 * base_size <= glyph.size <= .9 * base_size
                and .1 * base_size <= direction * (glyph.baseline - baseline) <= .9 * base_size
                and min(g.left for g in baseline_glyphs) <= glyph.left
            ):
                return False
        script_glyphs = [g for g in raised if g is not None]
        if (
            max(g.baseline for g in script_glyphs) - min(g.baseline for g in script_glyphs)
            > .1 * base_size
            or any(
                following.left < previous.left - .1 * base_size
                or following.left > previous.right + .5 * base_size
                for previous, following in zip(script_glyphs, script_glyphs[1:])
            )
        ):
            return False
        leftmost = min(g.left for g in script_glyphs)
        base_right = max(g.right for g in baseline_glyphs)
        if not base_right - .25 * base_size <= leftmost <= base_right + base_size:
            return False
    return True


def narrow_by_neighbors(
    candidates: list[list[dict]],
    start: Callable[[dict], tuple[int, int]],
    end: Callable[[dict], tuple[int, int]],
    anchor_ok: Callable[[dict], bool] = lambda record: True,
) -> list[list[dict]]:
    """Use independently unique neighboring occurrences, never ordinal pairing."""
    while True:
        claims = Counter(start(items[0]) for items in candidates if len(items) == 1)
        anchors = [
            items[0] if len(items) == 1 and claims[start(items[0])] == 1
            and anchor_ok(items[0]) else None
            for items in candidates
        ]
        following: list[tuple[int, int] | None] = [None] * len(anchors)
        upper = None
        for pos in reversed(range(len(anchors))):
            following[pos] = upper
            if anchors[pos] is not None:
                upper = start(anchors[pos])
        lower = None
        narrowed = []
        for pos, items in enumerate(candidates):
            # Unique passages are anchors, not guesses about serialization order.
            narrowed.append([
                item for item in items
                if (lower is None or start(item) >= lower)
                and (following[pos] is None or end(item) <= following[pos])
            ] if len(items) > 1 else items)
            if anchors[pos] is not None:
                lower = end(anchors[pos])
        if all(len(a) == len(b) for a, b in zip(candidates, narrowed)):
            return narrowed
        candidates = narrowed


def resolve_source_paragraphs(
    index: PageIndex, paragraphs: list[dict], *, provenance_only: bool = False,
    math_matching: bool = False,
) -> list[dict]:
    """Resolve exact occurrences only inside independently verified clause bounds.

    provenance_only measures PDF provenance without requiring a source clause;
    it is a diagnostic and adds technical_qa_eligible separately.
    """
    heading_positions = [
        pos for pos, paragraph in enumerate(paragraphs) if paragraph["paragraph_kind"] == "heading"
    ]
    heading_candidates = []
    for pos in heading_positions:
        anchored = anchor_heading(index, paragraphs, pos)
        heading_candidates.append(
            [anchored] if anchored else index.locate(paragraphs[pos]["source_text"])[1]
        )
    heading_candidates = narrow_by_neighbors(heading_candidates, span_start, span_end)
    headings = {
        pos: matches[0] if len(matches) == 1 else None
        for pos, matches in zip(heading_positions, heading_candidates)
    }
    following = {}
    next_heading = None
    for pos in reversed(range(len(paragraphs))):
        following[pos] = next_heading
        if pos in headings:
            next_heading = pos
    toc_positions: set[int] = set()
    toc_region = None
    if provenance_only and index.pages and not (heading_positions and not headings[heading_positions[0]]):
        # A component without headings (a cover file) ends the TOC region at its last page.
        first = heading_positions[0] if heading_positions else len(paragraphs)
        region_end = (
            span_start(headings[first]) if heading_positions
            else (index.pages[-1].number, len(index.pages[-1].text))
        )
        window = ((index.pages[0].number, 0), region_end)
        contents = [
            pos for pos in range(first)
            if normalize_with_offsets(paragraphs[pos]["source_text"])[0].lower() == "contents"
        ]
        if len(contents) == 1:
            status, found = index.locate(paragraphs[contents[0]]["source_text"], bounds=window)
            if status == "exact_normalized_unique":
                toc_region = (span_end(found[0]), window[1])
                toc_positions = {
                    pos for pos in range(contents[0] + 1, first)
                    if str(paragraphs[pos].get("source_style") or "").lower().startswith("toc")
                }
    candidates, contexts = [], []
    active = None
    active_position = None
    for pos, paragraph in enumerate(paragraphs):
        if pos in headings:
            active = headings[pos]
            active_position = pos
        upper_heading = headings.get(following[pos])
        upper = span_start(upper_heading) if upper_heading else (
            (index.pages[-1].number, len(index.pages[-1].text))
            if following[pos] is None and index.pages else None
        )
        lower = span_end(active) if active else (
            (index.pages[0].number, 0) if provenance_only and index.pages else None
        )
        bounds = (lower, upper) if lower and upper and lower <= upper else None
        is_toc_style = str(paragraph.get("source_style") or "").lower().startswith("toc")
        spatial = paragraph.get("math_requires_layout_verification")
        can_verify_layout = math_matching and paragraph.get("math_layout_supported")
        if (paragraph.get("embedded_object_types") or paragraph.get("math_unsupported")
                or (spatial and not can_verify_layout)):
            matches = []
        elif provenance_only and is_toc_style and not active:
            # Strict and leader matching are both confined to the verified PDF TOC region.
            bounds = toc_region if pos in toc_positions else None
            matches = []
            if bounds:
                matches = index.locate(paragraph["source_text"], bounds=bounds)[1]
                row = split_toc_row(paragraph["source_text"])
                if not matches and row:
                    matches = index.locate_toc_row(*row, bounds)
        elif pos in headings:
            matches = [active] if active and bounds else []
        elif bounds and (paragraph["clause"] or provenance_only):
            _, matches = index.locate(paragraph["source_text"], bounds=bounds)
            if not matches:
                matches = index.locate_across_pages(paragraph["source_text"], bounds)
            if (not matches and math_matching and paragraph.get("math_spans")
                    and not paragraph.get("math_unsupported")):
                matches = index.locate_math(
                    paragraph["source_text"], paragraph["math_spans"], bounds,
                )
        else:
            matches = []
        if spatial:
            matches = [
                {**match, "math_layout_verified": True,
                 "math_layout_method": "pdf_glyph_script_geometry_v1"}
                for match in matches if index.verify_math_layout(paragraph, match)
            ]
        candidates.append(matches)
        contexts.append({
            "heading_physical_pdf_page": active["physical_pdf_page"] if active else None,
            "heading_start_offset_page": active["start_offset_page"] if active else None,
            "heading_end_offset_page": active["end_offset_page"] if active else None,
            "heading_evidence_text": active["evidence_text"] if active else None,
            "heading_source_paragraph_index": (
                paragraphs[active_position]["source_paragraph_index"]
                if active and active_position is not None else None
            ),
            "heading_anchor_method": (
                active.get("anchor_method", "exact_heading_with_ordered_heading_context")
                if active else None
            ),
            "clause_end_physical_pdf_page": upper[0] if bounds else None,
            "clause_end_offset_page": upper[1] if bounds else None,
            "section_verified_on_pdf": bool(bounds and (paragraph["clause"] or provenance_only)),
            "candidate_occurrences": len(matches),
        })
    resolved = narrow_by_neighbors(candidates, span_start, span_end)
    records = []
    for paragraph, context, matches in zip(paragraphs, contexts, resolved):
        unique = matches[0] if len(matches) == 1 else {}
        accepted = bool(unique and context["section_verified_on_pdf"])
        status = (
            "exact_clause_context_occurrence" if accepted else
            "embedded_object_not_verified" if paragraph.get("embedded_object_types") else
            "equation_structure_not_verified" if (
                paragraph.get("math_unsupported") or paragraph.get("math_requires_layout_verification")
            ) else
            "section_heading_not_verified" if not context["section_verified_on_pdf"] else
            "ambiguous_multiple_occurrences" if len(matches) > 1 else "unmapped_within_clause"
        )
        records.append({
            **paragraph, **context, **unique,
            "match_status": status, "accepted_for_review": accepted,
            "mapping_method": "verified_clause_bounds_and_exact_neighbor_context",
            "mapping_confidence": 1.0 if accepted else None,
            "rejection_reason": "" if accepted else status,
            "pdf_provenance_verified": accepted,
            "technical_qa_eligible": bool(
                accepted and paragraph["clause"]
                and not str(paragraph.get("source_style") or "").lower().startswith("toc")
            ),
        })
    # Reject all claimants, including partial overlaps such as a cell value
    # mistakenly located inside another source paragraph.
    ordered = sorted(
        (r for r in records if r["accepted_for_review"]), key=span_start,
    )
    previous = None
    collisions = set()
    for record in ordered:
        if previous is not None and span_start(record) < span_end(previous):
            collisions.update((previous["source_paragraph_index"], record["source_paragraph_index"]))
        if previous is None or span_end(record) > span_end(previous):
            previous = record
    for record in records:
        if record["source_paragraph_index"] in collisions:
            record.update(
                accepted_for_review=False, mapping_confidence=None,
                pdf_provenance_verified=False, technical_qa_eligible=False,
                match_status="source_span_collision", rejection_reason="source_span_collision",
            )
    return records


def _markdown_character_transformations(text: str, source: dict) -> list[dict] | None:
    """Require every character difference to have explicit DOCX character support."""
    markdown, md_starts, md_ends = normalize_with_offsets(text)
    original, starts, ends = normalize_with_offsets(source["source_text"])
    if markdown == original:
        return []
    if len(markdown) != len(original):
        return None
    hyphens = set(source.get("nobreak_hyphen_offsets", []))
    symbols = {
        symbol["offset"]: symbol
        for symbol in json.loads(source.get("symbol_chars") or "[]")
    }
    transformations = []
    for pos, (md_char, source_char) in enumerate(zip(markdown, original)):
        if md_char == source_char:
            continue
        offset = starts[pos]
        symbol = symbols.get(offset)
        if md_char == "\u2011" and source_char == "-" and offset in hyphens:
            rule = "word_nonbreaking_hyphen"
        elif symbol and source_char == chr(int(symbol["code"], 16)) and md_char == (
            VERIFIED_SYMBOL_MAP.get((symbol["font"], int(symbol["code"], 16)))
        ):
            rule = "word_symbol_font"
        else:
            return None
        transformations.append({
            "rule": rule,
            "markdown_start": md_starts[pos], "markdown_end": md_ends[pos],
            "source_start": offset, "source_end": ends[pos],
            "markdown_text": text[md_starts[pos]:md_ends[pos]],
            "source_text": source["source_text"][offset:ends[pos]],
        })
    return transformations


def markdown_source_transformations(text: str, source: dict) -> list[dict] | None:
    transformations = _markdown_character_transformations(text, source)
    if transformations is not None or not len(source.get("math_spans", [])):
        return transformations
    original, starts, ends = normalize_with_offsets(source["source_text"])
    symbols = {
        symbol["offset"]: symbol
        for symbol in json.loads(source.get("symbol_chars") or "[]")
    }
    hyphens = set(source.get("nobreak_hyphen_offsets", []))
    equation_at = [
        next((i for i, (a, b) in enumerate(source["math_spans"])
              if a <= start and end <= b), None)
        for start, end in zip(starts, ends)
    ]
    pattern = []
    for pos, char in enumerate(original):
        in_math = equation_at[pos] is not None
        if in_math and (pos == 0 or equation_at[pos - 1] != equation_at[pos]):
            pattern.append(r"\s*")
        if in_math and char.isspace():
            continue
        alternatives = {char}
        symbol = symbols.get(starts[pos])
        if char == "-" and starts[pos] in hyphens:
            alternatives.add("\u2011")
        if symbol and char == chr(int(symbol["code"], 16)):
            decoded = VERIFIED_SYMBOL_MAP.get((symbol["font"], int(symbol["code"], 16)))
            if decoded:
                alternatives.add(decoded)
        pattern.append("(?:" + "|".join(re.escape(c) for c in sorted(alternatives)) + ")")
        if in_math:
            pattern.append(r"\s*")
    if not re.fullmatch("".join(pattern), normalize_with_offsets(text)[0]):
        return None
    return [{
        "rule": "office_math_whitespace_with_source_characters",
        "markdown_start": 0, "markdown_end": len(text),
        "source_start": 0, "source_end": len(source["source_text"]),
        "markdown_text": text, "source_text": source["source_text"],
    }]


def align_markdown_occurrences(blocks: list[dict], records: list[dict]) -> list[dict | None]:
    # The broad lookup only proposes candidates; the source-aware check authorizes each alias.
    lookup_characters = {code: decoded for (font, code), decoded in VERIFIED_SYMBOL_MAP.items()}
    lookup_characters[ord("\u2011")] = "-"
    by_text: dict[str, list[dict]] = defaultdict(list)
    by_math: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        key = normalize_with_offsets(record["source_text"])[0].translate(lookup_characters)
        by_text[key].append(record)
        if len(record.get("math_spans", [])):
            by_math[key.replace(" ", "")].append(record)
    cached: dict[str, list[dict]] = {}
    candidates = []
    for block in blocks:
        text = normalize_with_offsets(block["markdown_text"])[0]
        if text not in cached:
            key = text.translate(lookup_characters)
            possible = {
                record["source_paragraph_index"]: record
                for record in by_text.get(key, []) + by_math.get(key.replace(" ", ""), [])
            }
            cached[text] = [
                record for record in possible.values()
                if markdown_source_transformations(text, record) is not None
            ]
        candidates.append(cached[text])
    candidates = narrow_by_neighbors(
        candidates,
        lambda r: (r["source_paragraph_index"], 0),
        lambda r: (r["source_paragraph_index"] + 1, 0),
        lambda r: r["accepted_for_review"],
    )
    claims = Counter(items[0]["source_paragraph_index"] for items in candidates if len(items) == 1)
    return [
        items[0] if len(items) == 1 and items[0]["accepted_for_review"]
        and claims[items[0]["source_paragraph_index"]] == 1 else None
        for items in candidates
    ]


def load_verified_manifest(path: Path, root: Path) -> list[dict]:
    """Validate acquisition schema, all artifact hashes and frozen part/PDF identity."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {
            "document_id", "release", "series", "specification_type", "specification_number",
            "specification_title", "specification_version", "markdown_paths",
            "original_archive_path", "original_archive_sha256", "canonical_source_path",
            "canonical_source_sha256", "canonical_pdf_path", "canonical_pdf_sha256",
            "canonical_pdf_page_count", "official_archive_url", "verification_status",
        }
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Acquisition manifest missing columns: {sorted(missing)}")
        rows = list(reader)
    if not rows:
        raise ValueError("Acquisition manifest has no records.")
    ids = set()
    for row in rows:
        if row["document_id"] in ids:
            raise ValueError(f"Duplicate document ID: {row['document_id']}")
        ids.add(row["document_id"])
        if row["verification_status"] != "verified_exact_match":
            raise ValueError(f"Unverified document: {row['document_id']}")
        for field in ("document_id", "release", "series", "specification_title"):
            if not row[field].strip():
                raise ValueError(f"Blank {field}")
        if not row["specification_number"].startswith(row["series"] + "."):
            raise ValueError("Specification/series conflict")
        if row["release"] != f"Release {row['specification_version'].split('.')[0]}":
            raise ValueError("Release/version conflict")
        from urllib.parse import urlparse
        url = urlparse(row["official_archive_url"])
        if url.scheme != "https" or url.hostname != "www.3gpp.org":
            raise ValueError("Unapproved or missing official archive URL")
        sources = json.loads(row["canonical_source_path"])
        source_hashes = json.loads(row["canonical_source_sha256"])
        if not sources or {Path(p).name for p in sources} != set(source_hashes):
            raise ValueError("Source paths/hash inventory mismatch")
        artifacts = [
            (row["original_archive_path"], row["original_archive_sha256"]),
            (row["canonical_pdf_path"], row["canonical_pdf_sha256"]),
            *((source, source_hashes[Path(source).name]) for source in sources),
        ]
        for name, expected in artifacts:
            local = root / name
            if not HASH.fullmatch(expected) or not local.is_file():
                raise ValueError(f"Missing artifact or invalid hash: {name}")
            if sha256_file(local) != expected:
                raise ValueError(f"Artifact hash mismatch: {name}")
        with fitz.open(root / row["canonical_pdf_path"]) as pdf:
            if len(pdf) != int(row["canonical_pdf_page_count"]):
                raise ValueError("Canonical PDF page count mismatch")
    return rows


EXTRACTOR_V1 = "docx-extractor-v1"
EXTRACTOR_V2 = "docx-extractor-v2"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
# Selected Adobe Symbol mappings: unicode.org/Public/MAPPINGS/VENDORS/ADOBE/symbol.txt.
# The private-use prefix is Word's encoding; other fonts/codes stay undecoded.
VERIFIED_SYMBOL_MAP = {
    ("Symbol", 0xF0A3): "\u2264", ("Symbol", 0xF0B3): "\u2265", ("Symbol", 0xF0B1): "\u00b1",
    ("Symbol", 0xF0B4): "\u00d7", ("Symbol", 0xF0AE): "\u2192", ("Symbol", 0xF0AC): "\u2190",
    ("Symbol", 0xF0B0): "\u00b0", ("Symbol", 0xF0A5): "\u221e",
    ("Symbol", 0xF044): "\u2206", ("Symbol", 0xF06D): "\u03bc",
    ("Symbol", 0xF02D): "\u2212", ("Symbol", 0xF0AB): "\u2194",
    ("Symbol", 0x00A3): "\u2264",
}
# Math objects that add visible characters beyond m:t, which are not reconstructed.
UNSUPPORTED_MATH = {"nary", "rad", "acc", "bar", "groupChr", "box", "borderBox", "eqArr", "m", "phant"}
SPATIAL_MATH = UNSUPPORTED_MATH | {
    "sSub", "sSup", "sSubSup", "sPre", "f", "limLow", "limUpp",
}


def paragraph_content_v2(node) -> dict:
    """Source-order text with non-breaking hyphens, w:sym characters and Office Math spans."""
    parts: list[str] = []
    length = 0
    math_spans: list[list[int]] = []
    math_scripts: list[dict] = []
    symbols: list[dict] = []
    hyphens: list[int] = []
    embedded_object_types: list[str] = []
    stats = {
        "nobreak_hyphens": 0, "math_unsupported": False,
        "math_requires_layout_verification": False,
        "math_layout_supported": True,
    }

    def emit(value: str):
        nonlocal length
        parts.append(value)
        length += len(value)

    def walk(element, in_math: bool):
        for child in element:
            tag = child.tag
            local = tag.split("}")[-1] if isinstance(tag, str) else ""
            if tag == qn("w:t") or tag == qn("m:t"):
                value = child.text or ""
                if tag == qn("w:t") and any("\uf000" <= c <= "\uf0ff" for c in value):
                    props = child.getparent().find(qn("w:rPr"))
                    fonts = props.find(qn("w:rFonts")) if props is not None else None
                    if (fonts is not None and fonts.get(qn("w:ascii"))
                            and fonts.get(qn("w:ascii")) == fonts.get(qn("w:hAnsi"))
                            and not fonts.get(qn("w:asciiTheme"))
                            and not fonts.get(qn("w:hAnsiTheme"))
                            and props.find(qn("w:cs")) is None
                            and props.find(qn("w:rtl")) is None):
                        font = fonts.get(qn("w:hAnsi"))
                        for offset, char in enumerate(value):
                            if "\uf000" <= char <= "\uf0ff":
                                symbols.append({
                                    "font": font, "code": f"{ord(char):04X}",
                                    "offset": length + offset,
                                    "decoded": VERIFIED_SYMBOL_MAP.get((font, ord(char))),
                                    "origin": "explicit_word_run_font",
                                })
                emit(value)
            elif tag == qn("w:tab"):
                emit("\t")
            elif tag == qn("w:br"):
                emit("\n")
            elif tag == qn("w:noBreakHyphen"):
                stats["nobreak_hyphens"] += 1
                hyphens.append(length)
                emit("-")
            elif tag == "{urn:schemas-microsoft-com:office:office}OLEObject":
                embedded_object_types.append(child.get("ProgID") or "unknown")
            elif tag == qn("w:sym"):
                font = child.get(qn("w:font")) or ""
                code = int(child.get(qn("w:char")) or "0", 16)
                symbols.append({
                    "font": font, "code": f"{code:04X}", "offset": length,
                    "decoded": VERIFIED_SYMBOL_MAP.get((font, code)),
                })
                emit(chr(code))
            elif tag == qn("m:oMath"):
                start = length
                walk(child, True)
                math_spans.append([start, length])
            elif in_math and tag in {qn("m:sSub"), qn("m:sSup"), qn("m:sSubSup")}:
                stats["math_requires_layout_verification"] = True
                ranges = {}
                for item in child:
                    name = item.tag.split("}")[-1]
                    start = length
                    walk(item, True)
                    if name in {"e", "sub", "sup"}:
                        ranges[name] = (start, length)
                base = ranges.get("e")
                if not base or base[0] == base[1]:
                    stats["math_layout_supported"] = False
                required = {"sSub": {"sub"}, "sSup": {"sup"}, "sSubSup": {"sub", "sup"}}[local]
                for name, kind in (("sub", "subscript"), ("sup", "superscript")):
                    if name not in required:
                        continue
                    script = ranges.get(name)
                    if script and base and script[0] < script[1]:
                        math_scripts.append({
                            "kind": kind, "base_start": base[0], "base_end": base[1],
                            "script_start": script[0], "script_end": script[1],
                        })
                    else:
                        stats["math_layout_supported"] = False
            elif in_math and tag == qn("m:d"):
                props = child.find(qn("m:dPr"))
                def char(name, default):
                    node = props.find(qn(f"m:{name}")) if props is not None else None
                    value = node.get(qn("m:val")) if node is not None else None
                    return default if value is None else value
                elements = child.findall(qn("m:e"))
                emit(char("begChr", "("))
                for number, item in enumerate(elements):
                    if number:
                        emit(char("sepChr", "|"))
                    walk(item, True)
                emit(char("endChr", ")"))
            else:
                if in_math and local in UNSUPPORTED_MATH and tag.startswith("{" + M_NS):
                    stats["math_unsupported"] = True
                if in_math and local in SPATIAL_MATH and tag.startswith("{" + M_NS):
                    stats["math_requires_layout_verification"] = True
                    stats["math_layout_supported"] = False
                walk(child, in_math)

    walk(node, False)
    raw = "".join(parts)
    lead = len(raw) - len(raw.lstrip())
    text = raw.strip()
    spans = [[max(a - lead, 0), min(b - lead, len(text))] for a, b in math_spans]
    spans = [[a, b] for a, b in spans if a < b]
    for symbol in symbols:
        symbol["offset"] -= lead
    for script in math_scripts:
        for key in ("base_start", "base_end", "script_start", "script_end"):
            script[key] -= lead
    return {
        "text": text, "math_spans": spans, "symbols": symbols, **stats,
        "math_scripts": math_scripts,
        "nobreak_hyphen_offsets": [offset - lead for offset in hyphens],
        "embedded_object_types": embedded_object_types,
    }


def docx_paragraphs(path: Path, extractor: str = EXTRACTOR_V2) -> list[dict]:
    """Preserve body order; use DOCX heading styles, never numeric text alone."""
    document = Document(path)
    styles = {p._p: p.style.name for p in document.paragraphs if p.style}
    rows = []
    current_clause = current_title = ""
    ordinal = 0
    for node in document.element.body.iter(qn("w:p")):
        if extractor == EXTRACTOR_V2:
            content = paragraph_content_v2(node)
            text = content["text"]
        else:
            content = {
                "math_spans": [], "symbols": [], "nobreak_hyphens": 0,
                "nobreak_hyphen_offsets": [], "embedded_object_types": [],
                "math_unsupported": False,
            }
            text = "".join(
                "\t" if item.tag == qn("w:tab") else
                "\n" if item.tag == qn("w:br") else item.text or ""
                for item in node.iter()
                if item.tag in {qn("w:t"), qn("w:tab"), qn("w:br")}
            ).strip()
        if not text:
            continue
        style = styles.get(node, "")
        is_table = any(parent.tag == qn("w:tbl") for parent in node.iterancestors())
        heading = bool(re.fullmatch(r"Heading \d+", style))
        heading_text = normalize_evidence_text(text)
        match = CLAUSE.match(heading_text) if heading else None
        annex = ANNEX.fullmatch(heading_text) if heading else None
        if heading:
            if annex:
                current_clause, current_title = annex.group(1), annex.group(2)
            elif match:
                current_clause, current_title = match.group(1), match.group(2)
            elif CLAUSE_NUMBER.fullmatch(heading_text):
                current_clause, current_title = heading_text, ""
            else:
                current_clause, current_title = "", text
            ordinal = 0
        else:
            ordinal += 1
        rows.append({
            "source_paragraph_index": len(rows) + 1,
            "source_text": text,
            "paragraph_kind": "heading" if heading else "table_cell" if is_table else "paragraph",
            "source_style": style,
            "clause": current_clause,
            "section_name": current_title,
            "paragraph_name": None,
            "paragraph_ordinal_in_section": ordinal,
            "paragraph_label": f"Source paragraph {len(rows) + 1}",
            "paragraph_label_method": "derived_docx_body_ordinal_not_source_name",
            "heading_source_text": text if heading else "",
            "extractor_version": EXTRACTOR_V2 if extractor == EXTRACTOR_V2 else EXTRACTOR_V1,
            "math_spans": content["math_spans"],
            "math_unsupported": content["math_unsupported"],
            "math_requires_layout_verification": content.get("math_requires_layout_verification", False),
            "math_layout_supported": content.get("math_layout_supported", False),
            "math_scripts": content.get("math_scripts", []),
            "nobreak_hyphen_count": content["nobreak_hyphens"],
            "nobreak_hyphen_offsets": content["nobreak_hyphen_offsets"],
            "embedded_object_types": content["embedded_object_types"],
            "symbol_chars": json.dumps(content["symbols"]) if content["symbols"] else "",
        })
    return rows


def verify_internal_identity(path: Path, row: dict, cover_title: str | None) -> None:
    document = Document(path)
    header_parts = []
    for section in document.sections:
        for header in (section.header, section.first_page_header, section.even_page_header):
            header_parts.extend(p.text for p in header.paragraphs)
            header_parts.extend(c.text for t in header.tables for r in t.rows for c in r.cells)
    # Cover identity/title must be checked separately from running headers.
    from g3pp_benchmark.ingestion.canonical_sources import verify_docx_metadata
    check = verify_docx_metadata(
        path, row["specification_number"], row["specification_type"],
        cover_title, row["specification_version"], row["release"],
    )
    if check.verification_status != "verified_exact_match":
        raise ValueError(f"{path.name}: {check.verification_status}")
    expected = (row["specification_type"], row["specification_number"], row["specification_version"])
    identities = set(HEADER.findall("\n".join(header_parts)))
    if identities and identities != {expected}:
        raise ValueError(f"Cross-version or conflicting running-header identity in {path.name}")
    releases = set(re.findall(r"(?m)^\s*Release (\d+)\s*$", "\n".join(header_parts)))
    if releases and releases != {row["release"].removeprefix("Release ")}:
        raise ValueError(f"Conflicting release headers in {path.name}")


def rebuild_grounding(
    root: Path, output: Path, *, provenance_diagnostic: bool = False,
    extractor: str = EXTRACTOR_V2, math_matching: bool = False,
    only_sources: set[str] | None = None,
) -> dict:
    with ExitStack() as resources:
        return _rebuild_grounding(
            root, output, resources, provenance_diagnostic, extractor, math_matching, only_sources,
        )


def _rebuild_grounding(
    root: Path, output: Path, resources: ExitStack, provenance_diagnostic: bool = False,
    extractor: str = EXTRACTOR_V2, math_matching: bool = False,
    only_sources: set[str] | None = None,
) -> dict:
    """Audit frozen pilot and emit a new run without modifying historical artifacts."""
    minimum_coverage = 0.95
    root = root.resolve()
    rows = load_verified_manifest(root / "data/input/source_manifest.csv", root)
    conversion_path = root / "data/interim/pilot_conversion_results.json"
    conversion = json.loads(conversion_path.read_text(encoding="utf-8"))
    if output.exists():
        raise FileExistsError(f"Refusing to overwrite grounding run: {output}")
    output.mkdir(parents=True)
    with (root / "data/input/source_manifest_draft.csv").open(encoding="utf-8", newline="") as stream:
        draft = {Path(r["markdown_path"]).resolve(): r for r in csv.DictReader(stream)}
    pages_out, passages_out, clauses_out, summaries, markdown_summaries = [], [], [], [], []
    markdown_stream = resources.enter_context(
        (output / "markdown_pdf_alignment.jsonl").open("x", encoding="utf-8")
    )
    for row in rows:
        spec = row["specification_number"]
        if only_sources is not None and not any(
            Path(p).name in only_sources for p in json.loads(row["canonical_source_path"])
        ):
            continue
        parts = [
            p for p in conversion["source_conversions"]
            if p["specification_number"] == spec
            and p["specification_version"] == row["specification_version"]
        ]
        paths = {Path(p).name: root / p for p in json.loads(row["canonical_source_path"])}
        if {p["source_filename"] for p in parts} != set(paths):
            raise ValueError(f"Conversion part inventory mismatch: {spec}")
        # This is the order used by the frozen assembly, not newly inferred clause order.
        parts.sort(key=lambda p: p["source_filename"])
        hashes = json.loads(row["canonical_source_sha256"])
        offset = 0
        total_chars = accepted_chars = 0
        doc_passages = []
        with fitz.open(root / row["canonical_pdf_path"]) as pdf:
            for part in parts:
                source = paths[part["source_filename"]]
                if only_sources is not None and source.name not in only_sources:
                    offset += part["runs"][0]["pdf_page_count"]
                    continue
                if sha256_file(source) != part["source_sha256"]:
                    raise ValueError("Conversion source hash mismatch")
                runs = part["runs"]
                if (len(runs) != 2 or runs[0]["pdf_page_count"] != runs[1]["pdf_page_count"]
                        or runs[0]["page_text_sha256"] != runs[1]["page_text_sha256"]):
                    raise ValueError("Unstable or incomplete conversion")
                count = runs[0]["pdf_page_count"]
                cover = len(parts) == 1 or "_cover." in source.name
                verify_internal_identity(source, row, row["specification_title"] if cover else None)
                located_pages = []
                base = {
                    key: row[key] for key in (
                        "document_id", "release", "series", "specification_type",
                        "specification_number", "specification_version", "specification_title",
                        "official_archive_url", "official_document_url", "original_archive_sha256",
                        "canonical_pdf_path", "canonical_pdf_sha256",
                    )
                }
                base.update({
                    "document_name": row["specification_title"],
                    "source_filename": source.name,
                    "canonical_source_path": str(source.relative_to(root)),
                    "source_sha256": hashes[source.name],
                    "pdf_artifact_type": "locally_generated_not_official_pdf",
                })
                for local in range(count):
                    page = pdf[offset + local]
                    stable_hash = digest_text(normalize_evidence_text(page.get_text(sort=True)))
                    if stable_hash != runs[0]["page_text_sha256"][local]:
                        raise ValueError("Frozen component/page ordering or page text hash mismatch")
                    text = extract_evidence_page_text(page)
                    body_bounds = evidence_body_bounds(page, text)
                    normalized, starts, ends = normalize_with_offsets(text)
                    printed = detect_printed_page(page)
                    located_pages.append(LocatedPage(offset + local + 1, printed, text, normalized, starts, ends))
                    pages_out.append({
                        **base, "physical_pdf_page": offset + local + 1,
                        "pdf_page_index": offset + local, "component_pdf_page": local + 1,
                        "printed_page": printed, "page_text": text,
                        "page_text_sha256": digest_text(text),
                        "text_extraction_method": "pymupdf_text_sort_false",
                        "body_start_offset": body_bounds[0],
                        "body_end_offset": body_bounds[1],
                    })
                    located_pages[-1].body_bounds = (
                        pages_out[-1]["body_start_offset"], pages_out[-1]["body_end_offset"],
                    )
                index = PageIndex(
                    located_pages, geometry_provider=lambda number: extract_character_geometry(pdf[number - 1]),
                )
                paragraphs = docx_paragraphs(source, extractor)
                component_records = []
                for resolved in resolve_source_paragraphs(
                    index, paragraphs, provenance_only=provenance_diagnostic,
                    math_matching=math_matching,
                ):
                    length = len(normalize_with_offsets(resolved["source_text"])[0])
                    total_chars += length
                    accepted_chars += length if resolved["accepted_for_review"] else 0
                    evidence_id = "EV-" + digest_text(
                        f"{row['document_id']}:{source.name}:{resolved['source_paragraph_index']}:"
                        f"{row['canonical_pdf_sha256']}"
                    )[:24]
                    record = {
                        **base, **resolved, "evidence_id": evidence_id, "review_status": "pending",
                        "occurrence_id": (
                            digest_text(
                                f"{row['canonical_pdf_sha256']}:{span_start(resolved)}:{span_end(resolved)}"
                            ) if resolved["accepted_for_review"] else None
                        ),
                    }
                    doc_passages.append(record)
                    component_records.append(record)
                    if resolved["paragraph_kind"] == "heading":
                        clauses_out.append(record)
                markdown_paths = [
                    Path(p) for p in json.loads(row["markdown_paths"])
                    if Path(p).stem == source.stem
                ]
                if len(markdown_paths) != 1:
                    raise ValueError(f"Missing or ambiguous Markdown companion: {source.name}")
                md = markdown_paths[0]
                registered = draft.get(md.resolve())
                if (not registered or registered["markdown_sha256"] != sha256_file(md)
                        or registered["specification_number"] != spec
                        or registered["specification_version"] != row["specification_version"]):
                    raise ValueError(f"Markdown registration/hash/version mismatch: {md}")
                md_total = md_accepted = md_blocks = md_matched_blocks = 0
                blocks = read_markdown_blocks(md.read_text(encoding="utf-8"))
                aligned = align_markdown_occurrences(blocks, component_records)
                for block, source_record in zip(blocks, aligned):
                    text = normalize_with_offsets(block["markdown_text"])[0]
                    matched = source_record is not None
                    source_record = source_record or {}
                    md_total += len(text)
                    md_accepted += len(text) if matched else 0
                    md_blocks += 1
                    md_matched_blocks += int(matched)
                    fields = (
                        "evidence_id", "physical_pdf_page", "printed_page", "clause",
                        "section_name", "paragraph_name", "paragraph_label",
                        "start_offset_page", "end_offset_page", "evidence_text", "page_text_sha256",
                        "source_paragraph_index", "occurrence_id", "normalization_method",
                        "evidence_spans", "span_join_method",
                        "pdf_provenance_verified", "technical_qa_eligible",
                    )
                    markdown_stream.write(json.dumps({
                        **base, **block, "markdown_path": str(md),
                        "markdown_sha256": registered["markdown_sha256"],
                        **{key: source_record.get(key) for key in fields},
                        "accepted_for_review": matched,
                        "mapping_method": "markdown_neighbor_context_to_verified_docx_pdf_occurrence",
                        "markdown_source_transformations": (
                            markdown_source_transformations(block["markdown_text"], source_record)
                            if matched else None
                        ),
                        "rejection_reason": "" if matched else "no_unique_fully_grounded_source_paragraph",
                    }, ensure_ascii=False) + "\n")
                markdown_summaries.append({
                    "specification_number": spec, "markdown_filename": md.name,
                    "visible_blocks": md_blocks, "accepted_blocks": md_matched_blocks,
                    "eligible_characters": md_total, "accepted_characters": md_accepted,
                    "coverage": md_accepted / md_total if md_total else 0.0,
                })
                offset += count
            if only_sources is None and offset != len(pdf):
                raise ValueError(f"Unaccounted canonical pages: {spec}")
        passages_out.extend(doc_passages)
        summaries.append({
            "specification_number": spec, "version": row["specification_version"],
            "pages": offset, "source_paragraphs": len(doc_passages),
            "accepted_for_review": sum(p["accepted_for_review"] for p in doc_passages),
            "unresolved": sum(not p["accepted_for_review"] for p in doc_passages),
            "source_character_coverage": accepted_chars / total_chars if total_chars else 0,
            "eligible_characters": total_chars, "accepted_characters": accepted_chars,
        })
    markdown_stream.close()
    pd.DataFrame(pages_out).to_parquet(output / "page_text.parquet", index=False)
    pd.DataFrame(passages_out).to_parquet(output / "paragraph_provenance.parquet", index=False)
    pd.DataFrame(clauses_out).to_parquet(output / "clause_page_map.parquet", index=False)
    with (output / "evidence_passages.jsonl").open("x", encoding="utf-8") as accepted, (
        output / "unresolved_passages.jsonl"
    ).open("x", encoding="utf-8") as rejected:
        for passage in passages_out:
            stream = accepted if passage["accepted_for_review"] else rejected
            stream.write(json.dumps(passage, ensure_ascii=False) + "\n")
    summary = {
        "documents": summaries, "minimum_coverage": minimum_coverage,
        "markdown_fragments": markdown_summaries,
        "scope": "three-document pilot; no questions; no gold",
        "normalization": (
            "whitespace and ligatures; hard hyphens preserved; discretionary soft-hyphen "
            "linebreak removal only with exact source support"
        ),
        "coverage_denominator": "all nonempty DOCX body paragraphs including tables/front matter",
        "evidence_unit": (
            "single page slice, or evidence_spans containing every slice of an exact "
            "two-adjacent-page source paragraph; top-level span describes first page only"
        ),
        "markdown_alignment_gate": (
            "pass" if all(s["coverage"] >= minimum_coverage for s in markdown_summaries) else "fail"
        ),
        "extractor_version": extractor, "math_matching": math_matching,
        "matcher_version": "clause-matcher-v5-verified-script-layout",
        "markdown_matcher_version": "source-supported-character-equivalence-v3",
        "only_sources": sorted(only_sources) if only_sources else None,
        "diagnostic": "pdf_provenance_without_clause_requirement" if provenance_diagnostic else None,
        "gold_ready": False,
        "source_coverage_passed": all(s["source_character_coverage"] >= minimum_coverage for s in summaries),
        "manifest_sha256": sha256_file(root / "data/input/source_manifest.csv"),
        "conversion_record_sha256": sha256_file(conversion_path),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (output / "grounding_report.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>Grounding audit</title>"
        "<h1>Paragraph provenance audit — not gold</h1>"
        "<p>Exact full-paragraph occurrences within verified clause bounds; neighboring "
        "source context resolves repetitions. Span collisions and ambiguous occurrences "
        "require review. Paragraph names are null unless source-defined; ordinals "
        "are derived labels. Prior Markdown alignment failure is not waived.</p>"
        "<pre>" + html.escape(json.dumps(summary, indent=2)) + "</pre>",
        encoding="utf-8",
    )
    return summary
