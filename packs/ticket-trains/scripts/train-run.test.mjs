// Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
// Tests for train-run.mjs. Run: node --test <path to this file>
//
// Each test builds a throwaway repo (with a local bare "origin") under fs.mkdtemp and drives the runner against a fake
// `claude` that acts out a plan: edit code, finish post-op clean, stop with a question, or fail. Nothing real runs and
// nothing here deletes anything: the temp dirs are left for the OS to reap, by design.

import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { branchName, nextTicket, sessionSettings, slug, withOwner } from "./train-run.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const KIT = join(HERE, "..", "..", "..");
const sh = (cwd, cmd, args) => {
  const p = spawnSync(cmd, args, { cwd, encoding: "utf8" });
  assert.equal(p.status, 0, `${cmd} ${args.join(" ")}: ${p.stderr}`);
  return p.stdout.trim();
};
const git = (cwd, ...args) => sh(cwd, "git", args);

// The fake claude. Reads FAKE_PLAN (JSON: { "<prompt start>": action }) and appends each call to FAKE_CALLS.
const FAKE = `#!/usr/bin/env node
const fs = require("fs"), cp = require("child_process");
const args = process.argv.slice(2);
if (args[0] === "--version") { console.log("fake 1.0"); process.exit(0); }
const prompt = args[args.indexOf("-p") + 1];
fs.appendFileSync(process.env.FAKE_CALLS, JSON.stringify({ prompt, resume: args.includes("--resume"),
  settings: JSON.parse(args[args.indexOf("--settings") + 1]), system: args[args.indexOf("--append-system-prompt") + 1] }) + "\\n");
const plan = JSON.parse(fs.readFileSync(process.env.FAKE_PLAN, "utf8"));
const key = Object.keys(plan).find((k) => prompt.startsWith(k));
const action = key ? plan[key] : "noop";
const ticket = (prompt.match(/[A-Z]+-[0-9]+/) || [""])[0];
const dir = ".claude/state/" + ticket;
const out = (ok, text) => { console.log(JSON.stringify({ type: "system", subtype: "init", session_id: "sess-" + Date.now() }));
  console.log(JSON.stringify({ type: "result", subtype: ok ? "success" : "error_during_execution", is_error: !ok, result: text,
    session_id: "sess-1", usage: { input_tokens: 10, output_tokens: 5 }, total_cost_usd: 0.01 })); };
fs.mkdirSync(dir, { recursive: true });
function clean(h) {
  const gates = ["Self-red-team", "Contract audit", "Observability", "Security", "API Contract", "Migration Guard", "Compliance", "Docs Update", "Test", "Mock Fidelity", "Code review"];
  fs.writeFileSync(dir + "/post-op.md", gates.map(g => "| " + g + " | " + (g === "Self-red-team" ? "✅ Ran" : g === "Contract audit" ? "✅ 1/1 rows" : g === "Code review" ? "✅ Clear" : "✅ Pass") + " | fixture host evidence |\\n").join("") + "Fingerprint: " + h + "\\nResult: clean\\n");
  fs.writeFileSync(dir + "/completion.json", JSON.stringify({fingerprint:h, review: h.startsWith("none") ? {status:"not_required"} : {status:"complete",independent:true,fingerprint:h,evidence:"fixture independent review completed"}, findings:[]}));
}
let msg = "done";
if (action === "project-clean") { msg = "POST-OP REPORT\\n[clean]:  ✅ All gates clean — READY TO SHIP."; }
else if (action === "project-incomplete") { msg = "POST-OP REPORT\\n[issues]: ⚠️ 2 unresolved — post-op is INCOMPLETE"; }
else if (action === "edit-new") {
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
  fs.writeFileSync("brand-new.js", "// new\\n");
} else if (action === "fetch-origin") {
  // What a project's own coverage script does: fetch origin itself, then read origin/main.
  cp.execFileSync("git", ["fetch", "-q", "origin", "main"]);
  fs.writeFileSync(dir + "/fetched.txt", cp.execFileSync("git", ["remote", "get-url", "origin"], { encoding: "utf8" }).trim() + "\\n"
    + cp.execFileSync("git", ["rev-parse", "origin/main"], { encoding: "utf8" }).trim() + "\\n");
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
} else if (action === "edit") {
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
  fs.writeFileSync("new-" + ticket + ".test.js", "test\\n");
  cp.execFileSync("git", ["add", "-N", "new-" + ticket + ".test.js"]);
  fs.appendFileSync(dir + "/set-aside.md", "- [not run (unattended)] live check of GET / — app.js:1 — why: needs the live service\\n"
);
} else if (action === "edit-by-design") {
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
  fs.appendFileSync(dir + "/set-aside.md", "- [by design] a silenced thread goes to Human — app.js:1 — why: D6, owner should confirm\\n");
} else if (action === "edit-already-decided") {
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
  fs.writeFileSync(dir + "/review-rounds.md", "## Round 1\\nOrigins: first-draft 2 · fix-introduced 0 · pre-existing 1 · not a defect 0\\n- G1 retry storm — app.js:1 — fix now, fixed\\n- G2 minors on parked threads — app.js:1 — already decided (D4)\\n");
} else if (action === "edit-origins") {
  fs.appendFileSync("app.js", "// change for " + ticket + "\\n");
  fs.writeFileSync(dir + "/review-rounds.md", "## Round 1\\nOrigins: first-draft 2 · fix-introduced 0 · pre-existing 1 · not a defect 0\\n- G1 retry storm — app.js:1 — fix now, fixed\\n");
} else if (action === "clean") {
  const h = cp.execFileSync("node", [".claude/scripts/kit-tools.mjs", "fingerprint", "--base", "origin/main"], { encoding: "utf8" }).trim();
  clean(h);
} else if (action === "bare-clean") {
  const h = cp.execFileSync("node", [".claude/scripts/kit-tools.mjs", "fingerprint", "--base", "origin/main"], { encoding: "utf8" }).trim();
  fs.writeFileSync(dir + "/post-op.md", "Fingerprint: " + h + "\\nResult: clean\\n");
} else if (action === "clean-then-edit") {
  const h = cp.execFileSync("node", [".claude/scripts/kit-tools.mjs", "fingerprint", "--base", "origin/main"], { encoding: "utf8" }).trim();
  clean(h);
  fs.appendFileSync("app.js", "// unreviewed\\n");
} else if (action === "stop") {
  fs.appendFileSync("app.js", "// half done " + ticket + "\\n");
  fs.writeFileSync(dir + "/stop.json", JSON.stringify({ phase: "operate", question: "Should minors be screened here?", context: "app.js:2",
    options: [{ option: "screen", pro: "safe", con: "slower" }, { option: "skip", pro: "fast", con: "risk" }], recommendation: "screen" }));
} else if (action === "rename") {
  fs.renameSync("app.js", "main.js");
  cp.execFileSync("git", ["add", "-N", "main.js"]);
  fs.writeFileSync(dir + "/stop.json", JSON.stringify({ phase: "operate", question: "Keep the new name?", context: "main.js",
    options: [{ option: "keep", pro: "a", con: "b" }, { option: "revert", pro: "c", con: "d" }], recommendation: "keep" }));
} else if (action === "docs") {
  fs.mkdirSync("docs", { recursive: true });
  fs.writeFileSync("docs/guide.md", "# guide\\n");
} else if (action === "clean-docs") {
  clean("none (no reviewable change)");
} else if (action === "maxturns") { out(false, "max turns"); console.log(JSON.stringify({ type: "result", subtype: "error_max_turns", is_error: true, result: "max turns", session_id: "s" })); process.exit(1);
} else if (action === "sleep") {
  fs.appendFileSync("app.js", "// working " + ticket + "\\n");
  fs.writeFileSync(process.env.FAKE_CALLS + ".sleeping", "1");
  setTimeout(() => { out(true, "late"); process.exit(0); }, 30000);
  process.on("SIGINT", () => process.exit(130));
  return;
} else if (action === "silent") {
  // post-op ended its session with no end state
} else if (action === "fail") { out(false, "usage limit reached"); process.exit(1); }
else if (action === "report") { fs.mkdirSync(".claude/state/trains", { recursive: true }); fs.writeFileSync(".claude/state/trains/night-report.md", "# Return report\\n"); }
out(true, msg);
`;

