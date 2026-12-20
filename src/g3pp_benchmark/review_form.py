"""Offline review UI; exported decisions retain the immutable pilot bindings."""

import base64
import hashlib
import json
from contextlib import ExitStack

import fitz

from g3pp_benchmark.ingestion.grounding import normalize_with_offsets
from g3pp_benchmark.scope import read_json
from g3pp_benchmark.scoped_pipeline import ScopedCorpus
from g3pp_benchmark.utils.hashing import sha256_file
from g3pp_benchmark.validation.legacy_equations import glyphs


def span_rectangles(page: fitz.Page, text: str, geometry: dict, start: int, end: int) -> list:
    if not 0 <= start < end <= len(text):
        raise ValueError("Preview offsets are outside the frozen page")
    lines, covered = {}, set()
    for offset, char in geometry.items():
        positions = set(range(offset, offset + len(char["text"])))
        if offset < end and offset + len(char["text"]) > start:
            covered.update(positions)
            baseline = round(char["baseline"], 2)
            rect = fitz.Rect(char["bbox"])
            lines[baseline] = lines[baseline] | rect if baseline in lines else rect
    if any(i not in covered for i in range(start, end) if not text[i].isspace()):
        raise ValueError("Preview cannot map every non-whitespace character to a PDF glyph")
    if not lines:
        raise ValueError("Preview has no glyph rectangles")
    return [list(rect * page.rotation_matrix) for rect in lines.values()]


def raster(page: fitz.Page, clip: fitz.Rect | None = None) -> dict:
    pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False)
    png = pixmap.tobytes("png")
    return {
        "data_url": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
        "bounds": [pixmap.x / 2, pixmap.y / 2,
                   (pixmap.x + pixmap.width) / 2, (pixmap.y + pixmap.height) / 2],
        "png_sha256": hashlib.sha256(png).hexdigest(),
    }


def pdf_previews(corpus: ScopedCorpus) -> dict:
    pages, previews = {}, []
    with ExitStack() as stack:
        pdfs = {}
        for q in corpus.pilot["questions"]:
            citation = q["citation"]
            path = corpus.scope.root / citation["canonical_pdf_path"]
            if path not in pdfs:
                if sha256_file(path) != citation["canonical_pdf_sha256"]:
                    raise ValueError("Frozen PDF hash changed before preview rendering")
                pdfs[path] = stack.enter_context(fitz.open(path))
            page = pdfs[path][citation["physical_pdf_page"] - 1]
            raw = page.get_text("text", sort=False)
            start, end = citation["start_offset_page"], citation["end_offset_page"]
            if (hashlib.sha256(raw.encode()).hexdigest() != citation["page_text_sha256"]
                    or raw[start:end] != q["evidence_text"]):
                raise ValueError("Preview citation differs from the exact frozen page slice")
            a, b = q["answer_start_offset_page"], q["answer_end_offset_page"]
            if not start <= a < b <= end or (
                normalize_with_offsets(raw[a:b])[0] != normalize_with_offsets(q["answer"])[0]
            ):
                raise ValueError("Preview answer offsets differ from the frozen answer span")
            geometry = glyphs(page)
            evidence = span_rectangles(page, raw, geometry, start, end)
            answer = span_rectangles(page, raw, geometry, a, b)
            region = fitz.Rect(evidence[0])
            for rect in evidence[1:]:
                region |= fitz.Rect(rect)
            clip = fitz.Rect(region.x0 - 15, region.y0 - 45,
                             region.x1 + 15, region.y1 + 45) & page.rect
            page_key = citation["canonical_pdf_sha256"] + ":" + str(citation["physical_pdf_page"])
            if page_key not in pages:
                pages[page_key] = raster(page)
            previews.append({
                "page_key": page_key, "crop": raster(page, clip),
                "evidence_rectangles": evidence, "answer_rectangles": answer,
            })
    return {"pages": pages, "previews": previews}


