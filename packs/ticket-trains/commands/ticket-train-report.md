---
description: Write the return report for a ticket train's unattended run, leading with everything the run set aside. Changes no code.
argument-hint: "<train>"
---
<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->

Values written `<LIKE_THIS>` come from the Project facts block in `CLAUDE.md`.

# Ticket train: report

Invoked as `/ticket-train-report <train>`. The runner runs it in a fresh session at the end of every run. The owner
can run it at any time.

**Its only write is `.claude/state/trains/<train>-report.md`.** No code, git, ticket or state change. If a report
file already exists, rename it to `<train>-report.<YYYY-MM-DD-HHMM>.md` first.

## Read

- `node .claude/scripts/train-state.mjs summary .claude/state/trains/<train>.json`, and the same with each ticket key.
- For each ticket the run touched (`review`, `blocked`, `in_progress`), from `.claude/state/<ticket>/`:
  `set-aside.md`, `review-rounds.md`, `post-op.md`, `triage.md`, `outbox.md`, any `stop-*.json` and any
  `redesign-*.json` (the redesign panel's results).
- Its branch: `git log --oneline origin/<MAIN_BRANCH>..<branch>` and
  `git diff --stat origin/<MAIN_BRANCH>...<branch>`.

## Find what was set aside

`set-aside.md` is the run's own list. It may be incomplete, so check it against the records. Add every item it misses:
- each finding in `review-rounds.md` that wasn't fixed here: dispositions `noted`, `follow-up`, `own ticket`,
  `open class`, `rejected`, `already decided`, `needs owner`, `repeat`. Skip `nit`;
- every "by design", "pre-existing", "out of scope", "parked" or "follow-up" in the records;
- every check that didn't run (`not run`, `⏭️ Skipped`, `UNAVAILABLE`);
- every contract row with no Proved by cell filled in `triage.md`.

Mark each added item `(not in set-aside.md)`. Copy the run's reason as it was written; never soften or judge it.

## Write

```
# Return report: <train> — <date>
Run <n>: <started> → <ended> · <outcome>
Ready for review <n> · stopped with a question <n> · blocked <n> · not started <n>

## 1. What the run set aside (start here)
### <ticket> — <title>   [SAFETY: <reason> — full review]   (when its safety isn't "none")
- [<kind>] <finding> — <file:line> — run's reason: <as written>
(none: say "nothing set aside")

## 2. Stopped: your questions
### <ticket> — <title>
<question> · context <file:line>
A) <option> (+ <pro>; − <con>)   B) …   Run's recommendation: <…>
Answer with /ticket-train-triage <train>. The work waits in checkpoint <commit> on <branch>.

## 3. Ready for review
### <ticket> — <title>   [SAFETY …]
Branch <branch> · commit <short> · <files> files, +<a> −<d>
Tests: <counts from the last run in the records>   Review rounds: <n>, ended <clean>
Contract: <proved>/<total> rows proved   Not verified live: <verify_how>
Redesigned by the panel: <n> — <choice>: <change> (redesign-<n>.json; amendment in triage.md) | none
Would have posted: <outbox.md headings, or none>
Review: /ticket-train-review <train> <ticket>

## 4. Blocked, interrupted, not started
<ticket> — <reason> · checkpoint <commit> on <branch> | <why it didn't start>
<ticket> — safety: <why> · not run unattended; work it with the owner: /operate <ticket>

## Cost
<ticket>: <sessions> sessions · <input+output> tokens · $<cost>   (each ticket's `run.sessions` in the state file)

Owner action: <the first thing to do: review <safety ticket> first | answer <n> questions | none>
```

Plain language. Every set-aside item and question stays in, however small. Order tickets in section 3 with safety
tickets first, then by the number of set-aside items, most first.

Finish by printing section 1 and the owner action to the session.
