import json
import subprocess
from contextlib import closing

import pytest

from g3pp_benchmark import review_unified as unified
from g3pp_benchmark.review100 import CHECKS, FIELDS, digest
from g3pp_benchmark.utils.hashing import sha256_file


def fixture_groups(tmp_path):
    groups = []
    for n, (key, label, *_rest) in enumerate(unified.SETS):
        pack = tmp_path / key
        pack.mkdir()
        item = {
            "item_id": f"FIXTURE-{key}", "specification_number": "TEST",
            "question_type": "single-passage", "question": "Synthetic migration fixture?",
            "reference_answer": "Fixture", "required_answer_facts": [],
            "rubric": {"acceptable_equivalents": "Fixture", "material_errors": "Fixture"},
            "evidence": [], "table_context": None,
        }
        (pack / "draft_items.jsonl").write_text(json.dumps(item) + "\n")
        row = dict.fromkeys(FIELDS, "")
        row.update(item_id=item["item_id"], item_sha256=digest(item),
                   reviewer_id="Reviewer" if n == 0 else "reviewer",
                   review_date="2026-12-13T03:00:00Z", overall_verdict="Approved")
        row.update(dict.fromkeys(CHECKS, "Pass"))
        checks = {item["item_id"]: {
            "item_id": item["item_id"], "item_sha256": digest(item),
            "checks": {field: {"status": "Pass", "reason": "Synthetic"} for field in CHECKS},
            "findings": [],
        }}
        report = {
            "schema_version": 1, "automated_only": True, "run_id": key,
            "draft_items_sha256": sha256_file(pack / "draft_items.jsonl"),
            "input_sha256": {}, "provenance_checks": {"passed": True},
            "limitations": ["Synthetic fixture"], "items": list(checks.values()),
        }
        audit = pack / "prechecks.json"
        audit.write_text(json.dumps(report))
        record = json.dumps(row)
        groups.append({
            "key": key, "label": label, "pack": pack, "database": pack / "source.sqlite3",
            "items": [item], "records": [(item["item_id"], "Approved", record)],
            "history": [(n + 10, n + 20, item["item_id"], row["review_date"], record)],
            "checks": checks, "audit": audit,
        })
    return groups


def test_migration_preserves_records_history_roles_and_restart(tmp_path, monkeypatch):
    groups = fixture_groups(tmp_path)
    monkeypatch.setattr(unified, "sources", lambda root: groups)
    database, pack = tmp_path / "combined.sqlite3", tmp_path / "combined-pack"
    store, checks, membership, _assets = unified.initialize(tmp_path, database, pack)
    expected = [record for g in groups for record in g["records"]]
    with closing(store.connect()) as db:
        actual = db.execute("SELECT item_id,verdict,record FROM reviews ORDER BY item_id").fetchall()
        assert actual == sorted(expected)
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 2
        assert db.execute("SELECT source_sequence FROM history_origin ORDER BY sequence").fetchall() == [(10,), (11,)]
    assert len(store.approved()) == 2
    assert {r["review_dataset"] for r in store.approved()} == {"original100", "additional500"}
    auxiliary = store.ai_assisted()
    assert [r["item_id"] for r in auxiliary["records"]] == ["FIXTURE-additional500"]
    assert "Reserved original" in auxiliary["excluded"][0]["reasons"][0]
    current = store.load()
    current["rows"][0].update(overall_verdict="Pending", review_date="", reason="Later edit")
    store.save(current["rows"], current["revision"], [])
    reopened, *_ = unified.initialize(tmp_path, database, pack)
    assert reopened.load()["rows"] == current["rows"]
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM history_origin").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM history").fetchone()[0] == 3
    html = unified.render_unified(
        list(store.items.values()), current["rows"], checks,
        database={"path": str(database), "revision": 1, "token": "fixture"}, membership=membership,
    )
    assert 'id="dataset"' in html
    assert 'data-dataset="original100"' in html
    assert 'data-dataset="additional500"' in html
    assert "toLowerCase()!==name.toLowerCase()" in html
    assert all(f'id="tab-{tab}"' in html for tab in ("review", "automatic", "approved", "rejected"))
    assert "Accurate &mdash; automated checks (5/5)" in html
    assert "['automatic','approved','rejected'].includes(requestedView.get('tab'))" in html
    assert "['spec','type','auto','dataset'].some" in html
    assert '<option value="Approved">Approved</option>' not in html
    assert '<option value="Rejected">Rejected</option>' not in html
    assert "Original dashboard" not in html
    assert "controls.forEach(c=>c.value='');filter();location.hash=next.id;" not in html


