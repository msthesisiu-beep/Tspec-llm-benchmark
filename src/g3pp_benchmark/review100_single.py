"""Offline single-page verification of an existing validated review pack."""

import argparse
import json
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from g3pp_benchmark.review100 import CHECKS, FIELDS, STATUSES, esc, review_rows
from g3pp_benchmark.review100_precheck import load_prechecks
from g3pp_benchmark.scope import read_json, read_rows
from g3pp_benchmark.utils.hashing import sha256_file

STYLE = """
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:#eef3f7;color:#203044;font:16px/1.55 system-ui}
main{max-width:1640px;margin:auto;padding:24px}h1{margin:0}h2{font-size:1.25rem}h3{font-size:1.1rem}
a{color:#075985}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:.5rem 0;padding:1rem;background:#f0f5f9}
code,.path{overflow-wrap:anywhere}.path{user-select:all;font-size:.85rem}
header,.question{background:white;border:1px solid #ccd6df;border-radius:10px;padding:20px;margin-bottom:24px}
.toolbar{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin-top:16px}
label{display:flex;flex-direction:column;font-size:.85rem}input,select,button{font:inherit;padding:.45rem;border:1px solid #8b9aaa;border-radius:5px}
input{min-width:270px}button{cursor:pointer;background:white}summary{cursor:pointer;font-weight:600}
.question-title{display:flex;gap:16px;justify-content:space-between;align-items:center;border-bottom:1px solid #ccd6df;margin-bottom:16px}
.comparison{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:24px;align-items:start}
.answer-column{position:sticky;top:16px;max-height:calc(100vh - 32px);overflow:auto;padding-right:6px}
.evidence-column{min-width:0}.evidence-card{border:1px solid #ccd6df;border-radius:8px;padding:16px;margin-bottom:16px;scroll-margin-top:16px}
.evidence-card h3{margin-top:0}.reference{background:#e6f4ed;border-left:4px solid #087a52}
.badge{padding:3px 10px;border-radius:20px;background:#e8eef5;font-size:.85rem}
.notice{background:#fff3cd;padding:12px}.metadata{font-size:.85rem;color:#435369}
.preview{overflow:auto;max-height:800px;margin-top:8px}.preview img{width:100%;height:auto;display:block}
.preview.zoom img{width:200%;max-width:none}details{margin:12px 0}dt{font-weight:600}dd{margin:0 0 10px}
.verification{padding:12px;border:1px solid #a9c9ba;border-radius:8px;background:#f5fbf8;margin:16px 0}
.verification label{margin:7px 0}.check-row{display:grid;grid-template-columns:minmax(0,1fr) 110px;gap:8px;align-items:center}
.actions{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}.approve{background:#087a52;color:white}
textarea{font:inherit;width:100%;min-height:55px;padding:6px}.feedback{font-size:.9rem;white-space:pre-wrap}
.error{color:#a01e1e}.attestation{display:flex;flex-direction:row;align-items:center;gap:8px}
input[type=checkbox]{min-width:0;width:18px;height:18px}.review-session{border-top:1px solid #ccd6df;padding-top:12px}
[hidden]{display:none!important}:target{outline:3px solid #e4ae30;outline-offset:3px}
@media(max-width:800px){main{padding:10px}.comparison{grid-template-columns:minmax(0,1fr)}.answer-column{position:static;max-height:none}.question{padding:12px}}
@media print{.answer-column{position:static;max-height:none}.preview{max-height:none}.toolbar,button{display:none}}
"""