const vector = { input: "x", expected: "y", rejects: "z", source: "codex 2026-01-01" };
const ticket = (key, extra = {}) => ({
  key, state: "pending", title: `Fix the ${key} thing`, runtime_verifiable: true, verify_how: "GET / shows it",
  regression_test: "none", constraints: "none", notes: "none", safety: "none", pr: null, branch: null, peer_review: "skip",
  reason: null, result: null, contract: [{ id: "C1", class: "S4", invariant: "x", paths: "app.js", hostile_case: "x",
    authority: "x", proof: "x", counterfactual: "x", vector, proved_by: null }], contract_note: null, threat_model: "honest mistakes",
  triage: { date: "2026-01-01", status: "DONE", premise: "Reproduces", files: ["app.js"], summary: "fix it" },
  questions: [], decisions: [], open_findings: [], code_review: null, blocked_work: null, ...extra,
});

test("a finding the run set aside on its own judgment is never committed: it becomes the owner's question", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")],
    plan: { "/operate ABC-1": "edit-by-design", "/post-op ABC-1": "clean", "/operate ABC-2": "edit-already-decided", "/post-op ABC-2": "clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const [a, b] = state(r).queue;
  for (const t of [a, b]) {
    assert.equal(t.state, "blocked", `${t.key} is not committed for review`);
    assert.match(t.reason, /^question s1: 1 finding\(s\) set aside on the run's own judgment/);
    assert.equal(t.questions[0].blocking, true);
    assert.equal(t.questions[0].calls.length, 1);
    assert.equal(git(r.work, "rev-parse", t.branch), t.blocked_work.commit, "the work waits in a checkpoint");
  }
  assert.match(a.questions[0].calls[0], /^set-aside\.md: \[by design\] a silenced thread goes to Human/);
  assert.match(b.questions[0].calls[0], /^review-rounds\.md: .*already decided/);
  assert.match(a.questions[0].context, /silenced thread/);
});

test("set-asides the vote or the run's limits decided, and a round's Origins line, don't stop a ticket", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "edit", "/operate ABC-2": "edit-origins", "/post-op": "clean" } });
  assert.equal(runner(r, "run", "night").status, 0);
  assert.deepEqual(state(r).queue.map((t) => t.state), ["review", "review"]);
});