def test_unified_review_rejects_genuinely_different_reviewers(tmp_path, monkeypatch):
    groups = fixture_groups(tmp_path)
    row = json.loads(groups[1]["records"][0][2])
    row["reviewer_id"] = "Different reviewer"
    groups[1]["records"][0] = (row["item_id"], "Approved", json.dumps(row))
    monkeypatch.setattr(unified, "sources", lambda root: groups)
    with pytest.raises(ValueError, match="Only one reviewer"):
        unified.initialize(tmp_path, tmp_path / "combined.sqlite3", tmp_path / "combined-pack")


def test_view_numbering_tabs_and_filters_preserve_record_ids():
    program = r"""
const assert=require('node:assert/strict');
const nodes={};
function node(id){
  return nodes[id] ||= {
    value:'',textContent:'',options:[],attributes:{},
    setAttribute(k,v){this.attributes[k]=v},
    replaceChildren(...options){this.options=options;this.value=''},
    add(option){this.options.push(option)}
  };
}
const document={getElementById:node};
function Option(text,value){this.text=text;this.value=value}
const location={href:'http://127.0.0.1:8765/'};
const history={replaceState(_state,_title,url){location.href=url.href}};
const payload={checks:['answer','evidence','citation','scope','rubric']};
const questions=[
  ['original-1','original100','Approved'],
  ['original-2','original100','Pending'],
  ['additional-1','additional500','Pending'],
  ['additional-2','additional500','Approved'],
  ['additional-3','additional500','Revise'],
  ['original-rejected','original100','Rejected'],
  ['additional-rejected','additional500','Rejected']
].map(([id,dataset,status])=>({
  id,dataset:{dataset,status,spec:'TEST',type:'single',auto:'Flagged'},
  automaticBadge:{hidden:true},
  heading:{textContent:'Old numbering'},body:{textContent:'A source-grounded question'},
  querySelector(selector){
    return selector==='.comparison'?this.body:
      selector==='.automatic-verdict'?this.automaticBadge:this.heading;
  }
}));
const byId=new Map(questions.map(q=>[q.id,{overall_verdict:q.dataset.status,suggested_correction:''}]));
let activeReviewTab='review';
""" + unified.VIEW_LOGIC + r"""
const visible=()=>questions.filter(q=>!q.hidden).map(q=>q.id);
filter();
assert.deepEqual(visible(),['original-2','additional-1','additional-3']);
assert.equal(questions[1].heading.textContent,'Question 1 of 3');
assert.equal(nodes['tab-approved'].textContent,'Approved (2)');
nodes.dataset.value='additional500';filter();
assert.deepEqual(visible(),['additional-1','additional-3']);
assert.equal(questions[2].heading.textContent,'Question 1 of 2');
assert.equal(questions[4].heading.textContent,'Question 2 of 2');
assert.deepEqual(nodes.jump.options.map(o=>o.value),['','additional-1','additional-3']);
assert.equal(new URL(location.href).searchParams.get('dataset'),'additional500');
nodes.status.value='Pending';filter();
assert.deepEqual(visible(),['additional-1']);
assert.equal(nodes['tab-approved'].textContent,'Approved (1)');
selectReviewTab('approved');
assert.deepEqual(visible(),['additional-2']);
assert.equal(questions[3].heading.textContent,'Question 1 of 1');
assert.equal(nodes.status.disabled,true);
assert.equal(nodes['tab-approved'].attributes['aria-pressed'],'true');
assert.equal(new URL(location.href).searchParams.get('tab'),'approved');
// Editing an approval revokes it; it leaves Approved and returns to the queue.
byId.get('additional-2').overall_verdict='Pending';
questions[3].dataset.status='Pending';filter();
assert.deepEqual(visible(),[]);
assert.equal(nodes['empty-view'].hidden,false);
assert.equal(nodes.jump.options.length,1);
selectReviewTab('review');
assert.deepEqual(visible(),['additional-1','additional-2','additional-3']);
assert.equal(questions[2].heading.textContent,'Question 1 of 3');
// An approval leaves the queue without changing its permanent ID.
byId.get('additional-1').overall_verdict='Approved';
questions[2].dataset.status='Approved';filter();
assert.deepEqual(visible(),['additional-2','additional-3']);
assert.equal(questions[3].heading.textContent,'Question 1 of 2');
assert.equal(nodes['tab-approved'].textContent,'Approved (1)');
nodes.search.value='no matching text';filter();
assert.deepEqual(visible(),[]);
nodes.search.value='additional-3';filter();
assert.deepEqual(visible(),['additional-3']);
assert.equal(questions[4].heading.textContent,'Question 1 of 1');
nodes.search.value='';nodes.dataset.value='';filter();
assert.deepEqual(visible(),['original-2','additional-2','additional-3']);
assert.equal(new URL(location.href).searchParams.has('dataset'),false);
assert.equal(new URL(location.href).searchParams.has('tab'),false);
assert.equal(nodes['tab-rejected'].textContent,'Rejected (2)');
nodes.status.value='Pending';filter();
assert.equal(nodes['tab-rejected'].textContent,'Rejected (2)');
selectReviewTab('rejected');
assert.deepEqual(visible(),['original-rejected','additional-rejected']);
assert.equal(nodes.status.disabled,true);
assert.equal(nodes['tab-rejected'].attributes['aria-pressed'],'true');
assert.equal(new URL(location.href).searchParams.get('tab'),'rejected');
nodes.dataset.value='additional500';filter();
assert.deepEqual(visible(),['additional-rejected']);
assert.equal(questions[6].heading.textContent,'Question 1 of 1');
assert.deepEqual(nodes.jump.options.map(o=>o.value),['','additional-rejected']);
// Editing a rejection returns it to the queue without changing its ID.
byId.get('additional-rejected').overall_verdict='Pending';
questions[6].dataset.status='Pending';filter();
assert.deepEqual(visible(),[]);
assert.equal(nodes['empty-view'].hidden,false);
selectReviewTab('review');
assert.deepEqual(visible(),['additional-2','additional-3','additional-rejected']);
assert.equal(nodes.status.disabled,false);
// Rejecting a queued item moves it out of To review immediately.
byId.get('additional-3').overall_verdict='Rejected';
questions[4].dataset.status='Rejected';filter();
assert.deepEqual(visible(),['additional-2','additional-rejected']);
selectReviewTab('rejected');
assert.deepEqual(visible(),['additional-3']);
nodes.search.value='no matching text';filter();
assert.deepEqual(visible(),[]);
// Human approvals take precedence over automatic verification without rewriting records.
nodes.search.value='';nodes.dataset.value='';
questions[0].dataset.auto='Pass';
questions[1].dataset.auto='Pass';
const before=JSON.stringify([...byId]);
selectReviewTab('automatic');
assert.deepEqual(visible(),['original-2']);
assert.equal(questions[0].automaticBadge.hidden,false);
assert.equal(questions[1].heading.textContent,'Question 1 of 1');
assert.equal(nodes['tab-automatic'].textContent,'Automatically verified (1)');
assert.equal(nodes['tab-automatic'].attributes['aria-pressed'],'true');
assert.equal(nodes.status.disabled,true);
assert.equal(new URL(location.href).searchParams.get('tab'),'automatic');
assert.equal(JSON.stringify([...byId]),before);
selectReviewTab('approved');
assert.deepEqual(visible(),['original-1','additional-1']);
selectReviewTab('review');
assert.ok(!visible().includes('original-2'));
selectReviewTab('automatic');
nodes.dataset.value='additional500';filter();
assert.deepEqual(visible(),[]);
nodes.dataset.value='';nodes.search.value='original-2';filter();
assert.deepEqual(visible(),['original-2']);
nodes.search.value='';
// Human objections override automated passes, including corrections on Pending items.
const row=byId.get('original-2');
for(const objection of [
  {overall_verdict:'Rejected'}, {overall_verdict:'Revise'},
  {suggested_correction:'Fix answer'}, {answer:'Fail'}
]){
  Object.assign(row,objection);filter();
  assert.deepEqual(visible(),[]);
  assert.equal(questions[1].automaticBadge.hidden,true);
  Object.assign(row,{overall_verdict:'Pending',suggested_correction:'',answer:''});
}
filter();
assert.deepEqual(visible(),['original-2']);
// Approving an automatic pass moves it to Approved immediately.
row.overall_verdict='Approved';filter();
assert.deepEqual(visible(),[]);
selectReviewTab('approved');
assert.deepEqual(visible(),['original-1','original-2','additional-1']);
row.overall_verdict='Pending';
selectReviewTab('automatic');
assert.deepEqual(visible(),['original-2']);
questions[1].dataset.auto='Flagged';filter();
assert.deepEqual(visible(),[]);
"""
    result = subprocess.run(["node", "-e", program], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
