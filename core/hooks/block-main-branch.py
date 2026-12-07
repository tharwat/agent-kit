#!/usr/bin/env python3
# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""PreToolUse Bash hook: keep agents off the main branch.

Blocks (exit 2, reason on stderr):
  - `git commit` while the current branch is the main branch;
  - `git push` whose target is the main branch: `origin main`, `HEAD:main`,
    `refs/heads/main`, `+main`, `:main`, `--all`/`--mirror`, or a push with no
    refspec (or `HEAD`) while on main. Force flags make no difference: any
    push to main is blocked;
  - `gh pr merge --admin`.

Everything else is allowed (exit 0): paths such as `src/main.ts`,
`git checkout main`, `git pull`, `git fetch`, `git diff origin/main...HEAD`,
`gh pr create --base main`, `gh pr merge` without `--admin`, and commit
messages that mention "main".

The integration branch is the `MAIN_BRANCH` row of the Project facts table in
CLAUDE.md, defaulting to `main`. A configured `RELEASE_BRANCH` is protected too;
`none` leaves that role unconfigured. The hook reads git state locally, makes no
network calls, writes nothing, and fails open (exit 0 with a one-line stderr
note) on any internal error.
"""

import json
import fnmatch
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True  # never leave __pycache__ in .claude/hooks/
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import kit_facts
    import kit_shell
except ImportError:  # a partial install: fail open in main()
    kit_shell = kit_facts = None

DEFAULT_MAIN = "main"

def valid_branch(value):
    if not isinstance(value, str) or not value or value.startswith('-') or value == 'HEAD':
        return False
    return subprocess.run(['git', 'check-ref-format', 'refs/heads/' + value],
                          capture_output=True, timeout=5).returncode == 0


class Blocked(Exception):
    pass


# ---------------------------------------------------------------- main branch

def read_main_branch(cwd):
    value = kit_facts.fact(kit_facts.read_facts(cwd), "MAIN_BRANCH", DEFAULT_MAIN)
    return value if valid_branch(value) else DEFAULT_MAIN


def read_release_branch(cwd):
    value = kit_facts.fact(kit_facts.read_facts(cwd), "RELEASE_BRANCH", "none")
    return value if value.lower() != "none" and valid_branch(value) else None


def current_branch(directory):
    """Short name of the checked-out branch, or None (detached, not a repo, error)."""
    return kit_facts.current_branch(directory)


# ---------------------------------------------------------------- checks

def normalize_ref(ref):
    if ref.startswith("refs/heads/"):
        return ref[len("refs/heads/"):]
    return ref


def supports_push_groups(version):
    # Git 2.55 added explicit push groups; older Git treats the same name as one remote.
    match = re.search(r'\bgit version (\d+)\.(\d+)', version or '')
    if not match:
        raise Blocked('could not determine Git push-group support; verify the Git executable')
    return tuple(map(int, match.groups())) >= (2, 55)


def check_push(args, directory, main, branch_of=None, protected=(), config=None, resolve=None,
               remote_names=(), push_groups=False, group_config=None):
    branch_of = branch_of or current_branch
    config = config or (lambda key: [])
    resolve = resolve or (lambda value: value)
    group_config = group_config or (lambda name: config('remotes.' + name))
    protected = {main, *protected}
    positionals = []
    everything = False
    tags = False
    repo_option = None
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            positionals.extend(args[i + 1:])
            break
        if tok.startswith("-"):
            name = tok.split("=", 1)[0]
            if name in ("--all", "--mirror", "--branches"):
                everything = True
            if name == '--tags':
                tags = True
            if name == '--repo':
                repo_option = tok.split('=', 1)[1] if '=' in tok else (args[i + 1] if i + 1 < len(args) else None)
            if name in kit_shell.PUSH_OPTS_WITH_VALUE and "=" not in tok:
                i += 1
        else:
            positionals.append(tok)
        i += 1

    if everything:
        raise Blocked("`git push --all/--mirror` pushes every branch, including `%s`" % main)

    branch = branch_of(directory)

    def last(key, default=None):
        values = config(key)
        return values[-1] if values else default

    remote = (positionals[0] if positionals else repo_option) or (
        last('branch.' + branch + '.pushRemote') if branch else None) or last('remote.pushDefault') or (
        last('branch.' + branch + '.remote') if branch else None) or (
            remote_names[0] if len(remote_names) == 1 else 'origin')
    def push_remotes(name, visiting=()):
        members = [item for value in group_config(name)
                   for item in re.split(r'[ \t\n]+', value) if item]
        if not members:
            return [name]
        if len(members) == 1:
            return members  # Git handles a single member directly, without another group lookup.
        if name in visiting:
            raise Blocked('cyclic push group cannot be verified; use an explicit remote')
        return [target for member in members for target in push_remotes(member, (*visiting, name))]

    # Only an explicit repository argument expands groups; implicit defaults select one remote.
    remotes = push_remotes(remote) if push_groups and (positionals or repo_option) else [remote]

    def guard_destination(destination):
        for target in protected:
            if any(fnmatch.fnmatchcase(ref, destination)
                   for ref in (target, 'heads/' + target, 'refs/heads/' + target)):
                raise Blocked('`git push` targets protected branch `%s`' % target)

    for remote in remotes:
        mappings = config('remote.' + remote + '.push')
        if last('remote.' + remote + '.mirror', 'false').lower() in ('true', 'yes', 'on', '1'):
            raise Blocked('configured mirror push includes protected branches')
        refspecs = list(positionals[1:])
        if not refspecs and not tags:
            refspecs = mappings
            if not refspecs:
                mode = last('push.default', 'simple')
                if mode == 'matching':
                    refspecs = [':']
                elif mode in ('upstream', 'tracking'):
                    refspecs = config('branch.' + branch + '.merge') if branch else []
                elif mode != 'nothing' and branch:
                    refspecs = [branch]
        tag_name = False
        for spec in refspecs:
            if tag_name:
                tag_name = False
                continue
            if spec == 'tag':
                tag_name = True
                continue
            spec = spec.lstrip('+')
            if spec.startswith('^'):
                continue
            if spec == ':':
                raise Blocked('matching push refspec includes protected branches')
            if ':' in spec:
                _source, destination = spec.split(':', 1)
                guard_destination(destination or _source)
                continue
            source = ('refs/heads/' + branch if spec == 'HEAD' and branch else resolve(spec)) or spec
            # Git may supply the destination for an unqualified source from remote.<name>.push.
            destinations = []
            for mapping in mappings:
                mapping = mapping.lstrip('+')
                if ':' not in mapping or mapping.startswith('^'):
                    continue
                pattern, destination = mapping.split(':', 1)
                patterns = [pattern]
                if '*' not in pattern and pattern:
                    patterns.append(('refs/heads/' + branch if pattern == 'HEAD' and branch else resolve(pattern)) or pattern)
                for source_pattern in set(patterns):
                    for candidate in (source, spec):
                        match = re.fullmatch(re.escape(source_pattern).replace(r'\*', '(.*)'), candidate)
                        if match:
                            destinations.append(destination.replace('*', match.group(1)) if '*' in source_pattern else destination)
            for destination in destinations or [source]:
                guard_destination(destination)


def check_git(args, directory, main, branches=None, protected=()):
    """`branches` maps a directory to the branch an earlier command in this same tool call switched it to."""
    branches = {} if branches is None else branches

    original_directory = directory
    sub, rest, directory = kit_shell.git_split(args, directory)
    if sub not in ('commit', 'push', 'checkout', 'switch'):
        return
    prefix = args[:len(args) - len(rest) - 1]

    def query(*tail):
        return subprocess.run(['git', *prefix, *tail], cwd=original_directory,
                              capture_output=True, text=True, timeout=5)

    def read_git(*tail):
        result = query(*tail)
        return result.stdout.strip() if result.returncode == 0 else None

    key = read_git('rev-parse', '--absolute-git-dir') or os.path.normpath(directory)

    def branch_of(d):
        return branches[key] if key in branches else read_git('symbolic-ref', '--quiet', '--short', 'HEAD')

    def config(name):
        typed = ['--bool'] if name.startswith('remote.') and name.endswith('.mirror') else []
        result = query('config', *typed, '--get-all', name)
        if result.returncode not in (0, 1):
            raise Blocked('could not resolve the local push configuration; use an explicit verified destination')
        return result.stdout.splitlines() if result.returncode == 0 else []
    group_entries = None

    def group_config(name):
        nonlocal group_entries
        if group_entries is None:
            result = query('config', '--null', '--get-regexp', '^remotes[.]')
            if result.returncode not in (0, 1):
                raise Blocked('could not resolve local push groups; use an explicit verified destination')
            group_entries = [entry.partition('\n') for entry in result.stdout.split('\0') if entry]
        # Git compares group names against normalized config keys, preserving exact name case.
        return [value for key, separator, value in group_entries if separator and key == 'remotes.' + name]
    if sub == "commit":
        if "-h" in rest or "--help" in rest:
            return
        if branch_of(directory) in {main, *protected}:
            raise Blocked("`git commit` on `%s`" % branch_of(directory))
    elif sub == "push":
        check_push(rest, directory, main, branch_of, protected, config,
                   lambda value: read_git('rev-parse', '--symbolic-full-name', value),
                   (read_git('remote') or '').splitlines(),
                   supports_push_groups(read_git('--version')), group_config)
    elif sub in ("checkout", "switch"):
        actual_directory = read_git('rev-parse', '--show-toplevel') or directory
        target = kit_facts.switched_to(sub, rest, actual_directory, main)
        if target is not None:
            branches[key] = target or None


def check_gh(args):
    if len(args) >= 2 and args[0] == "pr" and args[1] == "merge" and "--admin" in args[2:]:
        raise Blocked("`gh pr merge --admin` bypasses branch protection (gate G4)")


def check_command(command, cwd, main, release=None):
    branches = {}
    protected = (release,) if release else ()
    for cmd in kit_shell.iter_commands(command, cwd):
        if cmd.prog == "git":
            check_git(list(cmd.args), cmd.cwd, main, branches, protected)
        elif cmd.prog == "gh":
            check_gh(list(cmd.args))


# ---------------------------------------------------------------- entry point

def main():
    try:
        raw = sys.stdin.read()
        event = json.loads(raw)
        if kit_shell is None or kit_facts is None:
            raise ImportError("kit_shell.py or kit_facts.py is missing")
        if event.get("tool_name") != "Bash":
            return 0
        command = (event.get("tool_input") or {}).get("command") or ""
        if not command.strip():
            return 0
        cwd = event.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        main_branch = read_main_branch(cwd)
        check_command(command, cwd, main_branch, read_release_branch(cwd))
        return 0
    except Blocked as exc:
        sys.stderr.write(
            "Blocked by the main-branch guard: %s. Work on a feature branch; /discharge merges through a PR "
            "after the owner's yes (gates G3/G4).\n" % exc
        )
        return 2
    except Exception as exc:  # fail open on anything unexpected
        sys.stderr.write("block-main-branch: could not check the command (%s); allowing it.\n" % type(exc).__name__)
        return 0


if __name__ == "__main__":
    sys.exit(main())