test("once the owner answers the set-aside question, the same findings don't stop the ticket again", () => {
  const r = repo({ plan: { "/operate": "edit-by-design", "/post-op": "clean" } });
  runner(r, "run", "night");
  const s = state(r); const t = s.queue[0];
  t.questions[0].answer = "accept them as written";
  t.decisions.push({ id: "s1", decision: "accept them as written", by: "owner", date: "2026-01-02" });
  t.state = "pending"; t.reason = null;
  writeFileSync(join(r.work, ".claude/state/trains/night.json"), JSON.stringify(s));
  writeFileSync(r.planFile, JSON.stringify({ "/operate": "noop", "/post-op": "clean", "/ticket-train-report": "report" }));
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  assert.equal(state(r).queue[0].state, "review");
});

function repo({ tickets = [ticket("ABC-1")], plan = {}, workflow } = {}) {
  const root = mkdtempSync(join(tmpdir(), "train-run-"));
  const origin = join(root, "origin.git"), work = join(root, "work");
  git(root, "init", "-q", "--bare", "-b", "main", origin);
  git(root, "clone", "-q", origin, work);
  git(work, "config", "user.email", "t@example.com"); git(work, "config", "user.name", "T");
  git(work, "checkout", "-q", "-b", "main");
  mkdirSync(join(work, ".claude/scripts"), { recursive: true });
  mkdirSync(join(work, ".claude/ticket-trains"), { recursive: true });
  mkdirSync(join(work, ".claude/hooks"), { recursive: true });
  for (const file of ["check-record.py", "kit_facts.py"]) copyFileSync(join(KIT, "core/hooks", file), join(work, ".claude/hooks", file));
  copyFileSync(join(KIT, "core/scripts/kit-tools.mjs"), join(work, ".claude/scripts/kit-tools.mjs"));
  copyFileSync(join(HERE, "train-state.mjs"), join(work, ".claude/scripts/train-state.mjs"));
  copyFileSync(join(HERE, "train-run.mjs"), join(work, ".claude/scripts/train-run.mjs"));
  copyFileSync(join(HERE, "..", "run", "run-rules.md"), join(work, ".claude/ticket-trains/run-rules.md"));
  mkdirSync(join(work, ".claude/workflows"), { recursive: true });
  copyFileSync(join(KIT, "core/workflows/redesign-panel.js"), join(work, ".claude/workflows/redesign-panel.js"));
  writeFileSync(join(work, ".gitignore"), ".claude/state/\n");
  writeFileSync(join(work, "app.js"), "// app\n");
  git(work, "add", "-A"); git(work, "commit", "-q", "-m", "init"); git(work, "push", "-q", "origin", "main");
  mkdirSync(join(work, ".claude/state/trains"), { recursive: true });
  writeFileSync(join(work, ".claude/state/trains/night.json"), JSON.stringify({
    name: "night", revision: 0, created: "2026-01-01", procedure: ".claude/commands/ticket-train-run.md",
    triage_required: true, triaged: "2026-01-01", halt: null, planning: { started: "2026-01-01T08:00:00Z", ended: "2026-01-01T08:30:00Z" }, runs: [],
    rules: { sequential: true, base_branch: "main", branch_prefix: "feature/", test_commands: ".: npm test", adversarial: "none",
      forbidden: ["any G1-G7 action"], pre_authorized: [], ...(workflow ? { workflow } : {}) },
    queue: tickets, candidates: [], unqueued_work: [], excluded: [],
  }, null, 2));
  const fake = join(root, "fake-claude.cjs");
  writeFileSync(fake, FAKE); chmodSync(fake, 0o755);
  writeFileSync(join(root, "plan.json"), JSON.stringify({ "/ticket-train-report": "report", ...plan }));
  return { root, origin, work, fake, calls: join(root, "calls.jsonl"), planFile: join(root, "plan.json") };
}