def render_review_form(corpus: ScopedCorpus) -> str:
    payload = {
        "template": read_json(corpus.path / "review_template.json"),
        "questions": corpus.pilot["questions"],
        "excluded_fragment": corpus.scope.policy.excluded_fragment,
        "excluded_pdf_pages": [corpus.scope.excluded.first_page, corpus.scope.excluded.last_page],
        "pdf_urls": [
            (corpus.scope.root / q["citation"]["canonical_pdf_path"]).resolve().as_uri()
            + f'#page={q["citation"]["physical_pdf_page"]}'
            for q in corpus.pilot["questions"]
        ],
        "images": pdf_previews(corpus),
    }
    encoded = json.dumps(payload, ensure_ascii=True).replace("<", "\\u003c")
    return HTML.replace("__DATA__", encoded)


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy"
 content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; img-src data:; base-uri 'none'; form-action 'none'">
<title>Quick review - five-question pilot</title>
<style>
:root{color-scheme:light;--ink:#172b42;--accent:#075c50;--line:#ccd6df}
*{box-sizing:border-box}body{margin:0;background:#f1f5f8;color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1450px;margin:2rem auto;padding:0 1rem 4rem}
h1{margin:.25rem 0;font-size:2rem}h2{font-size:1.25rem;margin:.4rem 0}
.badge{font-weight:700;letter-spacing:.08em;color:var(--accent);font-size:.8rem}
.panel,.card{background:white;border:1px solid var(--line);border-radius:12px;padding:1.3rem;margin:1rem 0}
.notice{border-left:4px solid #bc7900;background:#fff7e7;padding:1rem}
.controls{display:flex;flex-wrap:wrap;gap:.7rem;align-items:center}
label{display:block}input[type=text],textarea{font:inherit;padding:.6rem;border:1px solid #8193a3;border-radius:6px}
input[type=text]{width:min(100%,370px)}textarea{width:100%;min-height:65px}
input[type=checkbox]{width:18px;height:18px;vertical-align:middle;margin-right:.5rem;accent-color:var(--accent)}
button,.pdf{font:inherit;border-radius:6px;padding:.6rem .8rem;border:1px solid #8296a7;cursor:pointer;background:white;color:var(--ink)}
button.primary{background:var(--accent);color:white;border-color:var(--accent)}
button:disabled{opacity:.5;cursor:not-allowed}button:focus-visible,a:focus-visible,input:focus-visible,textarea:focus-visible{outline:3px solid #2980bd;outline-offset:3px}
.decision{font-weight:700}.approved{color:#076043}.rejected{color:#a02d20}
.evidence{white-space:pre-wrap;background:#f2f6f9;padding:1rem;border-radius:6px;overflow-wrap:anywhere}
.muted{color:#485b6f;font-size:.9rem}.checks{display:grid;grid-template-columns:1fr 1fr;gap:.5rem;margin:1rem 0}
#message{white-space:pre-wrap;padding:.5rem 0}#message.error{color:#a02d20}
.toolbar{position:sticky;top:0;z-index:1;background:#fff;border-bottom:2px solid var(--accent);padding:.7rem 1rem}
.toolbar p{margin:.3rem 0}.card{scroll-margin-top:110px}
details{margin:.7rem 0}summary{cursor:pointer}
.comparison{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.2fr);gap:1.3rem;align-items:start}
.pdf-panel{background:#f6f8fa;padding:.6rem;border:1px solid var(--line);border-radius:8px}
.pdf-scroll{overflow:auto;max-height:750px;margin-top:.6rem}.pdf-view{position:relative;width:100%}
.pdf-view img{width:100%;display:block}.highlight{position:absolute;pointer-events:none}
.highlight.evidence-box{background:rgba(255,199,0,.22);border:1px solid #a06c00}
.highlight.answer-box{border:2px solid #0065bf;background:rgba(0,110,220,.06)}
.pdf-panel .controls{gap:.4rem}.pdf-panel button{font-size:.9rem;padding:.35rem .5rem}
@media(max-width:650px){.comparison{grid-template-columns:1fr}.checks{grid-template-columns:1fr}.toolbar{position:static}h1{font-size:1.65rem}.card{padding:1rem}}
</style>
</head>
<body><main>
<div class="badge">LOCAL / OFFLINE / NOT GOLD</div>
<h1>Five questions. One careful review.</h1>
<p>Read the answer and exact evidence, open the frozen PDF if needed, then decide for each item.
Nothing is approved by default. No data is uploaded and no project files are changed.</p>
<p>The side-by-side PNGs are rendered from the hash-checked frozen PDFs, not reconstructed text.
Amber highlights the cited evidence; blue outlines the answer. Offsets are zero-based characters in
the raw page text, not pixels; ranges are half-open [start, end). Images are embedded for offline sharing.</p>
<aside class="notice"><strong>Is five enough?</strong> Enough for a small workflow smoke test, not
benchmark-wide quality assurance. These are five deliberately simple definitions from two specifications,
not a random or representative sample. Tables, equations and multi-hop questions are not covered.
After two independent approvals per item, expand candidates in small batches and review examples from
each new question type and source before gold use. Ten decisions on five questions are still only five
distinct questions.</aside>
<p id="scope-note" class="muted"></p>
<section class="panel" aria-labelledby="identity-title">
<h2 id="identity-title">1. Identify yourself</h2>
<label for="reviewer">Reviewer name or email (ASCII)</label>
<input id="reviewer" type="text" autocomplete="off" maxlength="120" placeholder="Your name or email">
<label><input id="attest" type="checkbox">I am this reviewer and will personally make these decisions.</label>
<button id="start" class="primary" type="button">Start my review</button>
<p class="muted">Each reviewer should start independently in their own copy or tab. Reviewer identity is
self-declared; the curator must ensure two real, independent people reviewed the questions.</p>
</section>
<div class="toolbar">
<strong id="progress" aria-live="polite">Not started - 0 / 5 decisions</strong>
<p id="gate" class="muted">Human review is incomplete.</p>
<div class="controls">
<button id="download" type="button" disabled>Download review JSON</button>
<label for="import">Resume / merge review JSON:</label>
<input id="import" type="file" accept=".json,application/json" disabled>
</div>
<p class="muted">Save a draft at any time. Finish your own five decisions before importing another
reviewer's file; their judgments stay hidden. Rejections or conflicts block the gate.</p>
<div id="message" role="status" aria-live="polite"></div>
</div>
<div id="cards"></div>
<section class="panel">
<h2>3. Hand off the decisions</h2>
<p>Download your JSON and send the unchanged HTML to the second reviewer. After both independently
finish, either reviewer can import the other's JSON and download the combined file.
Partial JSON is a draft, not approval. Downloads do not automatically unlock generation.</p>
<p>Save the combined file outside the frozen bundle, then run the existing
<code>scoped-check-review</code> command. Its policy, evidence hashes and two-reviewer checks remain
authoritative. Do not edit the original pilot or blank template.</p>
<p class="muted">This page does not autosave. Download before closing. Keep a separate JSON for each
reviewer and the combined result.</p>
</section>
</main>
<script id="review-data" type="application/json">__DATA__</script>
<script>
"use strict";
const payload = JSON.parse(document.getElementById("review-data").textContent);
document.getElementById("scope-note").textContent = "Excluded from this benchmark: " +
  payload.excluded_fragment + " (original TS 38.523-1 PDF pages " +
  payload.excluded_pdf_pages[0] + "-" + payload.excluded_pdf_pages[1] +
  "). Other TS 38.523-1 fragments remain included. Reject a question that needs the excluded fragment.";
const checks = {
  answer_supported: "The answer is fully supported by this evidence",
  question_unambiguous: "The question is clear and unambiguous",
  citation_correct: "The PDF page, clause and cited span are correct",
  no_excluded_dependency: "No excluded-fragment evidence is needed"
};
let state = structuredClone(payload.template);
let active = "";
let dirty = false;
const key = value => value.trim().toLowerCase();
const validId = value => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9 ._@+-]{0,119}$/.test(value.trim());
const current = item => item.reviewers.find(r => active && key(r.reviewer_id) === key(active));
const complete = () => state.reviews.every(item => ["approve", "reject"].includes(current(item)?.decision));
const blank = () => structuredClone(payload.template.reviews[0].reviewers[0]);
function message(text, error = false) {
  const box = document.getElementById("message");
  box.textContent = text; box.className = error ? "error" : "";
}
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function updateProgress() {
  const count = state.reviews.filter(item => ["approve", "reject"].includes(current(item)?.decision)).length;
  document.getElementById("progress").textContent = (active || "Not started") + " - " + count + " / " + state.reviews.length + " decisions";
  const ready = state.reviews.every(item => item.reviewers.every(r =>
    r.reviewer_id && r.decision === "approve" && r.human_attestation === true &&
    Object.keys(checks).every(k => r[k] === true)));
  document.getElementById("gate").textContent = ready
    ? "Both declared reviews approve all five. Download and run scoped-check-review; not gold."
    : "Review gate incomplete or rejected. Larger generation remains blocked.";
}
function pending(review) {
  review.decision = "pending"; review.reviewed_at = ""; review.human_attestation = false;
  dirty = true;
}
function pdfPanel(index, citation) {
  const preview = payload.images.previews[index];
  const panel = element("aside", undefined, "pdf-panel");
  panel.append(element("strong", "Frozen PDF page " + citation.physical_pdf_page +
    " | printed label " + (citation.printed_page || "not detected")));
  panel.append(element("p", "Amber: evidence | Blue: answer | display overlays only", "muted"));
  const controls = element("div", undefined, "controls");
  const toggle = element("button", "Show full page"), zoom = element("button", "Zoom 2x");
  toggle.type = zoom.type = "button"; controls.append(toggle, zoom); panel.append(controls);
  const scroll = element("div", undefined, "pdf-scroll"), view = element("div", undefined, "pdf-view");
  scroll.append(view); panel.append(scroll);
  let full = false, large = false;
  function draw() {
    const image = full ? payload.images.pages[preview.page_key] : preview.crop;
    view.replaceChildren(); view.style.width = large ? "200%" : "100%";
    const img = element("img");
    img.src = image.data_url; img.alt = (full ? "Full frozen" : "Context crop of frozen") +
      " PDF page " + citation.physical_pdf_page + " for question " + (index + 1);
    view.append(img);
    const [x0, y0, x1, y1] = image.bounds;
    for (const [name, rectangles] of [["evidence-box", preview.evidence_rectangles], ["answer-box", preview.answer_rectangles]]) {
      for (const rect of rectangles) {
        const overlay = element("div", undefined, "highlight " + name);
        overlay.style.left = (100 * (rect[0] - x0) / (x1 - x0)) + "%";
        overlay.style.top = (100 * (rect[1] - y0) / (y1 - y0)) + "%";
        overlay.style.width = (100 * (rect[2] - rect[0]) / (x1 - x0)) + "%";
        overlay.style.height = (100 * (rect[3] - rect[1]) / (y1 - y0)) + "%";
        view.append(overlay);
      }
    }
    toggle.textContent = full ? "Show evidence context" : "Show full page";
    zoom.textContent = large ? "Fit width" : "Zoom 2x";
  }
  toggle.addEventListener("click", () => {full = !full; draw();});
  zoom.addEventListener("click", () => {large = !large; draw();});
  const metadata = element("details");
  metadata.append(element("summary", "PDF and raster hashes / highlight coordinates"));
  const text = element("pre", "PDF SHA-256: " + citation.canonical_pdf_sha256 +
    "\nFull-page PNG SHA-256: " + payload.images.pages[preview.page_key].png_sha256 +
    "\nEvidence rectangles (PDF points):\n" + JSON.stringify(preview.evidence_rectangles));
  text.style.whiteSpace = "pre-wrap"; text.style.overflowWrap = "anywhere";
  metadata.append(text); panel.append(metadata); draw();
  return panel;
}
function renderCards() {
  const cards = document.getElementById("cards"); cards.replaceChildren();
  payload.questions.forEach((q, index) => {
    const item = state.reviews[index], review = current(item), c = q.citation;
    const card = element("section", undefined, "card");
    card.id = "question-" + (index + 1);
    card.append(element("div", "QUESTION " + (index + 1) + " OF " + state.reviews.length, "badge"));
    card.append(element("h2", q.question));
    const comparison = element("div", undefined, "comparison"), prose = element("div");
    prose.append(element("p", "Candidate answer: " + q.answer));
    const link = element("a", "Open frozen PDF - page " + c.physical_pdf_page, "pdf");
    link.href = payload.pdf_urls[index]; link.target = "_blank"; link.rel = "noopener";
    prose.append(link, element("p", "Clause " + c.clause + " | raw evidence offsets [" +
      c.start_offset_page + ", " + c.end_offset_page + ") | answer offsets [" +
      q.answer_start_offset_page + ", " + q.answer_end_offset_page + ")", "muted"));
    prose.append(element("div", q.evidence_text, "evidence"));
    const details = element("details");
    details.append(element("summary", "Source identity and answer offsets"),
      element("p", c.source_filename + " | source paragraph " + c.source_paragraph_index, "muted"),
      element("p", "Answer offsets [" + q.answer_start_offset_page + ", " + q.answer_end_offset_page + ") | " + q.question_id, "muted"));
    prose.append(details); comparison.append(prose, pdfPanel(index, c)); card.append(comparison);
    const checklist = element("div", undefined, "checks");
    for (const [field, label] of Object.entries(checks)) {
      const wrapper = element("label"), box = element("input");
      box.type = "checkbox"; box.checked = review?.[field] === true; box.disabled = !active;
      box.addEventListener("change", () => {
        review[field] = box.checked; pending(review); renderCards();
      });
      wrapper.append(box, document.createTextNode(label)); checklist.append(wrapper);
    }
    card.append(checklist);
    const noteLabel = element("label", "Comment / issue (required when rejecting)");
    const note = element("textarea");
    note.id = "note-" + index; noteLabel.htmlFor = note.id;
    note.value = review?.comment || ""; note.disabled = !active;
    note.addEventListener("input", () => {review.comment = note.value; pending(review); updateProgress();
      status.textContent = "Your decision: pending (comment changed)"; status.className = "decision";});
    card.append(noteLabel, note);
    const actions = element("div", undefined, "controls");
    const approve = element("button", "Confirm all 4 checks and approve", "primary");
    approve.type = "button"; approve.disabled = !active;
    approve.addEventListener("click", () => {
      Object.keys(checks).forEach(field => {review[field] = true;});
      review.decision = "approve"; review.human_attestation = true;
      review.reviewed_at = new Date().toISOString(); dirty = true; renderCards();
      message("Recorded your explicit approval for question " + (index + 1) + ". Download to save.");
    });
    const reject = element("button", "Reject / needs correction");
    reject.type = "button"; reject.disabled = !active;
    reject.addEventListener("click", () => {
      if (!review.comment.trim()) {message("Add an issue comment before rejecting.", true); note.focus(); return;}
      review.decision = "reject"; review.human_attestation = true;
      review.reviewed_at = new Date().toISOString(); dirty = true; renderCards();
      message("Question " + (index + 1) + " rejected. This blocks the review gate.");
    });
    actions.append(approve, reject); card.append(actions);
    const status = element("p", "Your decision: " + (review?.decision || "pending"),
      "decision " + (review?.decision === "approve" ? "approved" : review?.decision === "reject" ? "rejected" : ""));
    card.append(status); cards.append(card);
  });
  updateProgress();
}
function mergeReviews(incoming) {
  if (!incoming || incoming.policy_sha256 !== state.policy_sha256 ||
      incoming.pilot_sha256 !== state.pilot_sha256 || !Array.isArray(incoming.reviews) ||
      incoming.reviews.length !== state.reviews.length) throw Error("Different policy/pilot or incomplete question inventory.");
  const next = structuredClone(state), questionIds = new Set();
  const resumingOwnComplete = incoming.reviews.every(item => Array.isArray(item.reviewers) &&
    item.reviewers.some(r => validId(r?.reviewer_id) && key(r.reviewer_id) === key(active) &&
      ["approve", "reject"].includes(r.decision)));
  for (const item of incoming.reviews) {
    const target = next.reviews.find(r => r.question_id === item.question_id);
    if (!target || questionIds.has(item.question_id) || item.question_sha256 !== target.question_sha256 ||
        !Array.isArray(item.reviewers) || item.reviewers.length !== target.reviewers.length)
      throw Error("Changed question binding or duplicate/missing question.");
    questionIds.add(item.question_id);
    const ids = new Set();
    for (const review of item.reviewers) {
      if (!review || Object.keys(review).sort().join("|") !== Object.keys(blank()).sort().join("|"))
        throw Error("Unexpected review fields.");
      if (review.reviewer_id === "") {
        if (Object.keys(blank()).some(k => review[k] !== blank()[k])) throw Error("An unnamed slot contains decisions.");
        continue;
      }
      if (!validId(review.reviewer_id) || ids.has(key(review.reviewer_id))) throw Error("Invalid or duplicate reviewer ID.");
      ids.add(key(review.reviewer_id));
      if (!["pending", "approve", "reject"].includes(review.decision) ||
          typeof review.comment !== "string" || typeof review.human_attestation !== "boolean" ||
          Object.keys(checks).some(k => ![true, false, null].includes(review[k])))
        throw Error("Invalid decision or checklist values.");
      if (review.decision === "pending") {
        if (review.reviewed_at !== "" || review.human_attestation) throw Error("Pending review has an approval attestation.");
      } else if (review.human_attestation !== true || typeof review.reviewed_at !== "string" ||
                 !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(review.reviewed_at) ||
                 !Number.isFinite(Date.parse(review.reviewed_at))) throw Error("Missing human attestation or ISO timestamp.");
      if (review.decision === "approve" && Object.keys(checks).some(k => review[k] !== true))
        throw Error("Approval is missing one or more checks.");
      if (review.decision === "reject" && !review.comment.trim()) throw Error("Rejected review needs an issue comment.");
      if (key(review.reviewer_id) !== key(active) && !complete() && !resumingOwnComplete)
        throw Error("Finish your own independent decisions before merging another reviewer.");
      let slot = target.reviewers.findIndex(r => r.reviewer_id && key(r.reviewer_id) === key(review.reviewer_id));
      if (slot < 0) slot = target.reviewers.findIndex(r => !r.reviewer_id);
      if (slot < 0) throw Error("No free reviewer slot; this file names a different reviewer.");
      const existing = target.reviewers[slot];
      if (existing.decision !== "pending") {
        if (review.decision === "pending") continue;
        if (Object.keys(blank()).some(k => existing[k] !== review[k])) throw Error("Conflicting saved decision; nothing was imported.");
      }
      target.reviewers[slot] = structuredClone(review);
    }
  }
  return next;
}
document.getElementById("start").addEventListener("click", () => {
  const name = document.getElementById("reviewer").value.trim();
  if (!validId(name) || !document.getElementById("attest").checked) {
    message("Enter your ASCII name/email and confirm you are personally reviewing.", true); return;
  }
  active = name;
  state.reviews.forEach(item => {item.reviewers[0].reviewer_id = active;});
  for (const id of ["reviewer", "attest", "start"]) document.getElementById(id).disabled = true;
  for (const id of ["download", "import"]) document.getElementById(id).disabled = false;
  dirty = true; renderCards(); message("Started. Review all four criteria before approving each question.");
});
document.getElementById("import").addEventListener("change", async event => {
  const file = event.target.files[0]; if (!file) return;
  try {
    if (file.size > 1024 * 1024) throw Error("Review file exceeds 1 MiB.");
    const next = mergeReviews(JSON.parse(await file.text()));
    state = next; dirty = true; renderCards(); message("Validated and merged. Download the combined JSON to save it.");
  } catch (error) {message("Import rejected: " + error.message, true);}
  event.target.value = "";
});
document.getElementById("download").addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(state, null, 2) + "\n"], {type: "application/json"}));
  const link = element("a");
  link.href = url; link.download = "reduced_scope_v1_decisions.json";
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  dirty = false; message("Download requested. Keep the JSON file; no project files were changed.");
});
addEventListener("beforeunload", event => {
  if (dirty) {event.preventDefault(); event.returnValue = "";}
});
renderCards();
</script>
</body></html>
"""
