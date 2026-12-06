# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Trusted configuration, secret-free source exports and local Git delivery."""
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
import time

from workflow_controller import Effect, Incomplete, digest
from workflow_process import GuardedProcess


SECRET_GLOBS = ('.env*', '*.env', '.envrc', '.mcp.json', '.npmrc', '.pypirc', '.netrc',
                '*.pem', '*.key', '*.p8', '*.p12', '*.pfx', 'id_rsa*', 'id_ed25519*', 'id_ecdsa*',
                '.git-credentials', '.aws/*', '.docker/config.json', '.kube/config', '.config/gh/*',
                '.claude/notify.env', '.claude/settings*.json', '.claude/agent-kit.lock.json')
OMIT_PARTS = {'.git', '.codex', '.agents', 'node_modules', '__pycache__', '.venv', 'venv'}
KEY = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{0,79}$')


def safe_name(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise Incomplete('run and ticket identifiers must use letters, digits, underscores or hyphens')
    return value


def stop(process):
    if process.poll() is not None:
        process.wait()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=3)
    except ProcessLookupError:
        pass


def execute(argv, cwd, deadline, *, environment=None, input=None, check=True):
    remaining = deadline - time.time()
    if remaining <= 0:
        raise Incomplete('recorded run budget exhausted')
    process = GuardedProcess(list(argv), deadline=deadline, cwd=cwd, env=environment or host_environment(),
                               stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = process.communicate(input=input, timeout=remaining)
    except BaseException:
        stop(process)
        raise
    if check and process.returncode:
        # Do not echo arbitrary subprocess output into public reports or exception logs.
        raise Incomplete('host command failed (exit %s): %s' % (process.returncode, Path(argv[0]).name))
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


def host_environment():
    env = {key: os.environ[key] for key in ('HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL') if key in os.environ}
    env.update(PATH=os.environ.get('PATH', os.defpath), PYTHONDONTWRITEBYTECODE='1',
               GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0',
               GIT_AUTHOR_NAME='Workflow Host', GIT_AUTHOR_EMAIL='workflow@localhost',
               GIT_COMMITTER_NAME='Workflow Host', GIT_COMMITTER_EMAIL='workflow@localhost')
    return env


def git(root, *arguments, deadline=None, input=None, check=True):
    return execute(['git', '-c', 'core.hooksPath=/dev/null', *arguments], root,
                   deadline if deadline is not None else time.time() + 30, input=input, check=check).stdout


def secret_path(name, extra=()):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts:
        raise Incomplete('source path escapes its checkout')
    variants = [name]
    while True:
        original = re.sub(r'(?:\.pre-agent-kit(?:\.[0-9]+)?|\.bak|\.backup|\.old|\.swp|~)$', '', variants[-1])
        if original == variants[-1]:
            break
        variants.append(original)
    return any(fnmatch.fnmatch(candidate, pattern)
               for value in variants for pattern in (*SECRET_GLOBS, *extra)
               for candidate in ([PurePosixPath(value).name] if '/' not in pattern else
                                 ['/'.join(PurePosixPath(value).parts[index:])
                                  for index in range(len(PurePosixPath(value).parts))]))


def omitted(name):
    parts = PurePosixPath(name).parts
    return (any(part in OMIT_PARTS for part in parts) or
            any(parts[index:index + 2] in (('.claude', 'state'), ('.claude', 'handoffs'), ('.claude', 'symphony.json'))
                for index in range(len(parts) - 1)))


def excluded_path(name, paths):
    """Project-relative literal roots do not inherit credential-pattern suffix matching."""
    parts = PurePosixPath(name).parts
    for value in paths:
        target = PurePosixPath(value)
        if target.is_absolute() or '..' in target.parts or not target.parts:
            raise Incomplete('literal source exclusions must be relative files or directories')
        if parts[:len(target.parts)] == target.parts:
            return True
    return False


def exclude_scratch(root):
    """Keep the delivery index aligned with source exclusions, regardless of project ignore rules."""
    target = Path(root) / '.git/info/exclude'
    existing = target.read_text() if target.is_file() else ''
    lines = sorted(OMIT_PARTS - {'.git'})
    lines += ['**/.claude/state', '**/.claude/handoffs', '**/.claude/symphony.json']
    missing = [line for line in lines if line not in existing.splitlines()]
    if missing:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(existing + '\n' + '\n'.join(missing) + '\n')


def source_tree(root, revision):
    records = git(root, 'ls-tree', '-rz', '--full-tree', revision).split(b'\0')
    result = []
    for record in records:
        if not record:
            continue
        metadata, name = record.split(b'\t', 1)
        mode, kind, identity = metadata.decode().split()
        result.append((name.decode('utf-8', 'surrogateescape'), mode, kind, identity))
    return result


def snapshot(source, revision, destination, *, extra_globs=(), excluded_paths=(), deadline=None):
    """Export approved blobs; no clone or historical answer/credential store enters the worker."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.exists():
        raise Incomplete('snapshot destination already exists; resume the existing run instead')
    entries = source_tree(source, revision)
    selected = [entry for entry in entries if not omitted(entry[0]) and not secret_path(entry[0], extra_globs)
                and not excluded_path(entry[0], excluded_paths)]
    if not selected:
        raise Incomplete('source export is empty')
    for name, mode, kind, identity in selected:
        if kind != 'blob' or mode not in ('100644', '100755'):
            raise Incomplete('source snapshot requires regular files: ' + name)
    # One Git process exports the frozen blobs. Per-file subprocesses make large project setup
    # look stalled before Symphony can emit progress, and consume the original ticket budget.
    content = git(source, 'cat-file', '--batch', input=('\n'.join(entry[3] for entry in selected)+'\n').encode(), deadline=deadline)
    offset = 0
    destination.mkdir(parents=True)
    for name, mode, kind, identity in selected:
        end = content.find(b'\n', offset)
        header = content[offset:end].decode().split() if end >= 0 else []
        if len(header) != 3 or header[:2] != [identity, 'blob'] or not header[2].isdigit():
            raise Incomplete('source export did not return the requested frozen blob')
        size = int(header[2]); start = end + 1
        if content[start + size:start + size + 1] != b'\n':
            raise Incomplete('source export returned a partial blob')
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content[start:start + size])
        target.chmod(0o755 if mode == '100755' else 0o644)
        offset = start + size + 1
    git(destination, 'init', '-q', '-b', 'main', deadline=deadline)
    exclude_scratch(destination)
    git(destination, '--literal-pathspecs', 'add', '--force', '--pathspec-from-file=-', '--pathspec-file-nul',
        input=b'\0'.join(entry[0].encode('utf-8', 'surrogateescape') for entry in selected) + b'\0', deadline=deadline)
    git(destination, 'commit', '-qm', 'Prepared secret-free workflow baseline', deadline=deadline)
    return git(destination, 'rev-parse', 'HEAD', deadline=deadline).decode().strip()


def fingerprint(workspace, *, extra_globs=(), excluded_paths=()):
    """Hash tracked and intended untracked source and modes, excluding ignored build artifacts."""
    root = Path(workspace).resolve(strict=True)
    selected = {name.decode('utf-8', 'surrogateescape') for name in
                git(root, 'ls-files', '--cached', '--others', '--exclude-standard', '-z').split(b'\0') if name}
    result = hashlib.sha256()
    for directory, folders, files in os.walk(root, followlinks=False):
        relative = Path(directory).relative_to(root)
        kept = []
        for name in sorted(folders):
            path = relative / name
            if omitted(path.as_posix()) or path.as_posix() in ('.claude/state', '.claude/handoffs'):
                continue
            if (root / path).is_symlink():
                raise Incomplete('symlink in candidate source: ' + path.as_posix())
            kept.append(name)
        folders[:] = kept
        for name in sorted(files):
            path = relative / name
            if omitted(path.as_posix()):
                continue
            if excluded_path(path.as_posix(), excluded_paths):
                raise Incomplete('protected host input appeared in candidate: ' + path.as_posix())
            if secret_path(path.as_posix(), extra_globs):
                raise Incomplete('secret-bearing file appeared in candidate: ' + path.as_posix())
            target = root / path
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise Incomplete('candidate source must contain regular files')
            if path.as_posix() not in selected:
                continue  # ignored build output is never part of the delivered source tree
            encoded_name = path.as_posix().encode()
            result.update(len(encoded_name).to_bytes(8, 'big') + encoded_name)
            result.update(b'x' if info.st_mode & 0o111 else b'-')
            result.update(hashlib.sha256(target.read_bytes()).digest())
    return result.hexdigest()


def local_delivery(candidate, delivered, remote, expected, fingerprint_source, deadline, verify_delivered=None):
    """Built-in local provider; no configured remote from the source project is used."""
    candidate, delivered, remote = map(lambda path: Path(path).resolve(), (candidate, delivered, remote))
    if any(remote.is_relative_to(root) for root in (candidate, delivered)):
        raise Incomplete('local provider must be outside both worker and delivery checkouts')
    request = {'fingerprint': expected, 'destination': str(delivered), 'provider': str(remote)}

    def inspect(key, budget):
        if not remote.is_dir() or not (delivered / '.git').is_dir():
            return None
        ref = 'refs/heads/delivery/' + key
        exists = execute(['git', '--git-dir=' + str(remote), 'show-ref', '--verify', ref], remote.parent,
                         budget, check=False)
        if exists.returncode:
            return None
        revision = exists.stdout.decode().split()[0]
        if git(delivered, 'rev-parse', 'HEAD', deadline=budget).decode().strip() != revision:
            raise Incomplete('local provider and delivered checkout disagree')
        if fingerprint_source(delivered) != expected:
            raise Incomplete('delivered local source changed')
        return {'key': key, 'revision': revision, 'fingerprint': expected}

    def apply(key, budget):
        exclude_scratch(candidate)
        indexed = git(candidate, 'ls-files', '-z', deadline=budget).split(b'\0')
        if any(omitted(name.decode('utf-8', 'surrogateescape')) for name in indexed if name):
            raise Incomplete('excluded scratch is already in the candidate index; preserve it before a fresh delivery plan')
        if fingerprint_source(candidate) != expected:
            raise Incomplete('candidate changed before local delivery')
        if not remote.exists():
            git(remote.parent, 'init', '--bare', '-q', str(remote), deadline=budget)
        message = 'Verified workflow delivery ' + key
        if git(candidate, 'log', '-1', '--format=%B', deadline=budget).decode().strip() != message:
            # Project .gitignore negations can override host exclude metadata. Stage only the
            # verified source set, rather than allowing ignore precedence to define delivery.
            git(candidate, 'add', '--update', deadline=budget)
            untracked = git(candidate, 'ls-files', '--others', '--exclude-standard', '-z', deadline=budget).split(b'\0')
            allowed = [name for name in untracked if name and not omitted(name.decode('utf-8', 'surrogateescape'))]
            if allowed:
                git(candidate, '--literal-pathspecs', 'add', '--pathspec-from-file=-', '--pathspec-file-nul',
                    input=b'\0'.join(allowed) + b'\0', deadline=budget)
            git(candidate, 'commit', '--allow-empty', '-qm', message, deadline=budget)
        revision = git(candidate, 'rev-parse', 'HEAD', deadline=budget).decode().strip()
        if not delivered.exists():
            git(remote.parent, 'clone', '-q', '--no-hardlinks', str(candidate), str(delivered), deadline=budget)
        else:
            head = git(delivered, 'rev-parse', '--verify', 'HEAD', deadline=budget, check=False).decode().strip()
            if head != revision:
                # Preserve an interrupted partial checkout and reconstruct, never discard work.
                preserved = delivered.with_name(delivered.name + '.preserved-' + digest([head, key])[:12])
                number = 1
                while preserved.exists():
                    preserved = delivered.with_name(delivered.name + '.preserved-' + digest([head, key])[:12] + '.' + str(number))
                    number += 1
                delivered.rename(preserved)
                git(remote.parent, 'clone', '-q', '--no-hardlinks', str(candidate), str(delivered), deadline=budget)
        if fingerprint_source(delivered) != expected:
            raise Incomplete('local delivered checkout differs from reviewed candidate')
        if verify_delivered is not None:
            verify_delivered(delivered)
        git(candidate, 'push', str(remote), 'HEAD:refs/heads/delivery/' + key, deadline=budget)

    return Effect('local-delivery', request, inspect, apply,
                  lambda observed, intent: observed.get('fingerprint') == intent['fingerprint'], retry_safe=True)
