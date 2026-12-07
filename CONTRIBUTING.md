<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Contributing

Read [CLAUDE.md](CLAUDE.md) and [the kit conventions](docs/kit-conventions.md) before changing the kit.
They define the template notation, project facts, owner-kept gates, pack format and backup policy.
Use a feature branch and a pull request to the integration branch; keep the change focused on one cause.

Use generic, disposable fixtures. Source-project names, ticket keys, account identifiers, credentials and
private transcripts do not belong in the public repository. Keep existing notices and follow the repository's
notice requirements for new files. New packs need a schema-valid pack manifest and a root manifest entry.

Before committing, run:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```

This runs installer scenarios, schema/content checks and the units' Python/Node suites. A green result
establishes those checked mechanics; generated application quality needs separate behavioral evidence.
Use a regression that reproduces concrete wrong behavior when changing a runtime mechanism. Test through
the real entry point and preserve failed attempts rather than resetting their evidence.

Installation, preflight and deterministic fixtures must not start model sessions or contact application
services. Model replays require an explicit resource allowance, isolated source, protected evaluation and
recorded usage. Never infer permission for another experiment from unused limits on a completed one.

Describe the trigger, resulting behavior, validation and remaining limits in the pull request. A release
candidate or successful fixture is not a release or live-pilot authorization. Update CHANGELOG.md for
user-visible changes. For third-party material, record source, revision, license and required notices.

Report suspected vulnerabilities using [the security reporting guide](SECURITY.md), without putting
credentials or exploit details into a public issue.
