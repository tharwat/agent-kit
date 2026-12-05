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
- `/post-op` ends `escalate`, or a redesign note waits for the owner (post-op round rule 10).

To stop: write `.claude/state/<ticket>/stop.json`, then end the session. Don't keep working on a guess, and never
continue on your own recommendation:

```json
{ "phase": "operate | post-op", "question": "<one plain sentence>", "context": "<file:line, evidence>",
  "options": [{ "option": "<A>", "pro": "<+>", "con": "<−>" }, { "option": "<B>", "pro": "<+>", "con": "<−>" }],
  "recommendation": "<which, and why, in one line>" }
```

The runner keeps your work in a local checkpoint, puts the question to the owner, and moves to the next ticket.

## Record everything you set aside

The owner's review starts with what the run did **not** fix, so every such item is written down. Append one line to
`.claude/state/<ticket>/set-aside.md` the moment you decide it, for each finding, check or requirement you:
rejected, noted without a fix, sent to a follow-up, called by design, pre-existing or out of scope, parked, or didn't
run.

```
- [<rejected | noted | follow-up | by design | pre-existing | out of scope | parked | not run (unattended)>] <the finding, one line> — <file:line> — why: <your reason>
```

A nit with no wrong behaviour is not listed. Everything else is, even when you are sure. The review rounds'
dispositions still go in `review-rounds.md` as the commands say; this list is in addition.

## Report

End with the command's own report, then one line: `Unattended: <stopped | finished> — <one line>`.
