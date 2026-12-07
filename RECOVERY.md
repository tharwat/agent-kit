<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->
# Recovering or removing an installation

Use a clean recovery branch or worktree. Preserve the current project rules and follow its owner-kept gates;
changing an installation does not authorize a merge, deployment or weaker production checks.

## Before an upgrade

Keep the previous kit tag/commit, install answers and `.claude/agent-kit.lock.json` with the project's private
upgrade records. Review the install diff and keep the project's own changes in version control. Keep these
records and installer backups in the project; do not publish configuration or credentials with a kit report.

## Stop an unattended run first

Use the installed `symphony_run.py status` or `report` command to identify the run. Stop its owned controller
with Ctrl+C, or send SIGTERM to that controller's recorded process. Collect its final report and confirm
`process_running` is false before changing installed workflow files. Preserve the run directory and receipts.
Stopping does not extend the original deadline or authorize more model sessions. A completed delivery can
still have an incomplete or failing application-quality result.

## Return to a previous kit version

Check out the exact previous kit tag/commit into a separate kit directory. Use the previous answers, reviewing
them against the project's current integration branch, customization and gates. In a clean project recovery
worktree, first inspect the complete plan:

```sh
python3 <previous-kit>/installer/agent_kit.py plan --upgrade --target <project-recovery-worktree> --answers <previous-answers.json>
```

Planning reads the project without applying changes. Resolve every reported conflict in the answers; retain
newer project-owned rules and content. Do not replace a shared settings file or a current project rule with an
older whole-file backup. Then apply the reviewed plan and verify the recovered installation:

```sh
python3 <previous-kit>/installer/agent_kit.py upgrade --target <project-recovery-worktree> --answers <previous-answers.json>
python3 <previous-kit>/installer/agent_kit.py verify --target <project-recovery-worktree>
```

`upgrade` is the installer's reconciliation command for an existing lock, including a reviewed return to an
earlier version. It does not make all historical versions compatible: stop if the older installer rejects the
lock or facts. Verify the recorded version and changed command files, then run the project's actual required
checks and review the final diff. Deliver the recovery through the project's normal authorization policy.
The isolated 1.16.0 → 1.17.0-rc.1 → 1.16.0 check preserved custom project rules and project-owned lessons,
restored earlier command bytes, and passed both verification steps; it is not evidence for every version pair.

Never resume a run whose sealed installed code changed. Preserve its evidence and create a separately
authorized run with explicit limits if more model work is needed.

## Remove the kit manually

There is no automatic uninstall command. Read `.claude/agent-kit.lock.json` before making a file list:

1. Keep project-owned material, including `docs/agent/`, lessons and current project rules.
2. Review each kit-owned file and current customization. Rename retired files aside with a distinct backup
   suffix; keep them instead of deleting them. The original replacements remain as `.pre-agent-kit` or a
   numbered `.pre-agent-kit.N` backup.
3. Reconcile shared `CLAUDE.md`, `AGENTS.md`, settings, hooks and MCP configuration by ownership. Remove only
   kit-owned blocks or entries, retaining unrelated project rules, hooks and credentials. Do not expose their
   values in a transcript or replace the whole file with a stale backup.
4. Restore an original backup only after reconciling newer project changes. Preserve the current file under
   another backup name first. Keep the lock as a recovery record under a different name once reconciliation
   finishes, so a later install does not mistake it for an active installation.
5. Review the diff, confirm shared configuration still parses, and run the project's checks before delivery.

Removal of workflow checks follows the project's existing safety-gate policy. A backup's existence does not
authorize dropping newer owner decisions or unrelated project configuration.
