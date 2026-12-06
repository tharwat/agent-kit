#!/usr/bin/env node
// Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
// train-run: the unattended run of a triaged ticket train. Node >= 18, no dependencies.
// Installed at .claude/scripts/train-run.mjs by the ticket-trains pack. The owner starts it in a terminal, from the repo
// root, and walks away; nothing merges, pushes or reaches a live service until the owner reviews (/ticket-train-review).
//
//   check <train>   print whether the train can run now, and why not; changes nothing
//   run   <train>   run every ready ticket, one at a time, then write the return report
//
// Per ticket: a branch from origin/<base>, then one fresh headless session per command (/operate, then /post-op),
// each in Claude Code's sandbox (writes only inside the repo, network only to localhost, no MCP servers, no secret
// files, nothing run outside the sandbox: an outside review engine such as Codex waits for the owner's review). A clean, covered post-op ends the ticket in `review`, committed on its branch (local only). A session that
// writes .claude/state/<ticket>/stop.json stops the ticket: its work is kept in a local checkpoint commit, its
// question goes to the owner, and the run moves on. At the end one more fresh session writes the return report.
//
// State goes through train-state.mjs (locked, validated). A run holds <state>.run.lock while it runs; it is released by
// rename. Nothing here deletes a file, discards a change or rewrites history beyond its own local checkpoint commits.

import { spawn, spawnSync } from "node:child_process";
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, readdirSync, realpathSync, renameSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { CHECKPOINT_KIND, readJson, summarize, triageGaps, updateFile, workflowOf } from "./train-state.mjs";

export const PHASES = Object.freeze(["operate", "post-op"]);
export const RULES_FILE = ".claude/ticket-trains/run-rules.md";
export const KIT_TOOLS = ".claude/scripts/kit-tools.mjs";
export const RECORD_CHECK = ".claude/hooks/check-record.py";
// The unattended redesign decision (run-rules.md, "Redesign"): without it every redesign would end in a stop.
export const REDESIGN_PANEL = ".claude/workflows/redesign-panel.js";
const SESSION_TIMEOUT_MS = Number(process.env.TRAIN_RUN_SESSION_TIMEOUT_MS) || 4 * 60 * 60_000;
const POST_OP_CONTINUES = 2;
// A session that fails this way failed on its ticket (too long, too many turns): that ticket is blocked and the run
// moves on. Any other failure (an API error, a usage limit, a crash) is the environment: the run stops, and the same
// command resumes it.
const TICKET_FAILURES = ["error_max_turns"];

class Stop extends Error {}
let stopRequested = false;
let currentChild = null;
let sessionGitEnv = {};

// ---------------------------------------------------------------- small helpers

const now = () => new Date().toISOString();
const today = () => now().slice(0, 10);
const statePath = (train) => `.claude/state/trains/${train}.json`;
const logDir = (train) => `.claude/state/trains/${train}-run`;
const ticketDir = (key) => `.claude/state/${key}`;

export function git(args, { allowFail = false } = {}) {
  const p = spawnSync("git", args, { encoding: "utf8" });
  if (p.status !== 0 && !allowFail) throw new Stop(`git ${args.join(" ")} failed: ${(p.stderr || p.stdout).trim().split("\n").pop()}`);
  return { ok: p.status === 0, out: (p.stdout ?? "").trim(), err: (p.stderr ?? "").trim() };
}

// A session has no network, but a project's own scripts may run `git fetch origin <base>` themselves (a coverage
// hash, say). So inside a session, origin's URL is rewritten to a local bare copy of the origin/<base> the runner just
// fetched: that fetch works offline and gets the same commits, and a push could only ever reach the local copy. The
// copy lives in the git directory, borrows its objects (alternates), and is refreshed at the start of every run.
export function localOrigin(base) {
  const common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"]).out;
  const mirror = join(common, "train-run-origin.git");
  if (!existsSync(mirror)) git(["init", "-q", "--bare", mirror]);
  writeFileSync(join(mirror, "objects", "info", "alternates"), `${join(common, "objects")}\n`);
  git(["--git-dir", mirror, "fetch", "-q", common, `+refs/remotes/origin/${base}:refs/heads/${base}`]);
  const url = git(["remote", "get-url", "origin"]).out;
  const n = Number(process.env.GIT_CONFIG_COUNT) || 0;
  return { GIT_CONFIG_COUNT: String(n + 1), [`GIT_CONFIG_KEY_${n}`]: `url.${mirror}.insteadOf`, [`GIT_CONFIG_VALUE_${n}`]: url };
}

export function slug(title) {
  return String(title).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40).replace(/-+$/, "") || "work";
}

