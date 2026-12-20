import hashlib
import runpy
from pathlib import Path

import fitz
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from g3pp_benchmark.ingestion.grounding import EXTRACTOR_V1, EXTRACTOR_V2
from g3pp_benchmark.validation.diagnostic import (
    MATH_METHOD, TOC_METHOD, validate_markdown_source, validate_reconstruction, validate_slices,
)
from g3pp_benchmark.validation.legacy_equations import (
    ImageBlocks, equation_model, equation_region, markdown_image_correspondence,
    partition_evidence, split_model, validate_equation_structure,
)


def test_explicit_linear_fraction_preserves_slash_but_stacked_fraction_stays_unsupported():
    def fraction(kind):
        return parse_xml(
            f'<w:p {nsdecls("w", "m")}><m:oMath><m:f>'
            f'<m:fPr><m:type m:val="{kind}"/></m:fPr>'
            '<m:num><m:r><m:t>a</m:t></m:r></m:num>'
            '<m:den><m:r><m:t>2</m:t></m:r></m:den>'
            '</m:f></m:oMath></w:p>'
        )
    model = equation_model(fraction("lin"))
    assert model["text"] == "a/2"
    assert not model["math_unsupported"]
    stacked = equation_model(fraction("bar"))
    assert not stacked["math_layout_supported"]
    semantic = split_model(model)[1][0]
    for displacement in (0, 4):
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 100), "a/", fontsize=10)
            page.insert_text((85, 100 + displacement), "2", fontsize=10)
            text = page.get_text("text", sort=False)
            _, spans = partition_evidence(model, text, 0)
            span = {**spans[0], **equation_region(page, spans[0])}
            errors = validate_equation_structure(semantic, span, page)
            if displacement:
                assert "linear_fraction_not_inline" in errors
            else:
                assert errors == []
                damaged = {**span, "bbox": [v + 1 for v in span["bbox"]]}
                assert "equation_region_mismatch" in validate_equation_structure(
                    semantic, damaged, page,
                )
                assert "unsupported_equation_structure" in validate_equation_structure(
                    split_model(stacked)[1][0], span, page,
                )


def test_markdown_image_identity_requires_bytes_and_preserves_object_slot(tmp_path):
    parser = ImageBlocks()
    parser.feed('<p>  Before <img src="./media/equation.wmf"/> after.</p>')
    parser.close()
    block = parser.contextual_blocks()[0]
    assert block["images"] == [{"src": "./media/equation.wmf", "text_offset": 7}]
    payload = b"source equation preview"
    original, derived = tmp_path / "original", tmp_path / "derived"
    (original / "media").mkdir(parents=True)
    (derived / "media").mkdir(parents=True)
    (derived / "media/equation.wmf").write_bytes(payload)
    objects = [{
        "object_index": 0, "preview_part": "/word/media/equation.wmf",
        "preview_sha256": hashlib.sha256(payload).hexdigest(),
    }]
    gaps = ["Before ", " after."]
    result = markdown_image_correspondence(block, objects, gaps, original / "source.md", derived)
    assert result["derived_verified"] and not result["original_verified"]
    image = original / "media/equation.wmf"
    image.write_bytes(b"different equation with the same filename")
    assert not markdown_image_correspondence(
        block, objects, gaps, original / "source.md", derived,
    )["original_verified"]
    image.write_bytes(payload)
    assert markdown_image_correspondence(
        block, objects, gaps, original / "source.md", derived,
    )["original_verified"]
    block["images"][0]["text_offset"] = 2
    result = markdown_image_correspondence(block, objects, gaps, original / "source.md", derived)
    assert not result["original_verified"] and not result["derived_verified"]


def page(text, start=0, end=None):
    return {
        "page_text": text, "page_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "printed_page": None, "body_start_offset": start,
        "body_end_offset": len(text) if end is None else end,
    }


def span(page_record, number, start, end):
    return {
        "document_id": "doc", "physical_pdf_page": number, "printed_page": None,
        "start_offset_page": start, "end_offset_page": end,
        "page_text_sha256": page_record["page_text_sha256"],
        "evidence_text": page_record["page_text"][start:end],
        "normalization_method": "whitespace_ligatures_hard_hyphens_preserved",
    }


