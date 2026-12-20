"""Conservative text normalization for exact evidence matching."""

import re

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}


def normalize_evidence_text(text: str) -> str:
    """Normalize whitespace and Unicode presentation ligatures only."""
    for ligature, expanded in _LIGATURES.items():
        text = text.replace(ligature, expanded)
    return re.sub(r"\s+", " ", text).strip()


def locate_normalized_span(needle: str, haystack: str) -> tuple[int, int] | None:
    """Locate a normalized span and map its offsets back to the original text."""
    normalized, source_offsets = _normalize_with_offsets(haystack)
    target = normalize_evidence_text(needle)
    if not target:
        return None
    start = normalized.find(target)
    if start < 0:
        return None
    end = start + len(target)
    return source_offsets[start], source_offsets[end - 1] + 1


def _normalize_with_offsets(text: str) -> tuple[str, list[int]]:
    characters: list[str] = []
    offsets: list[int] = []
    previous_was_whitespace = False
    for source_index, character in enumerate(text):
        expanded = _LIGATURES.get(character, character)
        if expanded.isspace():
            if characters and not previous_was_whitespace:
                characters.append(" ")
                offsets.append(source_index)
            previous_was_whitespace = True
            continue
        characters.extend(expanded)
        offsets.extend([source_index] * len(expanded))
        previous_was_whitespace = False

    if characters and characters[-1] == " ":
        characters.pop()
        offsets.pop()
    if characters and characters[0] == " ":
        characters.pop(0)
        offsets.pop(0)
    return "".join(characters), offsets
