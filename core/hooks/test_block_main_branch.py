#!/usr/bin/env python3
# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Tests for block-main-branch.py. Run: python3 -m unittest test_block_main_branch.py"""

import json
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "block-main-branch.py")

FACTS = """# CLAUDE.md — Example

## Project facts

| Fact | Value | Meaning |
|---|---|---|
| `PROJECT_NAME` | Example | Short name |
| `MAIN_BRANCH` | {main} | Integration branch |
| `RELEASE_BRANCH` | {release} | Production release branch, or none |
| `BRANCH_PREFIX` | feature/ | Feature branch prefix |
"""


def git(cwd, *args):
    subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True)


def make_repo(parent, name, branch):
    """A git repo whose HEAD points at `branch` (unborn is fine: no commits needed)."""
    path = os.path.join(parent, name)
    os.makedirs(path)
    git(path, "init", "-q")
    git(path, "symbolic-ref", "HEAD", "refs/heads/" + branch)
    return path


class HookCase(unittest.TestCase):
    main_branch = "main"   # value written in the CLAUDE.md facts table
    release_branch = "none"
    repo_branch = None     # branch the on-main repo is checked out on; defaults to main_branch

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = cls._tmp.name
        cls.project = os.path.join(root, "project")
        os.makedirs(cls.project)
        with open(os.path.join(cls.project, "CLAUDE.md"), "w", encoding="utf-8") as fh:
            fh.write(FACTS.format(main=cls.main_branch, release=cls.release_branch))
        cls.on_main = make_repo(cls.project, "on-main", cls.repo_branch or cls.main_branch)
        cls.on_feature = make_repo(cls.project, "on-feature", "feature/abc-1-nav")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def run_hook(self, command, cwd=None, tool="Bash", raw=None):
        payload = raw if raw is not None else json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": {"command": command, "description": "test"},
            "cwd": cwd or self.on_feature,
        })
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.project)
        return subprocess.run(
            [sys.executable, HOOK], input=payload, capture_output=True, text=True, env=env, timeout=30,
        )

    def assertBlocked(self, command, cwd=None):
        result = self.run_hook(command, cwd)
        self.assertEqual(result.returncode, 2, "expected block: %r\nstderr: %s" % (command, result.stderr))
        self.assertIn("main-branch guard", result.stderr)

    def assertAllowed(self, command, cwd=None, **kw):
        result = self.run_hook(command, cwd, **kw)
        self.assertEqual(result.returncode, 0, "expected allow: %r\nstderr: %s" % (command, result.stderr))


class PushGroupPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('push_group_guard', HOOK)
        cls.guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.guard)

    def test_git_version_boundary(self):
        for version, expected in [('git version 2.50.1 (Apple Git-155)', False),
                                  ('git version 2.54.9', False), ('git version 2.55.0.rc0', True),
                                  ('git version 2.56.1', True), ('git version 3.0.0', True)]:
            with self.subTest(version=version):
                self.assertEqual(self.guard.supports_push_groups(version), expected)
        with self.assertRaises(self.guard.Blocked):
            self.guard.supports_push_groups('unknown')

    def test_explicit_group_selection_and_implicit_remote_defaults(self):
        for grouped in (False, True):
            for selected_protected in (False, True):
                values = {'remotes.publish': ['other'], 'remote.pushDefault': ['publish'],
                          'remote.publish.push': ['HEAD:main' if selected_protected else 'HEAD:feature/safe'],
                          'remote.other.push': ['HEAD:feature/safe' if selected_protected else 'HEAD:main']}
                for args in (['publish'], ['--repo=publish'], []):
                    blocked = (not selected_protected) if grouped and args else selected_protected
                    with self.subTest(grouped=grouped, selected_protected=selected_protected, args=args):
                        call = lambda: self.guard.check_push(args, '.', 'main', branch_of=lambda d: 'feature/work',
                            config=lambda key: values.get(key, []), push_groups=grouped)
                        if blocked:
                            with self.assertRaises(self.guard.Blocked): call()
                        else:
                            call()

    def test_multiple_group_members_and_single_member_lookup(self):
        values = {'remotes.publish': ['safe protected'], 'remote.safe.push': ['HEAD:feature/safe'],
                  'remote.protected.push': ['HEAD:main']}
        call = lambda: self.guard.check_push(['publish'], '.', 'main', branch_of=lambda d: 'feature/work',
            config=lambda key: values.get(key, []), push_groups=True)
        with self.assertRaises(self.guard.Blocked): call()
        values['remotes.publish'] = ['safe']
        values['remotes.safe'] = ['protected']
        call()  # A one-member group uses that remote directly.
        values['remotes.publish'] = ['safe second']
        values['remote.second.push'] = ['HEAD:feature/second']
        with self.assertRaises(self.guard.Blocked): call()  # Multi-member pushes invoke each child normally.
        values['remotes.safe'] = ['publish second']
        with self.assertRaises(self.guard.Blocked): call()

    def test_group_lookup_uses_exact_normalized_config_key(self):
        with tempfile.TemporaryDirectory() as root:
            repo = make_repo(root, 'repo', 'feature/work')
            git(repo, 'config', 'remote.Publish.url', os.path.join(root, 'unused.git'))
            git(repo, 'config', 'remote.Publish.push', 'HEAD:feature/safe')
            git(repo, 'config', 'remote.other.push', 'HEAD:main')
            git(repo, 'config', 'remotes.Publish', 'other')
            normalized = subprocess.check_output(['git', '-C', repo, 'config', '--null',
                                                  '--get-regexp', '^remotes[.]'])
            self.assertIn(b'remotes.publish\nother\0', normalized)
            with patch.object(self.guard, 'supports_push_groups', return_value=True):
                self.guard.check_command('git push Publish', repo, 'main')
                with self.assertRaises(self.guard.Blocked):
                    self.guard.check_command('git push publish', repo, 'main')