function runner(r, ...args) {
  return spawnSync(process.execPath, [".claude/scripts/train-run.mjs", ...args], { cwd: r.work, encoding: "utf8",
    env: { ...process.env, TRAIN_RUN_CLAUDE: r.fake, FAKE_PLAN: r.planFile, FAKE_CALLS: r.calls } });
}
const state = (r) => JSON.parse(readFileSync(join(r.work, ".claude/state/trains/night.json"), "utf8"));
const calls = (r) => (existsSync(r.calls) ? readFileSync(r.calls, "utf8").trim().split("\n").map((l) => JSON.parse(l)) : []);

// ------------------------------------------------------------ pure helpers

test("branch names come from the prefix, the key and a short slug", () => {
  assert.equal(branchName("none", "ABC-12", "Fix the thing"), "abc-12-fix-the-thing");
  assert.equal(slug("Fix: the  Thing (again)!"), "fix-the-thing-again");
  assert.equal(branchName("feature/", "ABC-12", "Fix the thing"), "feature/abc-12-fix-the-thing");
  assert.equal(branchName("feature/", "#42", "x"), "feature/42-x");
  assert.ok(slug("a".repeat(80)).length <= 40);
});

test("sessions are sandboxed: localhost only, no secrets, no git history moves, no web", () => {
  const s = sessionSettings();
  assert.equal(s.sandbox.enabled, true);
  assert.equal(s.sandbox.allowUnsandboxedCommands, false);
  assert.deepEqual(s.sandbox.network.allowedDomains, ["localhost", "127.0.0.1"]);
  for (const d of ["WebFetch", "WebSearch", "Read(**/.env)", "Bash(git push *)", "Bash(git commit *)", "Bash(git reset *)"]) assert.ok(s.permissions.deny.includes(d), d);
  assert.equal(s.sandbox.excludedCommands, undefined, "nothing runs outside the sandbox");
  assert.ok(!s.permissions.allow.some((a) => /codex|Bash\(/i.test(a)), "no command is allowed past the sandbox");
  // Found by the first real-project trial: without a plain Bash allow, dontAsk refused every heredoc holding a brace (stop.json,
  // the return report). Bash stays inside the sandbox because unsandboxed commands are off.
  assert.ok(s.permissions.allow.includes("Bash"), "sandboxed shell commands are allowed, or dontAsk refuses some of them");
});

test("the next ticket is an interrupted one, then the first ready pending one", () => {
  const q = [ticket("ABC-1", { state: "blocked", reason: "x" }), ticket("ABC-2", { questions: [{ id: "q1", question: "?", options: ["a", "b"], recommendation: "a", blocking: true, default: null, answer: null }] }), ticket("ABC-3")];
  assert.equal(nextTicket({ queue: q }).key, "ABC-3");
  assert.equal(nextTicket({ queue: [...q, ticket("ABC-4", { state: "in_progress" })] }).key, "ABC-4");
  assert.equal(nextTicket({ queue: [ticket("ABC-1", { state: "review" })] }), null);
});

test("a safety ticket never runs unattended: it waits for a session with the owner", () => {
  const q = [ticket("ABC-1", { safety: "who gets contacted: minors" }), ticket("ABC-2", { safety: null }), ticket("ABC-3")];
  assert.equal(nextTicket({ queue: q }).key, "ABC-3");
  assert.deepEqual(withOwner({ queue: q }).map((t) => t.key), ["ABC-1", "ABC-2"]);
  assert.equal(nextTicket({ queue: q.slice(0, 2) }), null, "an unrecorded safety mark doesn't run either");
  assert.equal(nextTicket({ queue: [ticket("ABC-4", { state: "in_progress", safety: "money" })] }), null, "nor is one resumed");
});

// ------------------------------------------------------------ the run

test("check refuses a dirty tree, an untriaged train and a missing branch prefix", () => {
  const r = repo();
  writeFileSync(join(r.work, "app.js"), "// dirty\n");
  let c = runner(r, "check", "night");
  assert.equal(c.status, 1);
  assert.match(JSON.parse(c.stdout).problems.join("\n"), /working tree is not clean/);
  git(r.work, "stash", "-q");
  const s = state(r); s.triaged = null; delete s.rules.branch_prefix;
  writeFileSync(join(r.work, ".claude/state/trains/night.json"), JSON.stringify(s));
  c = runner(r, "check", "night");
  const p = JSON.parse(c.stdout).problems.join("\n");
  assert.match(p, /isn't triaged/);
  assert.match(p, /branch_prefix is missing/);
  assert.equal(calls(r).length, 0, "check starts no session");
});

test("check names a ticket left in progress by the older in-session run", () => {
  const r = repo({ tickets: [ticket("ABC-1", { state: "in_progress", branch: "feature/abc-1-x" })] });
  const c = runner(r, "check", "night");
  assert.equal(c.status, 1);
  assert.match(JSON.parse(c.stdout).problems.join("\n"), /ABC-1 is in_progress from the in-session run/);
});

test("a clean ticket ends in review, committed on its own branch, with one fresh session per command", () => {
  const r = repo({ plan: { "/operate": "edit", "/post-op": "clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const t = state(r).queue[0];
  assert.equal(t.state, "review");
  assert.equal(t.branch, "feature/abc-1-fix-the-abc-1-thing");
  assert.equal(git(r.work, "rev-parse", t.branch), t.run.commit);
  assert.match(git(r.work, "log", "-1", "--format=%B", t.branch), /^ABC-1: Fix the ABC-1 thing[\s\S]*Not yet reviewed by the owner/);
  assert.doesNotMatch(git(r.work, "log", "-1", "--format=%B", t.branch), /Co-Authored-By|Generated with/);
  assert.match(git(r.work, "show", "--stat", "--format=", t.branch), /new-ABC-1\.test\.js/);
  assert.equal(git(r.work, "rev-parse", "--abbrev-ref", "HEAD"), "main", "back on the starting branch");
  assert.equal(git(r.work, "ls-remote", "origin", t.branch), "", "nothing pushed");
  const c = calls(r);
  assert.deepEqual(c.map((x) => x.prompt), ["/operate ABC-1", "/post-op ABC-1", "/ticket-train-report night"]);
  assert.ok(c.every((x) => !x.resume), "each command is a fresh session");
  assert.match(c[0].system, /a stop is a stop/i);
  assert.match(c[0].system, /Ticket: ABC-1/);
  assert.equal(t.run.sessions.length, 2);
  assert.equal(t.run.sessions[0].usage.input, 10);
  assert.equal(state(r).runs[0].outcome, "finished");
  assert.ok(existsSync(join(r.work, ".claude/state/trains/night.json.run.lock.released")));
  assert.ok(existsSync(join(r.work, ".claude/state/trains/night-report.md")));
});

test("a stop keeps the work in a local checkpoint, asks the owner, and the run moves on", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "stop", "/operate ABC-2": "edit", "/post-op ABC-2": "clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "blocked");
  assert.match(a.reason, /^question s1: Should minors be screened here\?/);
  assert.equal(a.questions[0].blocking, true);
  assert.equal(a.questions[0].default, null);
  assert.equal(a.questions[0].recommendation, "screen");
  assert.equal(a.blocked_work.checkpointed, true);
  assert.equal(git(r.work, "rev-parse", a.branch), a.blocked_work.commit);
  assert.match(git(r.work, "show", a.blocked_work.commit, "--", "app.js"), /half done ABC-1/);
  assert.equal(a.run.phase, "operate", "it resumes in the phase it stopped in");
  assert.ok(!existsSync(join(r.work, ".claude/state/ABC-1/stop.json")), "the stop file is retired, not deleted");
  assert.ok(readdirSync(join(r.work, ".claude/state/ABC-1")).some((f) => /^stop-\d+\.json$/.test(f)));
  assert.equal(b.state, "review");
  assert.ok(!calls(r).some((c) => c.prompt === "/post-op ABC-1"), "a stopped ticket runs nothing more");
});

test("after the owner answers, the next run resumes the stopped ticket on its checkpoint", () => {
  const r = repo({ plan: { "/operate": "stop" } });
  runner(r, "run", "night");
  const s = state(r); const t = s.queue[0];
  t.questions[0].answer = "screen";
  t.decisions.push({ id: "s1", decision: "screen", by: "owner", date: "2026-01-02" });
  t.state = "pending"; t.reason = null;
  writeFileSync(join(r.work, ".claude/state/trains/night.json"), JSON.stringify(s));
  writeFileSync(r.planFile, JSON.stringify({ "/operate": "edit", "/post-op": "clean", "/ticket-train-report": "report" }));
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const after = state(r).queue[0];
  assert.equal(after.state, "review");
  assert.ok(after.blocked_work.resumed_at, "the checkpoint record is kept, with when it resumed");
  const files = git(r.work, "show", after.run.commit, "--", "app.js");
  assert.match(files, /half done ABC-1/, "the checkpointed work is part of the final commit");
  assert.equal(git(r.work, "rev-list", "--count", `origin/main..${after.branch}`), "1", "the checkpoint was folded back, not stacked");
  const resumed = calls(r).filter((c) => c.prompt === "/operate ABC-1").pop();
  assert.match(resumed.system, /s1 \(owner, 2026-01-02\): screen/);
});

test("a failed session stops the run; the same command resumes that ticket", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "edit", "/post-op ABC-1": "fail" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 3);
  assert.match(out.stdout, /post-op session failed/);
  let [a, b] = state(r).queue;
  assert.equal(a.state, "in_progress");
  assert.equal(a.run.phase, "post-op");
  assert.ok(a.run.checkpoint);
  assert.equal(b.state, "pending", "the run stopped instead of moving on");
  assert.equal(git(r.work, "status", "--porcelain"), "");
  writeFileSync(r.planFile, JSON.stringify({ "/post-op": "clean", "/operate": "edit", "/ticket-train-report": "report" }));
  assert.equal(runner(r, "run", "night").status, 0);
  [a, b] = state(r).queue;
  assert.equal(a.state, "review");
  assert.equal(b.state, "review");
  assert.equal(git(r.work, "rev-list", "--count", `origin/main..${a.branch}`), "1");
});

test("post-op that ends without an end state is continued in the same session, then blocked", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2"), ticket("ABC-3")], plan: { "/operate": "edit", "/post-op": "silent", "Continue /post-op": "silent" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 3);
  const q = state(r).queue;
  assert.equal(q[0].state, "blocked");
  assert.match(q[0].reason, /post-op did not finish/);
  assert.equal(calls(r).filter((c) => c.prompt.startsWith("Continue /post-op ABC-1")).length, 2);
  assert.ok(calls(r).filter((c) => c.prompt.startsWith("Continue")).every((c) => c.resume));
  assert.equal(q[2].state, "pending", "two non-question blocks in a row trip the circuit breaker");
  assert.match(state(r).runs[0].outcome, /circuit breaker/);
});

test("a tree that changed after post-op is never committed", () => {
  const r = repo({ plan: { "/operate": "edit", "/post-op": "clean-then-edit" } });
  runner(r, "run", "night");
  const t = state(r).queue[0];
  assert.equal(t.state, "blocked");
  assert.match(t.reason, /not committed: the tree is not the one post-op reviewed/);
  assert.match(git(r.work, "log", "-1", "--format=%s", t.branch), /WIP checkpoint — blocked/);
});

test("a second run waits for the first: the run lock", () => {
  const r = repo({ plan: { "/operate": "edit", "/post-op": "clean" } });
  writeFileSync(join(r.work, ".claude/state/trains/night.json.run.lock"), "pid 1\n");
  const out = runner(r, "run", "night");
  assert.equal(out.status, 1);
  assert.match(out.stdout, /another run holds/);
  assert.equal(calls(r).length, 0);
});

test("a renamed file (git add -N) is kept whole in the checkpoint", () => {
  const r = repo({ plan: { "/operate": "rename" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const t = state(r).queue[0];
  assert.equal(t.state, "blocked");
  const files = git(r.work, "show", "--name-status", "--format=", t.blocked_work.commit);
  assert.match(files, /main\.js/);
  assert.match(files, /app\.js/);
  assert.equal(git(r.work, "status", "--porcelain"), "");
});

test("a docs-only ticket that post-op calls clean is committed, but only while it is still docs-only", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "docs", "/post-op ABC-1": "clean-docs", "/operate ABC-2": "edit", "/post-op ABC-2": "clean-docs" } });
  assert.equal(runner(r, "run", "night").status, 0);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "review");
  assert.match(git(r.work, "show", "--stat", "--format=", a.run.commit), /docs\/guide\.md/);
  assert.equal(b.state, "blocked");
  assert.match(b.reason, /called this docs-only, but the tree has reviewable changes/);
});