def test_validator_uses_second_occurrence_offsets_and_rejects_corruption():
    p = page("value and value")
    row = span(p, 1, 10, 15)
    assert not validate_slices(row, {("doc", 1): p})
    row["start_offset_page"] = 0
    assert "raw_evidence_mismatch" in validate_slices(row, {("doc", 1): p})
    row["end_offset_page"] = 99
    assert "invalid_offsets" in validate_slices(row, {("doc", 1): p})


def test_cross_page_reconstruction_checks_every_slice_and_margin_bound():
    a = page("first half\nFOOTER", end=11)
    b = page("HEADER\nsecond half", start=7)
    spans = [span(a, 1, 0, 10), span(b, 2, 7, 18)]
    row = {**spans[0], "evidence_spans": spans, "source_text": "first half second half"}
    pages = {("doc", 1): a, ("doc", 2): b}
    assert not validate_slices(row, pages)
    assert not validate_reconstruction(row)
    b["body_start_offset"] = 0
    assert "cross_page_join_not_at_verified_body_boundaries" in validate_slices(row, pages)


def test_toc_reconstruction_preserves_literal_ellipsis_and_page_reference():
    row = {
        "source_text": "Entry ... literal\t12", "normalization_method": TOC_METHOD,
        "evidence_text": "Entry ... literal ........... 12",
    }
    assert not validate_reconstruction(row)
    row["evidence_text"] = "Entry literal ........... 12"
    assert validate_reconstruction(row)
    row["evidence_text"] = "Entry ... literal ........... 13"
    assert validate_reconstruction(row)


def test_equation_reconstruction_does_not_relax_surrounding_prose():
    row = {
        "source_text": "where NRB is the size", "math_spans": [[6, 9]],
        "normalization_method": MATH_METHOD, "evidence_text": "where N RB is the size",
    }
    assert not validate_reconstruction(row)
    row["evidence_text"] = "where N RB isthe size"
    assert validate_reconstruction(row)
    row["evidence_text"] = "where RB N is the size"
    assert validate_reconstruction(row)


def test_markdown_equivalence_requires_recorded_source_supported_offsets():
    source = {"source_text": "1-H", "nobreak_hyphen_offsets": [1]}
    transformation = {
        "rule": "word_nonbreaking_hyphen", "markdown_start": 3, "markdown_end": 4,
        "source_start": 1, "source_end": 2, "markdown_text": "\u2011", "source_text": "-",
    }
    row = {
        "markdown_text": "  1\u2011H",
        "markdown_source_transformations": [transformation],
    }
    assert not validate_markdown_source(row, source)
    assert validate_markdown_source({**row, "markdown_source_transformations": []}, source)
    assert validate_markdown_source(row, {**source, "nobreak_hyphen_offsets": []})
    assert validate_markdown_source({**row, "markdown_text": "1H"}, source)
    assert not validate_markdown_source({"markdown_text": "1-H"}, source)
    row["markdown_source_transformations"][0]["markdown_start"] = 0
    assert validate_markdown_source(row, source)


def test_source_identity_survives_new_equation_only_paragraph(tmp_path):
    document = Document()
    document.add_paragraph("before")
    p = document.add_paragraph()
    p._p.append(parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        '<m:sSub><m:e><m:r><m:t>N</m:t></m:r></m:e>'
        '<m:sub><m:r><m:t>RB</m:t></m:r></m:sub></m:sSub></m:oMath>'
    ))
    document.add_paragraph("after")
    path = tmp_path / "source.docx"
    document.save(path)
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/validate_provenance_diagnostic.py"))
    sources, prior, structure = module["source_inventory"](path, EXTRACTOR_V2, EXTRACTOR_V1)
    assert sources[2]["source_text"] == "NRB"
    assert prior == {1: 1, 2: None, 3: 2}
    assert structure[2] == ["sSub"]
