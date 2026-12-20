"""Extract visible paragraph/cell blocks without changing their technical content."""

from html.parser import HTMLParser
import re


class VisibleBlocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, list[str], dict]] = []
        self.ignored = 0
        self.blocks: list[dict] = []
        self.tables: list[dict] = []
        self.cells: list[dict] = []
        self.table_count = 0
        self.outside: list[str] = []

    def flush_outside(self) -> None:
        for paragraph in re.split(r"\n\s*\n", "".join(self.outside)):
            self.emit("plain_markdown", [paragraph], {})
        self.outside.clear()

    def emit(self, tag: str, parts: list[str], context: dict) -> None:
        text = "".join(parts).strip()
        if text:
            self.blocks.append({**context, "markdown_block_index": len(self.blocks) + 1,
                                "markdown_element": tag, "markdown_text": text})
        parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "style", "script"}:
            self.ignored += 1
        if self.ignored:
            return
        if not self.stack and tag in {"table", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.flush_outside()
        if tag == "table":
            self.table_count += 1
            self.tables.append({"index": self.table_count, "row": 0, "column": 0, "cell": None})
        elif tag == "tr" and self.tables:
            self.tables[-1]["row"] += 1
            self.tables[-1]["column"] = 0
        if tag in {"td", "th"}:
            if not self.tables:
                self.table_count += 1
                self.tables.append({"index": self.table_count, "row": 1, "column": 0, "cell": None})
            table = self.tables[-1]
            table["column"] += 1
            cell = {
                "table_index": table["index"], "table_row_index": table["row"],
                "table_column_index": table["column"], "table_cell_tag": tag,
                "table_cell_scope": dict(attrs).get("scope"),
                "table_colspan": dict(attrs).get("colspan", "1"),
                "table_rowspan": dict(attrs).get("rowspan", "1"),
                "parts": [],
            }
            self.cells.append(cell)
            table["cell"] = cell
        if tag in {"p", "td", "th", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            if self.stack:
                self.emit(*self.stack[-1])
            cell = self.tables[-1]["cell"] if self.tables else None
            if cell and tag == "p":
                cell["parts"].append("\n")
            context = {key: value for key, value in cell.items() if key != "parts"} if cell else {}
            self.stack.append((tag, [], context))
        elif tag == "br" and self.stack:
            self.stack[-1][1].append("\n")
            if self.tables and self.tables[-1]["cell"]:
                self.tables[-1]["cell"]["parts"].append("\n")

    def handle_endtag(self, tag):
        if tag in {"head", "style", "script"}:
            self.ignored -= 1
            return
        if self.ignored:
            return
        if self.stack and self.stack[-1][0] == tag:
            self.emit(*self.stack.pop())
        if tag in {"td", "th"} and self.tables:
            self.tables[-1]["cell"] = None
        if tag == "table" and self.tables:
            self.tables.pop()

    def handle_data(self, text):
        if not self.ignored and self.stack:
            self.stack[-1][1].append(text)
            if self.tables and self.tables[-1]["cell"]:
                self.tables[-1]["cell"]["parts"].append(text)
        elif not self.ignored:
            self.outside.append(text)

    def contextual_blocks(self) -> list[dict]:
        self.flush_outside()
        rows: dict[tuple[int, int], list[str]] = {}
        headers: dict[int, list[str]] = {}
        for cell in self.cells:
            text = " ".join("".join(cell["parts"]).split())
            rows.setdefault((cell["table_index"], cell["table_row_index"]), []).append(text)
            if cell["table_cell_tag"] == "th":
                headers.setdefault(cell["table_index"], []).append(text)
        for block in self.blocks:
            if "table_index" in block:
                block["table_row_texts"] = rows[block["table_index"], block["table_row_index"]]
                block["table_header_texts"] = headers.get(block["table_index"], [])
        return self.blocks


def read_markdown_blocks(text: str) -> list[dict]:
    if re.search(r"<(?:html|p|table|tr|td|th|thead|tbody|tfoot|h[1-6]|li)\b", text, re.IGNORECASE):
        parser = VisibleBlocks()
        parser.feed(text)
        parser.close()
        return parser.contextual_blocks()
    return [
        {"markdown_block_index": index + 1, "markdown_element": "plain_markdown",
         "markdown_text": paragraph.strip()}
        for index, paragraph in enumerate(text.split("\n\n")) if paragraph.strip()
    ]