test("a session that fails on its ticket (max turns) blocks that ticket and the run goes on", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "maxturns", "/operate ABC-2": "edit", "/post-op ABC-2": "clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "blocked");
  assert.match(a.reason, /^session failed in operate/);
  assert.equal(b.state, "review");
});

test("a run skips a safety ticket, says it waits for the owner, and check reports it", () => {
  const r = repo({ tickets: [ticket("ABC-1", { safety: "who gets contacted: minors" }), ticket("ABC-2")], plan: { "/operate ABC-2": "edit", "/post-op ABC-2": "clean" } });
  const c = JSON.parse(runner(r, "check", "night").stdout);
  assert.equal(c.first, "ABC-2");
  assert.deepEqual(c.with_owner, ["ABC-1"]);
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "pending", "never started");
  assert.equal(a.run ?? null, null);
  assert.equal(b.state, "review");
  assert.match(out.stdout + out.stderr, /safety tickets wait for a session with you: ABC-1 \(who gets contacted: minors\)/);
});

test("a script that fetches origin inside a session gets the runner's fetched origin/main from a local copy", () => {
  const r = repo({ plan: { "/operate ABC-1": "fetch-origin", "/post-op ABC-1": "clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const [url, rev] = readFileSync(join(r.work, ".claude/state/ABC-1/fetched.txt"), "utf8").trim().split("\n");
  assert.match(url, /train-run-origin\.git$/, "origin is rewritten to the local copy inside the session");
  assert.equal(rev, git(r.work, "rev-parse", "origin/main"));
  assert.equal(git(r.work, "remote", "get-url", "origin"), r.origin, "outside the session origin is unchanged");
  assert.equal(state(r).queue[0].state, "review");
});

test("a kept branch that moved blocks only its ticket", () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "stop", "/operate ABC-2": "stop" } });
  runner(r, "run", "night");
  const s = state(r); const t = s.queue[0];
  t.questions[0].answer = "screen"; t.decisions.push({ id: "s1", decision: "screen", by: "owner", date: "2026-01-02" });
  t.state = "pending"; t.reason = null;
  const q2 = s.queue[1]; q2.questions[0].answer = "screen"; q2.decisions.push({ id: "s1", decision: "screen", by: "owner", date: "2026-01-02" });
  q2.state = "pending"; q2.reason = null;
  writeFileSync(join(r.work, ".claude/state/trains/night.json"), JSON.stringify(s));
  git(r.work, "checkout", "-q", t.branch);
  git(r.work, "commit", "-q", "--allow-empty", "-m", "owner's own commit");
  git(r.work, "checkout", "-q", "main");
  writeFileSync(r.planFile, JSON.stringify({ "/operate": "edit", "/post-op": "clean", "/ticket-train-report": "report" }));
  assert.equal(runner(r, "run", "night").status, 0);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "blocked");
  assert.match(a.reason, /moved since its checkpoint/);
  assert.equal(b.state, "review");
});