CSV_LOGIC = r"""
function parseCSV(text){
  text=text.replace(/^\uFEFF/,'');
  const rows=[];let row=[],field='',quoted=false,closed=false;
  for(let i=0;i<text.length;i++){
    const c=text[i];
    if(quoted){
      if(c==='"'){if(text[i+1]==='"'){field+='"';i++}else{quoted=false;closed=true}}
      else field+=c;
    }else if(c===',' || c==='\r' || c==='\n'){
      row.push(field);field='';closed=false;
      if(c!==','){rows.push(row);row=[];if(c==='\r' && text[i+1]==='\n')i++}
    }else if(c==='"'){
      if(field || closed)throw Error('Invalid CSV quote');
      quoted=true;
    }else{
      if(closed)throw Error('Unexpected text after closing CSV quote');
      field+=c;
    }
  }
  if(quoted)throw Error('Unclosed CSV quote');
  if(field || closed || row.length){row.push(field);rows.push(row)}
  return rows;
}
function serializeCSV(rows,fields){
  const quote=v=>'"'+String(v).replace(/"/g,'""')+'"';
  return [fields,...rows.map(r=>fields.map(f=>r[f]))].map(r=>r.map(quote).join(',')).join('\r\n')+'\r\n';
}
function validateReviewRows(text,payload){
  const parsed=parseCSV(text),fields=payload.fields;
  if(JSON.stringify(parsed.shift())!==JSON.stringify(fields))throw Error('CSV columns do not match this review pack');
  if(parsed.length!==payload.rows.length)throw Error('CSV must contain exactly one row per item');
  const expected=new Map(payload.rows.map(r=>[r.item_id,r.item_sha256])),seen=new Set();
  const reviewers=new Set();
  const rows=parsed.map(values=>{
    if(values.length!==fields.length)throw Error('CSV row has the wrong number of columns');
    const r=Object.fromEntries(fields.map((f,i)=>[f,values[i]]));
    if(!expected.has(r.item_id)||seen.has(r.item_id)||r.item_sha256!==expected.get(r.item_id))
      throw Error('Unknown, duplicate or stale item binding: '+r.item_id);
    seen.add(r.item_id);
    if(!payload.statuses.includes(r.overall_verdict))throw Error('Invalid verdict: '+r.item_id);
    if(payload.checks.some(k=>!['','Pass','Fail'].includes(r[k])))throw Error('Quality checks must be blank, Pass or Fail: '+r.item_id);
    if(r.overall_verdict!=='Pending'){
      if(!r.reviewer_id.trim()||!/^\d{4}-\d{2}-\d{2}(?:T.*)?$/.test(r.review_date)||!Number.isFinite(Date.parse(r.review_date)))
        throw Error('A decided item needs reviewer identity and an ISO review date: '+r.item_id);
      reviewers.add(r.reviewer_id.trim());
    }
    if(r.overall_verdict==='Approved' && (payload.checks.some(k=>r[k]!=='Pass')||r.suggested_correction.trim()))
      throw Error('Approval requires five Pass checks and no pending correction: '+r.item_id);
    return r;
  });
  if(reviewers.size>1)throw Error('This is a single-reviewer pack; CSV contains multiple reviewers');
  const byId=new Map(rows.map(r=>[r.item_id,r]));
  return payload.rows.map(r=>byId.get(r.item_id));
}
"""

PREFILL_LOGIC = r"""
function prefillReviewRows(rows,checks,prechecks){
  return rows.map(row=>{
    const r={...row},report=prechecks[r.item_id];
    if(report && r.overall_verdict==='Pending'){
      for(const key of checks){
        const recommendation=report.checks[key].status;
        if(r[key]==='' && ['Pass','Fail'].includes(recommendation))r[key]=recommendation;
      }
    }
    return r;
  });
}
function precheckApprovalError(row,report,confirmed){
  if(!report)return '';
  if(!confirmed)return 'Personally verify the automated recommendations and tick the confirmation for this item before approving.';
  if(report.checks.citation_and_screenshot_accuracy.status==='Fail')
    return 'Citation verification failed. Correct the source mapping or screenshot in a fresh draft before approving.';
  if(Object.values(report.checks).some(c=>c.status!=='Pass') && !row.reason.trim())
    return 'Explain in Reason / notes why your human review resolves the automated failures or unresolved checks.';
  return '';
}
"""

AUTOSAVE_LOGIC = r"""
function reviewSnapshot(rows,payload,pageURI){
  const validated=validateReviewRows(serializeCSV(rows,payload.fields),payload);
  const items=new Map(payload.items.map(item=>[item.item_id,item]));
  return {
    schema_version:1,snapshot_at:new Date().toISOString(),
    dataset_role:'Working human-review records; not a frozen golden dataset',
    source_review_page:pageURI,review_rows:validated,
    approved_records:validated.filter(r=>r.overall_verdict==='Approved').map(r=>({
      ...items.get(r.item_id),review:{...r},automated_precheck:payload.prechecks[r.item_id]||null
    }))
  };
}
function restoreDiskRows(text,payload){
  const saved=JSON.parse(text);
  if(saved.schema_version!==1 || !Array.isArray(saved.review_rows) ||
    saved.review_rows.some(row=>!row || payload.fields.some(f=>typeof row[f]!=='string')))
    throw Error('Unsupported disk review file; it has not been overwritten.');
  return validateReviewRows(serializeCSV(saved.review_rows,payload.fields),payload);
}
async function writeDiskSnapshot(handle,previous,text){
  const writer=await handle.createWritable({mode:'exclusive'});
  try{
    if(await (await handle.getFile()).text()!==previous)
      throw Error('Disk results changed in another tab or program. Reconnect and restore them before saving.');
    await writer.write(text);
    await writer.close();
  }catch(error){
    try{await writer.abort()}catch(cleanupError){console.error('Could not abort disk writer',cleanupError)}
    throw error;
  }
}
function autosaveQueue(write,status){
  let pending=null,active=null;
  async function drain(){
    try{
      while(pending!==null){
        const next=pending;pending=null;status('saving');
        await write(next);
      }
      status('saved');
    }catch(error){pending=null;status('error',error)}
  }
  return snapshot=>{
    pending=snapshot;
    if(!active)active=drain().finally(()=>{active=null});
    return active;
  };
}
"""

