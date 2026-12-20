import csv
import json
from pathlib import Path

import fitz
import pytest
from docx import Document
from docx.oxml import parse_xml

from g3pp_benchmark.ingestion.grounding import (
    LocatedPage, PageIndex, docx_paragraphs, load_verified_manifest,
    normalize_with_offsets, verify_internal_identity, anchor_heading,
    rebuild_grounding, digest_text, paragraph_content_v2,
    resolve_source_paragraphs, align_markdown_occurrences,
)
from g3pp_benchmark.ingestion.pdf_parser import detect_printed_page
from g3pp_benchmark.ingestion.pdf_parser import evidence_body_bounds, extract_evidence_page_text
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.ingestion.markdown_blocks import read_markdown_blocks


def test_visible_markdown_blocks_preserve_table_structure_without_duplication():
    blocks = read_markdown_blocks(
        "<html><head><style>invisible</style></head><body>"
        "<table><tr><td><p>Parameter X</p><p>12 ms</p></td>"
        "<td>Value Y</td></tr></table><p>Not <b>optional</b>.</p></body></html>"
    )
    assert [b["markdown_text"] for b in blocks] == [
        "Parameter X", "12 ms", "Value Y", "Not optional."
    ]


def test_standalone_table_preserves_cells_rows_and_explicit_headers():
    blocks = read_markdown_blocks(
        '<table><tr><th scope="col">Parameter</th><th scope="col">Value</th></tr>'
        '<tr><td>Alpha</td><td>42</td></tr><tr><td>Beta</td><td>42</td></tr></table>'
    )
    assert [b["markdown_text"] for b in blocks] == ["Parameter", "Value", "Alpha", "42", "Beta", "42"]
    assert blocks[3]["table_row_texts"] == ["Alpha", "42"]
    assert blocks[5]["table_row_texts"] == ["Beta", "42"]
    assert blocks[3]["table_header_texts"] == ["Parameter", "Value"]
    assert blocks[3]["table_column_index"] == 2
    assert read_markdown_blocks("<table><tr><td>42</td></tr></table>")[0]["markdown_text"] == "42"
    assert read_markdown_blocks("<table><tr><td>42</td></tr></table>")[0]["table_header_texts"] == []


def test_standalone_table_does_not_hide_surrounding_prose_from_denominator():
    blocks = read_markdown_blocks("Before.\n\n<table><tr><td>42</td></tr></table>\n\nAfter.")
    assert [b["markdown_text"] for b in blocks] == ["Before.", "42", "After."]


def test_table_paragraphs_keep_separated_row_context():
    blocks = read_markdown_blocks("<table><tr><td><p>Alpha</p><p>42</p></td></tr></table>")
    assert blocks[0]["table_row_texts"] == ["Alpha 42"]


def located(number: int, text: str) -> LocatedPage:
    normalized, starts, ends = normalize_with_offsets(text)
    return LocatedPage(number, None, text, normalized, starts, ends)


def test_full_passage_offsets_and_no_shingle_false_acceptance():
    raw = "Header\nThe ﬁxed syn\u00ad\nthetic parameter is 12 ms.\nFooter"
    index = PageIndex([located(42, raw)])
    status, spans = index.locate("The fixed synthetic parameter is 12 ms.")
    assert status == "exact_normalized_unique"
    span = spans[0]
    assert span["normalization_method"] == "source_supported_soft_hyphen_linebreak"
    assert span["physical_pdf_page"] == 42
    assert raw[span["start_offset_page"]:span["end_offset_page"]] == span["evidence_text"]
    assert index.locate("The fixed synthetic parameter is 13 ms.")[0] == "unmapped"
    assert index.locate("The fixed synthetic parameter is 12 ms. Extra unsupported fact.")[0] == "unmapped"


def test_duplicate_text_does_not_get_first_page_by_default():
    index = PageIndex([located(1, "The timer expires after twelve ticks."),
                       located(2, "The timer expires after twelve ticks.")])
    assert index.locate("The timer expires after twelve ticks.")[0] == "ambiguous_multiple_occurrences"


def source_paragraphs(*texts: str) -> list[dict]:
    clause = ""
    paragraphs = []
    for pos, text in enumerate(texts):
        heading = text.startswith(("1 ", "2 "))
        if heading:
            clause = text.split()[0]
        paragraphs.append({
            "source_text": text, "source_paragraph_index": pos + 1,
            "clause": clause, "paragraph_kind": "heading" if heading else "paragraph",
        })
    return paragraphs


def test_short_repeated_cells_resolve_through_neighbors_and_keep_markdown_occurrence():
    texts = ("1 Parameters", "Alpha", "42", "Beta", "42", "End of table.")
    raw = "\n".join(texts)
    records = resolve_source_paragraphs(PageIndex([located(1, raw)]), source_paragraphs(*texts))
    cells = [r for r in records if r["source_text"] == "42"]
    assert all(r["accepted_for_review"] for r in records)
    assert [r["start_offset_page"] for r in cells] == [raw.index("42"), raw.rindex("42")]
    blocks = read_markdown_blocks(
        "<table><tr><td>Alpha</td><td>42</td></tr>"
        "<tr><td>Beta</td><td>42</td></tr></table>"
    )
    aligned = align_markdown_occurrences(blocks, records)
    assert aligned[1] is cells[0]
    assert aligned[3] is cells[1]
    # A bare repeated cell has no independently identifying context.
    assert align_markdown_occurrences(read_markdown_blocks("<table><tr><td>42</td></tr></table>"), records) == [None]


