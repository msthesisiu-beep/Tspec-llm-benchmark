"""Conservative local KG/RAG pilot; automation never supplies human gold approval."""

import hashlib
import html
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pandas as pd

from g3pp_benchmark.ingestion.grounding import normalize_with_offsets
from g3pp_benchmark.scope import AUDIT_FILES, Scope, read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def verify_audit(scope: Scope, audit: Path) -> dict:
    result = read_json(audit / "scope_validation.json")
    independent_path = audit / "independent_validation/revalidation_results.json"
    independent = read_json(independent_path)
    if (result["policy_sha256"] != scope.sha256 or not result["passed"]
            or not independent["passed"] or independent["failure_counts"]
            or set(result["included_fragments"]) != set(scope.components)
            or not result["included_denominators_and_acceptances_unchanged"]):
        raise ValueError("Audit is not approved for this reduced scope")
    if result["independent_validation_sha256"] != sha256_file(independent_path):
        raise ValueError("Independent validation report changed")
    if set(result["audit_hashes"]) != set(AUDIT_FILES):
        raise ValueError("Incomplete audit hash inventory")
    for name, expected in result["audit_hashes"].items():
        if sha256_file(audit / name) != expected:
            raise ValueError(f"Reduced audit changed: {name}")
        if name in independent["input_sha256"] and independent["input_sha256"][name] != expected:
            raise ValueError(f"Independent validation used different input: {name}")
    for metrics in result["included_fragments"].values():
        if min(metrics["source_coverage"], metrics["markdown_coverage"]) < .95:
            raise ValueError("An included fragment fails the unchanged 95% gate")
    return result


def definition(row: dict) -> tuple[str, str] | None:
    if "definition" not in row["section_name"].lower() or ":" not in row["source_text"]:
        return None
    term, answer = (part.strip() for part in row["source_text"].split(":", 1))
    if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9 ()/-]{1,79}", term)
            or term.upper().startswith(("NOTE", "EXAMPLE"))
            or not 20 <= len(answer) <= 450):
        return None
    return term, answer


def question_for(scope: Scope, row: dict) -> dict:
    reason = scope.selection_reason(row)
    parts = definition(row)
    if reason or parts is None:
        raise ValueError(f"Not eligible for minimal-review generation: {reason or 'not_definition'}")
    term, answer = parts
    scope.require_query(term)
    scope.require_query(answer)
    normalized, starts, ends = normalize_with_offsets(row["evidence_text"])
    target = normalize_with_offsets(answer)[0]
    if normalized.count(target) != 1:
        raise ValueError("Answer does not have a unique exact normalized PDF span")
    start = normalized.index(target)
    return {
        "question_id": "Q-" + digest([scope.sha256, row["evidence_id"]])[:24],
        "policy_sha256": scope.sha256, "evidence_id": row["evidence_id"],
        "question": (
            f'In {row["specification_type"]} {row["specification_number"]} '
            f'V{row["specification_version"]}, how is "{term}" defined?'
        ),
        "answer": answer, "answer_start_offset_page": row["start_offset_page"] + starts[start],
        "answer_end_offset_page": row["start_offset_page"] + ends[start + len(target) - 1],
        "citation": {key: row[key] for key in (
            "source_filename", "source_sha256", "canonical_pdf_path", "canonical_pdf_sha256",
            "specification_number", "specification_version", "clause", "physical_pdf_page",
            "printed_page", "start_offset_page", "end_offset_page", "page_text_sha256",
            "source_paragraph_index",
        )},
        "evidence_text": row["evidence_text"], "markdown_blocks": row["markdown_blocks"],
        "status": "candidate_pending_human_review", "gold_ready": False,
    }


def ordered_questions(scope: Scope, rows: list[dict]) -> list[dict]:
    # Round-robin specifications avoids putting all five questions on the same page.
    groups: dict[str, list[dict]] = {}
    for row in sorted(rows, key=lambda r: (
        r["specification_number"], r["source_filename"], r["source_paragraph_index"],
    )):
        groups.setdefault(row["specification_number"], []).append(question_for(scope, row))
    ordered = []
    while any(groups.values()):
        for group in groups.values():
            if group:
                ordered.append(group.pop(0))
    return ordered


REVIEW_CHECKS = ("answer_supported", "question_unambiguous", "citation_correct",
                 "no_excluded_dependency")