SCRIPT = r"""
const questions=[...document.querySelectorAll('.question')];
const payload=JSON.parse(document.getElementById('review-data').textContent);
let state=prefillReviewRows(payload.rows,payload.checks,payload.prechecks);
let dirty=JSON.stringify(state)!==JSON.stringify(payload.rows);
const byId=new Map(state.map(r=>[r.item_id,r]));
const controls=['search','spec','type','status','auto'].map(k=>document.getElementById(k)).filter(Boolean);
let databaseRevision=payload.database?.revision;
const confirmedApprovals=new Set();
let diskHandle=null,diskText='',diskUnsaved=false,diskBusy=false,diskConnecting=false;
const diskStatus=document.getElementById('disk-status');
const enqueueDisk=autosaveQueue(async snapshot=>{
  if(payload.database){
    const response=await fetch('/api/reviews',{
      method:'POST',headers:{'Content-Type':'application/json','X-Review-Token':payload.database.token},
      body:JSON.stringify({rows:snapshot.review_rows,revision:databaseRevision,confirmed:snapshot.confirmed})
    });
    const result=await response.json();
    if(!response.ok || result.saved!==true)throw Error(result.error||'Database did not confirm the save');
    databaseRevision=result.revision;
    return;
  }
  const text=JSON.stringify(snapshot,null,2)+'\n';
  await writeDiskSnapshot(diskHandle,diskText,text);
  diskText=text;
},(status,error)=>{
  diskUnsaved=status!=='saved';
  diskBusy=status==='saving';
  diskStatus.className='feedback'+(status==='error'?' error':'');
  diskStatus.textContent=status==='saved'?(payload.database?'Saved to SQLite database (review state and complete approved records).':'Saved to disk: review_results.json (review state and complete approved records).'):
    status==='saving'?'Saving to disk... Do not close this tab.':
    'NOT SAVED: '+error.message+' Keep this tab open; retry or download the review CSV.';
  if(status==='saved'){dirty=false;progress()}
});
function saveDisk(){
  if(!diskHandle && !payload.database)return;
  diskUnsaved=true;
  try{
    const snapshot=reviewSnapshot(state,payload,location.href);
    if(payload.database)snapshot.confirmed=[...confirmedApprovals];
    enqueueDisk(snapshot);
  }
  catch(error){diskStatus.className='feedback error';diskStatus.textContent='NOT SAVED: '+error.message}
}
function restoreState(rows){
  confirmedApprovals.clear();
  state=prefillReviewRows(rows,payload.checks,payload.prechecks);
  byId.clear();state.forEach(r=>byId.set(r.item_id,r));
  const reviewer=state.find(r=>r.overall_verdict!=='Pending');
  document.getElementById('reviewer').value=reviewer?reviewer.reviewer_id:'';
  document.getElementById('attest').checked=false;
  questions.forEach(q=>{draw(q);feedback(q,'');const c=q.querySelector('.confirm-prechecks');if(c)c.checked=false});
  dirty=JSON.stringify(state)!==JSON.stringify(rows);progress();filter();
}
document.getElementById('enable-disk').addEventListener('click',async()=>{
  if(diskConnecting || diskBusy){message('Wait for the disk save before reconnecting.',true);return}
  if(typeof showDirectoryPicker!=='function'){
    message('Disk autosave needs a browser with File System Access support (Chrome or Edge). Use Download review CSV instead.',true);return;
  }
  diskConnecting=true;
  try{
    const directory=await showDirectoryPicker({mode:'readwrite',id:'telecom-review-results'});
    const handle=await directory.getFileHandle('review_results.json',{create:true});
    const previous=await (await handle.getFile()).text();
    if(previous){
      const restored=restoreDiskRows(previous,payload);
      if(!confirm('This folder contains saved reviews for this pack. Restore them, replacing the current tab state? Cancel to keep this tab unchanged.'))return;
      restoreState(restored);
    }
    diskHandle=handle;diskText=previous;
    document.getElementById('disk-folder').textContent='Selected folder: '+directory.name+'/review_results.json';
    saveDisk();
  }catch(error){message('Disk autosave was not connected: '+error.message,true)}
  finally{diskConnecting=false}
});
document.getElementById('retry-disk').addEventListener('click',()=>{
  if(!diskHandle && !payload.database){message('Enable disk autosave and choose a folder first.',true);return}
  saveDisk();
});
if(payload.database){
  document.getElementById('enable-disk').hidden=true;
  document.getElementById('retry-disk').textContent='Retry database save';
  document.getElementById('disk-folder').textContent='SQLite database: '+payload.database.path;
  diskStatus.textContent='SQLite connected. Approvals and edits save automatically; no folder picker is needed.';
}
function message(text,error=false){
  const e=document.getElementById('review-message');e.textContent=text;e.className='feedback'+(error?' error':'');
}
function feedback(q,text,error=false){
  const e=q.querySelector('.feedback');e.textContent=text;e.className='feedback'+(error?' error':'');
}
function draw(q){
  const r=byId.get(q.id);q.dataset.status=r.overall_verdict;
  q.querySelector('.verdict-badge').textContent=r.overall_verdict;
  q.querySelectorAll('[data-review-field]').forEach(e=>e.value=r[e.dataset.reviewField]);
  q.querySelector('.current-review').textContent=JSON.stringify(r,null,2);
}
function progress(){
  const counts=Object.fromEntries(payload.statuses.map(s=>[s,state.filter(r=>r.overall_verdict===s).length]));
  document.getElementById('review-counts').textContent=state.length+' questions | '+
    payload.statuses.map(s=>s+': '+counts[s]).join(' | ');
  document.getElementById('save-state').textContent=dirty?(payload.database?'Current tab has changes not yet saved to SQLite.':'Unsaved changes: enable disk autosave or download your review CSV.'):'No unsaved changes in this tab; see save status above.';
}
function identity(){
  const name=document.getElementById('reviewer').value.trim();
  if(!name || !document.getElementById('attest').checked)throw Error('Enter your reviewer ID at the top and confirm that you personally reviewed these items.');
  if(state.some(r=>r.overall_verdict!=='Pending' && r.reviewer_id.trim()!==name))
    throw Error('Use the same reviewer ID as the existing decisions in this single-reviewer pack.');
  return name;
}
function decide(q,verdict){
  try{
    const r=byId.get(q.id),reviewer=identity();
    if(verdict==='Approved' && payload.checks.some(k=>r[k]!=='Pass'))
      throw Error('Mark all five verification checks Pass before approving.');
    if(verdict==='Approved' && r.suggested_correction.trim())
      throw Error('Resolve or clear the suggested correction before approving.');
    if(verdict==='Approved'){
      const error=precheckApprovalError(r,payload.prechecks[q.id],q.querySelector('.confirm-prechecks')?.checked);
      if(error)throw Error(error);
    }
    if(['Revise','Rejected'].includes(verdict) && !r.reason.trim() && !r.suggested_correction.trim())
      throw Error('Add a reason or suggested correction before marking Revise or Rejected.');
    r.overall_verdict=verdict;r.reviewer_id=reviewer;
    r.review_date=verdict==='Pending'?'':new Date().toISOString();
    if(verdict==='Approved')confirmedApprovals.add(q.id);else confirmedApprovals.delete(q.id);
    dirty=true;draw(q);progress();filter();
    saveDisk();
    feedback(q,verdict+' recorded in this tab. '+(diskHandle || payload.database?'Check the save status above.':'Enable disk autosave or download the review CSV to keep it.'));
  }catch(error){feedback(q,error.message,true)}
}
function download(){
  const text=serializeCSV(state,payload.fields);
  try{validateReviewRows(text,payload)}catch(error){message(error.message,true);return}
  const url=URL.createObjectURL(new Blob([text],{type:'text/csv;charset=utf-8'}));
  const a=document.createElement('a');a.href=url;a.download='review.csv';
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
  dirty=false;progress();message('Download requested. Keep the downloaded CSV. Replace the pack review.csv with it when ready; the HTML cannot overwrite that file directly.');
}
questions.forEach(q=>{
  q.querySelectorAll('[data-review-field]').forEach(e=>e.addEventListener('input',()=>{
    const r=byId.get(q.id);r[e.dataset.reviewField]=e.value;
    confirmedApprovals.delete(q.id);
    const confirmation=q.querySelector('.confirm-prechecks');if(confirmation)confirmation.checked=false;
    if(r.overall_verdict!=='Pending'){
      r.overall_verdict='Pending';r.review_date='';
      feedback(q,'Review edited: previous verdict reset to Pending. Record a new decision.');
    }
    dirty=true;draw(q);progress();filter();saveDisk();
  }));
  q.querySelectorAll('[data-verdict]').forEach(b=>b.addEventListener('click',()=>decide(q,b.dataset.verdict)));
  q.querySelector('.next-pending').addEventListener('click',()=>{
    const start=questions.indexOf(q);
    const next=[...questions.slice(start+1),...questions.slice(0,start+1)].find(e=>byId.get(e.id).overall_verdict==='Pending');
    if(!next){feedback(q,'No Pending items remain. Download your review CSV.');return}
    controls.forEach(c=>c.value='');filter();location.hash=next.id;
  });
  draw(q);
});
document.querySelectorAll('.download-review').forEach(b=>b.addEventListener('click',download));
document.getElementById('import-review').addEventListener('change',async e=>{
  try{
    const file=e.target.files[0];if(!file)return;
    const incoming=validateReviewRows(await file.text(),payload);
    if(dirty && !confirm('Import replaces the decisions in this tab. Download your current draft first if you need to keep it. Continue?'))return;
    restoreState(incoming);saveDisk();
    message('CSV imported; existing entries preserved and blank Pending checks prefilled where recommendations are available. '+(diskHandle || payload.database?'Autosave requested. ':'')+'Confirm your identity before recording new decisions. New approvals imported into SQLite must be personally confirmed before saving.');
  }catch(error){message('Import rejected: '+error.message,true)}
  finally{e.target.value=''}
});
addEventListener('beforeunload',e=>{if(dirty || diskUnsaved){e.preventDefault();e.returnValue=''}});
function filter(){
  const query=document.getElementById('search').value.toLowerCase().trim();
  let count=0;
  for(const q of questions){
    q.hidden=!q.textContent.toLowerCase().includes(query) ||
      ['spec','type','status','auto'].some(k=>document.getElementById(k)?.value &&
        document.getElementById(k).value!==q.dataset[k]);
    if(!q.hidden)count++;
  }
  document.getElementById('shown').textContent=count+' of '+questions.length+' questions shown';
}
controls.forEach(c=>c.addEventListener('input',filter));
document.getElementById('clear').addEventListener('click',()=>{controls.forEach(c=>c.value='');filter()});
document.querySelectorAll('.zoom-toggle').forEach(b=>b.addEventListener('click',()=>{
  const active=b.nextElementSibling.classList.toggle('zoom');
  b.textContent=active?'Fit width':'Zoom 2x';b.setAttribute('aria-pressed',String(active));
}));
document.getElementById('jump').addEventListener('change',e=>{
  if(!e.target.value)return;
  controls.forEach(c=>c.value='');filter();
  location.hash=e.target.value;
});
filter();
progress();
"""