export function branchName(prefix, key, title) {
  // BRANCH_PREFIX `none` means no prefix (as kit_facts reads it).
  const p = prefix === "none" ? "" : prefix;
  return `${p}${key.toLowerCase().replace(/^#/, "")}-${slug(title)}`;
}

function dirtyPaths() {
  // -z keeps unusual file names intact; a rename lists two paths, both of which are staged.
  const raw = spawnSync("git", ["status", "--porcelain", "-z", "--untracked-files=all"], { encoding: "utf8" }).stdout ?? "";
  const paths = [];
  const parts = raw.split("\0").filter(Boolean);
  for (let i = 0; i < parts.length; i++) {
    const entry = parts[i];
    paths.push(entry.slice(3));
    // A rename or copy carries its source as the next entry, in either status column (a `git add -N` file shows its
    // rename in the second one).
    if ("RC".includes(entry[0]) || "RC".includes(entry[1])) paths.push(parts[++i]);
  }
  return paths;
}

function update(train, target, patch) {
  const path = statePath(train);
  const { revision } = readJson(path);
  return updateFile(path, { target, expectedRevision: revision, patch });
}

const ticketOf = (train, key) => readJson(statePath(train)).queue.find((t) => t.key === key);

// The next ticket the run takes: an interrupted one first, then the first ready `pending` one in queue order.
// Only a ticket whose safety is "none" runs unattended. A ticket that touches who gets contacted, minors, crisis,
// money, PII or access waits for a session with the owner: a trial run showed an unattended run can treat a serious
// safety defect as "already decided" and leave it off the set-aside list, so a review on return would not meet it.
export function runsUnattended(t) { return t.safety === "none"; }

export function withOwner(state) {
  return state.queue.filter((t) => ["pending", "in_progress"].includes(t.state) && !runsUnattended(t));
}

export function nextTicket(state) {
  const interrupted = state.queue.find((t) => t.state === "in_progress" && runsUnattended(t));
  if (interrupted) return interrupted;
  return state.queue.find((t) => t.state === "pending" && runsUnattended(t) && !triageGaps(t, state.rules).length
    && !t.questions.some((q) => q.blocking && q.answer == null)) ?? null;
}

function ownerList(state) {
  return withOwner(state).map((t) => `${t.key} (${t.safety ?? "safety not recorded"})`).join(", ");
}

// ---------------------------------------------------------------- readiness (check and run share it)

export function problems(train, { claude = process.env.TRAIN_RUN_CLAUDE || "claude" } = {}) {
  const out = [];
  const top = git(["rev-parse", "--show-toplevel"], { allowFail: true });
  if (!top.ok) return ["not inside a git repository"];
  if (realpathSync(top.out) !== realpathSync(process.cwd())) out.push(`run from the repo root (${top.out}), not a subfolder`);
  const path = statePath(train);
  if (!existsSync(path)) return [...out, `no train file ${path}`];
  let state;
  try { state = readJson(path); summarize(state); } catch (e) { return [...out, `the train file is invalid: ${e.message}`]; }
  if (state.triage_required && state.triaged == null) out.push(`train ${train} isn't triaged: run /ticket-train-triage ${train} first`);
  if (state.halt != null) out.push(`train ${train} is halted: ${state.halt}`);
  if (!text(state.rules.branch_prefix)) out.push(`rules.branch_prefix is missing (a train made before kit 1.14.0): add it with node .claude/scripts/train-state.mjs update ${path} train <revision> '{"rules": {...the current rules, "branch_prefix": "<BRANCH_PREFIX>"}}'`);
  if (!nextTicket(state)) {
    const owner = withOwner(state).length ? `; safety tickets wait for a session with you: ${ownerList(state)}` : "";
    out.push(`no ticket is ready to run (none pending with safety "none", without gaps or open blocking questions)${owner}`);
  }
  for (const t of state.queue) if (t.state === "in_progress" && t.run == null) out.push(`${t.key} is in_progress from the in-session run of kit 1.13 or older: check its branch, then block it and re-triage it (node .claude/scripts/train-state.mjs update ${path} ${t.key} <revision> '{"state": "blocked", "reason": "left by the old run"}')`);
  if (git(["check-ignore", "-q", path], { allowFail: true }).ok === false) out.push(".claude/state/ is not gitignored: the run's own records would dirty the tree");
  const dirty = dirtyPaths();
  if (dirty.length) out.push(`the working tree is not clean (commit or stash first): ${dirty.slice(0, 5).join(", ")}${dirty.length > 5 ? ", …" : ""}`);
  if (!existsSync(RULES_FILE)) out.push(`${RULES_FILE} is missing: reinstall the ticket-trains pack`);
  if (!existsSync(REDESIGN_PANEL)) out.push(`${REDESIGN_PANEL} is missing: reinstall the kit core`);
  // Only the kit's own /post-op record is checked with kit-tools; a project's own workflow never uses it.
  if (workflowOf(state.rules).kind === "kit") {
    for (const file of [KIT_TOOLS, RECORD_CHECK]) if (!existsSync(file)) out.push(`${file} is missing: reinstall the kit core`);
  }
  if (existsSync(`${path}.run.lock`)) out.push(`another run holds ${path}.run.lock (if none is running, rename the lock to ${path}.run.lock.stale-<date>)`);
  const v = spawnSync(claude, ["--version"], { encoding: "utf8" });
  if (v.status !== 0) out.push(`the claude CLI did not answer (${claude} --version)`);
  return out;
}

