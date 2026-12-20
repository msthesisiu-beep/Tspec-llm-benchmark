# 3GPP-Rel19-KGQA

A provenance-first project for preparing reviewed knowledge-graph and KG-RAG
benchmarks from version-pinned 3GPP source documents.

## Current state

The three-document pilot has preserved archives, 14 verified DOCX components,
and three generated, frozen PDFs. The historical Markdown alignment gate
failed; no gold annotations exist. A separate reduced-scope workflow prepares
five candidate questions, without treating them as human-reviewed or gold.
A separate, explicitly single-reviewer [100-item review pack](data/reports/human_review_100_v2/index.html)
is also available, with all judgments pending. It does not change the older
two-reviewer workflow or the failed historical corpus gate.
Source readiness is not proof of gold readiness. The other 20 specification
versions remain outside the verified pilot.

The existing TSpec-LLM corpus is outside this project directory. The default
configuration points to `../3GPP-clean/Rel-19` as an input location and does
not copy or modify those files. This folder contains Markdown fragments, not
the canonical PDFs or source manifest; provide those separately before
claiming page-level provenance.

## Implementation roadmap

1. Validate source identities, paths, and hashes before ingestion.
2. Extract canonical PDFs page-by-page and build verifiable evidence units.
3. Generate KG and QA candidates only from those evidence units.
4. Validate claims, provenance, duplicates, and multi-hop necessity.
5. Require two independent human reviews and adjudication before gold export.
6. Split by evidence/document groups and produce leakage and evaluation reports.

The project reports input blockers instead of fabricating data when a stage's
required source or human-review artifacts are absent.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## First checks

```bash
g3pp-benchmark dry-run --config config/benchmark.yaml
g3pp-benchmark validate-manifest --manifest data/input/source_manifest.csv
pytest -q
```

The dry run only reads configuration, the manifest (when present), and input
directory metadata. It writes no reports and changes no source data.

## Source registration

```bash
g3pp-benchmark register-sources --config config/benchmark.yaml
```

This inventories the configured Markdown fragments and writes
`data/input/source_manifest_draft.csv` plus
`data/reports/canonical_document_requirements.csv`. The draft is not the
validated source manifest, and source filenames/paths/URLs are left blank or
marked as candidates unless an exact-stem canonical file with matching
embedded specification number and version is found. This command does not
download, convert, or modify documents and does not generate questions.

## Preparing the first pilot

1. Preserve exact-version sources and generated pagination artifacts under
   `data/raw/canonical_sources/` and `data/raw/canonical_pdfs/`.
2. Populate `data/input/source_manifest.csv` using its checked-in header and
   the field definitions in `config/benchmark.yaml`.
3. Ensure every row refers to one exact specification version and the
   corresponding canonical file. URLs must be verified by the dataset
   curator; this project never generates them.
4. Run `g3pp-benchmark validate-manifest ...` and resolve every integrity error
   before ingestion. The validator recognizes the legacy manifest and the
   acquisition manifest with JSON source-part paths and per-file hashes.
5. Continue only after source-integrity checks, evidence localization, and
   human review are available. The original configuration plans a 10-item pilot;
   the versioned reduced-scope policy below uses five without changing that
   configuration or its two-reviewer requirement.

## Auditable paragraph provenance

From this project directory, without installing the package:

```bash
PYTHONPATH=src python -m g3pp_benchmark validate-manifest --manifest data/input/source_manifest.csv
PYTHONPATH=src python -m g3pp_benchmark dry-run --config config/benchmark.yaml
PYTHONPATH=src python -m g3pp_benchmark audit-grounding --output data/interim/grounding_review
pytest -q
```

Choose a **new** output directory for another audit. The audit refuses to
overwrite an existing run or change archives, DOCX files, PDFs, or the manifest.
It rechecks all artifact hashes, DOCX internal identities, component page
boundaries, and both conversion runs' page-text hashes.

Outputs include page text, paragraph provenance, clause anchors, accepted
evidence JSONL, unresolved-passage JSONL, per-block Markdown alignment JSONL,
a summary, and an HTML report.
Every paragraph record carries document name/title, source filename, release,
series, specification/version, source/archive/PDF hashes, manifest-derived
URLs, and source paragraph ordinal. Accepted-for-review evidence additionally
requires a unique **full paragraph** match with page-local offsets and a
source-style heading also located on the PDF. Physical PDF pages are one-based;
printed labels are independently detected in margins.

Numeric table rows and table-of-contents entries are not treated as headings:
heading candidates come from DOCX heading styles. Missing section anchors and
unresolved repetitions remain rejected. Short and repeated passages are searched
inside verified clause boundaries, then constrained by independently unique
neighboring paragraphs (including table cells). Multiple source paragraphs
claiming overlapping PDF spans are rejected, not silently assigned by order.
A paragraph without a source-defined name has
`paragraph_name: null`; its explicitly derived ordinal is not an official
paragraph number or name. No LLM supplies metadata.

The conservative source-paragraph coverage denominator includes **all**
nonempty body paragraphs, including short table cells and front matter.
Markdown blocks must independently identify a source occurrence with an
accepted exact PDF span. Exact neighboring blocks can disambiguate repeated
source text; the source paragraph index and PDF occurrence ID are retained.
Standalone HTML tables emit cell blocks with row text and explicit header
context; absent headers are not inferred. All visible blocks, including short table cells,
remain in its coverage denominator. Draft-registration hashes and versions
are rechecked before any block is mapped.

Grounding and page extraction use the same unsorted PDF text (`sort=False`);
page-local offsets and hashes refer to that persisted text. Evidence validation
checks the recorded slice and recomputes its page hash, without relocating to
the first occurrence. The separate double-conversion stability check retains
sorted extraction. Technical hard hyphens are never removed: `NR-\nARFCN` can
match `NR-ARFCN`, not `NRARFCN`. Dehyphenation requires a discretionary soft
hyphen at a PDF line break and an exact matching unhyphenated source passage;
its normalization method is recorded. Historical audit outputs must be rebuilt
into a new directory before using these guarantees.

Numbered annexes and number-only DOCX headings retain their literal source
identifiers. Repeated headings can be resolved using independently anchored
neighboring headings in source order; a table-of-contents hit alone is not a
section boundary.

