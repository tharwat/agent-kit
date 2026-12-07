<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Complete local unattended example

Use a disposable Python project with Git, Python 3.11+, Node 18+, Codex CLI 0.166.0 and Symphony v0.0.3.
Install agent-kit with the `symphony` pack and `TICKET_SYSTEM: local-tickets`. The normal installation review
still applies. No Jira, database, deployment service or hosted delivery permission is needed.

Create `main.py`:

```python
def normalized_name(value):
    return value.strip()
```

Create `.local-tickets/TASK-1.md`:

```text
Make normalized_name accept strings only. Strip leading/trailing whitespace and return the remaining text.
Raise TypeError for None and other nonstrings, with message "name must be a string". Preserve internal
whitespace. Add regression tests, including empty and Unicode strings. No live services or new dependencies.
```

Commit the installed kit and starting application on the local integration branch. Leave ticket input local
if preferred. The runner exports committed code and copies the input separately. Configure normal project
facts for Python tests, then run `python3 .claude/scripts/symphony_run.py init`.

Create `protected-name-check.py` with this host-only acceptance check:

```python
import main
assert main.normalized_name('  Ada  ') == 'Ada'
assert main.normalized_name(' a  b ') == 'a  b'
assert main.normalized_name('  ') == ''
assert main.normalized_name('  Δ  ') == 'Δ'
for value in (None, 7, [], {}):
    try:
        main.normalized_name(value)
    except TypeError as error:
        assert str(error) == 'name must be a string'
    else:
        raise AssertionError('nonstrings must raise TypeError')
```

Edit `.claude/symphony.json` to retain the generated fields and set:

```json
{
  "version": 1,
  "integration_branch": "main",
  "source_revision": null,
  "run_root": ".claude/state/symphony/runs",
  "runtime": {
    "codex": "codex",
    "symphony": "symphony",
    "model": null,
    "reasoning_effort": null,
    "tool_roots": [],
    "test_environment": {}
  },
  "tickets": [{"id": "TASK-1", "title": "Validate names", "input": ".local-tickets/TASK-1.md"}],
  "checks": [
    {"name": "project-tests", "argv": ["python3", "-B", "-m", "unittest", "discover", "-s", "tests"]},
    {"name": "protected-behavior", "argv": ["python3", "-B", "-"], "input_file": "protected-name-check.py"}
  ],
  "delivery": {"mode": "local"},
  "ticket_seconds": 900,
  "optional_peer_review": false,
  "extra_secret_globs": [],
  "dependency_roots": []
}
```

Set `runtime.symphony` to the installed binary's path when it is not on PATH. `check` makes no model requests:

```sh
python3 .claude/scripts/symphony_run.py check
```

Starting a model run consumes the subscription/API allowance. After the owner supplies a budget, launch with
that budget (the numbers below are an example, not implied approval):

```sh
python3 .claude/scripts/symphony_run.py run --name names-example --seconds 1200 --sessions 8 --turns 20
```

The worker follows installed triage/operate/post-op records. The host independently reviews the contract and
final code, runs the checks and repeats checks on delivered source. The protected check is sent on stdin and
is absent from the worker export. It should fail on the original implementation and pass only with the requested
behavior. The original checkout stays unchanged. No remote is pushed and nothing is merged or deployed.

Inspect the run directory printed by the command:

```sh
python3 .claude/scripts/symphony_run.py report .claude/state/symphony/runs/names-example
```

A successful result says `status: complete`, `delivery_mode: local`, `outcome: verified_local_delivery`.
The final checkout is `tickets/TASK-1/delivered` inside that run directory. Incomplete means it did not meet
the contract within the original limits; read the reported error, preserved review feedback and check logs.
Resume that same directory after fixing an external dependency or recording a requested owner decision.
Do not convert incomplete work to a pass by changing its recorded source, input, evaluator or budget.
