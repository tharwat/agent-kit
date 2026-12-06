<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Symphony host integration

This opt-in pack installs a host integration library, not a ready-to-run agent service. Installation starts no
process, installs no Symphony binary, grants no additional permissions and contacts no tracker or model. A trusted
project adapter must supply isolated checkouts, a sandbox launcher, fingerprinting, independent review, stage
validation and authorized delivery effects. Python 3.9+ on macOS or Linux is required (`fcntl` locks).

Core installs `.claude/scripts/workflow_controller.py`; this pack adds `workflow_symphony.py` beside it. Import
both from a host-owned adapter outside the worker checkout. Do not run ticket-trains and Symphony on the same
ticket concurrently. Existing ticket-trains remain a separate runner and do not acquire recovery guarantees by
installing this pack.
Before starting a worker, place the approved library modules and adapter in an immutable host control directory;
pin their hashes in `policy_id` and verify them on resume. Never import executable host code from a checkout the
worker can change. The installed project copies are distribution inputs, not a protected control directory.

## Host contract

Construct `Controller(database, fingerprint, checks, environment, launcher=..., policy_id=...)` in a factory that returns a fresh
connection on every call. `Check(name, argv, directory='.', input=None)` names each required test, build or protected
check; at least one uniquely named check is required. Commands are argument arrays, never shell strings.
Set `policy_id` to the hash of the trusted launcher/adapter configuration; checks, stdin, environment and that
identity are bound into the journal's verification policy. Changing them requires fresh evidence in a new run.

- The database and adapter are host-owned and outside **both** candidate and delivered checkouts. Deny workers
  and reviewers access to the journal, adapter, evaluator inputs and control files. Merely putting the database
  next to a checkout does not enforce that boundary. The library does not create a sandbox itself.
- Fingerprinting must cover every delivered source/config file, intended untracked file, deletions and relevant
  modes. Exclude only host-approved scratch/output. Reject symlinks escaping the source set and secret-bearing
  paths. Do not copy project credentials into a worker or review snapshot.
- Supply a minimal environment and a native sandbox launcher for checks. No inherited service credentials,
  MCP servers, plugins, apps, hooks, browser access or network. Tool roots are read-only; only the candidate is
  writable to implementation. Independent review is read-only and receives no implementation transcript.
  `codex_sandbox_command` also overrides the CLI shell policy's `TMPDIR` for the exact checkout under test.
- `reviewer(workspace, prior_findings, deadline, request_key)` starts a fresh independent review and returns
  `{fingerprint, findings, resolutions}`. Every prior id needs one `resolved` or `not_a_defect` resolution with
  concrete repair/test or disproof evidence. A missing, failed, stale or partial review is incomplete. Cache a
  completed result under the durable request key; an interrupted paid request requires reconciliation, never
  silently another paid session. Keep its output outside worker write access.
- `validate_stage(stage, workspace, ticket)` must return exactly `True` after checking real triage, operate or
  post-op evidence. File existence and a worker's clean narrative are insufficient. Use the core gate/record
  checks plus independently collected execution/review evidence; post-op review is performed by the host.
- `effects()` returns nonempty, uniquely named `Effect` adapters for the **already authorized** delivery plan.
  Each has immutable `request`, `inspect(key, deadline)`, `apply(key, deadline)`, `accepts(observed, request)` and
  `retry_safe=False` by default. Query actual provider state by idempotency key. Set `retry_safe=True` only when
  the provider operation is idempotent. Ambiguous outcomes otherwise stop. Every callback bounds its I/O by the
  original deadline. The library cannot interrupt arbitrary Python callbacks that ignore it.

## Wiring

The project adapter constructs:

```python
host = SymphonyHost(factory, ticket, candidate, delivered, reviewer, effects, deadline,
                    title=title, description=contract, validate_stage=validate_stage)
server = host.server(capability_token)  # binds loopback, selecting an available port
print(server.server_address[1], flush=True)
try:
    server.serve_forever()
finally:
    server.server_close()
```

Generate a random capability token on the host (`secrets.token_urlsafe(32)`), keep it out of source/logs, and have
the Symphony connector send `Authorization: Bearer <token>`. Stop the agent runtime before stopping the host;
collect and join active jobs before exiting normally. Startup calls `resume()` for a persisted pending stage.
No automatic paid implementation/review session is started by restarting the library itself.

The restricted local GraphQL surface preserves the exercised Symphony connector protocol:

- `trialStage(stage, note)` requests `triage → operate → post-op → peer-review → discharge` in order. Here the
  `peer-review` stage is a compatibility acknowledgement of the **mandatory post-op independent review**, not
  an invocation of optional `/peer-review`. Never claim that the optional two-engine review ran.
- `trialStatus` reports the stage, persisted pending operation, deadline, fingerprint, review feedback and
  failing verification output. `issues` / `issue` expose only this configured local ticket. Other mutations are
  rejected. The connector must use the issued port and capability; it cannot point at a live tracker by default.
- An implementation repair may advance the candidate before delivery intent; it invalidates approval but retains
  every finding and the original deadline. Review failures return feedback, never permission to file a follow-up.
- Delivery journals intent before action, inspects provider state on recovery, records a receipt and runs the
  required checks on the delivered checkout. Only then is status `complete` and the issue `Delivered`.

## /post-op

All required checks and the fresh independent review must cover the same final fingerprint. Every confirmed
defect, including discovered existing bugs, is repaired and verified. The host's journal is authoritative for an
unattended run; worker-authored `completion.json` is only a structural manual-session record.

## /discharge

Honor scoped authorization already supplied; otherwise stop with the exact missing decision. Installation is
not authorization to merge, publish or write to a live service. A project adapter must enforce G1–G7 and its
project gates before effects. This library includes no hosted merge, production deployment or tracker-write
adapter. The offline tests prove recovery against persistent local provider fixtures, not hosted provider behavior
or a full production workflow. Verify a new provider adapter on an isolated target before enabling it.

## Status and continuation

While the host or agent is active, report meaningful progress at least every 60 seconds. Name the active tool,
review or test and whether the user must act. Continue executable authorized stages; never finish at a milestone
merely to announce the next stage. End with `Finished`, `Waiting on you` or `Blocked externally`, naming the
completed scope or exact dependency/action. A process that has exited is not working in the background.
