<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Pack: node-esm

Core commands read the matching section below at their "Packs may add …" lines. This pack has no facts of its own.

## /test

At Step 4 (run the suite):

- **Syntax check.** For `.mjs` and `.js` files there is no compiler, so run `<SYNTAX_CHECK_COMMAND>` (normally
  `node --check <file>`) on every changed file. `node --check` parses only: a wrong import path, a missing named
  export or a misspelled `node:` module fails only when the module loads. So every changed module must be imported
  by at least one test that the suite runs.
- **`node --test`.** Run the project's `<TEST_COMMANDS>` line, never a hand-picked `node --test <file>` subset. Take
  the counts from the runner's own summary. Node's default reporter prints `ℹ tests N`, `ℹ pass N` and `ℹ fail N`;
  the TAP reporter (`--test-reporter=tap`) prints `# tests N` instead. A non-zero exit is a red suite even when the
  visible tail looks green.
- **Writing tests for `node:test`.** Use `node:test` and `node:assert/strict`. Put test files where the project already
  keeps them (a `test/` folder, or co-located `*.test.mjs`) and match their naming; never impose a layout. Stub
  clients with `mock.method()` or the test context's `t.mock`, which restores itself after the test. Module mocking
  (`mock.module`) is experimental and needs a flag on most Node versions: prefer injecting the dependency.
- **What `node --test` can't load.** It parses no JSX and has no bundler, so a test that imports a `.jsx` file or
  anything reading `import.meta.env` fails the whole file. Keep such tests on the bundler's own runner, or test a pure
  helper module instead.

## /security

At Step 8 (pack checks): **dependency vulnerability audit.** If both the node-esm and typescript packs are installed,
run it once.

1. Find every JavaScript lockfile in the repo (`git ls-files` for `package-lock.json`, `npm-shrinkwrap.json`,
   `pnpm-lock.yaml`, `yarn.lock`, `bun.lock*`), not only those under `<TEST_COMMANDS>` dirs. A workspace keeps one at
   its root. Run each lockfile's audit once, in its dir. The package manager is the one `package.json`
   `packageManager` names. Without that field, it is the one whose lockfile is there; if a dir holds several, audit
   each and say which is stale.

   | Lockfile | Command |
   |---|---|
   | `package-lock.json` or `npm-shrinkwrap.json` | `npm audit --omit=dev --json` |
   | `pnpm-lock.yaml` | `pnpm audit --prod --json` |
   | `yarn.lock`, Yarn 1 (`packageManager: yarn@1…`, or no `.yarnrc.yml` and no `packageManager`) | `yarn audit --groups dependencies --json` |
   | `yarn.lock`, Yarn 2+ (`packageManager: yarn@2…` or later, or a `.yarnrc.yml`) | `yarn npm audit --all --recursive --environment production --json` |
   | none, or only `bun.lock` / `bun.lockb` | none: report `Dependency audit: not run (no supported lockfile)` |

2. For each advisory, record the package, severity, whether it is **direct** (in `package.json`) or **transitive**
   (and through which direct dependency), and whether a fixed version exists.
3. **Severity.** A `critical` or `high` advisory in a runtime dependency whose vulnerable code this project can reach
   is **S2**. Everything else, including dev-only and unreachable advisories, is `noted` with the reason.
4. **Repair confirmed defects in this run.** Reachable security defects block the Security gate even when
   already present on the base branch. Upgrade or replace the dependency under `<DEPENDENCY_POLICY>`, prove
   the affected path is repaired, and re-run checks. An advisory is a hypothesis: a dev-only or unreachable
   advisory with concrete disproof is recorded as an observation, not silently treated as a confirmed defect.
   No automatic follow-up ticket or tracker entry makes an unresolved defect pass. If a real repair requires
   an owner decision or cannot be verified, report the exact dependency and leave the gate incomplete.
5. **Never run `npm audit fix`** (or `pnpm` / `yarn` equivalents). It rewrites the lockfile, which is a dependency
   change you must make on purpose.
6. **Exit codes.** These commands exit non-zero when they *find* advisories: a non-zero exit with JSON advisories in
   the output is a result, not an error. Only when there is no parseable JSON (offline, a registry error, a retired
   audit endpoint, a missing lockfile) report `Dependency audit: not run (<reason>)`. That, or an empty answer, is
   never a pass.

## /release

At Step 6: run the `/security` dependency audit above on the release commit. An open S2 advisory blocks the release
until it is fixed or the owner accepts it.