def build_bundle(policy: Path, audit: Path, output: Path) -> dict:
    scope, audit = Scope(policy), audit.resolve()
    verified = verify_audit(scope, audit)
    candidates, excluded = {}, Counter()
    for row in read_rows(audit / "evidence_passages.jsonl"):
        reason = scope.selection_reason(row)
        if reason:
            excluded[reason] += 1
        elif definition(row) is None:
            excluded["not_a_short_definition"] += 1
        else:
            candidates[row["evidence_id"]] = {**row, "markdown_blocks": []}
    for block in read_rows(audit / "markdown_pdf_alignment.jsonl"):
        row = candidates.get(block.get("evidence_id"))
        if row is not None and block["accepted_for_review"]:
            scope.require_record(block)
            if (block["source_filename"] != row["source_filename"]
                    or block["source_paragraph_index"] != row["source_paragraph_index"]):
                raise ValueError("Markdown/source evidence identity mismatch")
            row["markdown_blocks"].append({key: block[key] for key in (
                "markdown_path", "markdown_sha256", "markdown_block_index",
                "source_paragraph_index",
            )})
    rows, seen = [], set()
    for row in candidates.values():
        if not row["markdown_blocks"]:
            excluded["no_verified_markdown_block"] += 1
            continue
        key = normalize_with_offsets(row["source_text"])[0].casefold()
        if key in seen:
            excluded["duplicate_definition"] += 1
            continue
        seen.add(key)
        question_for(scope, row)
        rows.append(row)
    if len(rows) < scope.policy.pilot_size:
        raise ValueError("Fewer than five independently verified simple definitions")
    pages = pd.read_parquet(audit / "page_text.parquet")
    required = {(r["document_id"], r["physical_pdf_page"]) for r in rows}
    page_rows = [
        p for p in pages.to_dict("records")
        if (p["document_id"], p["physical_pdf_page"]) in required
    ]
    by_page = {(p["document_id"], p["physical_pdf_page"]): p for p in page_rows}
    for row in rows:
        raw = by_page[row["document_id"], row["physical_pdf_page"]]["page_text"]
        if raw[row["start_offset_page"]:row["end_offset_page"]] != row["evidence_text"]:
            raise ValueError("Selected evidence no longer matches raw page offsets")
    output.mkdir(parents=True, exist_ok=False)
    database = output / "index.sqlite"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            CREATE TABLE evidence (id TEXT PRIMARY KEY, record TEXT NOT NULL);
            CREATE VIRTUAL TABLE retrieval USING fts5(id UNINDEXED, text);
            CREATE TABLE kg (subject TEXT, predicate TEXT, evidence_id TEXT REFERENCES evidence(id));
        """)
        for row in rows:
            term, _ = definition(row)
            connection.execute("INSERT INTO evidence VALUES (?, ?)",
                               (row["evidence_id"], json.dumps(row, ensure_ascii=False)))
            connection.execute("INSERT INTO retrieval VALUES (?, ?)",
                               (row["evidence_id"], row["source_text"]))
            connection.execute("INSERT INTO kg VALUES (?, 'defined_by', ?)",
                               (term, row["evidence_id"]))
    write_json(output / "raw_pages.json", page_rows)
    questions = ordered_questions(scope, rows)[:scope.policy.pilot_size]
    write_json(output / "pilot.json", {
        "policy_sha256": scope.sha256, "questions": questions, "gold_ready": False,
    })
    write_json(output / "review_template.json", {
        "policy_sha256": scope.sha256, "pilot_sha256": sha256_file(output / "pilot.json"),
        "reviews": [
            {"question_id": q["question_id"], "question_sha256": digest(q),
             "reviewers": [
                 {"reviewer_id": "", "reviewed_at": "", "human_attestation": False,
                  "decision": "pending", **{key: None for key in REVIEW_CHECKS}, "comment": ""}
                 for _ in range(scope.policy.minimum_human_reviewers)
             ]} for q in questions
        ],
    })
    cards = []
    project_root = scope.root
    for q in questions:
        c = q["citation"]
        link = (project_root / c["canonical_pdf_path"]).resolve().as_uri()
        cards.append(
            f'<section><h2>{html.escape(q["question"])}</h2>'
            f'<p><b>Candidate answer:</b> {html.escape(q["answer"])}</p>'
            f'<p><a href="{html.escape(link)}#page={c["physical_pdf_page"]}">'
            f'Frozen PDF page {c["physical_pdf_page"]}</a>; clause {html.escape(c["clause"])}; '
            f'raw offsets [{c["start_offset_page"]}, {c["end_offset_page"]})</p>'
            f'<pre>{html.escape(q["evidence_text"])}</pre>'
            f'<p>ID: {q["question_id"]}</p></section>'
        )
    (output / "review.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Five-question review</title>'
        '<style>body{font:17px system-ui;max-width:1000px;margin:3em auto}'
        'section{border-top:1px solid #aaa;padding:1em 0}pre{white-space:pre-wrap}</style>'
        '<h1>Five-question evidence pilot - NOT GOLD</h1>'
        '<p>Two distinct humans review each item: answer support, question clarity, citation '
        'accuracy, and absence of excluded-fragment dependencies. Save decisions in a copy of '
        'review_template.json; identify each reviewer and supply an ISO timestamp. '
        'Pending, rejected, missing or conflicting decisions block scoring and scaling.</p>'
        + "".join(cards) + '</html>', encoding="utf-8",
    )
    result = {
        "policy_path": str(scope.path), "policy_sha256": scope.sha256,
        "audit_path": str(audit), "scope_validation_sha256": sha256_file(audit / "scope_validation.json"),
        "files": {name: sha256_file(output / name) for name in (
            "index.sqlite", "raw_pages.json", "pilot.json", "review_template.json", "review.html",
        )},
        "indexed_definitions": len(rows), "pilot_questions": len(questions),
        "included_audit_fragments": len(verified["included_fragments"]),
        "selection_exclusions": dict(excluded),
        "index_scope": "Conservative short definitions only; not the full audited corpus.",
        "kg_scope": "Term --defined_by--> exact evidence; no inferred domain relations.",
        "gold_ready": False, "scaling_blocked_until_human_review": True,
    }
    write_json(output / "bundle.json", result)
    corpus = ScopedCorpus(policy, output)
    controls = corpus.leakage_controls()
    write_json(output / "leakage_checks.json", controls)
    if not controls["passed"]:
        raise ValueError("A scope leakage control failed")
    return result


class ScopedCorpus:
    def __init__(self, policy: Path, bundle: Path):
        self.scope, self.path = Scope(policy), bundle.resolve()
        self.metadata = read_json(self.path / "bundle.json")
        if self.metadata["policy_sha256"] != self.scope.sha256:
            raise ValueError("Bundle uses a different policy")
        required = {"index.sqlite", "raw_pages.json", "pilot.json", "review_template.json", "review.html"}
        if set(self.metadata["files"]) != required:
            raise ValueError("Incomplete scoped bundle")
        for name, expected in self.metadata["files"].items():
            if sha256_file(self.path / name) != expected:
                raise ValueError(f"Scoped bundle changed: {name}")
        audit = Path(self.metadata["audit_path"])
        if sha256_file(audit / "scope_validation.json") != self.metadata["scope_validation_sha256"]:
            raise ValueError("Bundle audit validation changed")
        verify_audit(self.scope, audit)
        self.rows = {}
        with closing(self.connect()) as connection:
            for evidence_id, record in connection.execute("SELECT id, record FROM evidence"):
                row = json.loads(record)
                if evidence_id != row["evidence_id"] or self.scope.selection_reason(row):
                    raise ValueError("Index contains ineligible evidence")
                question_for(self.scope, row)
                self.rows[evidence_id] = row
            indexed = dict(connection.execute("SELECT id, text FROM retrieval"))
            if indexed != {key: r["source_text"] for key, r in self.rows.items()}:
                raise ValueError("Retrieval index differs from checked evidence")
            edges = list(connection.execute("SELECT subject, predicate, evidence_id FROM kg"))
            expected = [(definition(r)[0], "defined_by", key) for key, r in self.rows.items()]
            if sorted(edges) != sorted(expected):
                raise ValueError("KG differs from checked evidence")
        self.questions = ordered_questions(self.scope, list(self.rows.values()))
        self.pilot = read_json(self.path / "pilot.json")
        if self.pilot["questions"] != self.questions[:self.scope.policy.pilot_size]:
            raise ValueError("Pilot differs from canonical scoped questions")

    def connect(self) -> sqlite3.Connection:
        uri = "file:" + quote(str(self.path / "index.sqlite"), safe="/") + "?mode=ro&immutable=1"
        return sqlite3.connect(uri, uri=True)

    def select(self, evidence_id: str) -> dict:
        if evidence_id not in self.rows:
            raise ValueError("Evidence ID is not in the scoped, verified index")
        row = self.rows[evidence_id]
        self.scope.require_record(row)
        return json.loads(json.dumps(row))

    def retrieve(self, query: str, limit: int = 5) -> list[dict]:
        self.scope.require_query(query)
        if not 1 <= limit <= 20:
            raise ValueError("Retrieval limit must be between 1 and 20")
        terms = re.findall(r"[A-Za-z0-9]+", query)
        if not terms:
            raise ValueError("Query must contain searchable words")
        expression = " OR ".join(f'"{term}"' for term in terms)
        with closing(self.connect()) as connection:
            ids = connection.execute(
                "SELECT id FROM retrieval WHERE retrieval MATCH ? ORDER BY rank, id LIMIT ?",
                (expression, limit),
            ).fetchall()
        return [self.select(item[0]) for item in ids]

    def graph(self, query: str, limit: int = 5) -> list[dict]:
        rows = self.retrieve(query, limit)
        return [
            {"subject": definition(r)[0], "predicate": "defined_by",
             "evidence_id": r["evidence_id"], "evidence": r}
            for r in rows
        ]

    def require_reviews(self, path: Path) -> dict:
        review = read_json(path)
        if (review["policy_sha256"] != self.scope.sha256
                or review["pilot_sha256"] != sha256_file(self.path / "pilot.json")):
            raise ValueError("Review belongs to a different policy or pilot")
        questions = {q["question_id"]: q for q in self.pilot["questions"]}
        records = review["reviews"]
        if len(records) != len(questions) or {r["question_id"] for r in records} != questions.keys():
            raise ValueError("Review must cover exactly the five pilot questions")
        for record in records:
            q = questions[record["question_id"]]
            if record["question_sha256"] != digest(q):
                raise ValueError("Reviewed question/evidence changed")
            reviewers = record["reviewers"]
            ids = {r["reviewer_id"].strip().casefold() for r in reviewers}
            if ("" in ids or len(ids) != len(reviewers)
                    or len(ids) < self.scope.policy.minimum_human_reviewers):
                raise ValueError("Two or more distinct named human reviewers are required per question")
            for reviewer in reviewers:
                if (reviewer["decision"] != "approve" or reviewer["human_attestation"] is not True
                        or any(reviewer[key] is not True for key in REVIEW_CHECKS)):
                    raise ValueError("Pending, rejected, or incomplete human review blocks scaling/scoring")
                datetime.fromisoformat(reviewer["reviewed_at"])
        return {"passed": True, "review_sha256": sha256_file(path),
                "reviewed_questions": len(questions), "gold_ready": False}

    def generate(self, count: int = 5, reviews: Path | None = None) -> list[dict]:
        if not 1 <= count <= len(self.questions):
            raise ValueError(f"Requested count must be between 1 and {len(self.questions)}")
        if count > self.scope.policy.pilot_size:
            if reviews is None:
                raise ValueError("Human-reviewed pilot required before scaling")
            self.require_reviews(reviews)
        return json.loads(json.dumps(self.questions[:count]))

    def score(self, predictions: list[dict], reviews: Path) -> dict:
        approved = self.require_reviews(reviews)
        questions = {q["question_id"]: q for q in self.pilot["questions"]}
        if (len(predictions) != len(questions)
                or {p["question_id"] for p in predictions} != questions.keys()):
            raise ValueError("Score exactly the reviewed pilot; missing, duplicate or unknown IDs rejected")
        correct = 0
        for prediction in predictions:
            question = questions[prediction["question_id"]]
            row = self.select(prediction["evidence_id"])
            if row["evidence_id"] != question["evidence_id"]:
                raise ValueError("Prediction cites evidence different from the reviewed question")
            self.scope.require_query(prediction["answer"])
            correct += (
                normalize_with_offsets(prediction["answer"])[0].casefold()
                == normalize_with_offsets(question["answer"])[0].casefold()
            )
        return {
            "metric": "human-reviewed pilot normalized exact match", "correct": correct,
            "total": len(questions), "score": correct / len(questions),
            "policy_sha256": self.scope.sha256, **approved,
            "scope": "Five reviewed definitions, not full benchmark performance.",
        }

    def leakage_controls(self) -> dict:
        controls = {}
        allowed = next(iter(self.rows.values()))
        same_document = next(
            c for c in self.scope.components.values()
            if c.document_id == self.scope.excluded.document_id
        )
        for label, row in {
            "excluded_source": {**allowed, "source_filename": self.scope.policy.excluded_fragment},
            "relabelled_excluded_page": {
                **allowed, **same_document.model_dump(exclude={"first_page", "last_page"}),
                "physical_pdf_page": self.scope.excluded.first_page,
            },
            "changed_source_hash": {**allowed, "source_sha256": "0" * 64},
        }.items():
            try:
                self.scope.require_record(row)
            except ValueError:
                controls[label] = True
            else:
                controls[label] = False
        query = self.scope.policy.excluded_fragment
        for label, function in (("retrieval", self.retrieve), ("kg", self.graph)):
            try:
                function(query)
            except ValueError:
                controls[label + "_rejects_excluded_target"] = True
            else:
                controls[label + "_rejects_excluded_target"] = False
        for label, function in (
            ("unknown_evidence", lambda: self.select("excluded-or-unknown-id")),
            ("scale_without_review", lambda: self.generate(self.scope.policy.pilot_size + 1)),
            ("score_without_review", lambda: self.score([], self.path / "review_template.json")),
        ):
            try:
                function()
            except ValueError:
                controls[label + "_rejected"] = True
            else:
                controls[label + "_rejected"] = False
        controls["all_indexed_sources_allowlisted"] = all(
            r["source_filename"] in self.scope.components for r in self.rows.values()
        )
        controls["all_questions_bind_to_checked_evidence"] = all(
            q["evidence_id"] in self.rows for q in self.questions
        )
        return {"passed": all(controls.values()), "controls": controls,
                "indexed_records_checked": len(self.rows), "gold_ready": False}
