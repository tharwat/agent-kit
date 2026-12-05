// Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
// Runs ../workflows/redesign-panel.js with scripted agents, to pin the rule code applies: a redesign is approved only
// when all three panelists agree and nothing touches the contract, scope, an owner decision or a gate.
// The Workflow tool's globals are stubbed: agent, parallel, pipeline, phase, log.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const SOURCE = readFileSync(fileURLToPath(new URL("../workflows/redesign-panel.js", import.meta.url)), "utf8");
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const body = SOURCE.replace("export const meta", "const meta");

const view = (over = {}) => ({ needed: true, choice: "reuse", change: "read the stored mode", deletes: "src/a.js:10-40",
  keeps_contract: true, touches_decision: false, changes_scope: false, gate: false, pro: "p", con: "c", evidence: "src/a.js:12", ...over });
const ARGS = { ticket: "ABC-1", base: "origin/main", part: ["src/a.js"], findings: ["src/a.js:12 — revert sends a silenced thread to auto (a defect in lines an earlier fix wrote)"] };

async function run(args, { views = [view(), view(), view()], compare = { same: true, change: "one change", why: "same" } } = {}) {
  const calls = [];
  const agent = async (prompt, opts) => {
    calls.push({ prompt, label: opts.label });
    if (opts.label === "compare") return compare;
    return views["abc".indexOf(opts.label.split(":")[1])];
  };
  const parallel = (fns) => Promise.all(fns.map((f) => f()));
  const pipeline = (items, fn) => Promise.all(items.map((x, i) => fn(x, x, i)));
  const out = await new AsyncFunction("args", "agent", "parallel", "pipeline", "phase", "log", body)(
    args, agent, parallel, pipeline, () => {}, () => {});
  return { out, calls };
}

test("all three agree on the same change and nothing touches the owner's ground: approved", async () => {
  const { out, calls } = await run(ARGS);
  assert.equal(out.approved, true);
  assert.equal(out.choice, "reuse");
  assert.equal(out.change, "one change");
  assert.equal(calls.filter((c) => c.label.startsWith("panel:")).length, 3);
  assert.ok(calls.filter((c) => c.label.startsWith("panel:")).every((c) => /no context from the author/.test(c.prompt)));
});

test("any disagreement or any owner ground: not approved, with every view kept for the owner", async () => {
  const cases = [
    [{ views: [view(), view(), view({ needed: false, choice: "none" })] }, /not every panelist/],
    [{ views: [view(), view(), view({ choice: "remove" })] }, /different kinds of change/],
    [{ views: [view(), view(), view({ keeps_contract: false })] }, /contract row/],
    [{ views: [view(), view({ touches_decision: true }), view()] }, /owner decision/],
    [{ views: [view({ changes_scope: true }), view(), view()] }, /what the ticket delivers/],
    [{ views: [view(), view({ gate: true }), view()] }, /Owner-Kept Gate/],
    [{ views: [view(), view(), null] }, /returned nothing/],
    [{ compare: { same: false, change: "", why: "two store it, one reads it" } }, /not the same change: two store it/],
    [{ compare: null }, /comparison returned nothing/],
  ];
  for (const [script, why] of cases) {
    const { out } = await run(ARGS, script);
    assert.equal(out.approved, false, String(why));
    assert.match(out.reason, why);
    assert.equal(out.change, null);
    assert.equal(out.views.length, 3);
  }
});

test("the comparer is only asked when the votes already agree", async () => {
  const { calls } = await run(ARGS, { views: [view(), view({ gate: true }), view()] });
  assert.ok(!calls.some((c) => c.label === "compare"));
});

test("without the part, the findings or the base, the panel does not run", async () => {
  for (const args of [{ ...ARGS, part: [] }, { ...ARGS, findings: [] }, { ...ARGS, base: "" }]) {
    const { out, calls } = await run(args);
    assert.equal(out.ran, false);
    assert.equal(out.approved, false);
    assert.equal(calls.length, 0);
  }
});

test("earlier redesigns on the ticket reach every panelist", async () => {
  const { calls } = await run({ ...ARGS, earlier: ["reuse: read the stored mode (src/a.js)"] });
  assert.ok(calls.filter((c) => c.label.startsWith("panel:")).every((c) => /already made on this ticket[\s\S]*read the stored mode/.test(c.prompt)));
});
