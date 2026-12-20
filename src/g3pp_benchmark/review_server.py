"""Loopback-only SQLite persistence for single-reviewer QA packs."""

import argparse
import csv
import io
import json
import logging
import mimetypes
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from g3pp_benchmark.review100 import CHECKS, FIELDS, STATUSES, digest, esc, review_rows
from g3pp_benchmark.review100_precheck import check_entries, load_prechecks
from g3pp_benchmark.review100_single import render_single_page
from g3pp_benchmark.scope import read_json, read_rows
from g3pp_benchmark.utils.hashing import sha256_file

LOG = logging.getLogger(__name__)


class ConflictError(ValueError):
    pass


class ReviewStore:
    def __init__(self, path, pack_hash, items, rows, prechecks=None):
        self.path = Path(path).resolve()
        self.items = {item["item_id"]: item for item in items}
        self.prechecks = prechecks or {}
        if len(self.items) != len(items):
            raise ValueError("Duplicate draft item IDs")
        self.validate(rows)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS items(
                    item_id TEXT PRIMARY KEY, item_sha256 TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reviews(
                    item_id TEXT PRIMARY KEY REFERENCES items(item_id),
                    verdict TEXT NOT NULL, record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS history(
                    sequence INTEGER PRIMARY KEY, revision INTEGER NOT NULL,
                    item_id TEXT NOT NULL REFERENCES items(item_id),
                    saved_at TEXT NOT NULL, record TEXT NOT NULL);
                CREATE VIEW IF NOT EXISTS approved_records AS
                    SELECT items.item_id, items.payload AS item_json, reviews.record AS review_json
                    FROM items JOIN reviews USING(item_id) WHERE reviews.verdict='Approved';
                CREATE TABLE IF NOT EXISTS ai_runs(
                    run_id TEXT PRIMARY KEY, report_sha256 TEXT NOT NULL, report TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ai_checks(
                    run_id TEXT NOT NULL REFERENCES ai_runs(run_id),
                    item_id TEXT NOT NULL REFERENCES items(item_id),
                    all_pass INTEGER NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(run_id,item_id));
            """)
            stored = db.execute("SELECT value FROM metadata WHERE key='pack_hash'").fetchone()
            if stored and stored[0] != pack_hash:
                raise ValueError("Database belongs to different drafts; use a separate database")
            if not stored:
                db.executemany("INSERT INTO metadata VALUES (?,?)", [
                    ("pack_hash", pack_hash), ("revision", "0"),
                ])
                db.executemany("INSERT INTO items VALUES (?,?,?)", [
                    (key, digest(item), json.dumps(item)) for key, item in self.items.items()
                ])
                db.executemany("INSERT INTO reviews VALUES (?,?,?)", [
                    (r["item_id"], r["overall_verdict"], json.dumps(r)) for r in rows
                ])
            persisted = {r[0]: (r[1], json.loads(r[2]))
                         for r in db.execute("SELECT item_id,item_sha256,payload FROM items")}
            if persisted != {key: (digest(item), item) for key, item in self.items.items()}:
                raise ValueError("Database item payloads do not match the bound drafts")
        self.validate(self.load()["rows"])

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def validate(self, rows):
        if not isinstance(rows, list) or len(rows) != len(self.items):
            raise ValueError("Exactly one review row per draft is required")
        seen, reviewers = set(), set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(FIELDS):
                raise ValueError("Unexpected review fields")
            if any(not isinstance(row[k], str) for k in FIELDS):
                raise ValueError("Review fields must be strings")
            key = row["item_id"]
            if key in seen or key not in self.items or row["item_sha256"] != digest(self.items[key]):
                raise ValueError("Unknown, duplicate or stale item binding")
            seen.add(key)
            verdict = row["overall_verdict"]
            if verdict not in STATUSES or any(row[k] not in ("", "Pass", "Fail") for k in CHECKS):
                raise ValueError("Invalid verdict or quality check")
            if verdict != "Pending":
                if not row["reviewer_id"].strip() or not row["review_date"]:
                    raise ValueError("A decision needs reviewer identity and review date")
                datetime.fromisoformat(row["review_date"].replace("Z", "+00:00"))
                reviewers.add(row["reviewer_id"].strip())
            if verdict == "Approved" and (
                any(row[k] != "Pass" for k in CHECKS) or row["suggested_correction"].strip()
            ):
                raise ValueError("Approval needs five Pass checks and no outstanding correction")
            if verdict in ("Revise", "Rejected") and not (
                row["reason"].strip() or row["suggested_correction"].strip()
            ):
                raise ValueError("Revision or rejection needs a reason")
        if len(reviewers) > 1:
            raise ValueError("Only one reviewer is permitted")

    def load(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            revision = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
            rows = {key: json.loads(record)
                    for key, record in db.execute("SELECT item_id,record FROM reviews")}
        return {"revision": revision, "rows": [rows[key] for key in self.items]}

    def save(self, rows, revision, confirmed):
        self.validate(rows)
        if type(revision) is not int or not isinstance(confirmed, list) or any(
            not isinstance(key, str) or key not in self.items for key in confirmed
        ):
            raise ValueError("Invalid revision or confirmation IDs")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
            if revision != current:
                raise ConflictError("Another tab saved newer reviews. Download your CSV, then reload to reconcile.")
            previous = {key: json.loads(record)
                        for key, record in db.execute("SELECT item_id,record FROM reviews")}
            changed = [r for r in rows if r != previous[r["item_id"]]]
            for row in changed:
                if row["overall_verdict"] != "Approved":
                    continue
                key = row["item_id"]
                if key not in confirmed:
                    raise ValueError(f"Personally confirm the approval for {key} before saving")
                report = self.prechecks.get(key)
                if report:
                    if report["checks"]["citation_and_screenshot_accuracy"]["status"] == "Fail":
                        raise ValueError("Failed citation verification blocks approval")
                    if any(c["status"] != "Pass" for c in report["checks"].values()) and not row["reason"].strip():
                        raise ValueError("Explain how human review resolved the automated flags")
            if changed:
                current += 1
                saved_at = datetime.now(timezone.utc).isoformat()
                db.executemany("UPDATE reviews SET verdict=?,record=? WHERE item_id=?", [
                    (r["overall_verdict"], json.dumps(r), r["item_id"]) for r in changed
                ])
                db.executemany("INSERT INTO history(revision,item_id,saved_at,record) VALUES (?,?,?,?)", [
                    (current, r["item_id"], saved_at, json.dumps(r)) for r in changed
                ])
                db.execute("UPDATE metadata SET value=? WHERE key='revision'", (str(current),))
        return current

    def approved(self):
        with closing(self.connect()) as db:
            groups = db.execute("SELECT value FROM metadata WHERE key='dataset_membership'").fetchone()
            groups = json.loads(groups[0]) if groups else {}
            return [
                {**json.loads(item), "review": json.loads(review),
                 **({"review_dataset": groups[key]} if key in groups else {}),
                 "automated_precheck": self.prechecks.get(key)}
                for key, item, review in db.execute("SELECT * FROM approved_records ORDER BY item_id")
            ]

    def register_ai_report(self, report):
        if (report.get("schema_version") != 1 or report.get("automated_only") is not True
                or report["provenance_checks"]["passed"] is not True):
            raise ValueError("Only provenance-validated automated reports can be registered")
        entries = check_entries(report, list(self.items.values()), CHECKS)
        run_id = report["run_id"]
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("AI report needs a run ID")
        report_hash = digest(report)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            pack_hash = db.execute("SELECT value FROM metadata WHERE key='pack_hash'").fetchone()[0]
            if report["draft_items_sha256"] != pack_hash:
                raise ValueError("AI report is bound to different drafts")
            existing = db.execute("SELECT report_sha256 FROM ai_runs WHERE run_id=?", (run_id,)).fetchone()
            if existing and existing[0] != report_hash:
                raise ValueError("AI audit runs are immutable; choose a new run ID")
            if not existing:
                db.execute("INSERT INTO ai_runs VALUES (?,?,?)", (run_id, report_hash, json.dumps(report)))
                db.executemany("INSERT INTO ai_checks VALUES (?,?,?,?)", [
                    (run_id, key, int(all(c["status"] == "Pass" for c in entry["checks"].values())),
                     json.dumps(entry)) for key, entry in entries.items()
                ])
            active = db.execute("SELECT value FROM metadata WHERE key='active_ai_run'").fetchone()
            if not active or active[0] != run_id:
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('active_ai_run',?)", (run_id,))
                db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
        self.prechecks = entries

    def ai_summary(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            active = db.execute("SELECT value FROM metadata WHERE key='active_ai_run'").fetchone()
            if not active:
                return None
            total, passed = db.execute(
                "SELECT count(*),sum(all_pass) FROM ai_checks WHERE run_id=?", active
            ).fetchone()
        return {"run_id": active[0], "total": total, "all_checks_pass": passed,
                "flagged": total - passed, "human_approval": False}

    def ai_assisted(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            active = db.execute("SELECT value FROM metadata WHERE key='active_ai_run'").fetchone()
            if not active:
                raise ValueError("No completed AI verification run is registered")
            report_hash, report_text = db.execute(
                "SELECT report_sha256,report FROM ai_runs WHERE run_id=?", active
            ).fetchone()
            report = json.loads(report_text)
            allowed = db.execute("SELECT value FROM metadata WHERE key='auxiliary_item_ids'").fetchone()
            allowed = set(json.loads(allowed[0])) if allowed else set(self.items)
            records, excluded = [], []
            for item, review, all_pass, result in db.execute("""
                SELECT i.payload,r.record,a.all_pass,a.result
                FROM items i JOIN reviews r USING(item_id) JOIN ai_checks a USING(item_id)
                WHERE a.run_id=? ORDER BY i.item_id
            """, active):
                item, review, result = json.loads(item), json.loads(review), json.loads(result)
                reasons = [f"{key}: {check['status']} - {check['reason']}"
                           for key, check in result["checks"].items() if check["status"] != "Pass"]
                if item["item_id"] not in allowed:
                    reasons.append("Reserved original pilot; excluded from the auxiliary dataset")
                if review["overall_verdict"] in ("Revise", "Rejected") or (
                    review["suggested_correction"].strip() or any(review[k] == "Fail" for k in CHECKS)
                ):
                    reasons.append("Human review has an unresolved objection or correction")
                if not all_pass or reasons:
                    excluded.append({"item_id": item["item_id"], "reasons": reasons})
                    continue
                records.append({
                    **item,
                    "validation": {
                        "kind": "AI-verified auxiliary; not human gold",
                        "ai_run_id": active[0], "ai_report_sha256": report_hash,
                        "checks": result["checks"], "human_review_status": review["overall_verdict"],
                        "limitations": report["limitations"],
                        "usage": "Separate auxiliary development/evaluation data. Do not index QA answers "
                                 "in a held-out benchmark retrieval corpus or mix these labels into human-gold metrics.",
                    },
                })
            revision = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
        return {"records": records, "excluded": excluded, "run_id": active[0],
                "report_sha256": report_hash, "database_revision": revision}


def make_server(pack, store, prechecks, port=8765, *, renderer=render_single_page, assets=None):
    token = secrets.token_urlsafe(32)
    pdfs = {e["canonical_pdf_sha256"]: Path(e["absolute_pdf_path"]).resolve(strict=True)
            for item in store.items.values() for e in item["evidence"]}
    for expected, path in pdfs.items():
        if sha256_file(path) != expected:
            raise ValueError(f"Frozen PDF hash mismatch: {path}")

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def allowed_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.allowed_host():
                self.send(403, b'{"error":"Invalid local host"}')
                return
            path = unquote(urlsplit(self.path).path)
            if path in ("/", "/index.html"):
                current = store.load()
                config = {"token": token, "revision": current["revision"], "path": str(store.path),
                          "ai_run": store.ai_summary()}
                html = renderer(list(store.items.values()), current["rows"], prechecks, database=config)
                for sha, pdf in pdfs.items():
                    html = html.replace(f'href="{esc(pdf.as_uri())}#page=', f'href="/pdf/{sha}.pdf#page=')
                self.send(200, html.encode(), "text/html; charset=utf-8")
            elif path == "/api/reviews":
                self.send(200, json.dumps(store.load()).encode())
            elif path == "/approved_records.jsonl":
                self.send(200, "".join(json.dumps(r) + "\n" for r in store.approved()).encode(),
                          "application/x-ndjson")
            elif path == "/ai_assisted_records.jsonl":
                if store.ai_summary() is None:
                    self.send(404, b'{"error":"No completed AI audit is registered"}')
                    return
                self.send(200, "".join(json.dumps(r) + "\n" for r in store.ai_assisted()["records"]).encode(),
                          "application/x-ndjson")
            elif path == "/review.csv":
                stream = io.StringIO(newline="")
                writer = csv.DictWriter(stream, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(store.load()["rows"])
                self.send(200, stream.getvalue().encode(), "text/csv; charset=utf-8")
            elif path.startswith("/pdf/") and path[5:-4] in pdfs and path.endswith(".pdf"):
                self.serve_file(pdfs[path[5:-4]])
            elif assets is not None and path in assets:
                self.serve_file(assets[path])
            elif path in ("/validation_summary.json", "/draft_items.jsonl") or path.startswith("/images/"):
                file = (pack / path.lstrip("/")).resolve()
                if file.is_relative_to(pack) and file.is_file():
                    self.serve_file(file)
                else:
                    self.send(404, b'{"error":"Asset not found"}')
            else:
                self.send(404, b'{"error":"Not found"}')

        def serve_file(self, path):
            size = path.stat().st_size
            start, end = 0, size - 1
            requested = self.headers.get("Range")
            if requested:
                match = re.fullmatch(r"bytes=(\d+)-(\d*)", requested)
                if match:
                    start = int(match[1])
                    end = min(int(match[2]) if match[2] else end, end)
                if not match or not 0 <= start <= end < size:
                    self.send(416, b'{"error":"Unsupported byte range"}')
                    return
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = stream.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_POST(self):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (not self.allowed_host() or self.headers.get("Origin", origin) != origin
                    or not secrets.compare_digest(self.headers.get("X-Review-Token", ""), token)):
                self.send(403, b'{"error":"Invalid local save authorization"}')
                return
            if self.path != "/api/reviews":
                self.send(404, b'{"error":"Not found"}')
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 2_000_000 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected JSON review state, at most 2 MB")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or set(data) != {"rows", "revision", "confirmed"}:
                    raise ValueError("Unexpected save payload")
                revision = store.save(data["rows"], data["revision"], data["confirmed"])
            except ConflictError as error:
                self.send(409, json.dumps({"error": str(error)}).encode())
            except (ValueError, TypeError, KeyError) as error:
                self.send(400, json.dumps({"error": str(error)}).encode())
            except sqlite3.Error:
                LOG.exception("SQLite save failed")
                self.send(500, b'{"error":"Database save failed; keep the tab open and retry"}')
            else:
                self.send(200, json.dumps({"revision": revision, "saved": True}).encode())

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--prechecks", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    pack = args.pack.resolve(strict=True)
    summary = read_json(pack / "validation_summary.json")
    pack_hash = sha256_file(pack / "draft_items.jsonl")
    if not summary["automated_validation"]["passed"] or summary["draft_items_sha256"] != pack_hash:
        raise ValueError("Review pack is not validated or drafts changed")
    items = list(read_rows(pack / "draft_items.jsonl"))
    precheck_path = args.prechecks or pack / "prechecks.json"
    if args.prechecks and not precheck_path.is_file():
        raise FileNotFoundError(f"Requested AI audit does not exist: {precheck_path}")
    prechecks = load_prechecks(precheck_path, pack, items) if precheck_path.exists() else {}
    store = ReviewStore(args.database, pack_hash, items, review_rows(pack, items), prechecks)
    if precheck_path.exists():
        store.register_ai_report(read_json(precheck_path))
    elif store.ai_summary() is not None:
        raise ValueError("This database has an AI audit; restart with its --prechecks path to avoid losing checks")
    server = make_server(pack, store, prechecks, args.port)
    print(f"Review: http://127.0.0.1:{server.server_port}/\nDatabase: {store.path}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