class BlockTests(HookCase):
    def test_commit_on_main(self):
        self.assertBlocked('git commit -m "add feature"', cwd=self.on_main)

    def test_commit_all_on_main(self):
        self.assertBlocked("git commit -am wip", cwd=self.on_main)

    def test_commit_on_main_with_heredoc_message(self):
        cmd = "git commit -m \"$(cat <<'EOF'\nfix nav\nEOF\n)\""
        self.assertBlocked(cmd, cwd=self.on_main)

    def test_commit_on_main_via_dash_C(self):
        self.assertBlocked("git -C %s commit -m x" % self.on_main, cwd=self.on_feature)

    def test_commit_on_main_after_cd(self):
        self.assertBlocked("cd %s && git commit -m x" % self.on_main, cwd=self.project)

    def test_push_origin_main(self):
        self.assertBlocked("git push origin main")

    def test_push_head_to_main(self):
        self.assertBlocked("git push origin HEAD:main")

    def test_push_head_to_refs_heads_main(self):
        self.assertBlocked("git push origin HEAD:refs/heads/main")

    def test_push_refs_heads_main(self):
        self.assertBlocked("git push origin refs/heads/main")

    def test_bare_push_on_main(self):
        self.assertBlocked("git push", cwd=self.on_main)

    def test_push_remote_only_on_main(self):
        self.assertBlocked("git push -u origin", cwd=self.on_main)

    def test_push_head_on_main(self):
        self.assertBlocked("git push origin HEAD", cwd=self.on_main)

    def test_force_push_main(self):
        self.assertBlocked("git push --force origin main")

    def test_short_force_push_main(self):
        self.assertBlocked("git push -f origin main")

    def test_force_with_lease_push_main(self):
        self.assertBlocked("git push --force-with-lease origin main")

    def test_plus_refspec_main(self):
        self.assertBlocked("git push origin +main")

    def test_delete_main(self):
        self.assertBlocked("git push origin :main")

    def test_push_all(self):
        self.assertBlocked("git push --all origin")

    def test_push_main_in_compound(self):
        self.assertBlocked("git status && git push origin main")

    def test_push_main_with_env_prefix(self):
        self.assertBlocked("GIT_TRACE=0 git push origin main")

    def test_push_main_inside_bash_c(self):
        self.assertBlocked('bash -c "git push origin main"')

    def test_push_main_inside_substitution(self):
        self.assertBlocked('echo "$(git push origin main)"')

    def test_switch_back_to_main_then_commit(self):
        self.assertBlocked("git checkout -b feat && git checkout main && git commit -m x", cwd=self.on_main)
        self.assertBlocked("git switch -c feat && git switch main && git commit -m x", cwd=self.on_main)

    def test_push_main_with_shell_options(self):
        self.assertBlocked('bash -o pipefail -c "git push origin main"')

    def test_push_main_after_rare_global_option(self):
        self.assertBlocked("git --super-prefix x push origin main")

    def test_push_main_via_xargs_and_eval(self):
        self.assertBlocked("echo main | xargs git push origin main")
        self.assertBlocked('eval "git push origin main"')

    def test_gh_pr_merge_admin(self):
        self.assertBlocked("gh pr merge 12 --squash --admin")

    def test_push_second_refspec_main(self):
        self.assertBlocked("git push origin feature/abc-1-nav main")