function text(v) { return typeof v === "string" && v.trim().length > 0; }

// Stopping: Ctrl-C reaches the session and the runner together; a SIGTERM sent to the runner alone is passed on to
// the session. Either way the runner keeps the current work in a checkpoint, records the run and releases its lock.
function onSignal(log) {
  stopRequested = true;
  log(`${now()} stop received: keeping the current work and stopping`);
  if (currentChild && currentChild.exitCode == null) currentChild.kill("SIGINT");
}

// ---------------------------------------------------------------- one headless session

// Sandbox and permissions for every session. Writes stay inside the repo, the network is closed except localhost,
// secret files can't be read, git history moves only through this runner, and nothing runs outside the sandbox. An
// outside review engine (Codex) therefore reports unavailable here; the owner's review can run /peer-review.
export function sessionSettings() {
  return {
    sandbox: {
      enabled: true, autoAllowBashIfSandboxed: true, allowUnsandboxedCommands: false,
      network: { allowedDomains: ["localhost", "127.0.0.1"], allowLocalBinding: true },
    },
    permissions: {
      // "Bash" is allowed outright: every command still runs inside the sandbox above (allowUnsandboxedCommands is
      // false), and the deny list still wins. Without it, dontAsk refuses any command Claude Code won't approve on its
      // own, such as a heredoc whose text holds a brace, so a session could not write its stop.json or the report.
      allow: ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "Agent", "Task", "TodoWrite", "Skill", "Workflow"],
      deny: ["WebFetch", "WebSearch", "Read(**/.env)", "Read(**/.env.*)", "Read(**/*.pem)", "Read(**/*.key)",
        "Bash(git push *)", "Bash(git commit *)", "Bash(git checkout *)", "Bash(git switch *)", "Bash(git rebase *)",
        "Bash(git merge *)", "Bash(git reset *)", "Bash(git pull *)", "Bash(git fetch *)", "Bash(gh *)"],
    },
  };
}

export function ticketContext(train, t) {
  const decisions = t.decisions.map((d) => `- ${d.id} (${d.by}, ${d.date}): ${d.decision}`).join("\n") || "- none";
  const questions = t.questions.filter((q) => q.answer != null).map((q) => `- ${q.id}: ${q.question} → ${q.answer}`).join("\n") || "- none";
  return [
    `## This ticket (train ${train}; from .claude/state/trains/${train}.json, read-only for you)`,
    `- Ticket: ${t.key} — ${t.title}`,
    `- Safety: ${t.safety ?? "not recorded"}`,
    `- Constraints: ${t.constraints}`,
    `- Notes: ${t.notes}`,
    `- Verify plan (not run while unattended; for the owner's review): ${t.verify_how}`,
    `- Regression test: ${t.regression_test}`,
    "Owner decisions (facts; never re-open them):",
    decisions,
    "Answered questions:",
    questions,
  ].join("\n");
}

function parseResult(file) {
  let result = null, sessionId = null;
  for (const line of readFileSync(file, "utf8").split("\n")) {
    if (!line.trim()) continue;
    let o;
    try { o = JSON.parse(line); } catch { continue; }
    if (o.session_id) sessionId = o.session_id;
    if (o.type === "result") result = o;
  }
  const u = result?.usage ?? {};
  return {
    sessionId, subtype: result?.subtype ?? null, isError: result == null || result.is_error === true || result.subtype !== "success",
    message: result?.result ?? result?.subtype ?? "no result from the session",
    usage: { input: u.input_tokens ?? 0, output: u.output_tokens ?? 0, cache_read: u.cache_read_input_tokens ?? 0,
      cache_write: u.cache_creation_input_tokens ?? 0, cost_usd: result?.total_cost_usd ?? null },
  };
}

