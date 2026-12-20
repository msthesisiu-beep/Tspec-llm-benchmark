const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const html = fs.readFileSync(process.argv[2], "utf8");
const data = html.match(/<script id="review-data" type="application\/json">([\s\S]*?)<\/script>/)[1];
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

class Node {
  constructor() { this.children = []; this.handlers = {}; this.value = ""; this.style = {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren() { this.children = []; }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  click() { if (this.handlers.click) this.handlers.click(); }
  remove() {}
}
const nodes = {};
let exported;
const sandbox = {
  structuredClone, Blob, setTimeout: () => {},
  URL: {createObjectURL: blob => { exported = blob; return "blob:test-only"; }},
  addEventListener: () => {},
  document: {
    getElementById: id => nodes[id] || (nodes[id] = new Node()),
    createElement: () => new Node(),
    createTextNode: text => ({textContent: text}),
    body: new Node()
  }
};
sandbox.document.getElementById("review-data").textContent = data;
vm.createContext(sandbox);
vm.runInContext(script, sandbox);
const run = code => vm.runInContext(code, sandbox);
sandbox.document.getElementById("reviewer").value = "TEST-ONLY-A";
sandbox.document.getElementById("attest").checked = true;
nodes.start.click();
assert.equal(run("state.reviews[0].reviewers[0].decision"), "pending");
run(`
  const other = structuredClone(payload.template);
  for (const item of other.reviews) {
    Object.assign(item.reviewers[0], {
      reviewer_id: "TEST-ONLY-B", decision: "approve", human_attestation: true,
      reviewed_at: "2026-01-01T00:00:00.000Z",
      ...Object.fromEntries(Object.keys(checks).map(k => [k, true]))
    });
  }
`);
assert.throws(() => run("mergeReviews(other)"), /independent decisions/);
assert.equal(run("state.reviews[0].reviewers[1].reviewer_id"), "");

for (const card of nodes.cards.children) {
  const actions = card.children.find(node => node.children?.some(
    child => child.textContent === "Confirm all 4 checks and approve"));
  actions.children[0].click();
}
assert.equal(run("complete()"), true);
assert.match(nodes.gate.textContent, /incomplete/);
run("const stale = structuredClone(other); stale.pilot_sha256 = 'stale';");
assert.throws(() => run("mergeReviews(stale)"), /Different policy/);
run("const duplicate = structuredClone(other); duplicate.reviews[0].reviewers[1] = structuredClone(duplicate.reviews[0].reviewers[0]);");
assert.throws(() => run("mergeReviews(duplicate)"), /duplicate reviewer/);
run("state = mergeReviews(other); renderCards();");
assert.match(nodes.gate.textContent, /Both declared reviews/);
run("const conflict = structuredClone(other); conflict.reviews[4].reviewers[0].comment = 'changed';");
assert.throws(() => run("mergeReviews(conflict)"), /Conflicting/);
assert.equal(run("state.reviews[4].reviewers[1].comment"), "");
nodes.download.click();
assert.ok(exported);

async function finish() {
  const result = JSON.parse(await exported.text());
  run(`
    const saved = structuredClone(state);
    state = structuredClone(payload.template);
    state.reviews.forEach(item => {item.reviewers[0].reviewer_id = active;});
    state = mergeReviews(saved);
  `);
  assert.equal(run("complete()"), true);
  // Re-render first so the checkbox handler is bound to the resumed state.
  run("renderCards();");
  const newChecklist = nodes.cards.children[0].children.find(node =>
    node.children?.some(label => label.children?.[0]?.type === "checkbox"));
  const box = newChecklist.children[0].children[0];
  box.checked = false; box.handlers.change();
  assert.equal(run("state.reviews[0].reviewers[0].decision"), "pending");
  assert.match(nodes.gate.textContent, /incomplete/);
  process.stdout.write(JSON.stringify(result));
}
finish().catch(error => {console.error(error); process.exitCode = 1;});