class AllowTests(HookCase):
    def test_new_branch_then_commit_on_main(self):
        # The commit lands on the branch created first in the same command.
        for cmd in ("git checkout -b feat && git commit -m x", "git switch -c feat; git commit -am wip",
                    "git checkout -b feat origin/main && git push -u origin HEAD",
                    "git switch --create=feat && git commit -m x"):
            with self.subTest(cmd=cmd):
                self.assertAllowed(cmd, cwd=self.on_main)

    def test_commit_on_feature_mentioning_main(self):
        self.assertAllowed('git commit -m "fix main nav on the main screen"')

    def test_commit_on_feature_heredoc_mentioning_main(self):
        cmd = "git commit -m \"$(cat <<'EOF'\nmerge origin/main into feature\ngit push origin main\nEOF\n)\""
        self.assertAllowed(cmd)

    def test_path_main_ts(self):
        self.assertAllowed("cat src/main.ts && git add src/main.ts")

    def test_checkout_main(self):
        self.assertAllowed("git checkout main")

    def test_checkout_detach_origin_main(self):
        self.assertAllowed("git checkout --detach origin/main")

    def test_pull(self):
        self.assertAllowed("git pull origin main")

    def test_fetch(self):
        self.assertAllowed("git fetch origin main")

    def test_merge_base_diff(self):
        self.assertAllowed("git diff origin/main...HEAD")

    def test_log_range(self):
        self.assertAllowed("git log --oneline origin/main..HEAD")

    def test_rebase_onto_main(self):
        self.assertAllowed("git rebase origin/main")

    def test_gh_pr_merge_without_admin(self):
        self.assertAllowed("gh pr merge 12 --squash --delete-branch")

    def test_gh_pr_create_base_main(self):
        self.assertAllowed('gh pr create --base main --title "ABC-1: nav" --body "targets main"')

    def test_push_feature_branch(self):
        self.assertAllowed("git push -u origin feature/abc-1-nav")

    def test_bare_push_on_feature(self):
        self.assertAllowed("git push")

    def test_push_head_on_feature(self):
        self.assertAllowed("git push origin HEAD")

    def test_force_push_feature_not_this_hooks_job(self):
        self.assertAllowed("git push --force-with-lease origin feature/abc-1-nav")

    def test_echo_quoted_push_main(self):
        self.assertAllowed('echo "never run: git push origin main"')

    def test_branch_named_like_main(self):
        self.assertAllowed("git push origin feature/main-menu")

    def test_non_bash_tool(self):
        self.assertAllowed("git push origin main", tool="Edit")

    def test_malformed_json_fails_open(self):
        result = self.run_hook("", raw="{not json")
        self.assertEqual(result.returncode, 0)
        self.assertIn("allowing", result.stderr)

    def test_unbalanced_quotes_fail_open(self):
        result = self.run_hook('git commit -m "unterminated', cwd=self.on_main)
        self.assertEqual(result.returncode, 0)

    def test_commit_outside_a_repo(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertAllowed("git commit -m x", cwd=plain)


class CustomMainBranchTests(HookCase):
    main_branch = "trunk"

    def test_push_custom_main_blocked(self):
        self.assertBlocked("git push origin trunk")

    def test_commit_on_custom_main_blocked(self):
        self.assertBlocked("git commit -m x", cwd=self.on_main)

    def test_push_literal_main_allowed_when_main_branch_is_trunk(self):
        self.assertAllowed("git push origin main")


class PlaceholderFactTests(HookCase):
    """An unfilled `{{MAIN_BRANCH}}` falls back to `main`."""
    main_branch = "{{MAIN_BRANCH}}"
    repo_branch = "main"

    def test_default_main_blocked(self):
        self.assertBlocked("git push origin main")

    def test_default_commit_on_main_blocked(self):
        self.assertBlocked("git commit -m x", cwd=self.on_main)


class SeparateReleaseBranchTests(HookCase):
    main_branch = "integration"
    release_branch = "stable"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.on_release = make_repo(cls.project, "on-release", cls.release_branch)

    def test_commits_to_both_configured_targets_are_blocked(self):
        self.assertBlocked('git commit -m "direct integration"', cwd=self.on_main)
        self.assertBlocked('git commit -m "direct release"', cwd=self.on_release)

    def test_explicit_and_implicit_release_pushes_are_blocked(self):
        for command in ['git push origin stable', 'git push origin HEAD:refs/heads/stable',
                        'git push', 'git push origin HEAD']:
            with self.subTest(command=command):
                self.assertBlocked(command, cwd=self.on_release)

    def test_switching_to_release_in_a_compound_command_is_blocked(self):
        self.assertBlocked('git switch stable && git commit -m "direct release"')

    def test_feature_work_and_read_only_release_inspection_remain_allowed(self):
        self.assertAllowed('git push origin feature/abc-1-nav')
        self.assertAllowed('git diff origin/stable...HEAD')
        self.assertAllowed('git checkout stable')

    def test_matching_and_wildcard_pushes_cover_both_protected_targets(self):
        for command in ['git push origin :', 'git push origin +:',
                        "git push origin 'refs/heads/*:refs/heads/*'",
                        "git push origin 'refs/heads/feature/*:refs/heads/*'"]:
            with self.subTest(command=command):
                self.assertBlocked(command)
        self.assertAllowed("git push origin 'refs/heads/feature/*:refs/heads/feature/*'")

    def test_saved_and_command_line_push_mappings_are_protected(self):
        repo = make_repo(self.project, 'push-mapping', 'feature/abc-2-work')
        git(repo, 'config', 'remote.origin.push', 'HEAD:stable')
        self.assertBlocked('git push origin', cwd=repo)
        self.assertAllowed('git push origin HEAD:feature/abc-2-work', cwd=repo)
        self.assertBlocked('git -c remote.origin.push=HEAD:integration push origin', cwd=repo)
        self.assertBlocked('git -c remote.other.push=HEAD:stable -c remote.pushDefault=other push', cwd=repo)

    def test_upstream_and_matching_defaults_cannot_bypass_protection(self):
        repo = make_repo(self.project, 'push-defaults', 'feature/abc-3-work')
        git(repo, 'config', 'branch.feature/abc-3-work.remote', 'origin')
        git(repo, 'config', 'branch.feature/abc-3-work.merge', 'refs/heads/stable')
        git(repo, 'config', 'push.default', 'upstream')
        self.assertBlocked('git push', cwd=repo)
        self.assertBlocked('git -c push.default=matching push origin', cwd=repo)
        self.assertAllowed('git -c push.default=current push origin', cwd=repo)

    def test_valueless_mirror_configuration_is_true(self):
        self.assertBlocked('git -c remote.origin.mirror push origin')
        self.assertAllowed('git -c remote.origin.mirror= push origin HEAD:feature/abc-1-nav')

    def test_sole_remote_and_remote_group_names_follow_real_push_selection(self):
        repo = make_repo(self.project, 'sole-remote', 'feature/abc-5-work')
        git(repo, '-c', 'user.name=Kit Test', '-c', 'user.email=kit@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-m', 'fixture')
        bare = os.path.join(self.project, 'sole-origin.git')
        git(self.project, 'init', '--bare', bare)
        git(repo, 'remote', 'add', 'only', bare)
        git(repo, 'config', 'remote.only.push', 'HEAD:stable')
        native = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain'],
                                capture_output=True, text=True, check=True).stdout
        self.assertIn('refs/heads/stable', native)
        with self.subTest(selection='sole remote'):
            self.assertBlocked('git push', cwd=repo)
        self.assertAllowed('git push only HEAD:feature/abc-5-work', cwd=repo)
        git(repo, 'remote', 'rename', 'only', 'publish')
        git(repo, 'remote', 'add', 'other', bare)
        git(repo, 'config', 'remote.other.push', 'HEAD:refs/heads/feature/abc-5-work')
        git(repo, 'config', 'remotes.publish', 'other')
        native = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain', 'publish'],
                                capture_output=True, text=True, check=True).stdout
        grouped = 'refs/heads/feature/abc-5-work' in native
        if grouped:
            self.assertNotIn('refs/heads/stable', native)
            self.assertAllowed('git push publish', cwd=repo)
        else:
            self.assertIn('refs/heads/stable', native)
            self.assertBlocked('git push publish', cwd=repo)
        git(repo, 'config', 'remote.publish.push', 'HEAD:refs/heads/feature/safe')
        git(repo, 'config', 'remote.other.push', 'HEAD:stable')
        for mirror in ('false', 'true'):
            with self.subTest(unrelated_mirror=mirror):
                git(repo, 'config', 'remote.other.mirror', mirror)
                native = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain', 'publish'],
                                        capture_output=True, text=True, check=True).stdout
                if grouped:
                    if mirror == 'false':
                        self.assertIn('HEAD:refs/heads/stable', native)
                    self.assertBlocked('git push publish', cwd=repo)
                else:
                    self.assertIn('HEAD:refs/heads/feature/safe', native)
                    self.assertNotIn('refs/heads/stable', native)
                    self.assertAllowed('git push publish', cwd=repo)

    def test_abbreviated_head_destinations_are_protected(self):
        repo = make_repo(self.project, 'abbreviated-heads', 'feature/abc-6-work')
        git(repo, '-c', 'user.name=Kit Test', '-c', 'user.email=kit@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-m', 'fixture')
        bare = os.path.join(self.project, 'abbreviated-origin.git')
        git(self.project, 'init', '--bare', bare)
        git(repo, 'remote', 'add', 'origin', bare)
        for target in ('integration', 'stable'):
            git(repo, 'push', 'origin', 'HEAD:refs/heads/' + target)
            native = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain',
                                     'origin', 'HEAD:heads/' + target],
                                    capture_output=True, text=True, check=True).stdout
            self.assertIn('refs/heads/' + target, native)
            self.assertBlocked('git push origin HEAD:heads/' + target, cwd=repo)
            self.assertBlocked('git -c remote.origin.push=HEAD:heads/' + target + ' push origin', cwd=repo)
        self.assertAllowed('git push origin HEAD:refs/heads/feature/abc-6-work', cwd=repo)

    def test_real_git_dry_run_confirms_matching_and_configured_destinations(self):
        repo = make_repo(self.project, 'actual-push', 'feature/abc-4-work')
        git(repo, '-c', 'user.name=Kit Test', '-c', 'user.email=kit@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-m', 'fixture')
        bare = os.path.join(self.project, 'actual-origin.git')
        git(self.project, 'init', '--bare', bare)
        for branch in ('integration', 'stable'):
            git(repo, 'branch', branch)
        git(repo, 'remote', 'add', 'origin', bare)
        git(repo, 'push', 'origin', 'integration', 'stable')
        git(repo, 'config', 'remote.origin.push', 'HEAD:stable')
        configured = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain', 'origin'],
                                    capture_output=True, text=True, check=True).stdout
        self.assertIn('refs/heads/stable', configured)
        self.assertBlocked('git push origin', cwd=repo)
        matching = subprocess.run(['git', '-C', repo, 'push', '--dry-run', '--porcelain', 'origin', ':'],
                                  capture_output=True, text=True, check=True).stdout
        self.assertIn('refs/heads/integration', matching)
        self.assertIn('refs/heads/stable', matching)
        self.assertBlocked('git push origin :', cwd=repo)


class ValidReleaseRefTests(HookCase):
    main_branch = 'integration'
    release_branch = 'release+prod'

    def test_valid_git_branch_with_plus_is_protected(self):
        git(self.on_feature, 'check-ref-format', 'refs/heads/release+prod')
        self.assertBlocked('git push origin HEAD:release+prod')


if __name__ == "__main__":
    unittest.main()
