<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Unattended Symphony runner

This opt-in pack installs a runnable queue and built-in adapters. Supply ticket Markdown, required check
commands, delivery policy and resource limits; no project-specific Python adapter is required. Installation
starts no service or model session. Application-quality validation remains a separate gate from installation
and scripted recovery tests. Do not infer production readiness from a successful setup check.

## Supported runtime

- macOS or Linux, Python 3.11+, Node 18+, Git, authenticated Codex CLI **0.166.0**.
- A local Symphony **v0.0.3** executable. Install the appropriate upstream release separately, then set
  `runtime.symphony` to its executable path. The pack does not download or silently upgrade runtimes.
  The executable must match an upstream macOS/Linux ARM64 or x86_64 release SHA-256 recorded by the runner.
  [Upstream release](https://github.com/openai/symphony/releases/tag/v0.0.3) provides the platform assets and checksums.
- `gh` authenticated on the host is required only for `github_pr`. Workers never receive its credentials.
- Native sandbox capability checks must pass on the machine. No permission-bypass fallback is available.
  Windows is unsupported. Runtime versions beyond this matrix require validation before use.

Read `docs/workflow/unattended-example.md` for a complete local project example. Do not run ticket-trains and
this runner concurrently on the same tickets. A foreground CLI runs continuously without keyboard input;
it is not an installed login service and does not restart itself after a machine reboot.

## Setup and commands

From the project root:

```sh
python3 .claude/scripts/symphony_run.py init
python3 .claude/scripts/symphony_run.py check
python3 .claude/scripts/symphony_run.py run --name local-example --seconds 1800 --sessions 12 --turns 30
```

`init` creates `.claude/symphony.json` from Project facts. Edit its ticket list and required checks before
`check`. Use a committed integration branch: the runner freezes its revision and exports that source,
leaving the original working tree untouched. Uncommitted application edits are not included. Ticket inputs
are copied separately, so their requests need not be committed. A ticket key uses a prefix and number.
All queued tickets must be independent: each starts from the same frozen integration revision.

`integration_branch` comes from the legacy `MAIN_BRANCH` fact and selects feature integration only.
`RELEASE_BRANCH` is a separate project-policy fact; configuring it grants no permission to access or release
production. This runner's PR delivery does not promote changes to a different release branch or environment.

`check` verifies configuration, executable versions, native filesystem/network canaries and (when configured)
read-only GitHub repository access. It starts **zero model requests** and performs no hosted writes.
`run` requires explicitly authorized positive time/session/turn limits. `ticket_seconds` defaults to 900;
each ticket receives the smaller of that allowance and the global time remaining. Limits control resources;
exhaustion reports incomplete and preserves work. It never counts as a quality pass.

The runner prints its persistent run directory. Inspect and continue it with:

```sh
python3 .claude/scripts/symphony_run.py status <run-directory>
python3 .claude/scripts/symphony_run.py report <run-directory>
python3 .claude/scripts/symphony_run.py resume <run-directory>
python3 .claude/scripts/symphony_run.py answer <run-directory> --ticket TASK-1 --text 'The recorded product decision.'
```

A genuine missing product decision parks that ticket and continues the other ready tickets. `status` includes
the exact question. `answer` records the decision in protected host history and the ticket's read-only decision
file. Then `resume` processes unfinished tickets. Original deadlines, model limits, input hashes and control
code remain fixed. An expired run needs a separately authorized new run; resume cannot extend its budget.
SIGINT/SIGTERM stops owned processes, preserves work and does not start another ticket. On abrupt controller
death, parent-lifetime guardians stop owned worker/check/review processes. Resume reconciles saved stage work,
review session identity and provider receipts; an ambiguous paid request stops for reconciliation.

## Configuration and isolation

Required checks have unique `name`, an `argv` array and optional relative `directory`. A shell command is
explicitly `['/bin/sh', '-c', 'the command']` in JSON (use JSON double quotes). An `input_file` contains a
protected check sent on stdin; the host excludes it from the worker source. Do not put evaluator code in a
worker-readable test file. Source/history exports omit credential filenames, service configuration,
previous agent state and dependency directories. Add project-specific secret filename globs in
`extra_secret_globs`; do not supply credentials as test environment values.

The worker receives only its isolated source and scratch directory with no network, MCP, apps, plugins,
browser or hooks. Git metadata, kit workflow inputs, ticket text and owner decisions are read-only.
Host controls, journals, evaluator inputs and independent-review results stay outside the checkout.
Only configured model/reasoning metadata is inherited; service transports and values are not forwarded.

Use `dependency_roots` for existing local dependencies, for example
`[{"source":"node_modules","destination":"node_modules"}]`. Dedicated `node_modules`, `.venv` or `venv`
directories inside the project can be linked read-only; they are excluded from delivered source.
Escaping symlinks are refused unless they target an already granted runtime tool root. Secret filenames
inside a dependency root are denied. No online dependency installation occurs. `runtime.tool_roots` grants
read access to additional tool installations; home, filesystem root and project ancestors are refused.

## Completion and delivery

The same adapter handles one ticket or a queue: triage with independent contract review, implementation,
post-op with controller-run checks and fresh independent final-code review, optional extra review, discharge.
Plan review approves acceptance and proof design and records discovered baseline bugs for implementation.
It can approve a plan that owns those repairs. Final-code review requires actual repair or evidenced disproof
for every retained finding; a planned repair cannot satisfy that gate.
Every confirmed discovered defect requires repair and verification in the same run, including unrelated
pre-existing bugs. Separate repair records preserve those bugs. No tracker follow-up is created automatically.
Every prior finding needs a concrete repair or disproof disposition. Missing/stale review, missing behavior,
failed checks and unresolved findings are incomplete. Worker-authored green text cannot establish completion.

`delivery.mode: local` is the default. The host commits verified source to an isolated local bare provider,
creates a delivered checkout and reruns required checks there. The source project's remote and integration
branch are untouched. Result paths and receipts are in the run directory.

`delivery.mode: github_pr` additionally requires `repository: owner/repository`, `authorize_writes: true` and
a nonempty `authorization` describing the owner's scoped permission. The host prepares a branch and opens a
PR against the configured integration branch using the frozen source commit. Effects are inspected before
retry, so a restart after provider action does not create duplicate branches/PRs. A replaced branch or closed
unmerged PR stops reconciliation. Outcome is **ready for owner review**, with no merge or deployment.
Automatic hosted merge is not enabled before the application-quality and pilot gates pass. Installation
itself does not authorize hosted writes, releases, production data or tracker changes.

## Evidence and continuation

The host seals executable modules and policy hashes before launch. SQLite stores stage/check/finding/effect
records; review diagnostics and events stay host-owned. `first-draft.patch` captures source before the first
post-op review; local provider history and delivered source preserve the final artifact. `report` includes
per-ticket state, question, limits and observed token events. Missing usage is unknown; dollar cost is null
when the runtime did not report it. Do not sum repeated cumulative usage notifications.

While active, progress prints at least every 30 seconds and includes whether an owner action is needed.
A stopped process does not continue in the background. Report `Finished`, `Waiting on you` or
`Blocked externally` with the precise scope or missing action whenever handing control back.