// Runs one headless session and resolves with its record and how it ended: `ok`, `ticket` (failed on its ticket),
// `environment` (failed for another reason) or `interrupted` (the owner stopped the run).
export async function runSession({ train, key, phase, prompt, system, resume, claude = process.env.TRAIN_RUN_CLAUDE || "claude" }) {
  mkdirSync(logDir(train), { recursive: true });
  const n = readdirSync(logDir(train)).filter((f) => f.startsWith(`${key}-${phase}-`)).length + 1;
  const log = join(logDir(train), `${key}-${phase}-${n}.jsonl`);
  const args = ["-p", prompt, "--permission-mode", "dontAsk", "--settings", JSON.stringify(sessionSettings()),
    "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
    "--append-system-prompt", system, "--output-format", "stream-json", "--verbose"];
  if (resume) args.push("--resume", resume);
  const started = now();
  const fd = openSync(log, "w");
  let timedOut = false, code, signal;
  try {
    ({ code, signal } = await new Promise((resolve) => {
      const child = spawn(claude, args, { stdio: ["ignore", fd, fd], env: { ...process.env, ...sessionGitEnv } });
      currentChild = child;
      const timer = setTimeout(() => { timedOut = true; child.kill("SIGTERM"); }, SESSION_TIMEOUT_MS);
      child.on("error", () => { clearTimeout(timer); resolve({ code: 127, signal: null }); });
      child.on("close", (c, sig) => { clearTimeout(timer); resolve({ code: c, signal: sig }); });
    }));
  } finally { currentChild = null; closeSync(fd); }
  const r = parseResult(log);
  const failed = code !== 0 || signal != null || r.isError;
  const kind = stopRequested ? "interrupted"
    : timedOut ? "ticket"
    : !failed ? "ok"
    : TICKET_FAILURES.includes(r.subtype) ? "ticket"
    : signal != null ? "interrupted" : "environment";
  const message = timedOut ? `the session ran past ${Math.round(SESSION_TIMEOUT_MS / 60_000)} minutes` : kind === "interrupted" ? "the session was interrupted" : r.message;
  return {
    record: { phase, started, ended: now(), session_id: r.sessionId, log, outcome: kind === "ok" ? "finished" : `${kind}: ${String(message).slice(0, 120)}`, usage: r.usage },
    kind, message, sessionId: r.sessionId,
  };
}

// ---------------------------------------------------------------- checkpoints and stops

// Keeps every change of the ticket in one local commit on its branch. Never pushed, reviewed or merged.
function checkpoint(key, label) {
  const paths = dirtyPaths();
  const diffCheck = git(["diff", "--check", "HEAD"], { allowFail: true }).ok ? "clean" : "failed";
  if (!paths.length) return { commit: git(["rev-parse", "HEAD"]).out, made: false, diffCheck };
  git(["add", "--", ...paths]);
  git(["commit", "-q", "--no-verify", "-m", `${key}: ${label}`]);
  return { commit: git(["rev-parse", "HEAD"]).out, made: true, diffCheck };
}

export function readStop(key) {
  const file = join(ticketDir(key), "stop.json");
  if (!existsSync(file)) return null;
  try {
    const s = JSON.parse(readFileSync(file, "utf8"));
    const options = Array.isArray(s.options) ? s.options.filter((o) => text(o?.option)) : [];
    if (!text(s.question) || options.length < 2 || !text(s.recommendation)) throw new Error("incomplete");
    return { question: s.question.trim(), context: text(s.context) ? s.context.trim() : "see the ticket's notes",
      options: options.map((o) => `${o.option.trim()} (+ ${o.pro ?? "?"}; − ${o.con ?? "?"})`), recommendation: s.recommendation.trim() };
  } catch {
    return { question: `The run stopped this ticket but its question file (${file}) could not be read. How should it continue?`,
      context: `${ticketDir(key)}/`, options: ["continue from the kept work, after reading the run's notes (+ keeps the work; − you read the notes first)", "drop the ticket (+ no more spend; − the work waits on its branch)"],
      recommendation: "read the notes in the ticket's state folder, then continue or drop" };
  }
}

// A stop file is renamed once it has been turned into a question, so a resumed session starts without one.
function retireStop(key) {
  const file = join(ticketDir(key), "stop.json");
  if (existsSync(file)) renameSync(file, join(ticketDir(key), `stop-${Date.now()}.json`));
}