test("SIGTERM to the runner stops the session, keeps the work and releases the lock", async () => {
  const r = repo({ tickets: [ticket("ABC-1"), ticket("ABC-2")], plan: { "/operate ABC-1": "sleep" } });
  const { spawn } = await import("node:child_process");
  const child = spawn(process.execPath, [".claude/scripts/train-run.mjs", "run", "night"], { cwd: r.work,
    env: { ...process.env, TRAIN_RUN_CLAUDE: r.fake, FAKE_PLAN: r.planFile, FAKE_CALLS: r.calls } });
  let out = ""; child.stdout.on("data", (d) => { out += d; });
  const t0 = Date.now();
  while (!existsSync(r.calls + ".sleeping")) { assert.ok(Date.now() - t0 < 20000, "the session never started"); await new Promise((res) => setTimeout(res, 50)); }
  child.kill("SIGTERM");
  const code = await new Promise((res) => child.on("close", res));
  assert.equal(code, 3, out);
  assert.ok(Date.now() - t0 < 25000, "the runner did not wait out the session");
  assert.match(out, /stop received/);
  const [a, b] = state(r).queue;
  assert.equal(a.state, "in_progress");
  assert.ok(a.run.checkpoint, "the work is in a checkpoint");
  assert.equal(b.state, "pending", "no further ticket started");
  assert.ok(existsSync(join(r.work, ".claude/state/trains/night.json.run.lock.released")));
  assert.ok(!calls(r).some((c) => c.prompt.startsWith("/ticket-train-report")), "no report after a stop");
});