def test_clause_bounds_disambiguate_repeats_on_same_page():
    texts = ("1 First", "Same passage.", "2 Second", "Same passage.")
    raw = "\n".join(texts)
    records = resolve_source_paragraphs(PageIndex([located(1, raw)]), source_paragraphs(*texts))
    assert all(r["accepted_for_review"] for r in records)
    assert records[1]["start_offset_page"] == raw.index("Same passage.")
    assert records[3]["start_offset_page"] == raw.rindex("Same passage.")


def test_missing_next_clause_anchor_cannot_supply_a_verified_boundary():
    records = resolve_source_paragraphs(
        PageIndex([located(1, "1 First\nA unique passage.")]),
        source_paragraphs("1 First", "A unique passage.", "2 Missing heading"),
    )
    assert not any(r["accepted_for_review"] for r in records)


def test_source_span_collision_rejects_every_claimant():
    records = resolve_source_paragraphs(
        PageIndex([located(1, "1 First\nDuplicated source passage.")]),
        source_paragraphs("1 First", "Duplicated source passage.", "Duplicated source passage."),
    )
    assert all(r["rejection_reason"] == "source_span_collision" for r in records[1:])
    assert not any(r["accepted_for_review"] for r in records[1:])


def test_ambiguous_repetitions_are_not_paired_by_source_order():
    records = resolve_source_paragraphs(
        PageIndex([located(1, "1 First\n42\n42")]), source_paragraphs("1 First", "42", "42"),
    )
    assert not any(r["accepted_for_review"] for r in records[1:])


def test_cross_page_source_passage_keeps_independent_page_offsets():
    a = located(3, "Header\n1 First\nThe procedure continues\nRelease 19")
    b = located(4, "Header\non the following physical page.\nRelease 19")
    a.body_bounds = (a.text.index("1 First"), a.text.index("\nRelease"))
    b.body_bounds = (b.text.index("on the"), b.text.index("\nRelease"))
    text = "The procedure continues on the following physical page."
    records = resolve_source_paragraphs(PageIndex([a, b]), source_paragraphs("1 First", text))
    assert records[1]["accepted_for_review"]
    spans = records[1]["evidence_spans"]
    assert [s["physical_pdf_page"] for s in spans] == [3, 4]
    for span, page in zip(spans, [a, b]):
        assert page.text[span["start_offset_page"]:span["end_offset_page"]] == span["evidence_text"]
    assert normalize_with_offsets("\n".join(s["evidence_text"] for s in spans))[0] == text
    index = PageIndex([a, b])
    assert not index.locate_across_pages(text, ((3, 0), (3, len(a.text))))
    b.number = 5
    assert not PageIndex([a, b]).locate_across_pages(text, ((3, 0), (5, len(b.text))))


def test_cross_page_does_not_skip_intervening_body_text_or_technical_hyphen():
    first = located(1, "The procedure requires")
    second = located(2, "Other body text.\nexplicit approval.")
    assert not PageIndex([first, second]).locate_across_pages(
        "The procedure requires explicit approval.", ((1, 0), (2, len(second.text))),
    )
    first = located(1, "Use NR-")
    second = located(2, "ARFCN.")
    index = PageIndex([first, second])
    assert not index.locate_across_pages("Use NRARFCN.", ((1, 0), (2, len(second.text))))
    assert index.locate_across_pages("Use NR-ARFCN.", ((1, 0), (2, len(second.text))))


def test_margin_trimming_keeps_same_numeric_value_in_body():
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((280, 30), "42")
    page.insert_text((72, 120), "42")
    page.insert_text((72, 150), "Body text.")
    page.insert_text((72, 815), "Release 19")
    text = extract_evidence_page_text(page)
    start, end = evidence_body_bounds(page, text)
    assert text[start:end] == "42\nBody text.\n"
    pdf.close()


@pytest.mark.parametrize("text,needle", [("42.5", "42"), ("NR-ARFCN", "NR"), ("3.42", "42")])
def test_short_matches_cannot_change_numeric_or_identifier_boundaries(text, needle):
    assert PageIndex([located(1, text)]).locate(needle)[0] == "unmapped"


def test_technical_hyphen_is_preserved_across_layout_linebreak():
    assert normalize_with_offsets("NR-\nARFCN")[0] != normalize_with_offsets("NRARFCN")[0]
    index = PageIndex([located(1, "The parameter is NR-\nARFCN.")])
    assert index.locate("The parameter is NR-ARFCN.")[0] == "exact_normalized_unique"
    assert index.locate("The parameter is NRARFCN.")[0] == "unmapped"
    assert PageIndex([located(1, "A syn-\nthetic value.")]).locate("A synthetic value.")[0] == "unmapped"


def test_short_heading_requires_exact_following_paragraph_not_toc_guess():
    index = PageIndex([
        located(1, "1 Scope\n5\n2 References\n7"),
        located(5, "1 Scope\nThis unique synthetic paragraph defines the scope."),
    ])
    paragraphs = [
        {"source_text": "1 Scope", "clause": "1", "paragraph_kind": "heading"},
        {"source_text": "This unique synthetic paragraph defines the scope.",
         "clause": "1", "paragraph_kind": "paragraph"},
    ]
    heading = anchor_heading(index, paragraphs, 0)
    assert heading["physical_pdf_page"] == 5
    assert heading["evidence_text"] == "1 Scope"
    assert "unique synthetic paragraph" in heading["anchor_body_evidence_text"]


def test_numeric_clause_suffix_is_not_a_whole_heading_match():
    index = PageIndex([located(3, "14.1 General system behavior")])
    assert index.locate("4.1 General system behavior")[0] == "unmapped"