A source paragraph spanning two adjacent PDF pages may carry `evidence_spans`,
an ordered list of independent page-local slices, hashes, and printed labels.
The top-level page/offset/text fields describe the **first slice only**; consumers
must validate every slice and reconstruct the full normalized source passage.
Only recognized, geometrically verified margin labels are trimmed at page
boundaries. No body text or table columns may be skipped or reordered to obtain
a match. Paragraphs spanning more than two pages remain unresolved.

Unnumbered headings (for example, `Foreword`) are useful boundary anchors, but
do not acquire a fabricated clause identifier. The current page-local
`EvidenceRecord` schema allows an empty clause string syntactically; the audit's
eligibility rule still requires a verified, nonempty source clause. Cover
material and TOC entries remain in both denominators even when they cannot pass
this rule. PDF dot leaders, missing equation symbols, and missing technical
hyphens are not silently normalized away.

To reproduce character accounting for an immutable audit:

```bash
PYTHONPATH=src python scripts/report_grounding.py \
  --audit data/interim/grounding_occurrence_review \
  --output data/reports/grounding_recovery --label baseline
```

The output reports record counts and normalized characters by rejection reason
for each specification, source component, and Markdown fragment. Deficits use
`max(0, ceil(0.95 * eligible_characters) - accepted_characters)`. Source-component
and aggregate Markdown-specification statistics are diagnostics, not additional
gates. Output files are not overwritten.

This stricter audit does **not waive** the failed Markdown alignment gate.
Exact shingle coverage from the old pilot is diagnostic, not proof that a
whole paragraph is supported. An audit exits nonzero if source coverage or
any fragment's Markdown coverage is below 95%; it still preserves diagnostics
for review. Even a
passing audit does not promote records to gold or waive human review.

### Independent diagnostic revalidation

```bash
PYTHONPATH=src python scripts/validate_provenance_diagnostic.py \
  data/interim/provenance_diagnostic_tight_review_v2 \
  data/interim/grounding_recovery_review \
  data/reports/independent_validation_baseline
```

The output directory must be new. Revalidation does not modify the saved run.
It hashes the inputs, checks persisted text against the frozen PDFs, verifies
every accepted raw slice and cross-page reconstruction, checks source heading
assignments, and links Markdown evidence back to its accepted source occurrence.
Failures are recorded in `failures.jsonl`; a failed report exits nonzero.
Legacy extractor-v1 checks validate its saved text, not completeness of omitted
Office Math. Historical gate verdicts and human-review requirements are unchanged.

Extractor v2 preserves Word non-breaking hyphens, raw symbol-font characters
(with limited decoding annotations), and Office Math text in source order.
Its eligible-character denominator can differ from v1. Comparisons map filtered
paragraph indices through stable XML paragraph positions: newly nonempty equation
paragraphs must not shift the identities of all following records.

Equation symbol order alone is **not** proof of subscript, superscript, fraction,
or other spatial structure. With `--math-matching`, the current matcher can verify
simple right-hand subscripts and superscripts using PDF glyph baselines, font
sizes, and horizontal positions. Glyph offsets must reproduce the exact persisted
page text. Each script must be smaller than its base, displaced in the correct
vertical direction, and immediately to its right. This conservative check rejects
cross-page equations, missing glyph geometry, fractions, roots, accents, and
other unsupported structures with `equation_structure_not_verified`.
Flat equations may use recorded, equation-local whitespace matching.
The earlier experimental target-matrix results are preserved but must not be
treated as independently validated gains.

Embedded OLE objects, including legacy `Equation.3` and `Equation.DSMT4`
equations, are now explicitly rejected with `embedded_object_not_verified`.
Their surrounding prose alone is not evidence for the complete paragraph.
This intentionally removes some historical acceptances and does not change the
text-only denominator. Converting an object to Office Math is not sufficient:
its source identity, complete equation, PDF structure, and Markdown representation
still need verification.

### Variant D audit and footer reconstruction

Variant D uses `docx-extractor-v2` and fail-closed equation matching:

```bash
PYTHONPATH=src python - <<'PY'
from pathlib import Path
from g3pp_benchmark.ingestion.grounding import rebuild_grounding

rebuild_grounding(
    Path.cwd(),
    Path("data/interim/variant_d_full_diagnostic"),
    provenance_diagnostic=True,
    extractor="docx-extractor-v2",
    math_matching=True,
)
PY

PYTHONPATH=src python scripts/run_provenance_diagnostic.py \
  data/interim/variant_d_full_diagnostic \
  data/interim/grounding_recovery_review

PYTHONPATH=src python scripts/validate_provenance_diagnostic.py \
  data/interim/variant_d_full_diagnostic \
  data/interim/provenance_diagnostic_tight_review_v2 \
  data/reports/independent_validation_v1/variant_d
```

The layout matcher may ignore whitespace adjacent to punctuation only in the
matching view. It preserves the raw PDF text and page-local offsets. Paragraph
9078 in TS 38.523-1 is a page-1509 table-note case; it is accepted only after
that layout view is unique and is completely within the verified
`7.1.1.4.2.7` clause bounds. A layout-only match is not used for spatial
equations. Cross-page joins require separately verified, adjacent body bounds;
recognised running footer lines are excluded from the reconstruction view while
their raw text remains persisted.

The report for the sealed baseline is
`data/reports/independent_validation_v1/validation_report.html`. Variant-D
results must be written to a new directory and compared against the sealed
baseline. Original source/Markdown 95% gate failures are never waived.

The completed three-document variant-D report is
`data/reports/independent_validation_v1/variant_d_report.html`, with machine-
readable totals in `variant_d_summary.json`. Independent evidence validation is
in `data/reports/independent_validation_v1/variant_d/revalidation_results.json`;
the audit and provenance report are in
`data/interim/variant_d_full_diagnostic/`.

### Character and script-layout recovery

The current matcher preserves raw source, Markdown, and PDF text. Markdown
character differences are accepted only with explicit DOCX support:

- A non-breaking hyphen may match the retained hyphen at a recorded
  `w:noBreakHyphen` position; hyphens are never deleted.
- Selected Symbol-font characters may match their documented Unicode encoding.
  The font/code must come from `w:sym` or an explicit, unambiguous Word run font,
  not from a guessed interpretation of a private-use character.
- Whitespace may differ inside recorded Office Math spans, but every symbol
  and the surrounding prose must still match. Source equations must first pass
  the PDF evidence checks, including script-layout verification when applicable.

