"""Conservative clause-heading detection for extracted page text."""

import re
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field


class ClauseHeading(BaseModel):
    """A heading-like clause number and title with page-local text offset."""

    model_config = ConfigDict(extra="forbid")

    clause: str
    title: str
    start_offset_page: int = Field(ge=0)


_HEADING = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(\d+(?:\.\d+){0,5})[.)]?\s+([^\n].*?)\s*$"
)


def parse_clause_headings(page_text: str) -> list[ClauseHeading]:
    """Find numbered heading candidates without inferring absent clause labels."""
    headings: list[ClauseHeading] = []
    offset = 0
    for line in page_text.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        match = _HEADING.match(content)
        if match:
            title = match.group(2).strip()
            if title and not re.fullmatch(r"[\d\s.,;:()/-]+", title):
                headings.append(
                    ClauseHeading(
                        clause=match.group(1),
                        title=title,
                        start_offset_page=offset + match.start(1),
                    )
                )
        offset += len(line)
    return headings


def map_offsets_to_clause(
    start_offset_page: int, headings: Iterable[ClauseHeading]
) -> ClauseHeading | None:
    """Return the nearest preceding clause heading, if one is known."""
    preceding = [
        heading for heading in headings if heading.start_offset_page <= start_offset_page
    ]
    return max(preceding, key=lambda heading: heading.start_offset_page, default=None)