def test_source_heading_styles_not_numeric_tables_or_toc(tmp_path: Path):
    doc = Document()
    doc.add_paragraph("5 Fake table of contents entry .... 20")
    doc.add_heading("5 Genuine section", level=1)
    doc.add_paragraph("The synthetic timer expires after twelve ticks.")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "9 Numeric value not a heading"
    path = tmp_path / "test.docx"
    doc.save(path)
    records = docx_paragraphs(path)
    assert records[0]["clause"] == ""
    assert records[-1]["clause"] == "5"
    assert records[-1]["paragraph_kind"] == "table_cell"
    assert all(r["paragraph_name"] is None for r in records)


def test_annex_and_number_only_headings_preserve_source_clause_identity(tmp_path):
    doc = Document()
    doc.add_heading("Annex A (informative):\nChange history", 1)
    doc.add_paragraph("A recorded change.")
    doc.add_heading("12.1.9", 2)
    doc.add_paragraph("Number-only section body.")
    doc.add_heading("Foreword", 1)
    doc.add_paragraph("Unnumbered front matter.")
    path = tmp_path / "headings.docx"
    doc.save(path)
    rows = docx_paragraphs(path)
    assert [r["clause"] for r in rows] == ["A", "A", "12.1.9", "12.1.9", "", ""]
    assert rows[0]["section_name"] == "Change history"
    assert rows[2]["section_name"] == ""
    assert rows[4]["section_name"] == "Foreword"


def test_heading_sequence_resolves_toc_repetitions_without_neighbor_body():
    pages = [
        located(1, "1 First\n2 Second\n3 Third"),
        located(2, "1 First\nUnique introduction paragraph."),
        located(3, "2 Second\n3 Third\nRepeated text."),
    ]
    paragraphs = source_paragraphs("1 First", "Unique introduction paragraph.",
                                   "2 Second", "3 Third", "Repeated text.")
    # The fixture helper recognizes only clauses 1 and 2.
    paragraphs[3].update(paragraph_kind="heading", clause="3")
    paragraphs[4]["clause"] = "3"
    records = resolve_source_paragraphs(PageIndex(pages), paragraphs)
    assert all(r["accepted_for_review"] for r in records)
    assert records[2]["physical_pdf_page"] == 3
    assert records[3]["physical_pdf_page"] == 3


def test_printed_header_page_is_not_physical_page():
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((290, 32), "117")
    page.insert_text((72, 90), "9 Example numeric body text")
    assert detect_printed_page(page) == "117"
    page.insert_text((290, 810), "118")
    assert detect_printed_page(page) is None
    doc.close()


def test_conflicting_running_version_is_rejected(tmp_path: Path):
    doc = Document()
    doc.add_paragraph("3GPP TS 38.001 V19.0.0")
    doc.add_paragraph("(Release 19)")
    doc.sections[0].header.paragraphs[0].text = "3GPP TS 38.001 V18.0.0"
    path = tmp_path / "wrong.docx"
    doc.save(path)
    row = {"specification_number": "38.001", "specification_type": "TS",
           "specification_version": "19.0.0", "release": "Release 19"}
    with pytest.raises(ValueError, match="Cross-version"):
        verify_internal_identity(path, row, None)


def test_acquisition_manifest_checks_hashes_before_readiness(tmp_path: Path):
    source = tmp_path / "fixture.docx"
    source.write_bytes(b"synthetic test source")
    archive = tmp_path / "fixture.zip"
    archive.write_bytes(b"synthetic test archive")
    pdf_path = tmp_path / "fixture.pdf"
    pdf = fitz.open()
    pdf.new_page()
    pdf.save(pdf_path)
    pdf.close()
    row = {
        "document_id": "DOC-fixture", "release": "Release 19", "series": "38",
        "specification_type": "TS", "specification_number": "38.001",
        "specification_version": "19.0.0", "specification_title": "Synthetic only",
        "markdown_paths": "[]", "original_archive_path": str(archive),
        "original_archive_sha256": sha256_file(archive),
        "canonical_source_path": json.dumps([str(source)]),
        "canonical_source_sha256": json.dumps({source.name: sha256_file(source)}),
        "canonical_pdf_path": str(pdf_path), "canonical_pdf_sha256": sha256_file(pdf_path),
        "canonical_pdf_page_count": "1", "official_archive_url": "https://www.3gpp.org/",
        "verification_status": "verified_exact_match",
    }
    manifest = tmp_path / "manifest.csv"
    with manifest.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        writer.writeheader()
        writer.writerow(row)
    assert len(load_verified_manifest(manifest, tmp_path)) == 1
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        load_verified_manifest(manifest, tmp_path)