Supported symbol mappings are based on the
[Unicode-hosted Adobe Symbol table](https://www.unicode.org/Public/MAPPINGS/VENDORS/ADOBE/symbol.txt).
Unknown fonts and codes remain undecoded. Each accepted Markdown block records
`markdown_source_transformations`; the independent validator recomputes these
from the frozen DOCX and rechecks script geometry against the frozen PDF.
Neighbor-based occurrence resolution and collision rejection still apply.

Run a fresh audit and validate its saved evidence separately:

```bash
PYTHONPATH=src python -m g3pp_benchmark audit-grounding \
  --provenance-diagnostic --math-matching \
  --output data/interim/alignment_recovery_next

PYTHONPATH=src python scripts/validate_provenance_diagnostic.py \
  data/interim/alignment_recovery_next \
  data/interim/variant_d_full_diagnostic \
  data/reports/alignment_recovery_next_validation
```

Both output directories must be new. A nonzero coverage-gate exit still leaves
the audit available for independent validation. Validation passing proves the
accepted evidence, not that every fragment meets 95% or that the dataset is gold.

The full recovery snapshot is
[`alignment_recovery_v3_full`](data/interim/alignment_recovery_v3_full/grounding_report.html);
the [baseline comparison](data/reports/alignment_recovery_v3_comparison.json)
checks unchanged source text and coverage denominators. Thirteen of fourteen
Markdown fragments meet 95%, and all three source coverage gates pass.
The remaining `s07011326-s070114` fragment is at 81.25% with a 45,511-character
deficit. Its coverage is lower than the historical 81.78% because omitted
embedded equations no longer count as supported prose. The overall Markdown
gate still fails and gold remains blocked.
The [independent recovery validation](data/reports/alignment_recovery_v3_validation/revalidation_results.json)
passes with no failures across 7,368 PDF pages, 339,297 accepted source records,
and 339,010 accepted Markdown blocks. All 225 accepted simple-script paragraphs
also pass the final contiguous-glyph checks.

### Isolated legacy-equation trial

The [legacy trial](data/reports/legacy_equation_trial_v2/trial_results.json) tests
three paragraphs from the remaining failing fragment, using two isolated
LibreOffice conversions per paragraph. Each sample retains hashes of its
original OLE payloads and preview images. The frozen DOCX, PDF, and registered
Markdown are not modified, and no trial record is promoted into accepted evidence.

All 222 unique image references in that Markdown fragment are missing from its
original directory. Exact-named preview parts exist inside the canonical DOCX.
A separate [source-derived media bundle](data/reports/legacy_equation_trial_v2/source_derived_markdown/restoration_manifest.json)
copies the unchanged Markdown and reconstructs those assets with per-file hashes.
It is explicitly **not** verified original Markdown media and is not registered
as a canonical input. Its per-document directory avoids collisions with other
specifications that also reference names such as `media/image1.wmf`.

The [trial validation](data/reports/legacy_equation_trial_v2/trial_validation.json)
checks all 222 reconstructed assets and six conversion outputs. Paragraph 7950's
nine recovered equations match a complete span on frozen PDF page 1493 and pass
the simple-script geometry checks. Accepted neighboring paragraphs identify its
Markdown occurrence, and source-image names and intervening prose agree.
Paragraph 396 retains an unconverted `Equation.DSMT4` object; paragraph 3601
contains an unsupported fraction and has no complete PDF text match.

This establishes a candidate for a separately versioned, source-derived audit,
not a repaired 95% gate for the original corpus. A production legacy-aware audit
still needs verified handling of the remaining objects and equation structures,
source-to-derived identities, collision checks, and full independent revalidation.

### Deep legacy-rendering investigation

The [root-cause report](data/reports/legacy_native_probe_v1/root_cause_report.json)
inventories all 342 rejected embedded-object paragraphs: 609 objects, comprising
506 `Equation.3` and 103 `Equation.DSMT4` objects. These paragraphs account for
46,980 normalized source characters. The remaining Markdown deficit is 45,511
characters, so recovering a few sample paragraphs cannot clear the gate.

Two isolated native-rendering conversions produce identical reference primitives
for all 609 objects. Nevertheless, none of the 11 objects in the three sampled
paragraphs has a complete translated primitive match in its frozen-PDF clause
window. Isolation changes equation geometry, backgrounds, and some image masks;
repeatability alone is not evidence of fidelity to the original context.

A fresh conversion of the unchanged full component reproduces all 156 frozen
pages, including glyph offsets, drawing primitives, and decoded image hashes.
A metadata-only bookmark experiment also preserves all 156 pages when
`UseTaggedPDF=true` is explicitly retained in the PDF export options. Omitting
that option changes extraction offsets and some image hashes. However, only
five of six requested paragraph-boundary destinations export; the missing end
boundary prevents treating this experiment as complete source tracing.
These probes are diagnostic artifacts, not production matchers.
Both full-context variants also reproduce every page's pixels at 72 DPI.
Rendering emitted `No common ancestor in structure tree` diagnostics; pixel
equality does not establish PDF tag-tree validity, and those diagnostics remain
unresolved.

The [fresh fragment audit](data/interim/legacy_deep_analysis_v1/summary.json)
still reports **81.25%** Markdown coverage with unchanged counts and original
input hashes. Its source-only component coverage is 81.27%; the earlier passing
source gates were document-wide aggregates, not a passing gate for this component.
The [independent validation](data/reports/legacy_deep_analysis_v1_validation/revalidation_results.json)
passes for all 156 pages, 7,549 accepted source records, and 7,547 accepted Markdown
blocks, with zero failures. The 95-test suite passes.

No legacy paragraph was promoted and no production acceptance rule was changed.
A safe recovery still needs complete full-context boundary tracing, versioned
source-derived media registration, Markdown/object correspondence, collision
checks, and independent validation before rerunning the full-corpus gate.

### Scoped sample verification against `legacy_deep_analysis_v1`

The [sample verification](data/reports/legacy_scoped_samples_v4/validation.json)
uses the **unmodified full-context render**, not the bookmarked or isolated
renders, to locate paragraphs between two independently unique prose anchors
inside their verified clauses. Isolated DOCX conversions provide only candidate
math structure: their input XML, OLE payloads and previews must match the frozen
source, both conversions must agree, and intervening prose must be unchanged.
The validator reloads the inputs and checks each saved object against frozen-PDF
symbols, script positions, principal baselines, source order and surrounding
text. Pixel similarity is not an acceptance criterion.

| Paragraph | Frozen page | Independent source/PDF result |
| --- | --- | --- |
| 396 | 1366 | Rejected: uniquely localized raster equation, but its visual structure is not verified. |
| 3601 | 1421 | Pass: explicit OMML `m:f` type `lin` supplies the previously omitted `/`; slash/operands share the principal baseline, scripts and ceiling delimiters pass geometry checks. |
| 7950 | 1493 | Pass: all nine objects match in source order, with complete symbol, script-geometry and intervening-prose checks. |

The linear-fraction rule is confined to this prototype. Stacked fractions and
unsupported spatial structures remain rejected; production extraction and
acceptance rules are unchanged.

The [candidate evidence](data/reports/legacy_scoped_samples_v4/candidates.json)
stores every equation's frozen physical page, bounding box, exact glyph offsets,
source-object/preview hashes, and exact surrounding-text offsets. Markdown
occurrences are resolved separately using baseline neighbor context. Image
slots and intervening prose match the source objects, and reconstructed image
bytes match the corresponding DOCX previews. **The original Markdown image
files are still absent**, so none of these three blocks is counted as a new
original-Markdown acceptance. The 943 characters in the two source/PDF-verified
blocks are not a coverage gain.

The [paragraph 9078 check](data/reports/legacy_scoped_samples_v4/footer_validation.json)
confirms it was already accepted at page 1509, raw offsets `[3132, 4071)`.
The `3GPP` footer is physically in the bottom margin despite appearing first in
raw extraction. Only the body matching view excludes it; raw text, its hash,
and offsets are retained. New regression tests cover this extraction order and
reject text-only footer identification for a label in the body.

Reproduce into a new directory:

```bash
PYTHONPATH=src python scripts/verify_legacy_samples.py \
  data/interim/legacy_deep_analysis_v1 \
  data/reports/legacy_scoped_samples_next
```

The [fresh fragment comparison](data/reports/legacy_scoped_samples_v4/fragment_comparison.json)
is a preservation check, not a fragment-wide equation-recovery rollout: no
sample passed original-image verification, so recovery was not scaled to other
paragraphs. Coverage remains 268,938 / 330,998 characters (81.25%), with **zero
recovered characters**, a **45,511-character deficit**, and no changed or lost
acceptances. Frozen inputs, baseline files and historical gates are unchanged.
The [fresh fragment's independent validation](data/reports/legacy_scoped_fragment_v1_validation/revalidation_results.json)
has zero failures. All 99 tests pass, and all nine
[corrupted-evidence controls](data/reports/legacy_scoped_samples_v4/negative_controls.json)
are rejected.

## Reduced scope and minimum human review

The versioned [exclusion policy](config/rel19-reduced-scope-v1.json) excludes only
`38523-1-j00_s07011326-s070114.docx` and its corresponding Markdown content.
It does **not** exclude all of TS 38.523-1. The policy records the 81.25% coverage
failure and pins `legacy_deep_analysis_v1` as the exclusion baseline, plus
`alignment_recovery_v3_full` as the full component inventory/comparison baseline.
The original failure and the 95% per-fragment gate remain unchanged.

Every reduced-scope consumer requires the same policy digest and verified audit.
Missing/changed hashes, unknown sources, mismatched source/PDF identities,
out-of-component physical pages, and excluded-fragment query targets are rejected.
Cross-references, equations, tables, compound spans and duplicate excluded
paragraphs are kept out of this minimal-review selection. Original PDF page
numbers, raw page text and half-open `[start, end)` offsets are retained.

The local index is deliberately **short definitions only**, not every accepted
paragraph. SQLite FTS retrieval returns the checked source evidence; the small
KG has `term --defined_by--> evidence` edges, not inferred domain relations.
There is no unfiltered alternative KG/RAG/question/scoring path. These consumers
do not certify an external index, arbitrary generated prose, multi-hop questions
or semantic dependencies that require human judgment.

From this project directory, use new output paths; existing runs are never
overwritten:

```bash
export PYTHONPATH=src
python -m g3pp_benchmark create-scope-policy \
  --baseline data/interim/alignment_recovery_v3_full \
  --exclusion-baseline data/interim/legacy_deep_analysis_v1 \
  --output config/rel19-reduced-scope-v1.json
python -m g3pp_benchmark audit-reduced-scope \
  --policy config/rel19-reduced-scope-v1.json \
  --output data/interim/reduced_scope_v1
python -m g3pp_benchmark build-scoped-pilot \
  --policy config/rel19-reduced-scope-v1.json \
  --audit data/interim/reduced_scope_v1 \
  --output data/review/reduced_scope_v1
python -m g3pp_benchmark scoped-retrieve \
  --policy config/rel19-reduced-scope-v1.json \
  --bundle data/review/reduced_scope_v1 --query 'antenna connector'
# Add --graph for the grounded definition KG view.
```

The fresh audit runs the independent DOCX/Markdown/PDF validator on every
accepted record and raw frozen page. It compares per-component coverage
denominators and hashes of every accepted record with the historical full audit.
`scope_validation.json` distinguishes the original failed verdict from the new,
reduced-scope verdict. `leakage_checks.json` records actual pipeline rejection
controls; the regression suite also injects excluded evidence into generation
and scoring, checks stale artifacts, and tests both review-gate outcomes.

The completed [fresh audit](data/interim/reduced_scope_v1/scope_validation.json)
passes all **13 included fragments**. Minimum Markdown coverage is **95.222659%**;
minimum source coverage is **95.587627%**. It verifies **13,804,439 / 14,181,230**
eligible Markdown characters, with no included fragment below 95%. The
[independent validation](data/interim/reduced_scope_v1/independent_validation/revalidation_results.json)
checks **7,212 frozen pages**, **331,748 accepted source records** and **331,463
accepted Markdown blocks**, with **zero failures**. All included coverage
denominators and accepted-record hashes are unchanged: no added, lost or changed
acceptances. Exclusion recovers no previously rejected characters.

The [pilot bundle](data/review/reduced_scope_v1/bundle.json) indexes **71**
conservative definitions and exports **five** questions. Its
[live pipeline checks](data/review/reduced_scope_v1/pipeline_validation.json)
recheck every indexed evidence/answer span against the six corresponding frozen
PDF pages. All five pilot evidence IDs are returned in the top five for their
term queries in both retrieval and the KG view. Ten scope/review rejection
controls pass, including the real CLI refusal to scale without human decisions.
These are provenance/workflow checks, not answer-quality or benchmark scores.
**No human approvals have been recorded.**

### Five questions, ten human decisions

Use the [interactive quick-review form](data/review/reduced_scope_v1/quick_review.html)
for the shortest workflow: identify yourself, read each question and evidence,
then explicitly confirm all four checks and approve, or reject with a comment.
Nothing starts approved. Changing a check or comment returns that item to pending.
The side-by-side PNG context crops and full-page views come directly from the
hash-checked frozen PDFs; amber highlights the evidence and blue outlines the
answer. Highlights are mapped by exact raw offsets to PDF glyph boxes, not by
searching for the first matching text. The UI shows physical/printed page
numbers, clause, evidence/answer offsets, and optional hashes/rectangle coordinates.
Offsets count raw page-text characters, not image pixels.

Images are embedded in the HTML for offline sharing. Use **Show full page** and
**Zoom 2x** as needed. The original PDF links require access to the local PDFs;
the embedded images do not. The page works without a server or network access
and does not autosave or write approval records into the project.

Each reviewer downloads their own JSON. After independently reviewing all five,
import the other reviewer's JSON and download the combined file. The form rejects
stale pilot/question hashes, duplicate identities, missing checks and conflicting
saved decisions rather than silently overwriting them. You can resume your own
saved draft. Run `scoped-check-review` on the combined file before scaling.
The unchanged policy still requires two distinct reviewers per question.

To generate another standalone copy from verified inputs:

```bash
PYTHONPATH=src python -m g3pp_benchmark scoped-review-form \
  --policy config/rel19-reduced-scope-v1.json \
  --bundle data/review/reduced_scope_v1 \
  --output data/review/another_quick_review.html
```

Five is sufficient only for a small workflow check. These deliberately selected
definitions occupy two PDF pages across two specifications; they cannot establish
benchmark-wide accuracy or coverage of tables, equations or multi-hop questions.
Two reviewers improve review reliability but do not turn five items into ten
independent samples. After approval, expand in small batches with examples
stratified across the new sources and question types; each gold item still needs
its required review.

Open [the review cards](data/review/reduced_scope_v1/review.html). They show each
question, extractive candidate answer, exact source evidence, frozen PDF link,
clause and original offsets. The five simple definitions are a **workflow
quality smoke test**, not statistical validation of the full benchmark.

Two distinct humans each review the same five questions. For each question
they check answer support, clarity, citation accuracy and absence of excluded
dependencies. Copy [the blank review form](data/review/reduced_scope_v1/review_template.json)
to a separate decisions file; fill reviewer identities, ISO timestamps,
human attestations, the four checks and `decision: "approve"` or `"reject"`.
The tool checks declared identities and attestations, not external identity
authentication; the curator must ensure the reviewers are real and independent.
Do not edit the immutable pilot, bundle, or blank template.

```bash
python -m g3pp_benchmark scoped-check-review \
  --policy config/rel19-reduced-scope-v1.json \
  --bundle data/review/reduced_scope_v1 \
  --reviews data/review/reduced_scope_v1_decisions.json
# Only after the five questions have two complete, independent approvals:
python -m g3pp_benchmark scoped-generate \
  --policy config/rel19-reduced-scope-v1.json \
  --bundle data/review/reduced_scope_v1 \
  --reviews data/review/reduced_scope_v1_decisions.json \
  --count 10 --output data/review/reduced_scope_v1_candidates10.json
```

Pending, missing, rejected or conflicting decisions block scaling and scoring.
Repeated pre-review exports return the same deterministic five, not extra
batches. Even after approval, additional exports remain **candidates**, never
automatically gold. Scaled items need their own review before gold use.

`scoped-score` accepts `--policy`, `--bundle`, `--reviews`, `--predictions` and
`--output`. Predictions are a JSON list containing exactly the five reviewed
`question_id`, `evidence_id`, and `answer` values. Wrong/unknown evidence IDs,
excluded answers, duplicate questions, and missing questions are rejected.
The metric is normalized exact match on the reviewed pilot, **not** full
benchmark performance. Empty/wrong answers count as wrong. No scoring result
or human approval is fabricated in the delivered pilot.

## Single-reviewer 100-item verified-subset pilot

Open [the offline dashboard](data/reports/human_review_100_v2/index.html).
For review without switching pages, open
[all 100 questions side by side](data/reports/human_review_100_v2/all_questions.html):
each question and answer stays on the left while its evidence, exact offsets,
PDF links and zoomable screenshots appear on the right. Search, filters and
an item jump selector work offline. Narrow screens stack the two columns.
In this view, citation headings, PDF links and screenshot labels consistently
show only **Document page 5176**, for example: the verified number printed
on the sheet. Physical positions remain internal to the link targets and
JSONL provenance; links still use `#page=5290`, not `#page=5176`, to open
the correct content. Unknown printed labels appear as **Document page unknown**,
never as an inferred number or a substituted physical position.
The frozen PDFs and their internal numbering are not changed.
This is one HTML page using the existing relative image assets; keep it in
the review-pack folder. It reads the same review CSV without modifying
questions, evidence, the original dashboard or pinned generators.

**Verify directly in the page:** enter your reviewer ID at the top and confirm
the personal-review checkbox. Beside each answer, mark the five quality checks
`Pass` or `Fail`, add any notes/correction, and choose **Approve**, **Needs
revision**, or **Reject**. Approval requires all five checks to pass and no
outstanding correction; edits reset a previous verdict to Pending. **Next
pending** jumps to the next unfinished item. Counts and status filters update
immediately. Source-provenance checks are not substitutes for these human checks.

**Automated prechecks:** when the pack contains `prechecks.json`, the single-page
view fills only blank quality fields on Pending items with the machine's
Pass/Fail recommendations. Unresolved checks remain unselected. Existing human
entries and all verdicts are preserved; reviewer IDs and dates are never
generated. Each check shows its automated result, with item-specific reasons
under **Automated findings and reasons**. Filter **Automated result: Flagged**
to prioritize failures and uncertainty.

These are AI-assisted recommendations, not completed human checks. Before
approving, personally inspect the item and select its confirmation checkbox.
All five fields must be Pass; overriding semantic failures or unresolved checks
also requires an explanation in Reason / notes. A failed citation check blocks
approval until the mapping/screenshot is corrected in a fresh draft. Editing a
review or importing a CSV resets the per-item confirmation. Pending Pass entries
in a downloaded CSV must not be interpreted as human approval.

The strict verifier reuses the baseline gates in a temporary directory so the
historical validation summary is not rewritten. It rechecks source paragraphs,
clause anchors, table-cell identity, document page labels, and fresh full-page,
highlighted and crop renders. Semantic recommendations are a separately
recorded AI audit bound to the exact draft and evidence, not inferred from
hash equality. The combined report is versioned, hash-bound and refuses stale
inputs. It does not modify the authoritative review CSV or any frozen input.

```bash
# Run after creating a complete, source-grounded semantic audit of these drafts.
# An existing output is never overwritten; choose a new version for another run.
PYTHONPATH=src python3 -m g3pp_benchmark.review100_precheck \
  --pack data/reports/human_review_100_v2 \
  --semantic data/reports/human_review_100_v2/semantic_precheck_v2.json \
  --output data/reports/human_review_100_v2/prechecks.json

# The default prechecks.json is loaded automatically; --prechecks selects another run.
# Use a separate output to avoid refreshing an open tab with unsaved human decisions.
PYTHONPATH=src python3 -m g3pp_benchmark.review100_single \
  --pack data/reports/human_review_100_v2 \
  --output-name all_questions_prechecked.html
```

Open the separate prechecked view and import your latest downloaded review CSV
to carry over existing decisions. Import preserves nonblank checks and verdicts,
and fills only remaining blank Pending checks. The old review page is not
rewritten by the command above.

The completed audit is `semantic_precheck_v2.json`; the interrupted, incomplete
v1 audit is retained only for history. The initial combined `prechecks.json`
contains 100 recommendations: 72 items pass every automated check and 28 have
failures or unresolved checks. At generation, all 100 human verdicts were Pending.
The verifier freshly compared 699 images across 233 page-local slices. These
results do not make the pilot a human-approved golden dataset.

**Disk autosave:** in the new single-page view, click **Enable / reconnect disk
autosave** and grant access to a folder in a File System Access-capable browser
(Chrome or Edge). Every subsequent decision or edit writes `review_results.json`
in that folder. This single snapshot holds all review rows and the complete
currently approved questions, reference answers, rubrics, fact mappings and
evidence metadata, including existing PDF/image references. PDFs and screenshots
are not copied. Editing an approved item resets it to Pending and removes it
from the approved records in the next save. This is a working review snapshot,
not a frozen gold export.

Wait for **Saved to disk** before closing. Permission, write and concurrent-file
errors are shown as **NOT SAVED**; retry or download the CSV rather than closing.
Reconnect to the same folder after reopening: existing saved reviews are
validated against item hashes and restored only after confirmation. A wrong-pack
file is rejected without overwriting it. Folder permission is needed each session;
no background server or network upload is used. Keep separate folders for packs.

**Unified SQLite review (current workflow):**

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_unified --root . \
  --port 8765 --redirect-port 8766
```

Open **http://127.0.0.1:8765/** for all **600 questions**, using the Dataset
filter to show the original 100 or additional 500. The authoritative database
is `data/reviews/all_600.sqlite3`. **Automatically verified** contains items
passing all five automated checks that are not yet human-approved, and labels
them **Accurate - automated checks (5/5)**. This is an automated assessment,
not independent proof of accuracy or a human approval. Human Rejected/Revise
decisions, failed human checks and suggested corrections override automatic
verification. **Approved** contains all human-approved items, including those
that also pass the automated checks; a personal approval moves an item there
from Automatically verified.
**Rejected** contains human-rejected items; **To review** contains the remaining
Pending and Revise items. Editing a decision recalculates its tab immediately.
Saved human verdicts, attestations, history and export eligibility are unchanged;
automatic verification is derived from the persisted, validated audit on reload.
All tabs retain the dataset and search filters. Open
`http://127.0.0.1:8765/?tab=automatic` for automatically verified items or
`http://127.0.0.1:8765/?tab=rejected` for rejected items.
Wait for the SQLite save confirmation before closing.

### Strict independent re-evaluation of approved items

Freeze the current approved records into disjoint, source-bound review batches:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_strict prepare --root . \
  --output data/reports/strict_review_20261218_v1 --batches 4
```

Independent reviewers inspect each question, answer, required facts, rubric and
cited evidence without consulting prior Pass labels. Each of the four semantic
checks needs an individual source-grounded reason; missing support is Unresolved,
not Pass. Fresh provenance, PDF-offset and screenshot checks supply the fifth
check through the existing `review_ai.verify_grounding` workflow. Its legacy
semantic judgments are not reused in the strict result.

Collect only after every batch and both fresh citation reports are complete:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_strict collect \
  --output data/reports/strict_review_20261218_v1
```

The collector rejects missing/duplicate items, incomplete evidence coverage,
stale content hashes and corrections that do not match the frozen source.
It writes HTML, CSV and JSON results without creating human approvals or changing
the original questions. A Pass requires all five checks to pass; proposed content
corrections need adjudication, revalidation and fresh human review.

After the reviewers re-evaluate their proposed corrections and record explicit
Pass/Unresolved outcomes bound to the corrected fields, stage separate corrected
candidates and remove failed/unresolved originals from the Approved queue:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_strict stage-corrections \
  --output data/reports/strict_review_20261218_v1
PYTHONPATH=src python3 -m g3pp_benchmark.review_strict quarantine \
  --output data/reports/strict_review_20261218_v1 --port 8765
```

Quarantine uses the normal revision-checked local save API, backs up SQLite,
preserves historical approvals, and resets only flagged items to Pending with
explicit automated reasons and correction links. It never attributes machine
findings to a human annotator. It stops if the live reviews changed since the
audit snapshot. Corrected candidates are not silently substituted into frozen
drafts and do not inherit the original approval.

Serve the completed report and correction details with the review website:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_unified --root . \
  --port 8765 --redirect-port 8766 \
  --strict-audit data/reports/strict_review_20261218_v1
```

Display numbering starts at **1** in each filtered tab, including Additional
500; permanent item IDs, evidence links and saved records are unchanged.
Jump to question and Next pending stay within the selected filters.
Dataset and tab selection are retained in the URL (for example,
`http://127.0.0.1:8765/?dataset=additional500&tab=approved`).
Clear filters keeps the current tab but clears all filters, including Dataset.

Saved review rows and original history are
migrated without rewriting their contents; `history_origin` retains source
dataset, sequence and revision IDs. The old database files remain retained
snapshots, not synchronized writable copies. Restarting the unified command
does not reimport old decisions over newer unified reviews.

The original reviewer spellings differ only in capitalization. The combined
view treats these as the same identity without rewriting saved reviewer names.
AI results and human verdicts remain separate, and the original 100 are always
excluded from the auxiliary export even if their AI checks pass. Approved-item
exports include `review_dataset` labels.

The former 500-item URL on port 8766 redirects to the unified page with its
Additional 500 filter selected. Saves from stale pages are rejected rather than
written to retired databases; download unsaved CSV before reloading. Use only
the unified service now, not the two legacy server commands below.

**SQLite autosave (legacy single-pack mode):**

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_server \
  --pack data/reports/human_review_100_v2 \
  --database data/reviews/pilot_100.sqlite3 --port 8765
```

Open **http://127.0.0.1:8765/** instead of the old `file:` review page. No folder
picker is required. Each approval/edit commits a transaction to the local SQLite
database; wait for **Saved to SQLite database** before closing the tab. Restart
with the same command/database to resume. The service binds only to loopback
and must remain running while reviewing; no external service receives data.
The database contains immutable draft payloads, current review rows, an
`approved_records` view joining complete approved items to human decisions, and
a revision history. Revoking or editing an approval removes it from the current
approved view without erasing its history. Concurrent stale-tab writes are
rejected, not silently merged. No approvals are generated automatically.

The live page provides `/approved_records.jsonl` and `/review.csv` exports.
The database is authoritative for this workflow; the original pack CSV, frozen
inputs and historical reports are not overwritten. PDF links in the local
HTTP page stream the same hash-verified existing PDFs through the loopback
service, retaining the correct page target and visible absolute source path.
Keep the database with its `-wal` and `-shm` files while running; use SQLite's
backup facility for a live backup. For the frozen-gold export workflow below,
download the live review CSV first. Existing CSV approvals imported through
the page must be personally confirmed before they are newly saved to SQLite.

Until autosave is enabled, decisions are held **only in the current tab** until
you click **Download review CSV**. Download regularly if autosave is unavailable.
Neither mode auto-approves anything. **Resume from CSV** imports a
downloaded review after checking item IDs, content hashes, quality fields,
verdicts and reviewer identity. A stale/wrong-pack CSV is rejected before
changing current decisions; replacing undownloaded edits asks for confirmation.
To use the decisions in the existing export workflow, back up and replace the
pack's `review.csv` with your downloaded CSV (not the HTML). The original
dashboard is a snapshot until regenerated.

Refresh the single-page view after updating the pack's CSV with:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review100_single \
  --pack data/reports/human_review_100_v2
```

This separately requested draft set has **25 TR 38.799**, **35 TS 38.523-1**
(across ten included technical fragments), and **40 TS 38.104** items, all
Release 19 V19.0.0. The primary types are **40 single-passage**, **25
table/parameter** (12 actual tables and 13 prose parameter lookups), **20
procedure/condition**, and **15 multi-evidence**. The fixed seed `1900100`
shuffles explicit source-inspected question plans; this is purposive
stratified curation, not a representative random sample or exhaustive qrels.

The source run is `alignment_recovery_v3_full`; the completed independent
validation is `reduced_scope_v1/independent_validation`. The pack verifies
the validation report's input hashes, the frozen manifest/PDF/DOCX/Markdown
identities, and selected raw page slices again. Source clauses, DOCX table
cells, headers, applicable notes, PDF glyph boxes and Markdown representations
are recorded. Equations are deliberately not used. The excluded
`s07011326-s070114` fragment remains excluded; other 20 specifications and
historical audits are untouched. Canonical PDFs are locally converted,
frozen artifacts, **not official 3GPP PDF downloads**; official links point to
the original 3GPP archives.

Each item has exact existing-PDF file URIs with physical page numbers,
full-page PNGs, annotated copies, and zoomable crops. Amber marks the exact
citation and blue marks other cited table context on the same physical page.
Unknown printed labels remain blank in JSON. Raw page text remains in the
original `page_text.parquet`, unmodified; offsets are zero-based,
end-exclusive into `get_text("text", sort=False)`, hashed as UTF-8.

Edit [review.csv](data/reports/human_review_100_v2/review.csv) as the **sole
review record**. Keep `item_id` and `item_sha256` unchanged. Supply your
reviewer ID, ISO review date, `Pass`/`Fail` in the five quality columns, and
`Pending`, `Approved`, `Revise`, or `Rejected` as the overall verdict. Record
reasons and suggested corrections. HTML is read-only; it does not silently
write decisions or autosave. Regeneration reads the CSV and preserves its
bytes. No second reviewer, adjudication or inter-rater statistics are implied.

From this project directory:

```bash
# New draft: an existing destination is preserved and gets a timestamped sibling.
PYTHONPATH=src python3 -m g3pp_benchmark.review100 build \
  --output data/reports/human_review_100_v3

# Refresh the delivered HTML after editing your CSV; validates the pack too.
PYTHONPATH=src python3 -m g3pp_benchmark.review100 regenerate \
  --pack data/reports/human_review_100_v2

# Recheck hashes, offsets, page bounds, glyph highlights, support and local links.
PYTHONPATH=src python3 -m g3pp_benchmark.review100 validate \
  --pack data/reports/human_review_100_v2

# Only after every item has a human verdict (none Pending):
PYTHONPATH=src python3 -m g3pp_benchmark.review100 export \
  --pack data/reports/human_review_100_v2 \
  --version rel19-single-reviewer-v1 \
  --output data/held_out/rel19-single-reviewer-v1
```

The export is a new, versioned, write-protected directory containing **only
approved** items, evidence, rubrics, screenshots, review decisions and hashes.
It requires one declared reviewer, an ISO date and five `Pass` checks for each
approved row, with no outstanding correction. Existing export directories
are never overwritten. Revisions to questions/evidence require a new draft,
new item-content bindings and fresh decisions. Code/input changes invalidate
the pinned validation; build a fresh draft rather than editing its manifest.
The first generated [v1 pack](data/reports/human_review_100/index.html) is
retained unchanged; v2 improves screenshot readability and table context.

All items are initialized **Pending**; consult your current CSV or SQLite
review record for subsequent human decisions. Automated citation checks and a
single-reviewer pilot do not establish benchmark-wide answer quality,
inter-rater reliability, retrieval completeness, or independent RAG
performance. No RAG evaluation or human approval is generated by these tools.

## Additional 500-question draft pack

The completed expansion is
[human_review_500_v6](data/reports/human_review_500_v6/index.html), with all
questions in [one page](data/reports/human_review_500_v6/all_questions.html).
It contains 500 additional Pending drafts: 20 from TR 38.799, 410 from
TS 38.523-1 and 70 from TS 38.104. The adjusted primary-type mix is 168
single-passage, 51 table/parameter, 193 procedure/condition and 88 multi-evidence.
The expansion uses 502 explicit plans; two fail the unchanged evidence/overlap
requirements. Use the expansion entry point, not the original 63-item builder:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review500_expand build --root .
PYTHONPATH=src python3 -m g3pp_benchmark.review500 regenerate \
  --pack data/reports/human_review_500_v6
PYTHONPATH=src python3 -m g3pp_benchmark.review500 validate \
  --pack data/reports/human_review_500_v6
PYTHONPATH=src python3 -m g3pp_benchmark.review_server \
  --pack data/reports/human_review_500_v6 \
  --database data/reviews/pilot_500_v6.sqlite3 --port 8766
```

The legacy 500-item service used **http://127.0.0.1:8766/** and a separate
database. After consolidation, use the unified service above; the old URL
redirects to its Additional 500 filter. New builds choose a fresh numbered
directory; regeneration preserves the pack CSV. Validation checks 692 page-local
slices, 2,076 images and 10,696 local HTML links. No exact evidence/text,
clause-ancestry or span overlaps with the original 100 were found. However, 11
source fragments are shared: this is **not document-independent**. There are 89
page-local slices with unknown printed labels; physical PDF targets and offsets
remain verified. Mechanical provenance does not establish semantic correctness
or exhaustive relevance. All questions still require human review before gold
promotion. Detailed limits and executed checks are in
[run_results.json](data/reports/human_review_500_v6/run_results.json).

### AI-assisted verification, separate from human gold

The 500-item AI audit evaluates question clarity, answer correctness, evidence
sufficiency and rubric scope against the cited passages and relevant source
context. A separate deterministic pass rechecks frozen hashes, exact raw-text
offsets, source headings, table positions and freshly rendered screenshots.
Pass, Fail and Unresolved are recommendations, not human decisions; an AI audit
cannot prove complete scientific correctness or exhaustive retrieval relevance.

The completed `ai_audit_v2` checks all 500 items: **406 pass all five checks** and
**94 are excluded** from the auxiliary set. There are 30 semantic/rubric flags
and 68 items with an unresolved printed-page label (four items overlap).
All 692 page-local slices were checked against their frozen sources and fresh
screenshots. Machine results are stored for all 500 in SQLite; no human verdict,
reviewer identity or approval history was created or overwritten by registration.
The first auxiliary snapshot is
[ai_assisted_items.jsonl](data/auxiliary/rel19-ai-grounded-v1/ai_assisted_items.jsonl);
[excluded_items.jsonl](data/auxiliary/rel19-ai-grounded-v1/excluded_items.jsonl)
records every excluded ID and reason.

Content-bound audit parts are combined and verified with:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_ai verify \
  --pack data/reports/human_review_500_v6 \
  --decisions data/reports/human_review_500_v6/ai_audit_v1/semantic_001_250.json \
    data/reports/human_review_500_v6/ai_audit_v1/semantic_251_500.json \
  --output data/reports/human_review_500_v6/ai_audit_v2 \
  --allow-updated-review-ui
```

Audit outputs are versioned and never overwritten. The v1 attempt stopped when
it detected the explicitly changed review UI code; its semantic inputs are kept.
The v2 run records the old/new UI hashes and revalidates using a temporary
manifest without changing the historical baseline. The opt-in flag permits
only that exact UI module to change, never PDFs, source text, draft records,
images, policy or other pinned inputs. The legacy build-time validator intentionally
still requires its original UI code hash; it does not replace this new
versioned validation. Reuse the completed report
for export/server startup; choose a new audit directory for another verification
run. Starting the server with the report stores immutable machine results in
`ai_runs` and `ai_checks`, separate from human `reviews` and approval history:

```bash
PYTHONPATH=src python3 -m g3pp_benchmark.review_ai export \
  --pack data/reports/human_review_500_v6 \
  --database data/reviews/pilot_500_v6.sqlite3 \
  --prechecks data/reports/human_review_500_v6/ai_audit_v2/ai_audit_v2_prechecks.json \
  --output data/auxiliary/rel19-ai-grounded-v1
PYTHONPATH=src python3 -m g3pp_benchmark.review_server \
  --pack data/reports/human_review_500_v6 \
  --database data/reviews/pilot_500_v6.sqlite3 --port 8766 \
  --prechecks data/reports/human_review_500_v6/ai_audit_v2/ai_audit_v2_prechecks.json
```

Reload the live review page after the service is restarted with an audit.
Blank Pending check fields are prepopulated; existing human values, identities,
dates and verdicts are not changed. Machine flags are visible in the Automated
result filter. No AI run creates a human approval.

The completed audit is also preserved in the unified 600-item database. The
per-pack startup/export commands above document the original workflow; current
decisions must be read/exported from the unified service, not the retained old
database snapshots. The original versioned 406-item auxiliary export remains
unchanged; the live unified auxiliary export reflects subsequent human objections
and continues to exclude all original-pilot items.

The versioned `ai_assisted_items.jsonl` export and live
`/ai_assisted_records.jsonl` endpoint include **only all-five-checks-Pass** items,
excluding any human Fail, Revise, Rejected or outstanding correction. Unknown
printed-page labels remain Unresolved under this strict gate, even when physical
PDF provenance passes. Excluded IDs and reasons are recorded separately. Exported
records retain the complete answer, rubric, fact support groups and evidence
with hashes/offsets; the manifest records audit hashes and the database revision.
The live export reflects later human objections; an earlier versioned snapshot
does not change retroactively.

Use these as explicitly labelled **AI-verified auxiliary data**, not human gold.
Keep their evaluation metrics separate, and do not index the generated QA answers
into the corpus used for held-out KG/RAG evaluation. Exact held-out evidence and
clause overlaps are excluded, but the shared source fragments preclude a claim
of document-independent evaluation. No KG/RAG configuration is evaluated here.

## Reproducibility and attribution

Input documents remain user-supplied. Keep original TSpec-LLM files and
official source files unchanged, preserve their licenses and attribution, and
record hashes for every source and derived artifact. The source manifest is
the sole authority for document URLs. See the parent TSpec-LLM dataset card
for its stated licensing and citation information; verify the terms that
apply to each canonical specification before redistribution.
