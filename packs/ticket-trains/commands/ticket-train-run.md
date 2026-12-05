---
description: Check that a triaged ticket train can run unattended, and print the one terminal command that starts it. Runs nothing itself.
argument-hint: "<train>"
---
<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->

Values written `<LIKE_THIS>` come from the Project facts block in `CLAUDE.md`.

# Ticket train: run

Invoked as `/ticket-train-run <train>`. The third step of **create → triage → run → review**.

**The run itself happens outside this session.** The owner starts it in a terminal and walks away:

```bash
node .claude/scripts/train-run.mjs run <train>
```

It works the ready tickets one at a time, in queue order. **Only tickets whose `safety` is `none` run.** A safety
ticket stays `pending` and waits for a session with the owner (`/operate <ticket>`): an unattended run can call a
serious safety defect "already decided" and leave it off the set-aside list. Each command (`/operate`, then `/post-op`) runs in its own
fresh headless session, in Claude Code's sandbox, under `.claude/ticket-trains/run-rules.md`:

- **Nothing live.** No network except localhost, no MCP servers, no secret files, no `/verify`, `/discharge`, deploy,
  ticket or chat writes. What a session would have posted goes to `.claude/state/<ticket>/outbox.md`.
- **Nothing merges.** A ticket whose `/post-op` ends clean, with the tree it reviewed, is committed on its own branch
  (`<BRANCH_PREFIX><ticket>-<slug>`, local only) and waits in `review`.
- **A stop is a stop.** A session that needs the owner writes its question and ends. The runner keeps the work in a
  local checkpoint commit, blocks the ticket on that question, and moves to the next ticket. It never continues on
  its own recommendation.
- **A redesign is decided by a panel, not a stop.** When review says a part needs a redesign, three agents with no
  author context each judge it separately; code approves it only if all three propose the same change and none finds
  it touches the ticket's scope, an owner decision or an Owner-Kept Gate. Approved: the plan is amended first, then
  the part is rebuilt and reviewed like any change. Anything else stops the ticket with the three views.
- **Nothing is set aside on the session's own judgment.** A session may set aside only what the review vote decided
  or a check the run can't make. The runner reads the records: a finding the session called by design, already
  decided, out of scope or parked is never committed; the ticket waits on that question.
- **Everything set aside is written down** (`.claude/state/<ticket>/set-aside.md`), so the review starts there.
- At the end one more fresh session writes the return report (`/ticket-train-report`):
  `.claude/state/trains/<train>-report.md`.

The run stops early on Ctrl-C, a failed or interrupted session (the same command resumes that ticket), two tickets in
a row blocked for a reason that isn't a question, or a tree left unclean.

## What this command does

1. `node .claude/scripts/train-run.mjs check <train>`. It changes nothing. It checks: the train is triaged and not
   halted, a ticket is ready, the run starts from the repo root with a clean tree, `.claude/state/` is gitignored,
   the rules file and the kit helper are installed, no other run holds the train, and the `claude` CLI answers.
2. Not ready → list each problem with its fix (usually `/ticket-train-triage <train>`) and stop.
3. Ready → print:

```
Train <train> is ready: <n> tickets will run, starting with <first>.
Not run, they wait for a session with you (safety): <with_owner, or none>
Start it in a terminal, from the repo root, then leave it:
  node .claude/scripts/train-run.mjs run <train>
It uses this checkout: don't work in it while the run is on (use another worktree).
Keep the machine awake. When you're back: .claude/state/trains/<train>-report.md, then /ticket-train-review <train>
Owner action: start the run in a terminal
```

Never start the run from this session: it would run inside this session's own permissions, and a session can't
outlast its tool timeout.

## Codex

The runner drives Claude Code sessions. Under Codex, run the same steps by hand, one fresh `codex exec` per command,
and follow `.claude/ticket-trains/run-rules.md`.