// ------------------------------------------------------------ a project's own workflow

const PROJECT = { kind: "project", post_op_clean: "READY TO SHIP", post_op_incomplete: "post-op is INCOMPLETE" };
const ownTicket = (key) => ticket(key, { contract: [], threat_model: null });

test("a project's own post-op: READY TO SHIP in its report ends the ticket in review, new files included", () => {
  const r = repo({ tickets: [ownTicket("ABC-1")], workflow: PROJECT, plan: { "/operate": "edit-new", "/post-op": "project-clean" } });
  const out = runner(r, "run", "night");
  assert.equal(out.status, 0, out.stdout + out.stderr);
  const t = state(r).queue[0];
  assert.equal(t.state, "review");
  assert.match(git(r.work, "show", "--stat", "--format=", t.run.commit), /brand-new\.js/);
  assert.equal(git(r.work, "status", "--porcelain"), "");
});

test("a project's own post-op: an INCOMPLETE report blocks the ticket, even if it also says READY TO SHIP elsewhere", () => {
  const r = repo({ tickets: [ownTicket("ABC-1")], workflow: PROJECT, plan: { "/operate": "edit", "/post-op": "project-incomplete" } });
  runner(r, "run", "night");
  const t = state(r).queue[0];
  assert.equal(t.state, "blocked");
  assert.match(t.reason, /^post-op incomplete/);
});