@pytest.mark.parametrize("split_page", [False, True])
@pytest.mark.parametrize("equivalent_hyphen", [False, True])
def test_end_to_end_paragraph_provenance_and_markdown_hash_gate(
    tmp_path: Path, split_page, equivalent_hyphen,
):
    inputs = tmp_path / "data/input"
    interim = tmp_path / "data/interim"
    inputs.mkdir(parents=True)
    interim.mkdir(parents=True)
    source = tmp_path / "fixture.docx"
    doc = Document()
    for text in ("3GPP TS 38.001 V19.0.0", "Technical Specification Group Radio Access Network;",
                 "Synthetic procedure", "(Release 19)"):
        doc.add_paragraph(text)
    doc.add_heading("1 Synthetic scope", 1)
    body = "The synthetic procedure uses precisely twelve timer ticks."
    if equivalent_hyphen:
        body += " BS type 1-H."
        before, after = body.split("-")
        paragraph = doc.add_paragraph(before)
        paragraph.add_run()._r.append(parse_xml(f"<w:noBreakHyphen {NS}/>"))
        paragraph.add_run(after)
    else:
        doc.add_paragraph(body)
    doc.save(source)
    pdf_path = tmp_path / "fixture.pdf"
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 90), "1 Synthetic scope")
    if split_page:
        prefix, suffix = body.split("precisely ")
        page.insert_text((72, 130), prefix)
        page = pdf.new_page()
        page.insert_text((72, 90), "precisely " + suffix)
    else:
        page.insert_text((72, 130), body)
    stable_hashes = [digest_text(" ".join(p.get_text(sort=True).split())) for p in pdf]
    page_count = len(pdf)
    pdf.save(pdf_path)
    pdf.close()
    archive = tmp_path / "fixture.zip"
    import zipfile
    with zipfile.ZipFile(archive, "w") as z:
        z.write(source, source.name)
    markdown = tmp_path / "fixture.md"
    markdown_body = body.replace("-", "\u2011") if equivalent_hyphen else body
    markdown.write_text(f"<p>{markdown_body}</p>")
    row = {
        "document_id": "DOC-fixture", "release": "Release 19", "series": "38",
        "specification_type": "TS", "specification_number": "38.001",
        "specification_version": "19.0.0", "specification_title": "Synthetic procedure",
        "markdown_paths": json.dumps([str(markdown)]),
        "original_archive_path": str(archive), "original_archive_sha256": sha256_file(archive),
        "canonical_source_path": json.dumps([str(source)]),
        "canonical_source_sha256": json.dumps({source.name: sha256_file(source)}),
        "canonical_pdf_path": str(pdf_path), "canonical_pdf_sha256": sha256_file(pdf_path),
        "canonical_pdf_page_count": str(page_count), "official_archive_url": "https://www.3gpp.org/",
        "official_document_url": "", "verification_status": "verified_exact_match",
    }
    with (inputs / "source_manifest.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=row)
        writer.writeheader()
        writer.writerow(row)
    registered = {
        "markdown_path": str(markdown), "markdown_sha256": sha256_file(markdown),
        "specification_number": "38.001", "specification_version": "19.0.0",
    }
    with (inputs / "source_manifest_draft.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=registered)
        writer.writeheader()
        writer.writerow(registered)
    run = {"pdf_page_count": page_count, "page_text_sha256": stable_hashes}
    (interim / "pilot_conversion_results.json").write_text(json.dumps({
        "source_conversions": [{
            "specification_number": "38.001", "specification_version": "19.0.0",
            "source_filename": source.name, "source_sha256": sha256_file(source),
            "runs": [run, run],
        }]
    }))
    out = tmp_path / "audit"
    summary = rebuild_grounding(tmp_path, out)
    assert summary["markdown_alignment_gate"] == "pass"
    assert summary["gold_ready"] is False
    records = [json.loads(line) for line in (out / "evidence_passages.jsonl").read_text().splitlines()]
    evidence = next(r for r in records if r["source_text"] == body)
    assert evidence["section_name"] == "Synthetic scope"
    assert evidence["clause"] == "1"
    assert evidence["paragraph_name"] is None
    assert evidence["source_filename"] == source.name
    assert evidence["physical_pdf_page"] == 1
    assert evidence["source_sha256"] == sha256_file(source)
    import pandas as pd
    from g3pp_benchmark.ingestion.pdf_parser import extract_pdf_pages
    from g3pp_benchmark.schemas.documents import PageRecord
    from g3pp_benchmark.schemas.evidence import EvidenceRecord
    from g3pp_benchmark.validation.evidence_validator import validate_evidence_record
    from g3pp_benchmark.utils.text_normalization import normalize_evidence_text
    persisted = pd.read_parquet(out / "page_text.parquet").iloc[0].to_dict()
    page_record = PageRecord(**{k: persisted[k] for k in (
        "document_id", "pdf_page_index", "physical_pdf_page", "printed_page",
        "page_text", "page_text_sha256", "canonical_pdf_sha256",
    )})
    assert page_record.page_text == extract_pdf_pages(pdf_path, "DOC-fixture")[0].page_text
    evidence_record = EvidenceRecord(**{
        k: evidence[k] for k in EvidenceRecord.model_fields if k in evidence
    }, normalized_text=normalize_evidence_text(evidence["evidence_text"]))
    validate_evidence_record(evidence_record, page_record)
    aligned = json.loads((out / "markdown_pdf_alignment.jsonl").read_text().splitlines()[0])
    assert aligned["occurrence_id"] == evidence["occurrence_id"]
    from g3pp_benchmark.validation.diagnostic import validate_markdown_source
    assert not validate_markdown_source(aligned, evidence)
    assert bool(aligned["markdown_source_transformations"]) == equivalent_hyphen
    assert aligned["markdown_text"] == markdown_body
    if split_page:
        assert len(evidence["evidence_spans"]) == 2
        assert aligned["evidence_spans"] == evidence["evidence_spans"]
        assert normalize_with_offsets("\n".join(
            s["evidence_text"] for s in evidence["evidence_spans"]
        ))[0] == body
    with fitz.open(pdf_path) as pdf:
        text = pdf[0].get_text(sort=False)
        assert text[evidence["start_offset_page"]:evidence["end_offset_page"]] == evidence["evidence_text"]
    with pytest.raises(FileExistsError):
        rebuild_grounding(tmp_path, out)
    markdown.write_text("Changed source: another version.")
    with pytest.raises(ValueError, match="Markdown registration/hash/version mismatch"):
        rebuild_grounding(tmp_path, tmp_path / "changed-audit")


LEADER = "." * 20


def toc_case(pdf_rows: str, source_rows: list[tuple[str, str]], body: str = "1 Scope\nBody text."):
    """Contents title, TOC rows, then the first verified heading."""
    raw = f"Contents\n{pdf_rows}\n{body}"
    paragraphs = [{"source_text": "Contents", "source_paragraph_index": 1, "clause": "",
                   "paragraph_kind": "paragraph", "source_style": "TT"}]
    for number, (text, style) in enumerate(source_rows, 2):
        paragraphs.append({"source_text": text, "source_paragraph_index": number, "clause": "",
                           "paragraph_kind": "paragraph", "source_style": style})
    paragraphs += [
        {"source_text": "1 Scope", "source_paragraph_index": 90, "clause": "1",
         "paragraph_kind": "heading", "source_style": "Heading 1"},
        {"source_text": "Body text.", "source_paragraph_index": 91, "clause": "1",
         "paragraph_kind": "paragraph", "source_style": "Normal"},
    ]
    return raw, resolve_source_paragraphs(PageIndex([located(2, raw)]), paragraphs, provenance_only=True)


def test_toc_leader_between_entry_and_reference_keeps_raw_evidence():
    raw, records = toc_case(f"3.1 Definitions {LEADER} 42", [("3.1\tDefinitions\t42", "toc 2")])
    row = records[1]
    assert row["pdf_provenance_verified"] and not row["technical_qa_eligible"]
    assert row["normalization_method"] == "toc_row_dot_leader_between_entry_and_page_reference"
    assert row["evidence_text"] == f"3.1 Definitions {LEADER} 42"
    assert raw[row["start_offset_page"]:row["end_offset_page"]] == row["evidence_text"]
    assert row["physical_pdf_page"] == 2


def test_same_text_and_reference_outside_toc_style_is_not_leader_normalized():
    _, records = toc_case(f"3.1 Definitions {LEADER} 42", [("3.1\tDefinitions\t42", "Normal")])
    assert not records[1]["pdf_provenance_verified"]


def test_leader_rule_is_confined_to_the_verified_toc_region():
    # A body row with the same text and leader after the first heading is out of region.
    body = f"1 Scope\n3.1 Definitions {LEADER} 42"
    _, records = toc_case("Nothing relevant", [("3.1\tDefinitions\t42", "toc 2")], body)
    assert not records[1]["pdf_provenance_verified"]


def test_duplicate_body_occurrence_does_not_hijack_or_block_toc_row():
    body = "1 Scope\n3.1 Definitions 42"
    _, records = toc_case(f"3.1 Definitions {LEADER} 42", [("3.1\tDefinitions\t42", "toc 2")], body)
    assert records[1]["pdf_provenance_verified"]
    assert records[1]["evidence_text"] == f"3.1 Definitions {LEADER} 42"


def test_duplicate_toc_rows_in_region_are_ambiguous_and_rejected():
    rows = f"3.1 Definitions {LEADER} 42\n3.1 Definitions {LEADER} 42"
    _, records = toc_case(rows, [("3.1\tDefinitions\t42", "toc 2")])
    assert not records[1]["pdf_provenance_verified"]


def test_mismatched_page_reference_is_rejected():
    _, records = toc_case(f"3.1 Definitions {LEADER} 42", [("3.1\tDefinitions\t43", "toc 2")])
    assert not records[1]["pdf_provenance_verified"]


def test_literal_ellipsis_is_never_treated_as_a_leader():
    _, records = toc_case(
        "3.1 Definitions ... 42", [("3.1\tDefinitions\t42", "toc 2")],
    )
    assert not records[1]["pdf_provenance_verified"]
    _, records = toc_case(
        f"3.1 Range 1...5 {LEADER} 42", [("3.1\tRange 1 5\t42", "toc 2")],
    )
    assert not records[1]["pdf_provenance_verified"]


def test_toc_region_in_a_heading_less_cover_component_ends_at_its_last_page():
    raw = f"Contents\n3.1 Definitions {LEADER} 42"
    paragraphs = [
        {"source_text": "Contents", "source_paragraph_index": 1, "clause": "",
         "paragraph_kind": "paragraph", "source_style": "TT"},
        {"source_text": "3.1\tDefinitions\t42", "source_paragraph_index": 2, "clause": "",
         "paragraph_kind": "paragraph", "source_style": "toc 2"},
    ]
    records = resolve_source_paragraphs(PageIndex([located(1, raw)]), paragraphs, provenance_only=True)
    assert records[1]["pdf_provenance_verified"]
    assert not records[1]["technical_qa_eligible"]


NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)


def para(inner: str):
    return parse_xml(f"<w:p {NS}>{inner}</w:p>")


def run(text: str) -> str:
    return f"<w:r><w:t xml:space='preserve'>{text}</w:t></w:r>"


def test_extractor_v2_preserves_non_breaking_hyphen_confirmed_example():
    node = para(run("BS type 1") + "<w:r><w:noBreakHyphen/></w:r>" + run("H TAB connector"))
    content = paragraph_content_v2(node)
    assert content["text"] == "BS type 1-H TAB connector"
    assert content["nobreak_hyphens"] == 1
    raw = "using BS type 1-C antenna or BS type 1-H TAB connector"
    assert PageIndex([located(1, raw)]).locate(content["text"])[0] == "exact_normalized_unique"


def test_symbol_font_character_is_kept_and_decoded_only_when_mapping_is_verified():
    node = para(
        run("f_offset ") + "<w:r><w:sym w:font='Symbol' w:char='F0A3'/></w:r>"
        + "<w:r><w:sym w:font='Wingdings' w:char='F0E0'/></w:r>"
    )
    content = paragraph_content_v2(node)
    assert content["text"] == "f_offset \uf0a3\uf0e0"
    assert [s["decoded"] for s in content["symbols"]] == ["\u2264", None]
    assert PageIndex([located(1, "x f_offset \uf0a3\uf0e0 y")]).locate(content["text"])[0] == "exact_normalized_unique"


def test_markdown_equivalence_requires_source_character_metadata():
    record = {
        "source_text": "BS type 1-H \uf0a3 12",
        "source_paragraph_index": 1, "accepted_for_review": True,
        "nobreak_hyphen_offsets": [9],
        "symbol_chars": json.dumps([
            {"font": "Symbol", "code": "F0A3", "offset": 12, "decoded": "\u2264"},
        ]),
    }
    block = {"markdown_text": "BS type 1\u2011H \u2264 12"}
    assert align_markdown_occurrences([block], [record]) == [record]
    assert align_markdown_occurrences([block], [{**record, "nobreak_hyphen_offsets": []}]) == [None]
    assert align_markdown_occurrences([block], [{**record, "symbol_chars": ""}]) == [None]
    forged = {**record, "symbol_chars": json.dumps([
        {"font": "Wingdings", "code": "F0A3", "offset": 12, "decoded": "\u2264"},
    ])}
    assert align_markdown_occurrences([block], [forged]) == [None]
    for wrong in ("BS type 1H \u2264 12", "BS type 1-H \u2265 12", "BS type 1-H \u2264 13"):
        assert align_markdown_occurrences([{"markdown_text": wrong}], [record]) == [None]
    duplicate = {**record, "source_paragraph_index": 2}
    assert align_markdown_occurrences([block], [record, duplicate]) == [None]
    assert align_markdown_occurrences([block], [{**record, "accepted_for_review": False}]) == [None]


def test_extracted_character_offsets_refer_to_trimmed_source_text():
    content = paragraph_content_v2(para(
        run("  BS type 1") + "<w:r><w:noBreakHyphen/></w:r>" + run("H ")
        + "<w:r><w:sym w:font='Symbol' w:char='F0A3'/></w:r>" + run(" 12  ")
    ))
    assert content["text"] == "BS type 1-H \uf0a3 12"
    assert content["nobreak_hyphen_offsets"] == [9]
    assert content["symbols"][0]["offset"] == 12


@pytest.mark.parametrize("font", ["Symbol", "Wingdings", None])
def test_private_use_text_requires_explicit_matching_run_font(font):
    properties = (
        f'<w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}"/></w:rPr>' if font else ""
    )
    content = paragraph_content_v2(para(
        run("  Offset ") + f"<w:r>{properties}<w:t>\uf044</w:t></w:r>" + run("f.")
    ))
    record = {
        "source_text": content["text"], "symbol_chars": json.dumps(content["symbols"]),
        "source_paragraph_index": 1, "accepted_for_review": True,
    }
    assert content["text"] == "Offset \uf044f."
    block = {"markdown_text": "Offset \u2206f."}
    assert align_markdown_occurrences([block], [record]) == (
        [record] if font == "Symbol" else [None]
    )
    assert align_markdown_occurrences([{"markdown_text": "Offset f."}], [record]) == [None]


def test_embedded_equation_is_not_accepted_as_its_surrounding_prose():
    content = paragraph_content_v2(para(
        run("The limit is ") + '<w:r><w:object>'
        '<o:OLEObject xmlns:o="urn:schemas-microsoft-com:office:office" ProgID="Equation.3"/>'
        "</w:object></w:r>" + run(" units.")
    ))
    paragraphs = source_paragraphs("1 Scope", content["text"])
    paragraphs[1].update(content, source_text=content["text"])
    record = resolve_source_paragraphs(
        PageIndex([located(1, "1 Scope\n" + content["text"])]), paragraphs,
        math_matching=True,
    )[1]
    assert record["match_status"] == "embedded_object_not_verified"
    assert record["embedded_object_types"] == ["Equation.3"]
    assert not record["accepted_for_review"]


def math(inner: str) -> str:
    return f"<m:oMath>{inner}</m:oMath>"


def mrun(text: str) -> str:
    return f"<m:r><m:t>{text}</m:t></m:r>"


def test_office_math_is_extracted_in_source_order_with_equation_spans():
    node = para(run("where ") + math(
        "<m:sSub><m:e>" + mrun("N") + "</m:e><m:sub>" + mrun("RB") + "</m:sub></m:sSub>"
    ) + run(" is the size."))
    content = paragraph_content_v2(node)
    assert content["text"] == "where NRB is the size."
    assert content["math_spans"] == [[6, 9]]
    assert not content["math_unsupported"]


def test_equation_match_requires_every_symbol_in_order_and_is_unique():
    node = para(run("where ") + math(mrun("NRB")) + run(" is the size."))
    content = paragraph_content_v2(node)
    paragraph = {**content, "source_text": content["text"], "clause": "1", "paragraph_kind": "paragraph",
                 "source_paragraph_index": 2, "source_style": "Normal"}
    heading = {"source_text": "1 Scope", "source_paragraph_index": 1, "clause": "1",
               "paragraph_kind": "heading", "source_style": "Heading 1"}
    def run_on(pdf: str, matching=True):
        index = PageIndex([located(1, "1 Scope\n" + pdf)])
        return resolve_source_paragraphs(index, [heading, paragraph], math_matching=matching)[1]
    ok = run_on("where N RB is the size.")
    assert ok["accepted_for_review"]
    assert ok["normalization_method"] == "office_math_whitespace_insensitive_within_equation"
    assert not run_on("where N RB is the size.", matching=False)["accepted_for_review"]
    assert not run_on("where RB N is the size.")["accepted_for_review"]
    assert not run_on("where N RB \u03bc0 is the size.")["accepted_for_review"]
    assert not run_on("where N RB is the size.\nwhere N RB is the size.")["accepted_for_review"]


def test_markdown_equation_whitespace_preserves_every_symbol_and_surrounding_prose():
    from g3pp_benchmark.ingestion.grounding import markdown_source_transformations
    from g3pp_benchmark.validation.diagnostic import validate_markdown_source

    source = {
        "source_paragraph_index": 1, "source_text": "where NRB is the size.",
        "math_spans": [[6, 9]], "accepted_for_review": True,
    }
    text = "where N RB is the size."
    block = {
        "markdown_text": text,
        "markdown_source_transformations": markdown_source_transformations(text, source),
    }
    assert align_markdown_occurrences([block], [source]) == [source]
    assert not validate_markdown_source(block, source)
    for wrong in ("where N is the size.", "where RB N is the size.", "where N RB isthe size."):
        assert align_markdown_occurrences([{"markdown_text": wrong}], [source]) == [None]
        assert validate_markdown_source({**block, "markdown_text": wrong}, source)
    assert align_markdown_occurrences([block], [{**source, "accepted_for_review": False}]) == [None]
    assert validate_markdown_source(
        {**block, "markdown_source_transformations": []}, source,
    )


def test_unsupported_math_structure_stays_unresolved():
    node = para(run("sum ") + math("<m:nary><m:e>" + mrun("x") + "</m:e></m:nary>"))
    content = paragraph_content_v2(node)
    assert content["math_unsupported"]
    paragraph = {**content, "source_text": content["text"], "clause": "1", "paragraph_kind": "paragraph",
                 "source_paragraph_index": 2, "source_style": "Normal"}
    heading = {"source_text": "1 Scope", "source_paragraph_index": 1, "clause": "1",
               "paragraph_kind": "heading", "source_style": "Heading 1"}
    index = PageIndex([located(1, "1 Scope\nsum \u2211 x")])
    assert not resolve_source_paragraphs(index, [heading, paragraph], math_matching=True)[1]["accepted_for_review"]
    index = PageIndex([located(1, "1 Scope\nsum x")])
    assert not resolve_source_paragraphs(index, [heading, paragraph], math_matching=True)[1]["accepted_for_review"]


def test_flattened_subscript_is_not_structure_evidence_even_on_exact_match():
    content = paragraph_content_v2(para(math(
        "<m:sSub><m:e>" + mrun("N") + "</m:e><m:sub>" + mrun("RB") + "</m:sub></m:sSub>"
    )))
    assert content["math_requires_layout_verification"]
    paragraph = {
        **content, "source_text": content["text"], "clause": "1", "paragraph_kind": "paragraph",
        "source_paragraph_index": 2, "source_style": "Normal",
    }
    heading = {
        "source_text": "1 Scope", "source_paragraph_index": 1, "clause": "1",
        "paragraph_kind": "heading", "source_style": "Heading 1",
    }
    for evidence in ("NRB", "N RB"):
        index = PageIndex([located(1, "1 Scope\n" + evidence)])
        result = resolve_source_paragraphs(index, [heading, paragraph], math_matching=True)[1]
        assert result["match_status"] == "equation_structure_not_verified"
        assert not result["pdf_provenance_verified"]
        assert not result["technical_qa_eligible"]


@pytest.mark.parametrize("script_tag,script_name,direction", [
    ("sSub", "sub", 1), ("sSup", "sup", -1),
])
def test_script_matching_requires_pdf_glyph_layout(script_tag, script_name, direction):
    from g3pp_benchmark.ingestion.pdf_parser import extract_character_geometry
    from g3pp_benchmark.validation.diagnostic import validate_math_layout

    content = paragraph_content_v2(para(run("where ") + math(
        f"<m:{script_tag}><m:e>{mrun('N')}</m:e>"
        f"<m:{script_name}>{mrun('RB')}</m:{script_name}></m:{script_tag}>"
    ) + run(" is the size.")))
    paragraphs = source_paragraphs("1 Scope", content["text"])
    paragraphs[1].update(content, source_text=content["text"])
    for shift, size, horizontal_shift, expected in (
        (direction * 2.5, 6, 0, True),
        (-direction * 2.5, 6, 0, False),
        (0, 10, 0, False),
        (direction * 2.5, 6, 40, False),
    ):
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 50), "1 Scope", fontsize=11)
            page.insert_text((72, 100), "where N", fontsize=10)
            x = 72 + fitz.get_text_length("where N", fontsize=10)
            page.insert_text((x + horizontal_shift, 100 + shift), "RB", fontsize=size)
            after = x + horizontal_shift + fitz.get_text_length("RB", fontsize=size)
            page.insert_text((after, 100), " is the size.", fontsize=10)
            text = page.get_text(sort=False)
            geometry = extract_character_geometry(page)
            index = PageIndex([located(1, text)], geometry_provider=lambda number: geometry)
            result = resolve_source_paragraphs(index, paragraphs, math_matching=True)[1]
            assert result["accepted_for_review"] is expected
            if expected:
                assert result["math_layout_verified"]
                assert not validate_math_layout(result, paragraphs[1], geometry)
                assert validate_math_layout(
                    {**result, "math_layout_method": "text_only"}, paragraphs[1], geometry,
                )
                assert validate_math_layout(result, paragraphs[1], {})
                from dataclasses import replace
                script_offset = result["start_offset_page"] + result["evidence_text"].index("B")
                assert validate_math_layout(result, paragraphs[1], {
                    **geometry,
                    script_offset: replace(geometry[script_offset], left=500, right=505),
                })


