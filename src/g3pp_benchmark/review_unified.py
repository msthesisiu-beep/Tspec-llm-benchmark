"""One authoritative review database, with original-pilot and auxiliary roles preserved."""

import argparse
import json
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from g3pp_benchmark.review100 import digest, esc
from g3pp_benchmark.review100_precheck import load_prechecks
from g3pp_benchmark.review100_single import SCRIPT, render_single_page
from g3pp_benchmark.review_server import ReviewStore, make_server
from g3pp_benchmark.scope import read_json, read_rows, write_json
from g3pp_benchmark.utils.hashing import sha256_file

SETS = (
    ("original100", "Original 100 - held-out candidate", "human_review_100_v2",
     "pilot_100.sqlite3", "prechecks.json"),
    ("additional500", "Additional 500 - AI-assisted", "human_review_500_v6",
     "pilot_500_v6.sqlite3", "ai_audit_v2/ai_audit_v2_prechecks.json"),
)
LABELS = {key: label for key, label, *_ in SETS}

VIEW_LOGIC = r"""
function selectReviewTab(tab){
  if(activeReviewTab!==tab){
    activeReviewTab=tab;
    document.getElementById('status').value='';
  }
  filter();
}
function filter(){
  const query=document.getElementById('search').value.toLowerCase().trim();
  const counts={review:0,automatic:0,approved:0,rejected:0},visible=[];
  for(const q of questions){
    const row=byId.get(q.id),verdict=row.overall_verdict;
    const automatic=q.dataset.auto==='Pass' && !['Rejected','Revise'].includes(verdict) &&
      !row.suggested_correction.trim() && !payload.checks.some(key=>row[key]==='Fail');
    q.querySelector('.automatic-verdict').hidden=!automatic;
    const tab=verdict==='Approved'?'approved':automatic?'automatic':verdict==='Rejected'?'rejected':'review';
    const status=document.getElementById('status').value;
    const matches=(q.id+' '+q.querySelector('.comparison').textContent).toLowerCase().includes(query) &&
      (tab!=='review' || !status || status===q.dataset.status) &&
      !['spec','type','auto','dataset'].some(k=>document.getElementById(k)?.value &&
        document.getElementById(k).value!==q.dataset[k]);
    if(matches)counts[tab]++;
    q.hidden=!matches || tab!==activeReviewTab;
    if(!q.hidden)visible.push(q);
  }
  for(const [tab,label] of [['review','To review'],['automatic','Automatically verified'],['approved','Approved'],['rejected','Rejected']]){
    const button=document.getElementById('tab-'+tab);
    button.textContent=label+' ('+counts[tab]+')';
    button.setAttribute('aria-pressed',String(activeReviewTab===tab));
  }
  document.getElementById('status').disabled=activeReviewTab!=='review';
  const jump=document.getElementById('jump'),previous=jump.value;
  jump.replaceChildren(new Option('Choose a question',''));
  visible.forEach((q,i)=>{
    q.querySelector('.question-title h2').textContent='Question '+(i+1)+' of '+visible.length;
    jump.add(new Option('Question '+(i+1),q.id));
  });
  if(visible.some(q=>q.id===previous))jump.value=previous;
  document.getElementById('shown').textContent=visible.length+' questions in this view';
  document.getElementById('empty-view').hidden=visible.length!==0;
  const url=new URL(location.href);
  const dataset=document.getElementById('dataset').value;
  if(dataset)url.searchParams.set('dataset',dataset);else url.searchParams.delete('dataset');
  if(activeReviewTab!=='review')url.searchParams.set('tab',activeReviewTab);else url.searchParams.delete('tab');
  if(url.href!==location.href)history.replaceState(null,'',url);
}
"""


class UnifiedStore(ReviewStore):
    def validate(self, rows):
        # The saved sole-reviewer IDs differ only in capitalization; retain their original bytes.
        if isinstance(rows, list):
            rows = [{**r, "reviewer_id": r["reviewer_id"].casefold()}
                    if isinstance(r, dict) and isinstance(r.get("reviewer_id"), str) else r
                    for r in rows]
        super().validate(rows)


