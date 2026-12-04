---
description: The owner's review of a ticket the unattended run finished. Set-aside items first, then fixes if asked, then /discharge to merge. Records the owner's minutes.
argument-hint: "<train> [<ticket>]"
---
<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->

Values written `<LIKE_THIS>` come from the Project facts block in `CLAUDE.md`.

# Ticket train: review

Invoked as `/ticket-train-review <train> [<ticket>]`. The last step of **create → triage → run → review**, attended.
This is where a ticket from an unattended run merges. The run itself never merges.

State changes go through the helper. Read the revision just before each update:

```bash
node .claude/scripts/train-state.mjs summary .claude/state/trains/<train>.json [<ticket>]
node .claude/scripts/train-state.mjs update .claude/state/trains/<train>.json <ticket> <revision> '<json patch>'
```

Times are UTC from `date -u +%FT%TZ`. If Node is unavailable, say so and stop.

## With no ticket: the review queue

List the `review` tickets: safety tickets first, then by number of set-aside items, most first. Give each its
set-aside count and its branch. Then list the tickets stopped on a question, with the question, and point those at
`/ticket-train-triage <train>`. If `.claude/state/trains/<train>-report.md` is missing or older than the last run,
run `/ticket-train-report <train>` first. End with `Owner action: review <first ticket>: /ticket-train-review <train> <ticket>`.

## With a ticket

1. **Start the clock.** The ticket must be `review`. If its `review` is null, update
   `{"review": {"started": "<now>", "ended": null, "outcome": null}}`. It is recorded once, so a second sitting keeps
   the first start.
2. **Check out its branch.** The tree must be clean. Then `git checkout <branch>` and confirm `HEAD` is `run.commit`
   or a later commit of this review.
3. **Set-aside items first.** Show every item for this ticket from section 1 of the return report, and from
   `.claude/state/<ticket>/set-aside.md` if the report is missing. For a safety ticket, say plainly that its review is
   a full one: every changed line, not a skim. Then show the diff summary (`git diff --stat origin/<MAIN_BRANCH>...HEAD`),
   the tests the run recorded, and the outbox (`.claude/state/<ticket>/outbox.md`).
4. **Ask one question** (Claude: `AskUserQuestion`; Codex: one plain message), each option with a pro and a con:
   - **Merge:** go to step 6.
   - **Fix first:** the owner names what. Each item goes through the normal workflow on this branch: `/operate` (a
     fix batch, with a regression test), then `/post-op`. Leave it uncommitted: `/discharge` commits it. Ask again
     after.
   - **Not this ticket:** go to step 7.
5. Answer the owner's questions about the diff as they come. A set-aside item the owner calls a defect is a fix.
6. **Merge.**
   1. Write the proofs back: for each contract row, update `proved_by` with `{ "test", "result", "path_exercised",
      "counterfactual_result" }` from the Proved by cells in `.claude/state/<ticket>/triage.md` (send the whole
      `contract` list). A row still empty is not proved: say which, and fix it before merging.
   2. Post each outbox item that is still true with ticket op **comment** (or **create**), after the owner has seen it.
   3. If the ticket's `peer_review` is `run`, run `/peer-review <ticket>` now (the run never sends code out). A
      verified finding it leaves open is a fix (step 4, **Fix first**).
   4. Run `/discharge <ticket>` in full: `/verify` against real services before merge, the PR, the owner's yes (G3),
      the merge, post-merge checks, open items, close. Record the PR number the moment it exists (update `{"pr": <N>}`).
   5. Merged and verified → update `{"state": "done", "result": "<one line>", "review": {..., "ended": "<now>",
      "outcome": "merged"}}`. Merged but the post-merge check didn't confirm → `needs_verify` with the same `review`
      fields and what isn't confirmed. A pre-merge `/verify` failure is a fix (step 4, **Fix first**).
7. **Not this ticket.** Update `{"state": "blocked", "reason": "set aside at review — <the owner's words>",
   "review": {..., "ended": "<now>", "outcome": "set aside"}}`. The branch stays as it is.

## Report

```
REVIEW: <train> · <ticket> — <merged PR #N | needs_verify | set aside | still in review>
Your minutes on this ticket: <review minutes> (+ <planning share> planning share)
Average per merged ticket so far: <owner_minutes.per_merged_ticket>
Next: /ticket-train-review <train> <next ticket> | none in review
Owner action: none | <the single next thing>
```

The minutes are wall-clock from the first review start to the merge, including `/verify` and CI waits, so they are an
upper bound on the owner's time. Compare them with the same measure on tickets worked attended.