def test_combined_subscript_superscript_requires_both_displacements():
    from dataclasses import replace
    from g3pp_benchmark.ingestion.grounding import verify_script_layout
    from g3pp_benchmark.ingestion.pdf_parser import CharacterGeometry

    content = paragraph_content_v2(para(math(
        "<m:sSubSup><m:e>" + mrun("N") + "</m:e><m:sub>" + mrun("i")
        + "</m:sub><m:sup>" + mrun("2") + "</m:sup></m:sSubSup>"
    )))
    source = {**content, "source_text": content["text"]}
    span = {"evidence_text": "Ni2", "start_offset_page": 0}
    glyphs = {
        0: CharacterGeometry(72, 79, 100, 10),
        1: CharacterGeometry(79, 83, 102.5, 6),
        2: CharacterGeometry(79, 83, 97.5, 6),
    }
    assert verify_script_layout(source, span, glyphs)
    assert not verify_script_layout(source, span, {**glyphs, 2: replace(glyphs[2], baseline=102.5)})
    assert not verify_script_layout(source, {**span, "evidence_spans": [span]}, glyphs)


def test_running_footer_is_trimmed_only_through_layout_verified_body_bounds():
    first = located(1, "Body starts and the sentence continues\nVALID FOOTER 7\n")
    second = located(2, "HEADER\nacross the page break and ends.")
    first.body_bounds = (0, len("Body starts and the sentence continues\n"))
    second.body_bounds = (len("HEADER\n"), len(second.text))
    bounds = ((1, 0), (2, len(second.text)))
    text = "Body starts and the sentence continues across the page break and ends."
    assert len(PageIndex([first, second]).locate_across_pages(text, bounds)) == 1
    first.body_bounds = second.body_bounds = None
    assert PageIndex([first, second]).locate_across_pages(text, bounds) == []


