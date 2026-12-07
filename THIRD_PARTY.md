<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Dependency and license provenance

Agent-kit source is distributed under [MIT](LICENSE). External tools and optional third-party skills retain
their own licenses. The repository does not bundle the Symphony or Codex runtime binaries.

| External runtime | Validated version | Upstream license and source |
|---|---|---|
| OpenAI Symphony | v0.0.3 | [Apache-2.0 at v0.0.3](https://github.com/openai/symphony/blob/v0.0.3/LICENSE) |
| OpenAI Codex CLI | 0.166.0 | [Apache-2.0 at rust-v0.166.0](https://github.com/openai/codex/blob/rust-v0.166.0/LICENSE) |

The optional runner checks the selected executable versions and hashes. Supported Symphony release hashes
are recorded in [symphony_run.py](packs/symphony/scripts/symphony_run.py); the run receipt binds the actual
Codex native executable, including when installed through the npm launcher. Install runtime artifacts from
their upstream distribution and retain their license/notice material when distributing those artifacts.
The kit's MIT license does not relabel external runtime artifacts.

Python and Node are host runtimes; the supported minimums and tested operating systems are documented in
[the Symphony pack](packs/symphony/pack.md). Installer/core scripts use the host runtimes rather than
shipping interpreter distributions. Optional packs document their additional tools separately.

Optional downloaded skills are declared in each `packs/<name>/pack.json` under `third_party`, with source,
immutable revision, content hash and license. The installer does not fetch them during ordinary `apply`:
[INSTALL.md](INSTALL.md) describes the explicit third-party installation step and lock records. Keep their
notices with the installed material. Repository CI checks package metadata and declared content; a new
dependency needs its own provenance and license review.

GitHub Actions dependencies are referenced by full commit identifiers in `.github/workflows/kit-checks.yml`.
Those actions run in CI and are not copied into installed projects by the unattended runner.