function block(train, t, { reason, question }) {
  const cp = checkpoint(t.key, `${CHECKPOINT_KIND} (${reason})`);
  const fresh = ticketOf(train, t.key);
  const patch = {
    state: "blocked", reason,
    blocked_work: { branch: fresh.branch, commit: cp.commit, reason, checkpoint_kind: CHECKPOINT_KIND, diff_check: cp.diffCheck,
      checkpointed: cp.made, resumed_at: null },
    run: { ...fresh.run, checkpoint: null },
  };
  if (question) patch.questions = [...fresh.questions, question];
  update(train, t.key, patch);
}

function stopQuestion(t, stop) {
  const n = t.questions.filter((q) => /^s[0-9]+$/.test(q.id)).length + 1;
  return { id: `s${n}`, asked: today(), question: stop.question, context: stop.context, options: stop.options,
    recommendation: stop.recommendation, blocking: true, default: null, answer: null };
}

// ---------------------------------------------------------------- one ticket

// The kept branch has commits the run didn't make: the ticket waits for the owner, and the run goes on.
function moved(train, t, branch) {
  update(train, t.key, { state: "blocked", reason: `branch ${branch} moved since its checkpoint: check it, then re-triage` });
  return "skipped";
}

function prepareBranch(train, t, base) {
  if (t.state === "in_progress" && t.run?.checkpoint) {
    // An interrupted run: back to its branch, and its checkpoint back into uncommitted work.
    git(["checkout", "-q", t.branch]);
    if (git(["rev-parse", "HEAD"]).out !== t.run.checkpoint) return moved(train, t, t.branch);
    git(["reset", "-q", "--soft", "HEAD~1"]);
    update(train, t.key, { run: { ...t.run, checkpoint: null } });
    return;
  }
  if (t.state === "in_progress") { git(["checkout", "-q", t.branch]); return; }
  if (t.blocked_work) {
    // Back from the owner's answer: the kept work continues where it stopped.
    const w = t.blocked_work;
    git(["checkout", "-q", w.branch]);
    if (git(["rev-parse", "HEAD"]).out !== w.commit) return moved(train, t, w.branch);
    if (w.checkpointed) git(["reset", "-q", "--soft", "HEAD~1"]);
    update(train, t.key, { state: "in_progress", reason: null, blocked_work: { ...w, resumed_at: now() },
      run: { ...(t.run ?? { sessions: [] }), phase: t.run?.phase ?? "operate", checkpoint: null } });
    return;
  }
  const branch = branchName(readJson(statePath(train)).rules.branch_prefix, t.key, t.title);
  if (git(["rev-parse", "--verify", "--quiet", `refs/heads/${branch}`], { allowFail: true }).ok) {
    update(train, t.key, { state: "blocked", reason: `branch ${branch} already exists; rename it, then re-triage` });
    return "skipped";
  }
  git(["checkout", "-q", "-b", branch, `origin/${base}`]);
  update(train, t.key, { state: "in_progress", branch, run: { phase: "operate", commit: null, checkpoint: null, sessions: t.run?.sessions ?? [] } });
}

function postOpRecord(key) {
  const file = join(ticketDir(key), "post-op.md");
  if (!existsSync(file)) return { mtime: 0 };
  const body = readFileSync(file, "utf8");
  const last = (label) => [...body.matchAll(new RegExp(`^${label}:\\s*(.+)$`, "gm"))].pop()?.[1]?.trim() ?? null;
  return { mtime: statSync(file).mtimeMs, result: last("Result"), fingerprint: last("Fingerprint") };
}

function commitTicket(train, t, base, fingerprint) {
  const record = spawnSync("python3", [RECORD_CHECK, "--kind", "post-op", "--ticket", t.key], { encoding: "utf8" });
  if (record.status !== 0) return { error: `post-op completion evidence is incomplete: ${(record.stdout || record.stderr || "record checker unavailable").trim()}` };
  const changed = dirtyPaths();
  if (!changed.length) return { error: "post-op ended clean but the ticket changed nothing" };
  const tool = (args) => spawnSync("node", [KIT_TOOLS, ...args, "--base", `origin/${base}`], { encoding: "utf8" });
  const last = (p) => (p.stderr || p.stdout).trim().split("\n").pop();
  if (/^none\b/.test(fingerprint ?? "")) {
    // post-op found nothing reviewable (docs only). Commit only if that is still true of the tree.
    const fp = tool(["fingerprint"]);
    if (fp.status === 0 || !/empty diff/.test(last(fp))) return { error: `post-op called this docs-only, but the tree has reviewable changes (${fp.status === 0 ? "fingerprint " + fp.stdout.trim() : last(fp)})` };
    git(["add", "--", ...changed]);
  } else {
    if (!/^[0-9a-f]{64}$/.test(fingerprint ?? "")) return { error: `post-op's record has no usable fingerprint (${fingerprint ?? "none"})` };
    const cov = tool(["covered", "--hash", fingerprint]);
    if (cov.status !== 0) return { error: `the tree is not the one post-op reviewed (${last(cov)})` };
    git(["add", "-u"]);
  }
  return finishCommit(train, t);
}