test("a project's own post-op with no verdict is continued in the same session, then blocked", () => {
  const r = repo({ tickets: [ownTicket("ABC-1")], workflow: PROJECT, plan: { "/operate": "edit", "/post-op": "noop", "Continue /post-op": "noop" } });
  runner(r, "run", "night");
  assert.match(state(r).queue[0].reason, /post-op did not finish/);
  assert.equal(calls(r).filter((c) => c.prompt.startsWith("Continue /post-op")).length, 2);
});

test("the kit workflow still needs a full contract; a project's own workflow needs only the triage record", () => {
  const r = repo({ tickets: [ownTicket("ABC-1")], plan: {} });
  const c = runner(r, "check", "night");
  assert.equal(c.status, 1);
  assert.match(JSON.parse(c.stdout).problems.join("\n"), /no ticket is ready/);
});

test("check refuses a run when the redesign panel isn't installed, for either workflow", () => {
  for (const r of [repo(), repo({ tickets: [ownTicket("ABC-1")], workflow: PROJECT })]) {
    spawnSync("git", ["mv", ".claude/workflows/redesign-panel.js", ".claude/workflows/redesign-panel.js.pre-agent-kit"], { cwd: r.work });
    git(r.work, "commit", "-q", "-m", "no panel");
    const out = runner(r, "check", "night");
    assert.notEqual(out.status, 0);
    assert.match(JSON.parse(out.stdout).problems.join("\n"), /redesign-panel\.js is missing/);
  }
});

test("a project's own workflow doesn't need the kit's helper; the kit workflow does", () => {
  const r = repo({ tickets: [ownTicket("ABC-1")], workflow: PROJECT });
  spawnSync("git", ["mv", ".claude/scripts/kit-tools.mjs", ".claude/scripts/kit-tools.mjs.pre-agent-kit"], { cwd: r.work });
  git(r.work, "commit", "-q", "-m", "no kit helper");
  assert.equal(runner(r, "check", "night").status, 0);
  const k = repo();
  spawnSync("git", ["mv", ".claude/scripts/kit-tools.mjs", ".claude/scripts/kit-tools.mjs.pre-agent-kit"], { cwd: k.work });
  git(k.work, "commit", "-q", "-m", "no kit helper");
  assert.match(JSON.parse(runner(k, "check", "night").stdout).problems.join("\n"), /kit-tools\.mjs is missing/);
});

test("a bare clean narrative is never committed as finished kit work", () => {
  const r = repo({ plan: { "/operate": "edit", "/post-op": "bare-clean" } });
  const result = runner(r, "run", "night");
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(state(r).queue[0].state, "blocked");
  assert.match(state(r).queue[0].reason, /completion evidence is incomplete/);
});