def sources(root):
    result = []
    for key, label, pack_name, database_name, audit_name in SETS:
        pack = (root / "data/reports" / pack_name).resolve(strict=True)
        database = (root / "data/reviews" / database_name).resolve(strict=True)
        items = list(read_rows(pack / "draft_items.jsonl"))
        audit = pack / audit_name
        checks = load_prechecks(audit, pack, items)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            records = db.execute("SELECT item_id,verdict,record FROM reviews ORDER BY item_id").fetchall()
            history = db.execute("SELECT sequence,revision,item_id,saved_at,record FROM history ORDER BY sequence").fetchall()
            stored = {r[0]: (r[1], json.loads(r[2]))
                      for r in db.execute("SELECT item_id,item_sha256,payload FROM items")}
            if stored != {i["item_id"]: (digest(i), i) for i in items}:
                raise ValueError(f"Database items differ from frozen drafts: {database}")
        result.append({
            "key": key, "label": label, "pack": pack, "database": database, "items": items,
            "records": records, "history": history, "checks": checks, "audit": audit,
        })
    return result


def initialize(root, database, pack):
    groups = sources(root)
    items = [item for group in groups for item in group["items"]]
    membership = {item["item_id"]: group["key"] for group in groups for item in group["items"]}
    if len(membership) != len(items):
        raise ValueError("Source datasets contain duplicate item IDs")
    rows = [json.loads(record) for group in groups for _, _, record in group["records"]]
    checks = {key: value for group in groups for key, value in group["checks"].items()}
    if not pack.exists():
        pack.mkdir(parents=True, exist_ok=False)
        with (pack / "draft_items.jsonl").open("x", encoding="utf-8") as stream:
            for item in items:
                stream.write(json.dumps(item, ensure_ascii=False) + "\n")
        inputs, limitations = {}, []
        for group in groups:
            audit = read_json(group["audit"])
            for path, expected in audit["input_sha256"].items():
                if path in inputs and inputs[path] != expected:
                    raise ValueError("Source audit inputs have conflicting hashes")
                inputs[path] = expected
            inputs[str(group["audit"])] = sha256_file(group["audit"])
            limitations.extend(audit["limitations"])
        inputs[str(pack / "draft_items.jsonl")] = sha256_file(pack / "draft_items.jsonl")
        report = {
            "schema_version": 1, "automated_only": True, "run_id": "unified600-ai-v1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
            "input_sha256": inputs, "provenance_checks": {"passed": True},
            "limitations": list(dict.fromkeys(limitations)),
            "items": list(checks.values()),
            "source_audits": [str(g["audit"]) for g in groups],
            "note": "Combines existing verified audits without changing judgments or human decisions.",
        }
        write_json(pack / "prechecks.json", report)
        write_json(pack / "validation_summary.json", {
            "item_count": len(items), "draft_items_sha256": report["draft_items_sha256"],
            "automated_validation": {"passed": True, "kind": "Validated constituent source audits"},
            "dataset_counts": {g["key"]: len(g["items"]) for g in groups},
            "source_audits": report["source_audits"],
            "separation": "The original100 are never included in the AI auxiliary export.",
        })
    if list(read_rows(pack / "draft_items.jsonl")) != items:
        raise ValueError("Unified drafts differ from their frozen source datasets")
    combined = load_prechecks(pack / "prechecks.json", pack, items)
    if combined != checks:
        raise ValueError("Unified AI judgments differ from their source audits")
    store = UnifiedStore(database, sha256_file(pack / "draft_items.jsonl"), items, rows, combined)
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        migrated = db.execute("SELECT value FROM metadata WHERE key='unified_migration'").fetchone()
        if not migrated:
            db.execute("""CREATE TABLE IF NOT EXISTS history_origin(
                sequence INTEGER PRIMARY KEY REFERENCES history(sequence),
                dataset_id TEXT NOT NULL, source_sequence INTEGER NOT NULL,
                source_revision INTEGER NOT NULL)""")
            for group in groups:
                db.executemany("UPDATE reviews SET verdict=?,record=? WHERE item_id=?", [
                    (verdict, record, key) for key, verdict, record in group["records"]
                ])
                for sequence, revision, key, saved_at, record in group["history"]:
                    cursor = db.execute(
                        "INSERT INTO history(revision,item_id,saved_at,record) VALUES (?,?,?,?)",
                        (revision, key, saved_at, record),
                    )
                    db.execute("INSERT INTO history_origin VALUES (?,?,?,?)",
                               (cursor.lastrowid, group["key"], sequence, revision))
            snapshot = {g["key"]: {
                "database": str(g["database"]), "review_records_sha256": digest(g["records"]),
                "history_sha256": digest(g["history"]), "history_count": len(g["history"]),
            } for g in groups}
            for key, value in (
                ("unified_migration", snapshot), ("dataset_membership", membership),
                ("auxiliary_item_ids", [key for key, value in membership.items() if value == "additional500"]),
            ):
                db.execute("INSERT INTO metadata VALUES (?,?)", (key, json.dumps(value)))
            latest = max((row[1] for g in groups for row in g["history"]), default=0)
            db.execute("UPDATE metadata SET value=? WHERE key='revision'", (str(latest + 1),))
        elif json.loads(db.execute(
            "SELECT value FROM metadata WHERE key='dataset_membership'"
        ).fetchone()[0]) != membership:
            raise ValueError("Unified dataset membership changed")
    store.register_ai_report(read_json(pack / "prechecks.json"))
    assets = {}
    for group in groups:
        for item in group["items"]:
            for evidence in item["evidence"]:
                for span in evidence["page_slices"]:
                    for key in ("crop", "full_page", "highlighted_page"):
                        relative = span["images"][key]
                        target = (group["pack"] / relative).resolve(strict=True)
                        if not target.is_relative_to(group["pack"]):
                            raise ValueError("Screenshot escapes its source pack")
                        uri = "/" + relative
                        if uri in assets and assets[uri] != target:
                            raise ValueError("Ambiguous source screenshot path")
                        assets[uri] = target
    return store, combined, membership, assets