CHECK_LABELS = {
    "question_clarity": "Question is clear and unambiguous",
    "reference_answer_correctness": "Reference answer is technically correct",
    "evidence_sufficiency": "Evidence supports every required answer fact",
    "citation_and_screenshot_accuracy": "Document page, offsets and screenshots are accurate",
    "rubric_quality": "Rubric captures the required facts and conditions",
}


def verification_form(review: dict, precheck: dict | None = None) -> str:
    parts = [
        '<div class="verification"><h3>Verify this question</h3>',
        (
            '<p class="metadata">Automated recommendations are prefilled only into blank Pending checks. '
            'Existing entries are preserved. AI results are not human verification; nothing is approved automatically.</p>'
            if precheck else
            '<p class="metadata">Source provenance checks passed. Your human checks below are separate; nothing is approved automatically.</p>'
        ),
    ]
    for key in CHECKS:
        recommendation = (
            f'<br><small class="metadata">Automated: {esc(precheck["checks"][key]["status"])}</small>'
            if precheck else ""
        )
        parts.append(
            f'<label class="check-row"><span>{CHECK_LABELS[key]}{recommendation}</span><select data-review-field="{key}">'
        )
        for value, label in (("", "Not checked"), ("Pass", "Pass"), ("Fail", "Fail")):
            selected = " selected" if review[key] == value else ""
            parts.append(f'<option value="{value}"{selected}>{label}</option>')
        parts.append("</select></label>")
    if precheck:
        parts.append("<details><summary>Automated findings and reasons</summary><ul>")
        for key in CHECKS:
            result = precheck["checks"][key]
            parts.append(
                f'<li><b>{esc(CHECK_LABELS[key])}: {esc(result["status"])}</b> '
                f'{esc(result["reason"])}</li>'
            )
        parts.extend(f"<li>{esc(finding)}</li>" for finding in precheck["findings"])
        parts.append(
            '</ul></details><label class="attestation"><input type="checkbox" class="confirm-prechecks">'
            'I personally verified these recommendations against the question, answer and evidence.</label>'
        )
    for field, label in (
        ("reason", "Reason / notes"),
        ("suggested_correction", "Suggested correction"),
    ):
        parts.append(
            f'<label>{label}<textarea data-review-field="{field}">{esc(review[field])}</textarea></label>'
        )
    parts.append('<div class="actions">')
    for status, label in (
        ("Approved", "Approve"),
        ("Revise", "Needs revision"),
        ("Rejected", "Reject"),
        ("Pending", "Set pending"),
    ):
        parts.append(
            f'<button type="button" data-verdict="{status}" class="{"approve" if status == "Approved" else ""}">{label}</button>'
        )
    parts.append(
        '</div><div class="actions"><button type="button" class="next-pending">Next pending</button>'
        '<button type="button" class="download-review">Download review CSV</button></div>'
        '<p class="feedback" role="status" aria-live="polite"></p></div>'
    )
    return "".join(parts)


