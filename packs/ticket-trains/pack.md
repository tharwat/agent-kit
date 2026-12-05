<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Pack: ticket-trains

Plan a batch of independent tickets in one sitting, run them while you're away, and review each when you're back:
**create → triage → run → review**, with `/ticket-train-status` at any time. State lives at
`.claude/state/trains/<train>.json` and is written only through `node .claude/scripts/train-state.mjs` (locked,
revisioned, validated, atomic).

The run is `node .claude/scripts/train-run.mjs run <train>`, started by the owner in a terminal. Each command runs in
its own fresh headless session in Claude Code's sandbox, under `.claude/ticket-trains/run-rules.md`: nothing live,
nothing merged, a stop is a stop, a redesign is decided by a panel of three agents (or stops), nothing is set aside on
the session's own judgment, and everything set aside is written down. A finished ticket waits committed on its
own local branch for the owner's review, where it merges through `/discharge`. **Only tickets whose safety is
`none` run.** A safety ticket (who gets contacted, minors, crisis, money, PII, access) is planned with the train but
worked in a session with the owner: an unattended run can treat a serious safety defect as already decided and leave
it off its list, so a review on return would not meet it.

## Pack facts

None. The train records its rules (`base_branch`, `branch_prefix`, `test_commands`, `forbidden`, `pre_authorized`)
from Project facts and the owner's words at create time.

## /triage

Rows for "Workflow after triage":

| When | Command | Purpose |
|---|---|---|
| Several independent tickets planned as a batch | `/ticket-train-create <train> <ticket> …` | Planning, part 1: light premise check, independence, safety marks, boundaries. Ships nothing |
| Before the run | `/ticket-train-triage <train>` | Planning, part 2: the full `/triage` per ticket, then every question to the owner one at a time, each option with a pro and a con. Answers are recorded verbatim. Also answers the questions a run stopped on. Ships nothing |
| Ready to run | `/ticket-train-run <train>` | Checks the train and prints the terminal command that starts the unattended run. Runs nothing itself |
| After a run | `/ticket-train-report <train>` | The return report, leading with everything the run set aside. The run writes it at its end |
| Back at the keyboard | `/ticket-train-review <train> [<ticket>]` | The owner's review: set-aside items first, fixes if asked, optional `/peer-review`, then `/discharge` (G3 asked as usual). Records the owner's minutes per merged ticket |
| Any time | `/ticket-train-status [<train>]` | Read-only progress, including open questions and the owner's minutes. Safe mid-run |

The run starts with no context and no tracker access, so the verify plan, boundaries, the ticket itself
(`.claude/state/<ticket>/ticket.md`) and the answer to every question triage can raise must be recorded first. A
question that still surfaces mid-run stops only that ticket and hands it back to `/ticket-train-triage`.

When `/triage` runs inside `/ticket-train-triage`, the train also needs, per ticket: the contract rows verbatim with
their class, the vectors with provenance (engine and date), the threat-model line, and the blast-radius file list.
`/ticket-train-triage` Step 2 copies them from `.claude/state/<ticket>/triage.md`.

## Markers

Comment-as-record markers this pack adds to `docs/workflow/ticket-ops.md` §3. A record is a comment whose first line
starts with the marker; check with ticket op **get** before writing, so a re-run doesn't write it twice.

| Marker (first line) | Written by | Read by |
|---|---|---|
| `TRAIN TRIAGE (<train>): <ticket> — <date>` | `/ticket-train-triage` (one per triaged ticket) | the run (in its saved copy), the owner |
| `TRAIN TRIAGE DECISION (<train>): <ticket>` | `/ticket-train-triage` (an answer that changed scope, verbatim) | the run, the owner |