def render_unified(items, rows, prechecks, *, database, membership, strict_audit=None):
    html = render_single_page(items, rows, prechecks, database=database)

    def replace_once(old, new):
        nonlocal html
        if html.count(old) != 1:
            raise ValueError("Pinned review renderer changed; unified adapter needs revalidation")
        html = html.replace(old, new)

    replace_once("['search','spec','type','status','auto']", "['search','spec','type','status','auto','dataset']")
    original_filter = SCRIPT[SCRIPT.index("function filter(){"):SCRIPT.index("controls.forEach(c=>c.addEventListener('input',filter));")]
    replace_once(original_filter, VIEW_LOGIC)
    replace_once("const questions=", "const requestedView=new URLSearchParams(location.search);\n"
                 "let activeReviewTab=['automatic','approved','rejected'].includes(requestedView.get('tab'))?"
                 "requestedView.get('tab'):'review';\n"
                 "const questions=")
    replace_once("let databaseRevision=", "const selectedDataset=requestedView.get('dataset');\n"
                 "if(['original100','additional500'].includes(selectedDataset))"
                 "document.getElementById('dataset').value=selectedDataset;\n"
                 "document.querySelectorAll('[data-review-tab]').forEach(button=>"
                 "button.addEventListener('click',()=>selectReviewTab(button.dataset.reviewTab)));\n"
                 "let databaseRevision=")
    replace_once("reviewers.add(r.reviewer_id.trim())", "reviewers.add(r.reviewer_id.trim().toLowerCase())")
    replace_once("r.reviewer_id.trim()!==name", "r.reviewer_id.trim().toLowerCase()!==name.toLowerCase()")
    replace_once('<option value="Approved">Approved</option>', "")
    replace_once('<option value="Rejected">Rejected</option>', "")
    replace_once(' | <a href="index.html">Original dashboard</a>', "")
    replace_once("const start=questions.indexOf(q);",
                 "if(activeReviewTab!=='automatic')selectReviewTab('review');\n    const start=questions.indexOf(q);")
    replace_once(".find(e=>byId.get(e.id).overall_verdict==='Pending')",
                 ".find(e=>!e.hidden && byId.get(e.id).overall_verdict==='Pending')")
    replace_once("No Pending items remain. Download your review CSV.",
                 "No Pending items match these filters. Change the filters to see other items.")
    replace_once("controls.forEach(c=>c.value='');filter();location.hash=next.id;", "location.hash=next.id;")
    replace_once("controls.forEach(c=>c.value='');filter();\n  location.hash=e.target.value;",
                 "location.hash=e.target.value;")
    replace_once("</style>", '[data-review-tab][aria-pressed="true"]{background:#075985;color:white}'
                 '.automatic-verdict{background:#e6f4ed;color:#065f46}</style>')
    tabs = (
        '<div class="actions" role="group" aria-label="Review tabs">'
        '<button type="button" id="tab-review" data-review-tab="review" aria-pressed="true">To review</button>'
        '<button type="button" id="tab-automatic" data-review-tab="automatic" aria-pressed="false">Automatically verified</button>'
        '<button type="button" id="tab-approved" data-review-tab="approved" aria-pressed="false">Approved</button>'
        '<button type="button" id="tab-rejected" data-review-tab="rejected" aria-pressed="false">Rejected</button>'
        '</div>'
    )
    dropdown = f'<label>Dataset<select id="dataset"><option value="">All {len(items)}</option>'
    dropdown += "".join(f'<option value="{key}">{esc(label)}</option>' for key, label in LABELS.items())
    dropdown += "</select></label>"
    replace_once('<div class="toolbar">', tabs + '<div class="toolbar">' + dropdown)
    replace_once('<p id="shown" aria-live="polite"></p>',
                 '<p id="shown" aria-live="polite"></p><p id="empty-view" hidden>No questions match this tab and its filters.</p>')
    html = re.sub(
        r'<section class="question" id="([^"]+)"([^>]*)>',
        lambda m: f'<section class="question" id="{m[1]}" data-dataset="{membership[m[1]]}"{m[2]}>'
                  f'<p class="badge">{esc(LABELS[membership[m[1]]])}</p>'
                  '<p class="badge automatic-verdict" hidden>Accurate &mdash; automated checks (5/5)</p>',
        html,
    )
    replace_once('<h1>All questions: answer and evidence side by side</h1>',
                 f'<h1>All {len(items)} questions: review workspace</h1>'
                 '<p class="notice">One authoritative database. Dataset labels and saved decisions are preserved. '
                 'Numbering starts at 1 in each filtered tab; permanent record IDs are unchanged. '
                 'Automatically verified contains not-yet-approved items passing all five automated checks. '
                 'The Accurate label reflects automated checks, not independent proof of accuracy or human approval. '
                 'Human rejections, revision requests, failed checks and suggested corrections take priority. '
                 'Human-approved questions move to Approved; rejected questions remain in Rejected. '
                 'Saved human decisions, attestations and exports are unchanged. '
                 'The AI auxiliary export includes only eligible Additional 500 items, never the original pilot. '
                 'Reviewer IDs differing only in capitalization are treated as the same identity; saved spelling is retained.</p>')
    if strict_audit is not None:
        counts = strict_audit["overall_counts"]
        replace_once('<div class="toolbar">',
                     f'<p class="notice">Independent strict audit: {strict_audit["evaluated_count"]} previously approved items; '
                     f'{counts.get("Pass", 0)} passed, {counts.get("Fail", 0)} failed, '
                     f'{counts.get("Unresolved", 0)} unresolved. '
                     '<a href="/strict-audit/index.html">Read audit results</a> | '
                     '<a href="/strict-audit/corrections.html">Review corrected candidates</a>. '
                     'Corrected content needs fresh validation and approval; original review history is preserved.</p>'
                     '<div class="toolbar">')
    return html