def anchor(item_id: str, evidence_id: str) -> str:
    return esc(f"{item_id}--{evidence_id}")


def evidence_card(item: dict, evidence: dict) -> str:
    eid = evidence["evidence_id"]
    supported = [
        f["fact_id"]
        for f in item["required_answer_facts"]
        if any(eid in group for group in f["support_groups"])
    ]
    url = evidence["official_document_url"] or evidence["official_archive_url"]
    label = (
        "Official 3GPP archive"
        if urlsplit(url).path.lower().endswith(".zip")
        else "Official 3GPP source"
    )
    parts = [
        f'<article class="evidence-card" id="{anchor(item["item_id"], eid)}">',
        f"<h3>{esc(eid)}</h3><p>Supports: <b>{esc(', '.join(supported))}</b></p>",
        f"<p><b>Clause {esc(evidence['clause'])}: {esc(evidence['section_name'])}</b></p>",
        f'<p class="metadata">{esc(evidence["source_filename"])} | <a href="{esc(url)}">{label}</a></p>',
    ]
    for span in evidence["page_slices"]:
        image = span["images"]
        uri = esc(span["pdf_page_uri"])
        page_label = esc(
            f"Document page {span['printed_page_label']}"
            if span["printed_page_label"]
            else "Document page unknown"
        )
        parts.extend(
            [
                f"<h4>{page_label}</h4>",
                f'<p class="metadata">Exact raw-text offsets [{span["start_offset_page"]}, {span["end_offset_page"]})</p>',
                f'<pre class="raw-quote">{esc(span["evidence_text"])}</pre>',
                f'<p><a href="{uri}">Open {page_label} in {esc(evidence["canonical_pdf_filename"])}</a></p>',
                f'<p class="path">{esc(span["absolute_pdf_path"])}</p>',
                '<p class="metadata">Amber: this citation. Blue: cited table context. Click an image to open the PDF.</p>',
                '<button type="button" class="zoom-toggle" aria-pressed="false">Zoom 2x</button><div class="preview">',
                f'<a href="{uri}"><img loading="lazy" src="{esc(image["crop"])}" alt="Evidence crop - {page_label}"></a>',
            ]
        )
        for key, text in (
            ("highlighted_page", "Highlighted full page"),
            ("full_page", "Unannotated full page"),
        ):
            parts.append(
                f'<details><summary>{text} - {page_label}</summary><a href="{uri}">'
                f'<img loading="lazy" src="{esc(image[key])}" alt="{text} - {page_label}"></a></details>'
            )
        parts.extend(
            [
                "</div><details><summary>Hashes and exact highlight geometry</summary>",
                "<pre>"
                + esc(
                    json.dumps(
                        {
                            "pdf_sha256": evidence["canonical_pdf_sha256"],
                            "page_text_sha256": span["page_text_sha256"],
                            "image_geometry": image,
                            "source_table_cell": evidence["source_table_cell"],
                        },
                        indent=2,
                    )
                )
                + "</pre></details>",
            ]
        )
    return "".join(parts) + "</article>"