def test_layout_whitespace_preserves_punctuation_source_and_raw_footer():
    source = "PDCP SDU size –Timing Advance"
    raw = "PDCP SDU size – Timing Advance\n3GPP TS 38.523-1 V19.0.0 (2025-03)\n1479\nRelease 19"
    page = LocatedPage(1509, "1479", raw, *normalize_with_offsets(raw))
    page.body_bounds = (0, raw.find("\n3GPP TS"))
    result = PageIndex([page]).locate(source)
    assert result[0] == "exact_normalized_unique"
    matches = result[1]
    assert len(matches) == 1
    assert matches[0]["normalization_method"] == "layout_whitespace_around_punctuation"
    assert raw[matches[0]["start_offset_page"]:matches[0]["end_offset_page"]] == "PDCP SDU size – Timing Advance"


def test_layout_whitespace_does_not_remove_running_footer_from_raw_pdf_text():
    source = "A footer-like body sentence"
    raw = "A footer-like body sentence\n3GPP TS 38.523-1 V19.0.0 (2025-03)\n1479\nRelease 19"
    page = LocatedPage(1509, "1479", raw, *normalize_with_offsets(raw))
    page.body_bounds = (0, len("A footer-like body sentence"))
    matches = PageIndex([page]).locate_across_pages(source, ((1509, 0), (1509, len(raw))))
    assert matches == []
    result = PageIndex([page]).locate(source)
    assert result[0] == "exact_normalized_unique"