def redirect_server(port, target_port):
    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{port}":
                self.send_error(403)
                return
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target_port}/?dataset=additional500")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            body = json.dumps({"error": f"Reviews moved to http://127.0.0.1:{target_port}/ . "
                               "Download any unsaved CSV, then reload the unified page."}).encode()
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), Redirect)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--redirect-port", type=int, default=8766)
    parser.add_argument("--strict-audit", type=Path,
                        help="Show a completed source-bound strict audit and its corrected candidates")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    pack = root / "data/reports/human_review_600_v1"
    database = root / "data/reviews/all_600.sqlite3"
    store, checks, membership, assets = initialize(root, database, pack)
    strict_audit = None
    if args.strict_audit is not None:
        audit_path = args.strict_audit.resolve(strict=True)
        strict_audit = read_json(audit_path / "strict_results.json")
        manifest = read_json(audit_path / "manifest.json")
        if (strict_audit["manifest_sha256"] != sha256_file(audit_path / "manifest.json")
                or manifest["draft_items_sha256"] != sha256_file(pack / "draft_items.jsonl")):
            raise ValueError("Strict audit is not bound to the current frozen question pack")
        correction_manifest = read_json(audit_path / "correction_manifest.json")
        if (correction_manifest["strict_results_sha256"] != sha256_file(audit_path / "strict_results.json")
                or correction_manifest["corrected_candidates_sha256"] != sha256_file(audit_path / "corrected_candidates.jsonl")):
            raise ValueError("Strict audit corrections changed since validation")
        for name in ("index.html", "strict_results.json", "strict_results.csv", "corrections.html",
                     "corrected_candidates.jsonl", "correction_manifest.json"):
            assets[f"/strict-audit/{name}"] = (audit_path / name).resolve(strict=True)

    def renderer(items, rows, prechecks, *, database):
        return render_unified(items, rows, prechecks, database=database, membership=membership,
                              strict_audit=strict_audit)

    server = make_server(pack, store, checks, args.port, renderer=renderer, assets=assets)
    redirect = redirect_server(args.redirect_port, args.port)
    threading.Thread(target=redirect.serve_forever, daemon=True).start()
    print(f"Unified review: http://127.0.0.1:{args.port}/\nDatabase: {database}", flush=True)
    try:
        server.serve_forever()
    finally:
        redirect.shutdown()
        redirect.server_close()
        server.server_close()


if __name__ == "__main__":
    main()
