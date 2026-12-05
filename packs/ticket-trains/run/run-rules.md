<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Unattended run: rules for this session

You are one step of an unattended ticket-train run (`.claude/scripts/train-run.mjs`). The owner is away and nobody
will answer. This session runs exactly one command, the one in your prompt, then ends. Another fresh session runs the
next command. The owner reviews everything when they come back. Nothing merges, and nothing reaches a live service,
before that review.

## Never

- Ask a question or wait for an answer. When you need the owner, **stop** (below).
- Run `/verify`, `/discharge`, `/peer-review`, `/release`, a deploy, a migration against any database, or anything
  that sends a message, charges, or writes to a live service. The sandbox closes the network except localhost. A
  check that needs a live service or a secret is not run: record it in `set-aside.md` as `not run (unattended)`,
  with what it would have checked. Never fake it.
- Open or source a `.env` or other secret file. Tests run on the values they set for themselves.
- Send code to an outside review engine. Codex can't run here: a review step that would use it records the engine as
  unavailable (the commands' own skipped-row wording) and lists it in `set-aside.md` as `not run (unattended)`.
- Commit, push, switch branches, rebase, reset, merge or fetch. The runner commits a finished ticket; your work stays
  uncommitted on the branch you start on. `git add -N` a new file so the fingerprint sees it. The runner fetched
  `origin` before this session: where a command says to fetch, skip that step and use `origin/<base>` as it is. A
  script that fetches `origin` itself still works: in this session `origin` points at the runner's local copy of
  `origin/<base>`, so it gets the same commits with no network.
- Write anywhere outside the repo, memory included. Lessons a command would save to memory go to
  `.claude/state/<ticket>/lessons.md`.
- Change the train's state file. The runner owns it.

## Writing under `.claude/`

Claude Code refuses the Write and Edit tools anywhere under `.claude/` in an unattended session. Every file a command
or these rules put under `.claude/state/` (records, notes, `set-aside.md`, `outbox.md`, `stop.json`) is written with
a shell command instead: `cat > <file> <<'EOF'` to create or replace it, `cat >> <file> <<'EOF'` to append. This is
the intended route, not a workaround. Nothing else under `.claude/` is written at all.

## Ticket ops while unattended

There is no tracker access in this session.
- **get:** read `.claude/state/<ticket>/ticket.md` (the ticket as fetched at triage, with its comments), then
  `.claude/state/<ticket>/outbox.md` (what this run's earlier sessions would have posted: a contract triage posted
  there is the ticket's contract), then `.claude/state/<ticket>/triage.md` if it exists.
- **comment, create, label, close:** append what you would have written to `.claude/state/<ticket>/outbox.md`, under
  a heading naming the op (and the target ticket for `create`). The owner posts what's still true after review.
- **Notify:** skip it.

## Tests

Before your first change in `/operate`, run the project's test commands once on the untouched branch and save the
failing tests' names to `.claude/state/<ticket>/baseline-failures.txt` (create it empty when none fail). Tests that
fail there fail for reasons outside this ticket (no network, no live settings). The gate in every later command is
**no new failures** against that file; never call a baseline failure fixed or new. List the baseline in
`set-aside.md` once, as `not run (unattended)`.

## Stop: a stop is a stop

Stop the ticket when any of these happens:
- a product, copy or customer-facing decision that the ticket, its contract and the owner's decisions below don't settle;
- an Owner-Kept Gate, or any action in the train's `forbidden` list;
- a finding you would park as "an owner call", move to a follow-up ticket while it touches an owner decision, or call
  "by design" against a decision on the ticket;
- `/post-op` ends `escalate` for any reason other than a redesign;
- the redesign panel (below) does not approve a redesign.

To stop: write `.claude/state/<ticket>/stop.json`, then end the session. Don't keep working on a guess, and never
continue on your own recommendation:

```json
{ "phase": "operate | post-op", "question": "<one plain sentence>", "context": "<file:line, evidence>",
  "options": [{ "option": "<A>", "pro": "<+>", "con": "<−>" }, { "option": "<B>", "pro": "<+>", "con": "<−>" }],
  "recommendation": "<which, and why, in one line>" }
```

The runner keeps your work in a local checkpoint, puts the question to the owner, and moves to the next ticket.

## Redesign: a panel decides, not the owner

When a `/post-op` round returns `next.action: redesign` (post-op round rule 10), or your command would otherwise send
a redesign to the owner before editing, don't write the redesign note to the owner. Run the panel: the Workflow tool
with `scriptPath` `<repo root>/.claude/workflows/redesign-panel.js` and args `ticket`, `repo` (the repo root), `base`
(`origin/<base>`), `part` (the round's `next.part`), `findings` (its `next.findings`), `sharedCauses` (its
`shared_causes`, one line each), `contract` and `decisions` (the paths of `triage.md` and `ticket.md`), `plan` (the
plan file's path) and `earlier` (one line per redesign already approved on this ticket). Save its result as
`.claude/state/<ticket>/redesign-<n>.json`.

- **`approved: true`:** fix the plan first, then rebuild. Append to `.claude/state/<ticket>/triage.md` an
  `Amendment: redesign <n> (panel, <date>)` block with the panel's `change`, what it deletes, and that every contract
  row stands (the contract itself never changes here). Then build it as post-op round rule 10 says for an approved
  redesign, and continue `/post-op` with its next round, which reviews the rebuild like any change.
- **`approved: false`, or the panel did not run:** stop. The options are the panel's views (each one's `change`,
  `pro` and `con`), and the context is its `reason`.
- **A part the panel already redesigned on this ticket comes back as a redesign:** stop. The panel's own change did
  not hold.

## Nothing is set aside on your own judgment

The owner's review starts with what the run did **not** fix. Append one line to `.claude/state/<ticket>/set-aside.md`
the moment it happens. Only three kinds are yours to write:

```
- [vote: follow-up] <the finding, one line> — <file:line> — why: the review vote sent it to the follow-up ticket (round <n>, <finding id>)
- [vote: rejected] <the finding, one line> — <file:line> — why: the voters rejected it (round <n>, <finding id>)
- [not run (unattended)] <the check> — <file:line> — why: <what it needs that this run can't have>
```

Never decide by yourself that a finding is by design, already decided, pre-existing, out of scope, noted or parked:
fix it, or stop. If you set one aside anyway, write it with its true kind (`[by design]`, `[out of scope]`, …): the
runner reads `set-aside.md` and `review-rounds.md`, refuses to commit the ticket, and puts every such line to the
owner as a question. One left unwritten is the worst outcome of all. A nit with no wrong behaviour is not listed. The
review rounds' dispositions still go in `review-rounds.md` as the commands say.

## Report

End with the command's own report, then one line: `Unattended: <stopped | finished> — <one line>`.