def test_9078_footer_at_start_of_extraction_preserves_body_and_raw_offsets():
    with fitz.open() as pdf:
        physical = pdf.new_page(width=595.3, height=841.9)
        physical.insert_text((285.75, 822.35), "3GPP", fontsize=9)
        physical.insert_text((106.55, 550), "Note 1: Each PDCP SDU is limited.", fontsize=9)
        physical.insert_text((106.55, 772.35), "PDCP SDU size - Timing Advance", fontsize=9)
        physical.insert_text((50, 50), "3GPP TS 38.523-1 V19.0.0 (2025-03)", fontsize=9)
        physical.insert_text((290, 60), "1479", fontsize=9)
        raw = extract_evidence_page_text(physical)
        raw_hash = digest_text(raw)
        start, end = evidence_body_bounds(physical, raw)
        assert raw[:start] == "3GPP\n"
        assert raw[end:].startswith("3GPP TS 38.523-1")
        assert "PDCP SDU size" in raw[start:end]  # Body text also extends into the lower margin.
        page = located(1509, raw)
        page.body_bounds = (start, end)
        source = "Note 1: Each PDCP SDU is limited.\nPDCP SDU size -Timing Advance"
        status, matches = PageIndex([page]).locate(source, bounds=((1509, start), (1509, end)))
        assert status == "exact_normalized_unique"
        assert len(matches) == 1
        span = matches[0]
        assert span["start_offset_page"] == start
        assert raw[span["start_offset_page"]:span["end_offset_page"]] == span["evidence_text"]
        assert span["page_text_sha256"] == raw_hash
        assert extract_evidence_page_text(physical) == raw
        assert page.text == raw
        footer = next(
            line for block in physical.get_text("dict")["blocks"] for line in block["lines"]
            if "".join(s["text"] for s in line["spans"]) == "3GPP"
        )
        assert footer["bbox"][1] >= physical.rect.height * .88


def test_footer_like_label_in_body_is_not_trimmed_by_text_alone():
    with fitz.open() as pdf:
        physical = pdf.new_page()
        physical.insert_text((72, 300), "3GPP")
        physical.insert_text((72, 320), "A body paragraph.")
        physical.insert_text((72, 340), "Release 19")
        raw = extract_evidence_page_text(physical)
        assert evidence_body_bounds(physical, raw) == (0, len(raw))