def render_single_page(
    items: list[dict], reviews: list[dict], prechecks: dict | None = None,
    *, database: dict | None = None,
) -> str:
    prechecks = prechecks or {}
    for row in reviews:
        if any(row[key] not in {"", "Pass", "Fail"} for key in CHECKS):
            raise ValueError(f"Quality checks must be blank, Pass or Fail: {row['item_id']}")
    by_review = {row["item_id"]: row for row in reviews}
    counts = Counter(row["overall_verdict"] for row in reviews)
    parts = [
        '<header id="top"><h1>All questions: answer and evidence side by side</h1>',
        f'<p id="review-counts">{len(items)} questions | '
        + esc(" | ".join(f"{s}: {counts[s]}" for s in STATUSES))
        + "</p>",
        '<p class="notice">Enable disk autosave and choose a folder once per session. Each decision or edit then saves review_results.json with all review state and complete approved questions, answers, evidence and rubrics. Reconnect to the same folder to resume. Until enabled, decisions stay only in this tab; download the review CSV before closing. Nothing is uploaded; frozen sources and the pack review.csv are not overwritten.</p>',
        '<p id="page-number-note" class="metadata">Document page is the number printed on the sheet. Links open the corresponding location automatically. Unknown document page numbers are marked unknown, not inferred. Frozen PDFs are unchanged.</p>',
        '<p><a href="review.csv">Review CSV</a> | <a href="index.html">Original dashboard</a> | <a href="validation_summary.json">Validation summary</a></p>',
        '<div class="review-session"><label>Your reviewer ID<input id="reviewer" type="text" autocomplete="name"></label>'
        '<label class="attestation"><input id="attest" type="checkbox">I am this reviewer and will personally verify each decision I record.</label>'
        '<div class="actions"><button type="button" class="download-review">Download review CSV</button>'
        '<button type="button" id="enable-disk">Enable / reconnect disk autosave</button>'
        '<button type="button" id="retry-disk">Retry disk save</button>'
        '<label>Resume from CSV<input id="import-review" type="file" accept=".csv,text/csv"></label></div>'
        '<p id="disk-folder" class="path"></p><p id="disk-status" role="status" aria-live="polite">Disk autosave is not enabled.</p>'
        '<p id="save-state" class="metadata"></p><p id="review-message" role="status" aria-live="polite"></p></div>',
        '<div class="toolbar"><label>Search questions, answers or evidence<input id="search" type="search"></label>',
    ]
    if database:
        parts[2] = (
            '<p class="notice">Local SQLite autosave is enabled. Each approval or edit is saved '
            'to the database shown below. Wait for <b>Saved to SQLite database</b> before closing. '
            'Reopen this local URL to resume. No folder picker or external upload is used. '
            'Frozen sources and the original review CSV are unchanged. '
            '<a href="/approved_records.jsonl">Export currently approved records</a> '
            '(working review set, not frozen gold).</p>'
        )
        if database.get("ai_run"):
            audit = database["ai_run"]
            parts[2] += (
                f'<p class="notice">Separate AI audit: {audit["all_checks_pass"]} items pass all checks; '
                f'{audit["flagged"]} are flagged. Human verdicts are unchanged. '
                '<a href="/ai_assisted_records.jsonl">Export AI-verified auxiliary records</a>. '
                'This excludes failed/unresolved checks and human objections; it is not human gold. '
                'Keep AI-assisted metrics separate and do not put these QA answers into the '
                'retrieval corpus used for held-out evaluation.</p>'
            )
    if prechecks:
        passed = sum(all(c["status"] == "Pass" for c in r["checks"].values()) for r in prechecks.values())
        parts.insert(
            3,
            f'<p class="notice">Automated precheck: {passed} items pass all checks; '
            f'{len(prechecks) - passed} have failures or unresolved checks. '
            'These are recommendations, not human approvals. Use the Automated result filter to inspect flagged items.</p>',
        )
    for field, label, values in (
        ("spec", "Specification", sorted({i["specification_number"] for i in items})),
        ("type", "Question type", sorted({i["question_type"] for i in items})),
        ("status", "Review status", STATUSES),
        *((("auto", "Automated result", ("Pass", "Flagged")),) if prechecks else ()),
    ):
        parts.append(
            f'<label>{label}<select id="{field}"><option value="">All</option>'
            + "".join(f'<option value="{esc(v)}">{esc(v)}</option>' for v in values)
            + "</select></label>"
        )
    parts.append(
        '<label>Jump to question<select id="jump"><option value="">Choose an item</option>'
    )
    for n, item in enumerate(items, 1):
        parts.append(f'<option value="{esc(item["item_id"])}">{n}. {esc(item["item_id"])}</option>')
    parts.append(
        '</select></label><button id="clear" type="button">Clear filters</button></div><p id="shown" aria-live="polite"></p></header>'
    )
    for n, item in enumerate(items, 1):
        identity = item["item_id"]
        review = by_review[identity]
        precheck = prechecks.get(identity)
        automatic = (
            "Pass" if precheck and all(c["status"] == "Pass" for c in precheck["checks"].values())
            else "Flagged" if precheck else ""
        )
        parts.extend(
            [
                f'<section class="question" id="{esc(identity)}" data-spec="{esc(item["specification_number"])}" data-type="{esc(item["question_type"])}" data-status="{esc(review["overall_verdict"])}" data-auto="{automatic}">',
                f'<div class="question-title"><h2>{n} / {len(items)} &mdash; {esc(identity)}</h2><a href="#top">Search / top</a></div>',
                '<div class="comparison"><div class="answer-column">',
                f'<span class="badge verdict-badge">{esc(review["overall_verdict"])}</span> <span class="badge">{esc(item["question_type"])}</span>',
                f'<h3>Question</h3><p class="question-text">{esc(item["question"])}</p>',
                f'<h3>Reference answer</h3><pre class="reference">{esc(item["reference_answer"])}</pre>',
                verification_form(review, precheck),
                "<details><summary>Required answer facts and scoring rubric</summary><ol>",
            ]
        )
        for fact in item["required_answer_facts"]:
            support = " OR ".join(
                " + ".join(f'<a href="#{anchor(identity, eid)}">{esc(eid)}</a>' for eid in group)
                for group in fact["support_groups"]
            )
            parts.append(
                f"<li><b>{esc(fact['fact_id'])}</b>: {esc(fact['text'])}<p>{support}</p></li>"
            )
        parts.extend(
            [
                "</ol><p>AND within a support group; OR between alternative groups.</p>",
                f"<p>{esc(item['rubric']['acceptable_equivalents'])}</p><p>Material errors: {esc(item['rubric']['material_errors'])}</p></details>",
            ]
        )
        if item["table_context"]:
            by_id = {e["evidence_id"]: e for e in item["evidence"]}
            parts.append("<details><summary>Table cells, headers and footnotes</summary><dl>")
            for role in ("caption", "row_key", "column_header", "cell_value", "footnotes"):
                parts.append(f"<dt>{esc(role.replace('_', ' '))}</dt><dd>")
                parts.append(
                    "; ".join(
                        f'<a href="#{anchor(identity, eid)}">{esc(by_id[eid]["source_text"])}</a>'
                        for eid in item["table_context"][role]
                    )
                    or "None applicable"
                )
                parts.append("</dd>")
            parts.append("</dl></details>")
        parts.extend(
            [
                '<details><summary>Current review record</summary><pre class="current-review">',
                esc(json.dumps(review, indent=2)),
                "</pre></details></div>",
                f'<div class="evidence-column"><h3>Evidence ({len(item["evidence"])} citations)</h3>',
            ]
        )
        parts.extend(evidence_card(item, e) for e in item["evidence"])
        parts.append("</div></div></section>")
    payload = json.dumps(
        {
            "fields": FIELDS,
            "checks": CHECKS,
            "statuses": STATUSES,
            "rows": reviews,
            "items": items,
            "prechecks": prechecks,
            "database": database,
        },
        ensure_ascii=True,
    ).replace("<", "\\u003c")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>All {len(items)} questions - side-by-side review</title><style>{STYLE}</style>"
        f'</head><body><main>{"".join(parts)}</main><script id="review-data" type="application/json">{payload}</script>'
        f"<script>{CSV_LOGIC}\n{PREFILL_LOGIC}\n{AUTOSAVE_LOGIC}\n{SCRIPT}</script></body></html>"
    )


class PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            if attrs["id"] in self.ids:
                raise ValueError(f"Duplicate HTML ID: {attrs['id']}")
            self.ids.add(attrs["id"])
        self.links.extend(attrs[k] for k in ("href", "src") if k in attrs)


def write_single_page(
    pack: Path, precheck_path: Path | None = None, output_name: str = "all_questions.html"
) -> Path:
    pack = pack.resolve(strict=True)
    if Path(output_name).name != output_name or Path(output_name).suffix != ".html":
        raise ValueError("Output must be an HTML filename inside the review pack")
    summary = read_json(pack / "validation_summary.json")
    if not summary["automated_validation"]["passed"]:
        raise ValueError("The source review pack has not passed validation")
    if sha256_file(pack / "draft_items.jsonl") != summary["draft_items_sha256"]:
        raise ValueError("Draft items changed; regenerate a fresh validated draft first")
    for name, expected in summary["input_paths_sha256"].items():
        if sha256_file(Path(name)) != expected:
            raise ValueError(f"Validated input changed: {name}")
    for name, expected in summary["image_sha256"].items():
        if sha256_file(pack / name) != expected:
            raise ValueError(f"Validated screenshot changed: {name}")
    before = sha256_file(pack / "review.csv")
    items = list(read_rows(pack / "draft_items.jsonl"))
    reviews = review_rows(pack, items)
    pdfs = {
        e["absolute_pdf_path"]: e["canonical_pdf_sha256"]
        for item in items
        for e in item["evidence"]
    }
    for name, expected in pdfs.items():
        if sha256_file(Path(name)) != expected:
            raise ValueError(f"Frozen PDF changed: {name}")
    if precheck_path is not None and not precheck_path.is_file():
        raise FileNotFoundError(f"Requested precheck report does not exist: {precheck_path}")
    precheck_path = precheck_path or pack / "prechecks.json"
    prechecks = load_prechecks(precheck_path, pack, items) if precheck_path.exists() else {}
    page = render_single_page(items, reviews, prechecks)
    parser = PageLinks()
    parser.feed(page)
    for link in parser.links:
        parsed = urlsplit(link)
        if parsed.scheme in {"https", "http"}:
            continue
        if not parsed.path:
            if parsed.fragment and unquote(parsed.fragment) not in parser.ids:
                raise ValueError(f"Broken in-page evidence link: {link}")
        else:
            target = (
                Path(unquote(parsed.path))
                if parsed.scheme == "file"
                else pack / unquote(parsed.path)
            )
            if not target.is_file():
                raise ValueError(f"Missing local review asset: {link}")
    if sha256_file(pack / "review.csv") != before:
        raise ValueError("Review CSV changed while rendering; rerun to use the latest decisions")
    output = pack / output_name
    output.write_text(page, encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--prechecks", type=Path)
    parser.add_argument("--output-name", default="all_questions.html")
    args = parser.parse_args()
    print(write_single_page(args.pack, args.prechecks, args.output_name))


if __name__ == "__main__":
    main()