function finishCommit(train, t) {
  const msg = `${t.key}: ${t.title}\n\nUnattended run of train ${train}. /post-op ended clean on this tree.\nNot yet reviewed by the owner: /ticket-train-review ${train} ${t.key}`;
  const c = git(["commit", "-q", "-m", msg], { allowFail: true });
  if (!c.ok) throw new Stop(`${t.key}: the commit failed (${c.err.split("\n").pop()}); the work is uncommitted on ${t.branch}`);
  return { commit: git(["rev-parse", "HEAD"]).out };
}

// A project's own post-op checks its own coverage before it reports clean, and nothing runs between its session and
// this commit. Every change goes in, new files included.
function commitProject(train, t) {
  const changed = dirtyPaths();
  if (!changed.length) return { error: "post-op reported clean but the ticket changed nothing" };
  git(["add", "--", ...changed]);
  return finishCommit(train, t);
}

// Returns "review", "question" or "failed" (a block that isn't a question). Throws Stop to end the whole run.
// /post-op's verdict: `clean`, `escalate` (kit), `incomplete` (a project's own post-op said so), or null (no verdict).
// The kit's post-op writes .claude/state/<ticket>/post-op.md; a project's own post-op is read from its final report.
export function postOpVerdict(workflow, key, { before, report }) {
  if (workflow.kind === "project") {
    const text = String(report ?? "");
    if (new RegExp(workflow.post_op_incomplete).test(text)) return { state: "incomplete" };
    if (new RegExp(workflow.post_op_clean).test(text)) return { state: "clean" };
    return { state: null };
  }
  const rec = postOpRecord(key);
  if (!(rec.mtime > before) || !rec.result) return { state: null };
  return { state: /^escalate/.test(rec.result) ? "escalate" : /^clean/.test(rec.result) ? "clean" : null, fingerprint: rec.fingerprint };
}

