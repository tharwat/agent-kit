---
description: Configure, check, run, resume and inspect the installed unattended Symphony workflow.
argument-hint: "init | check | run | resume | answer | status | report"
---
<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->

Values written `<LIKE_THIS>` come from the Project facts block in `CLAUDE.md`.

# Unattended workflow

Use the installed runner from the project root. It includes the runtime and delivery adapters; users supply
configuration and ticket inputs, never Python adapter code. Read `.claude/packs/symphony.md` for supported modes.

1. `python3 .claude/scripts/symphony_run.py init` creates `.claude/symphony.json`, deriving the integration branch
   and test/build/type-check commands from project facts. Preserve an existing configuration.
2. Prepare local Markdown ticket inputs containing the request and recorded owner decisions. Put their ids,
   titles and relative input paths in the configuration. Keep credentials out. Required checks are explicit
   command argument arrays; `input_file` can name a protected check sent on stdin outside worker access.
3. Run `python3 .claude/scripts/symphony_run.py check`. It checks tools and native filesystem/network isolation
   without a model call. Resolve missing runtimes before approving any usage.
4. Start only within an explicit usage authorization:
   `python3 .claude/scripts/symphony_run.py run --name <run-name> --seconds <seconds> --sessions <sessions> --turns <turns>`.
   These limits bound resources, not review quality. Never invent a budget or silently start a model experiment.
5. The runner prints the persistent run directory. Use
   `python3 .claude/scripts/symphony_run.py status <run-directory>` or `report <run-directory>` to inspect it,
   and `resume <run-directory>` to continue its recorded work without extending the original limits.
6. For a parked product question, record the owner's actual answer with
   `python3 .claude/scripts/symphony_run.py answer <run-directory> --ticket <ticket> --text '<decision>'`,
   then resume. Never invent the answer or extend an expired run's budget.

The same one-ticket engine handles a single input and a queue. The controller performs independent review,
executes required checks on candidate and delivered source and records authorized effects. Workers cannot
complete a ticket by writing a clean narrative or a follow-up ticket. A missing product decision parks the
ticket with its exact question; other ready independent tickets continue. An exhausted budget preserves work
and reports incomplete.

Local delivery writes an isolated local Git provider and delivered checkout. It does not modify the source
project, push its remote, merge a production branch or deploy. Hosted modes require an explicit delivery policy;
installation does not authorize hosted writes. Source inputs, evaluator code, controls and journals are outside
worker access. The source project keeps its current working tree and uncommitted work.

While running, report progress at least every 60 seconds, name active tools/reviews/checks and say whether the
user must act. Continue authorized stages through the requested outcome. Before ending, state `Finished`,
`Waiting on you` or `Blocked externally`, with the exact scope or required action. A running process must have
an identified result collection path. Never imply that a process continues after it has stopped.