// What a session may set aside by itself: what the review vote decided, or a check this run can't make. Every other
// kind ("by design", "out of scope", "already decided", "pre-existing", "parked", …) is the session overruling the
// ticket, its contract or the vote, and a written rule alone didn't stop that. So the runner checks the records, not
// the session: such a finding turns the ticket into a question for the owner, never into a commit.
const SET_ASIDE_ALLOWED = /^- \[(vote: rejected|not run \(unattended\))\]/i;
// In review-rounds.md "pre-existing" also names where a defect came from (the `Origins:` line), and the vote still
// decides those, so it is not read there; in set-aside.md every kind but the three above is the session's own call.
const OWN_CALL = /\b(by design|already decided|needs[- ]owner|owner call|out of scope|parked)\b/i;
export function ownCalls(t) {
  const read = (f) => { const p = join(ticketDir(t.key), f); return existsSync(p) ? readFileSync(p, "utf8").split("\n") : []; };
  const calls = [
    ...read("set-aside.md").filter((l) => /^- \[/.test(l) && !SET_ASIDE_ALLOWED.test(l)).map((l) => `set-aside.md: ${l.slice(2).trim()}`),
    ...read("review-rounds.md").filter((l) => OWN_CALL.test(l)).map((l) => `review-rounds.md: ${l.trim()}`),
  ];
  // Once the owner has answered a question about a finding, it is decided: it doesn't stop the ticket again.
  const asked = new Set(t.questions.filter((q) => q.answer != null).flatMap((q) => q.calls ?? []));
  return [...new Set(calls)].filter((c) => !asked.has(c));
}

function ownCallsQuestion(t, calls) {
  const shown = calls.slice(0, 12).join(" | ") + (calls.length > 12 ? ` | … ${calls.length - 12} more in .claude/state/${t.key}/` : "");
  return { ...stopQuestion(t, {
    question: `The run set aside ${calls.length} finding(s) on its own judgment instead of fixing them or stopping. Each one is yours to decide.`,
    context: shown,
    options: ["fix them in this ticket: say what each should do (+ nothing left over; − another run on this ticket)",
      "accept them as written (+ ready for review sooner; − the run's judgment stands in for yours)"],
    recommendation: "read each against the ticket's decisions, then answer per finding" }), calls };
}

async function runTicket(train, start, base, rulesText) {
  if (prepareBranch(train, start, base) === "skipped") return "failed";
  const workflow = workflowOf(readJson(statePath(train)).rules);
  let t = ticketOf(train, start.key);
  let phase = t.run.phase;
  while (phase !== "finished") {
    const system = `${rulesText}\n\n${ticketContext(train, t)}`;
    const before = phase === "post-op" ? postOpRecord(t.key).mtime : 0;
    let s = await runSession({ train, key: t.key, phase, prompt: `/${phase} ${t.key}`, system });
    let sessions = [...t.run.sessions, s.record];
    update(train, t.key, { run: { ...t.run, sessions } });
    // post-op may end its session before an end state; the same session continues, at most twice.
    for (let i = 0; phase === "post-op" && s.kind === "ok" && !existsSync(join(ticketDir(t.key), "stop.json"))
      && !postOpVerdict(workflow, t.key, { before, report: s.message }).state && i < POST_OP_CONTINUES; i++) {
      s = await runSession({ train, key: t.key, phase, prompt: `Continue /post-op ${t.key} to its end state (clean or escalate), under the same rules.`, system, resume: s.sessionId });
      sessions = [...sessions, s.record];
      update(train, t.key, { run: { ...ticketOf(train, t.key).run, sessions } });
    }
    t = ticketOf(train, t.key);
    if (s.kind === "interrupted" || s.kind === "environment" || stopRequested) {
      const cp = checkpoint(t.key, `WIP checkpoint — interrupted (${phase})`);
      update(train, t.key, { run: { ...t.run, checkpoint: cp.made ? cp.commit : null }, result: `interrupted in ${phase}: ${String(s.message).slice(0, 200)}` });
      throw new Stop(`${t.key}: the ${phase} session ${s.kind === "environment" ? "failed" : "was interrupted"} (${String(s.message).slice(0, 200)}). Run the same command again to resume this ticket.`);
    }
    if (s.kind === "ticket") {
      block(train, t, { reason: `session failed in ${phase}: ${String(s.message).slice(0, 160)}` });
      return "failed";
    }
    const stop = readStop(t.key);
    if (stop) {
      const q = stopQuestion(t, stop);
      retireStop(t.key);
      block(train, t, { reason: `question ${q.id}: ${stop.question.slice(0, 120)}`, question: q });
      return "question";
    }
    if (phase === "operate") {
      update(train, t.key, { run: { ...t.run, phase: "post-op" } });
      t = ticketOf(train, t.key); phase = "post-op"; continue;
    }
    const verdict = postOpVerdict(workflow, t.key, { before, report: s.message });
    if (!verdict.state) {
      block(train, t, { reason: "post-op did not finish: no end state after its sessions" });
      return "failed";
    }
    if (verdict.state === "incomplete") {
      block(train, t, { reason: "post-op incomplete: its report lists unresolved items (see the post-op session log)" });
      return "failed";
    }
    if (verdict.state === "escalate") {
      const q = stopQuestion(t, { question: `/post-op ended escalate on ${t.key} without a stop file. Its escalation is in .claude/state/${t.key}/review-rounds.md. How should it continue?`,
        context: `.claude/state/${t.key}/review-rounds.md`, options: ["apply the escalation's recommendation as written (+ keeps the work moving; − read it first)", "drop the ticket (+ no more spend; − the work waits on its branch)"],
        recommendation: "read the escalation, then answer it in your own words" });
      block(train, t, { reason: `question ${q.id}: post-op escalated`, question: q });
      return "question";
    }
    const calls = ownCalls(t);
    if (calls.length) {
      const q = ownCallsQuestion(t, calls);
      block(train, t, { reason: `question ${q.id}: ${calls.length} finding(s) set aside on the run's own judgment`, question: q });
      return "question";
    }
    const done = workflow.kind === "project" ? commitProject(train, t) : commitTicket(train, t, base, verdict.fingerprint);
    if (done.error) { block(train, t, { reason: `not committed: ${done.error}` }); return "failed"; }
    update(train, t.key, { state: "review", result: `ready for review on ${t.branch}`, run: { ...t.run, phase: "finished", commit: done.commit } });
    phase = "finished";
  }
  return "review";
}

// ---------------------------------------------------------------- the run

function takeLock(path) {
  const lock = `${path}.run.lock`;
  let fd;
  try { fd = openSync(lock, "wx"); } catch { throw new Stop(`another run holds ${lock}`); }
  writeFileSync(fd, `pid ${process.pid} at ${now()}\n`);
  closeSync(fd);
  return () => { try { renameSync(lock, `${lock}.released`); } catch { process.stderr.write(`train-run: could not release ${lock}; rename it by hand\n`); } };
}

export async function run(train, log = (m) => process.stdout.write(`${m}\n`)) {
  const issues = problems(train);
  if (issues.length) { log(`Train ${train} can't run:\n- ${issues.join("\n- ")}`); return 1; }
  const path = statePath(train);
  const release = takeLock(path);
  const signal = () => onSignal(log);
  process.on("SIGINT", signal); process.on("SIGTERM", signal);
  const startBranch = git(["rev-parse", "--abbrev-ref", "HEAD"]).out;
  const startCommit = git(["rev-parse", "HEAD"]).out;
  let outcome = "finished";
  const tally = { review: 0, question: 0, failed: 0 };
  let runIndex;
  try {
    const state = readJson(path);
    const base = state.rules.base_branch;
    runIndex = (state.runs ?? []).length;
    update(train, "train", { runs: [...(state.runs ?? []), { started: now(), ended: null, outcome: null }] });
    git(["fetch", "-q", "origin", base]);
    sessionGitEnv = localOrigin(base);
    const rules = readFileSync(RULES_FILE, "utf8");
    let failedInRow = 0;
    for (let t = nextTicket(readJson(path)); t && !stopRequested; t = nextTicket(readJson(path))) {
      log(`${now()} ${t.key}: ${t.state === "in_progress" ? "resuming" : "starting"} — ${t.title}`);
      const r = await runTicket(train, t, base, rules);
      tally[r]++;
      log(`${now()} ${t.key}: ${r === "review" ? "ready for your review" : r === "question" ? "stopped with a question for you" : `blocked — ${ticketOf(train, t.key).reason}`}`);
      if (dirtyPaths().length) throw new Stop(`the tree is not clean after ${t.key}; stopping so nothing mixes into the next ticket`);
      failedInRow = r === "failed" ? failedInRow + 1 : 0;
      if (failedInRow >= 2) { outcome = "circuit breaker: two tickets in a row blocked for a reason that isn't a question"; break; }
    }
  } catch (e) {
    outcome = e instanceof Stop ? e.message : `internal error: ${e.message}`;
    log(`${now()} run stopped: ${outcome}`);
  } finally {
    if (stopRequested && outcome === "finished") outcome = "stopped by the owner (Ctrl-C)";
    try {
      if (!dirtyPaths().length) git(["checkout", "-q", startBranch === "HEAD" ? startCommit : startBranch], { allowFail: true });
      const s = readJson(path);
      if (runIndex != null) update(train, "train", { runs: s.runs.map((r, i) => (i === runIndex ? { ...r, ended: now(), outcome, ...tally } : r)) });
    } finally { release(); }
  }
  if (stopRequested) { log(`Run of ${train} stopped by you: ${outcome}. Run the same command to resume; /ticket-train-report ${train} reports what is done so far.`); return 3; }
  log(`${now()} writing the return report`);
  const rep = await runSession({ train, key: "train", phase: "report", prompt: `/ticket-train-report ${train}`, system: readFileSync(RULES_FILE, "utf8") });
  log(`Run of ${train} ended: ${outcome}. Ready for review ${tally.review} · stopped with a question ${tally.question} · blocked ${tally.failed}.`);
  log(rep.kind !== "ok" ? `The report session failed (${rep.message}); run /ticket-train-report ${train} when you're back.` : `Return report: .claude/state/trains/${train}-report.md`);
  const owner = withOwner(readJson(path));
  if (owner.length) log(`Not run, safety tickets wait for a session with you: ${ownerList(readJson(path))}`);
  log(`Next: /ticket-train-review ${train}`);
  return outcome === "finished" ? 0 : 3;
}

// ---------------------------------------------------------------- CLI

export async function main(argv) {
  const [command, train, ...rest] = argv;
  if (!["check", "run"].includes(command) || !/^[a-z0-9]+(-[a-z0-9]+)*$/.test(train ?? "") || rest.length) {
    process.stderr.write("usage: train-run.mjs check <train> | run <train>   (from the repo root)\n");
    return 2;
  }
  if (command === "check") {
    let issues;
    try { issues = problems(train); } catch (e) { issues = [e.message]; }
    let next = null, owner = [];
    try { const st = readJson(statePath(train)); owner = withOwner(st).map((t) => t.key); if (!issues.length) next = nextTicket(st); } catch { /* reported in problems */ }
    process.stdout.write(`${JSON.stringify({ train, ready: issues.length === 0, problems: issues, first: next?.key ?? null, with_owner: owner,
      start: `node .claude/scripts/train-run.mjs run ${train}` })}\n`);
    return issues.length ? 1 : 0;
  }
  return await run(train);
}

const invoked = process.argv[1] && (() => { try { return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url)); } catch { return false; } })();
if (invoked) main(process.argv.slice(2)).then((code) => { process.exitCode = code; });
