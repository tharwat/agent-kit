#!/usr/bin/env python3
# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Configure and run the installed unattended workflow; no project adapter programming."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if not (HERE / 'workflow_controller.py').is_file():
    sys.path.insert(0, str(HERE.parents[2] / 'core/scripts'))

from workflow_controller import Check, Controller, Incomplete, digest
from workflow_codex import Budget, Runtime, configuration_metadata
from workflow_symphony import SymphonyHost
from workflow_process import GuardedProcess
from workflow_preflight import native_probe
from workflow_workspace import (execute, fingerprint, git, host_environment, local_delivery,
                                safe_name, secret_path, snapshot, stop, exclude_scratch, omitted, excluded_path)


CONFIG_NAME = '.claude/symphony.json'
SYMPHONY_RELEASE = {
    'bf204639b836d378f5d2ddb389f5d76602a62e9d1b115bdbefb07916848ae066': 'v0.0.3-linux_arm64',
    'ea35a04a54a6d37c0cafe3f195da871e47614a8c05765b90dbb4cac32e1435ee': 'v0.0.3-linux_x86_64',
    'b85d78b25cd5cacff92424416f6a3af7cafee5d675f56b5cd26d22d601c2026d': 'v0.0.3-macos_arm64',
    'e7db24d8b35d99a96b96db51e50c7974ab9a8ae06fd05abf6d03ead6bf183d90': 'v0.0.3-macos_x86_64',
}
MODULES = ('symphony_run.py', 'workflow_codex.py', 'workflow_workspace.py', 'workflow_symphony.py',
           'workflow_process.py', 'workflow_preflight.py', 'workflow_github.py')
RECORDS = ('triage.md', 'plan-check.json', 'inventory.json', 'self-review.md', 'post-op.md', 'review-rounds.md')


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.next')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def facts(project):
    path = Path(project) / 'CLAUDE.md'
    if not path.is_file():
        return {}
    hooks = HERE.parent / 'hooks' if (HERE.parent / 'hooks').is_dir() else HERE.parents[2] / 'core/hooks'
    sys.path.insert(0, str(hooks))
    import kit_facts
    text = path.read_text()
    result = {}
    for line in text.splitlines():
        match = kit_facts.FACT_ROW_RE.match(line.strip())
        if match and match[1] not in result:
            result[match[1]] = match[2].strip().strip('`').strip()
    commands = re.search(r'`TEST_COMMANDS`,[^\n]*\n\s*```[^\n]*\n(.*?)\n```', text, re.S)
    if commands:
        result['TEST_COMMANDS'] = commands[1]
    return result


def initial_config(project):
    values = facts(project)
    checks = []
    for line in values.get('TEST_COMMANDS', '').replace('<br>', '\n').splitlines():
        if ': ' in line:
            directory, command = line.split(': ', 1)
            checks.append({'name': 'tests-' + str(len(checks) + 1), 'directory': directory,
                           'argv': ['/bin/sh', '-c', command]})
    for name in ('TYPECHECK_COMMAND', 'BUILD_COMMAND', 'SYNTAX_CHECK_COMMAND'):
        value = values.get(name, 'none')
        if value.lower() != 'none' and '<file>' not in value:
            checks.append({'name': name.lower(), 'directory': '.', 'argv': ['/bin/sh', '-c', value]})
    return {'version': 1, 'integration_branch': values.get('MAIN_BRANCH', 'main'),
            'source_revision': None, 'run_root': '.claude/state/symphony/runs',
            'runtime': {'symphony': 'symphony', 'codex': 'codex', 'model': None, 'reasoning_effort': None,
                        'tool_roots': [], 'test_environment': {}},
            'checks': checks, 'tickets': [], 'optional_peer_review': False,
            'delivery': {'mode': 'local'}, 'ticket_seconds': 900, 'extra_secret_globs': [], 'dependency_roots': []}


def read_config(project, path=None):
    project = Path(project).resolve(strict=True)
    config_path = Path(path).resolve() if path else project / CONFIG_NAME
    config = json.loads(config_path.read_text())
    if config.get('version') != 1:
        raise Incomplete('unsupported unattended configuration version')
    if type(config.get('ticket_seconds', 900)) is not int or config.get('ticket_seconds', 900) <= 0:
        raise Incomplete('ticket_seconds must be a positive integer within the original run budget')
    if not isinstance(config.get('checks'), list) or not config['checks']:
        raise Incomplete('configure nonempty required checks before starting a run')
    names = set()
    for check in config['checks']:
        if (not isinstance(check, dict) or not isinstance(check.get('name'), str) or check['name'] in names or
                not isinstance(check.get('argv'), list) or not check['argv'] or
                not all(isinstance(item, str) and item for item in check['argv'])):
            raise Incomplete('each check needs a unique name and a nonempty command argument array')
        directory = Path(check.get('directory', '.'))
        if directory.is_absolute() or '..' in directory.parts:
            raise Incomplete('check directory must stay inside the candidate checkout')
        names.add(check['name'])
        if check.get('input_file'):
            protected = (project / check['input_file']).resolve(strict=True)
            if not protected.is_relative_to(project) or secret_path(protected.relative_to(project).as_posix(), config.get('extra_secret_globs', [])):
                raise Incomplete('protected check input must be a non-secret project file')
            check['input'] = protected.read_text()
            config.setdefault('source_exclude', []).append(protected.relative_to(project).as_posix())
    if not isinstance(config.get('tickets'), list) or not config['tickets']:
        raise Incomplete('add at least one local ticket input to the configuration')
    identities = set()
    for ticket in config['tickets']:
        safe_name(ticket.get('id'))
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9]*-[1-9][0-9]*', ticket['id']):
            raise Incomplete('local ticket identifiers must use a prefix and number, such as TASK-1')
        if ticket['id'] in identities or not isinstance(ticket.get('title'), str) or not ticket['title'].strip():
            raise Incomplete('tickets need unique identifiers and nonempty titles')
        identities.add(ticket['id'])
        path = (project / ticket.get('input', '')).resolve(strict=True)
        if not path.is_relative_to(project) or not path.is_file() or secret_path(path.relative_to(project).as_posix(), config.get('extra_secret_globs', [])):
            raise Incomplete('ticket input must be a local non-secret file inside the project')
    if config.get('delivery', {}).get('mode') not in ('local', 'github_pr'):
        raise Incomplete('supported delivery modes are local and github_pr; automatic hosted merge remains quality-gated')
    if config['delivery']['mode'] == 'github_pr':
        from workflow_github import policy
        policy(config)
        executable('gh')
    host_root = (project / config['run_root']).resolve()
    if project.is_relative_to(host_root):
        raise Incomplete('run root must not contain the source project')
    if host_root.is_relative_to(project):
        config.setdefault('source_exclude', []).append(host_root.relative_to(project).as_posix())
    return project, config


def executable(value):
    result = shutil.which(value)
    if not result:
        raise Incomplete('required executable is unavailable: ' + str(value))
    return str(Path(result).resolve())


def codex_executable(value, project):
    """Bind npm installations to the native executable, avoiding a mutable launcher payload."""
    launcher = Path(executable(value))
    if launcher.suffix != '.js':
        return str(launcher)
    package = launcher.parent.parent / 'package.json'
    if not package.is_file() or json.loads(package.read_text()).get('name') != '@openai/codex':
        raise Incomplete('use a native Codex executable or the supported official npm launcher')
    node = executable('node')
    # Match the official 0.166.0 launcher's package resolution, including its bundled fallback.
    resolve = '''const {createRequire}=require('node:module'),path=require('node:path'),fs=require('node:fs');
const cli=process.argv[1], req=createRequire(cli);
const targets={'linux:x64':['x86_64-unknown-linux-musl','@openai/codex-linux-x64'],
'linux:arm64':['aarch64-unknown-linux-musl','@openai/codex-linux-arm64'],
'darwin:x64':['x86_64-apple-darwin','@openai/codex-darwin-x64'],
'darwin:arm64':['aarch64-apple-darwin','@openai/codex-darwin-arm64']};
const [triple,pkg]=targets[process.platform+':'+process.arch]||[];
if(!triple)throw Error('unsupported Codex platform');
let vendor;try{vendor=path.join(path.dirname(req.resolve(pkg+'/package.json')),'vendor')}
catch{vendor=path.join(path.dirname(cli),'..','vendor')}
console.log(fs.realpathSync(path.join(vendor,triple,'bin','codex')));'''
    resolved = execute([node, '-e', resolve, str(launcher)], project, time.time() + 10).stdout.decode().strip()
    return executable(resolved)


def symphony_identity(path):
    identity = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if identity not in SYMPHONY_RELEASE:
        raise Incomplete('Symphony executable does not match a supported upstream v0.0.3 release checksum')
    return identity


def runtime_settings(project, config):
    requested = config['runtime']
    codex, symphony = codex_executable(requested.get('codex', 'codex'), project), executable(requested.get('symphony', 'symphony'))
    engine_hash = symphony_identity(symphony)
    # Explicit tool roots are capabilities, never convenient parent-directory grants.
    roots = [str(Path(sys.prefix).resolve()), '/usr', '/bin', '/sbin', '/lib', '/lib64',
             '/System/Library', '/opt/homebrew']
    node = shutil.which('node')
    if node:
        roots.append(str(Path(node).resolve().parent.parent))
    roots += requested.get('tool_roots', [])
    accepted = []
    for value in roots:
        path = Path(value).resolve()
        if not path.exists():
            continue
        if path == Path('/') or path == Path.home() or project.is_relative_to(path):
            raise Incomplete('runtime tool root would expose project or home data')
        if any(check.get('input_file') and (project / check['input_file']).resolve().is_relative_to(path)
               for check in config['checks']):
            raise Incomplete('protected check input conflicts with a tool read grant')
        if str(path) not in accepted:
            accepted.append(str(path))
    dependencies = []
    for item in config.get('dependency_roots', []):
        if not isinstance(item, dict) or not isinstance(item.get('destination'), str):
            raise Incomplete('dependency roots need source and destination; destination must be node_modules, .venv or venv')
        destination = Path(item['destination'])
        if destination.is_absolute() or '..' in destination.parts or destination.name not in ('node_modules', '.venv', 'venv'):
            raise Incomplete('dependency destination must be a relative dedicated dependency directory')
        relative = Path(item.get('source', ''))
        source = (project / relative).resolve(strict=True)
        if relative.is_absolute() or '..' in relative.parts or not source.is_relative_to(project) or source == project or not source.is_dir():
            raise Incomplete('dependency source must be a dedicated directory inside this project')
        if source.name not in ('node_modules', '.venv', 'venv'):
            raise Incomplete('only dedicated dependency directories may be granted read access')
        if any(entry['destination'] == item['destination'] for entry in dependencies):
            raise Incomplete('dependency destinations must be unique')
        denied = []
        for check in config['checks']:
            if check.get('input_file') and (project / check['input_file']).resolve().is_relative_to(source):
                raise Incomplete('protected check input conflicts with a dependency read grant')
        for directory, folders, files in os.walk(source, followlinks=False):
            for name in folders + files:
                path = Path(directory) / name
                if path.is_symlink():
                    resolved = path.resolve()
                    if not resolved.is_relative_to(source) and not any(resolved.is_relative_to(Path(root)) for root in accepted):
                        raise Incomplete('dependency symlink leaves its dedicated directory')
                if (secret_path(path.relative_to(project).as_posix(),
                                config.get('extra_secret_globs', []) + config.get('snapshot_exclude', [])) or
                        excluded_path(path.relative_to(project).as_posix(), config.get('source_exclude', []))):
                    denied.append(str(path))
                    denied.append(str(path.resolve()))
        dependencies.append({'source': str(source), 'destination': item['destination'], 'denied': denied})
    metadata = configuration_metadata()
    version = execute([codex, '--version'], project, time.time() + 10).stdout.decode().strip()
    if not re.search(r'\b0\.166\.0\b', version):
        raise Incomplete('this runtime currently supports Codex CLI 0.166.0; verify another version before enabling it')
    return {'codex': codex, 'symphony': symphony, 'symphony_sha256': engine_hash,
            'codex_sha256': hashlib.sha256(Path(codex).read_bytes()).hexdigest(),
            'host_roots': [str((project / config['run_root']).resolve())],
            'python': str(Path(sys.executable).resolve()),
            'path': os.pathsep.join(dict.fromkeys([str(Path(codex).parent), str(Path(sys.executable).resolve().parent),
                                                 *(str(Path(path).resolve().parent) for path in [node] if path),
                                                 '/usr/bin', '/bin', '/usr/sbin', '/sbin'])),
            'tool_roots': accepted, 'dependencies': dependencies, 'metadata': metadata, 'model': requested.get('model'),
            'reasoning_effort': requested.get('reasoning_effort'),
            'test_environment': requested.get('test_environment', {})}


def bundle(destination):
    destination.mkdir(parents=True)
    scripts = HERE if (HERE / 'workflow_controller.py').is_file() else HERE.parents[2] / 'core/scripts'
    hooks = HERE.parent / 'hooks' if (HERE.parent / 'hooks').is_dir() else HERE.parents[2] / 'core/hooks'
    inputs = [(HERE / name, name) for name in MODULES]
    inputs += [(scripts / 'workflow_controller.py', 'workflow_controller.py'),
               (scripts / 'kit-tools.mjs', 'kit-tools.mjs')]
    inputs += [(hooks / name, name) for name in ('check-record.py', 'kit_facts.py', 'kit_shell.py')]
    hashes = {}
    for source, name in inputs:
        content = source.read_bytes()
        (destination / name).write_bytes(content)
        hashes[name] = hashlib.sha256(content).hexdigest()
    write_json(destination / 'hashes.json', hashes)
    return hashes


def validate_bundle(control):
    expected = json.loads((control / 'hashes.json').read_text())
    for name, value in expected.items():
        if hashlib.sha256((control / name).read_bytes()).hexdigest() != value:
            raise Incomplete('host executable control changed: ' + name)
    return expected


@contextmanager
def repository_lock(root, identity=None):
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'repository.lock').open('a+') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Incomplete('another unattended run owns this project') from error
        try:
            stream.seek(0)
            stream.truncate(0)
            stream.write(json.dumps({'pid': os.getpid(), 'run': str(identity) if identity else None}))
            stream.flush()
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def create_run(project, config, name, seconds, sessions, turns):
    safe_name(name)
    if seconds <= 0 or sessions <= 0 or turns <= 0:
        raise Incomplete('run requires explicit positive time, session and turn budgets')
    root = (project / config['run_root']).resolve()
    directory = root / name
    if directory.exists():
        raise Incomplete('run already exists; resume it without extending the budget')
    # Resolve the committed integration base, leaving the original checkout and active work untouched.
    revision = config.get('source_revision') or 'refs/heads/' + config['integration_branch']
    base = git(project, 'rev-parse', '--verify', revision).decode().strip()
    settings = runtime_settings(project, config)
    preflight = native_probe(settings, project / '.claude/state/symphony/preflight')
    if config['delivery']['mode'] == 'github_pr':
        from workflow_github import preflight as github_preflight
        github_preflight(project, config, base, time.time() + 20)
    directory.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    controls = bundle(directory / 'control')
    started = time.time()
    record = {'version': 1, 'name': name, 'project': str(project), 'root': str(root), 'directory': str(directory),
              'source_revision': base, 'started': started, 'deadline': started + seconds,
              'max_sessions': sessions, 'max_turns': turns, 'configuration': config,
              'runtime': settings, 'control_hashes': controls, 'status': 'ready', 'input_hashes': {},
              'native_preflight': preflight}
    with sqlite3.connect(directory / 'queue.sqlite') as db:
        db.execute('CREATE TABLE queue (id TEXT PRIMARY KEY, position INTEGER, status TEXT, error TEXT)')
        for position, ticket in enumerate(config['tickets']):
            target = directory / 'inputs' / (ticket['id'] + '.md')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((project / ticket['input']).read_bytes())
            record['input_hashes'][ticket['id']] = hashlib.sha256(target.read_bytes()).hexdigest()
            db.execute('INSERT INTO queue VALUES(?,?,?,NULL)', (ticket['id'], position, 'ready'))
    record['policy'] = digest(record)
    write_json(directory / 'run.json', record)
    return directory


def repository_running(root, identity):
    path = Path(root) / 'repository.lock'
    if not path.is_file():
        return False
    with path.open('a+') as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            stream.seek(0)
            try:
                return json.loads(stream.read()).get('run') == str(identity)
            except (ValueError, TypeError):
                return None  # a lock exists but its controller identity is not yet readable
        fcntl.flock(stream, fcntl.LOCK_UN)
    return False


def read_run(directory):
    directory = Path(directory).resolve(strict=True)
    record = json.loads((directory / 'run.json').read_text())
    policy = record.pop('policy')
    if digest(record) != policy:
        raise Incomplete('recorded run configuration or budget changed')
    record['policy'] = policy
    if record['directory'] != str(directory):
        raise Incomplete('run directory changed; reconcile its stored paths before resuming')
    for name in ('codex', 'symphony'):
        if hashlib.sha256(Path(record['runtime'][name]).read_bytes()).hexdigest() != record['runtime'][name + '_sha256']:
            raise Incomplete('recorded runtime executable changed; reconcile the original run before resuming')
    if validate_bundle(directory / 'control') != record['control_hashes']:
        raise Incomplete('host executable manifest differs from the original run policy')
    for ticket, expected in record['input_hashes'].items():
        if hashlib.sha256((directory / 'inputs' / (ticket + '.md')).read_bytes()).hexdigest() != expected:
            raise Incomplete('recorded ticket input changed: ' + ticket)
    return record


def run_report(directory):
    record = read_run(directory)
    with sqlite3.connect(Path(directory) / 'queue.sqlite') as db:
        db.row_factory = sqlite3.Row
        tickets = [dict(row) for row in db.execute('SELECT * FROM queue ORDER BY position')]
    active = repository_running(Path(record['project']) / '.claude/state/symphony', directory)
    if active is False:
        for ticket in tickets:
            if ticket['status'] == 'running':
                ticket.update(recorded_status='running', status='incomplete',
                              error='controller stopped; resume reconciles preserved work within the original limits')
    complete = bool(tickets) and all(ticket['status'] == 'complete' for ticket in tickets)
    budget = Budget(Path(directory) / 'budget.sqlite', record['deadline'], record['max_sessions'], record['max_turns'])
    waiting = [ticket for ticket in tickets if ticket['status'] == 'waiting_on_owner']
    for ticket in waiting:
        question = Path(directory) / 'tickets' / ticket['id'] / 'question.json'
        if question.is_file():
            ticket['question'] = json.loads(question.read_text())
    return {'name': record['name'], 'status': 'complete' if complete else ('waiting_on_owner' if waiting else 'incomplete'), 'tickets': tickets,
            'deadline': record['deadline'], 'usage': budget.summary(), 'created_followups': 0,
            'delivery_mode': record['configuration']['delivery']['mode'],
            'outcome': ('ready_for_owner_review' if record['configuration']['delivery']['mode'] == 'github_pr'
                        else 'verified_local_delivery') if complete else 'unfinished',
            'process_running': active,
            'user_action': 'use answer with the ticket identifier and decision, then resume' if waiting else 'none'}


class WaitingOnOwner(Incomplete):
    pass


class Interrupted(Incomplete):
    pass


def finish_owner_answer(record, identity):
    """Reconcile a durable answer before queue scheduling; caller holds the repository lock."""
    root = Path(record['directory']) / 'tickets' / identity
    pending = root / 'answer-pending.json'
    intent = json.loads(pending.read_text())
    sequence, entry = intent['sequence'], intent['entry']
    decisions = root / 'decisions.json'
    history = json.loads(decisions.read_text()) if decisions.is_file() else []
    if len(history) == sequence - 1:
        history.append(entry)
        write_json(decisions, history)
    elif len(history) != sequence or history[-1] != entry:
        raise Incomplete('recorded owner-answer intent conflicts with decision history')
    ticket = next(item for item in record['configuration']['tickets'] if item['id'] == identity)
    adapter = Ticket(record, ticket, refresh_decisions=True)
    controller = adapter.factory()
    try:
        if controller.db.execute('SELECT 1 FROM effects WHERE run=?', (identity,)).fetchone():
            raise Incomplete('delivery intent already exists; a scope-changing answer needs a separately authorized new run')
        controller.adopt_candidate(identity, adapter.source_fingerprint(adapter.workspace))
        controller.db.execute('UPDATE runs SET review=NULL WHERE id=?', (identity,))
        controller.db.execute('UPDATE workflow SET stage=NULL,pending=NULL,error=NULL,feedback=NULL WHERE run=?', (identity,))
        controller.event(identity, owner_decision=sequence, retriage_required=True)
    finally:
        controller.close()
    archive = root / 'decision-history' / str(sequence)
    archive.mkdir(parents=True, exist_ok=True)
    for name in ('contract.json', 'contract-review.json', 'contract-intent.json'):
        source = root / name
        if source.is_file():
            source.replace(archive / name)
    question = root / 'question.json'
    if question.is_file():
        question.replace(root / ('question-answered-' + str(sequence) + '.json'))
    with sqlite3.connect(Path(record['directory']) / 'queue.sqlite') as db:
        db.execute('UPDATE queue SET status=?,error=NULL WHERE id=?', ('ready', identity))
    pending.replace(archive / 'answer.json')
    return {'ticket': identity, 'status': 'decision_recorded', 'deadline': adapter.deadline,
            'user_action': 'resume the original run; original budgets remain in force'}


def answer_ticket(directory, identity, text):
    """Record an operator decision without altering original inputs, limits or source history."""
    record = read_run(directory)
    if not isinstance(text, str) or not text.strip():
        raise Incomplete('supply the concrete decision with --text')
    safe_name(identity)
    with repository_lock(Path(record['project']) / '.claude/state/symphony', directory):
        root = Path(directory) / 'tickets' / identity
        pending = root / 'answer-pending.json'
        if pending.is_file():
            if json.loads(pending.read_text())['entry']['answer'] != text.strip():
                raise Incomplete('a different owner answer is already recorded; resume its pending transition first')
            return finish_owner_answer(record, identity)
        with sqlite3.connect(Path(directory) / 'queue.sqlite') as db:
            row = db.execute('SELECT status FROM queue WHERE id=?', (identity,)).fetchone()
            if row is None or row[0] != 'waiting_on_owner':
                raise Incomplete('only a ticket with a recorded missing decision can be answered')
            with sqlite3.connect(root / 'journal.sqlite') as journal:
                limit = journal.execute('SELECT deadline FROM runs WHERE id=?', (identity,)).fetchone()
                if limit is None or time.time() >= limit[0]:
                    raise Incomplete('original ticket budget expired; preserve the answer for a separately authorized new run')
                if journal.execute('SELECT 1 FROM effects WHERE run=?', (identity,)).fetchone():
                    raise Incomplete('delivery intent already exists; a scope-changing answer needs a separately authorized new run')
            question = root / 'question.json'
            if not question.is_file():
                raise Incomplete('recorded question is missing; reconcile the ticket before resuming')
            decisions = root / 'decisions.json'
            history = json.loads(decisions.read_text()) if decisions.is_file() else []
            write_json(pending, {'sequence': len(history) + 1, 'entry': {
                'question': json.loads(question.read_text()), 'answer': text.strip(), 'time': time.time()}})
        return finish_owner_answer(record, identity)


def contract_rows(text):
    return [line.rsplit('|', 2)[0].strip() for line in text.splitlines() if re.match(r'^\|\s*C[0-9]+\s*\|', line)]


def contract_intent(text):
    return ['|'.join(line.strip().strip('|').split('|')[:8]).strip()
            for line in text.splitlines() if re.match(r'^\|\s*C[0-9]+\s*\|', line)]


class Ticket:
    """The concrete adapter used by both a one-ticket invocation and every queue entry."""
    def __init__(self, run, ticket, *, refresh_decisions=False):
        self.run, self.ticket = run, ticket
        self.root = Path(run['directory']) / 'tickets' / ticket['id']
        self.workspace = Path(run['directory']) / 'workspaces' / ticket['id']
        self.delivered = self.root / 'delivered'
        self.control = Path(run['directory']) / 'control'
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = run['configuration']
        self.budget = Budget(Path(run['directory']) / 'budget.sqlite', run['deadline'], run['max_sessions'], run['max_turns'])
        exclusions = self.config.get('extra_secret_globs', []) + self.config.get('snapshot_exclude', [])
        literals = self.config.get('source_exclude', [])
        self.source_fingerprint = lambda root: fingerprint(root, extra_globs=exclusions, excluded_paths=literals)
        if self.workspace.exists() and not (self.root / 'baseline.json').is_file():
            # No worker is launched until baseline.json is durable. Preserve partial exports.
            preserved = self.workspace.with_name(self.workspace.name + '.partial-' + str(time.time_ns()))
            self.workspace.rename(preserved)
        if not self.workspace.exists():
            snapshot(run['project'], run['source_revision'], self.workspace,
                     extra_globs=exclusions, excluded_paths=literals, deadline=run['deadline'])
            baseline = git(self.workspace, 'rev-parse', 'HEAD').decode().strip()
            git(self.workspace, 'update-ref', 'refs/remotes/origin/' + self.config['integration_branch'], baseline)
            git(self.workspace, 'checkout', '-qb', 'feature/' + ticket['id'].lower() + '-unattended')
            exclude_scratch(self.workspace)
            write_json(self.root / 'baseline.json', {'snapshot': baseline, 'source': run['source_revision']})
        self.state = self.workspace / '.claude/state' / ticket['id']
        self.state.mkdir(parents=True, exist_ok=True)
        self.attach_dependencies(self.workspace)
        source_input = Path(run['directory']) / 'inputs' / (ticket['id'] + '.md')
        self.input_hash = hashlib.sha256(source_input.read_bytes()).hexdigest()
        target = self.state / 'ticket.md'
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != self.input_hash:
            raise Incomplete('protected ticket input changed in the worker checkout')
        if not target.exists():
            target.write_bytes(source_input.read_bytes())
        decisions = self.root / 'decisions.json'
        history = json.loads(decisions.read_text()) if decisions.is_file() else []
        decision_text = '# Recorded product decisions\n\n' + ''.join(
            'Question: ' + item['question']['question'] + '\nAnswer: ' + item['answer'] + '\n\n' for item in history)
        projection = self.state / 'decisions.md'
        if not projection.exists() or refresh_decisions:
            projection.write_text(decision_text)
        elif projection.read_text() != decision_text:
            raise Incomplete('protected product decisions changed in the worker checkout')
        self.settings = dict(run['runtime'], workspace=str(self.workspace), control=str(self.root),
            budget_database=str(self.budget.path), deadline=run['deadline'], max_sessions=run['max_sessions'],
            max_turns=run['max_turns'], worker_key=ticket['id'] + ':implementation',
            protected=['AGENTS.md', 'CLAUDE.md', 'CLAUDE.kit.md', '.claude/commands', '.claude/rules',
                       '.claude/scripts', '.claude/hooks', '.gitignore', '.claude/state/' + ticket['id'] + '/ticket.md',
                       '.claude/state/' + ticket['id'] + '/decisions.md',
                       *self.config.get('protected_paths', [])])
        self.protection = self.root / 'protected.json'
        if not self.protection.exists() or refresh_decisions:
            if refresh_decisions and self.protection.exists():
                previous = json.loads(self.protection.read_text())
                current = self.protected_hashes()
                decision_path = '.claude/state/' + ticket['id'] + '/decisions.md'
                if any(current[name] != value for name, value in previous.items() if name != decision_path):
                    raise Incomplete('protected workflow source changed before the operator decision')
            write_json(self.protection, self.protected_hashes())
        self.settings['fingerprint'] = self.source_fingerprint
        self.runtime = Runtime(self.settings, self.budget)
        self.checks = [Check(item['name'], tuple(item['argv']), item.get('directory', '.'), item.get('input'))
                       for item in self.config['checks']]
        spec = importlib.util.spec_from_file_location('host_record_check', self.control / 'check-record.py')
        self.records = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(self.control))
        spec.loader.exec_module(self.records)
        self.deadline = min(run['deadline'], time.time() + self.config.get('ticket_seconds', 900))
        self.host = TicketHost(self)
        controller = self.factory()
        try:
            self.deadline = controller.state(ticket['id'])['deadline']
        finally:
            controller.close()
        self.settings['execution_deadline'] = self.deadline

    def factory(self):
        if validate_bundle(self.control) != self.run['control_hashes']:
            raise Incomplete('host executable manifest changed')
        if hashlib.sha256((self.state / 'ticket.md').read_bytes()).hexdigest() != self.input_hash:
            raise Incomplete('protected ticket input changed')
        if self.protected_hashes() != json.loads(self.protection.read_text()):
            raise Incomplete('protected workflow source changed')
        self.attach_dependencies(self.workspace)
        return Controller(self.root / 'journal.sqlite', self.source_fingerprint, self.checks,
            self.runtime.environment(), launcher=self.runtime.launcher, process_factory=GuardedProcess,
            policy_id=digest([self.run['policy'], self.ticket['id'], self.input_hash]))

    def attach_dependencies(self, root):
        for entry in self.run['runtime'].get('dependencies', []):
            path = Path(root) / entry['destination']
            if path.is_symlink():
                if str(path.resolve()) != entry['source']:
                    raise Incomplete('dependency link changed')
            elif path.exists():
                raise Incomplete('dependency destination already contains source; preserve it before configuring a dependency root')
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(entry['source'], target_is_directory=True)
        # Host-only ignore metadata keeps dependency links out of all delivered source.
        exclude = Path(root) / '.git/info/exclude'
        text = exclude.read_text() if exclude.is_file() else ''
        for entry in self.run['runtime'].get('dependencies', []):
            line = '/' + entry['destination']
            if line not in text.splitlines():
                text += '\n' + line + '\n'
        exclude.write_text(text)

    def protected_hashes(self):
        result = {}
        for name in self.settings['protected']:
            root = self.workspace / name
            if not root.exists():
                result[name] = None
                continue
            paths = sorted(root.rglob('*')) if root.is_dir() else [root]
            entries = []
            for path in paths:
                if path.is_symlink():
                    raise Incomplete('symlink in protected workflow source')
                if path.is_file():
                    entries.append([str(path.relative_to(self.workspace)), hashlib.sha256(path.read_bytes()).hexdigest()])
            result[name] = digest(entries)
        return result

    def diff_fingerprint(self):
        self.source_fingerprint(self.workspace)
        exclude_scratch(self.workspace)
        names = git(self.workspace, 'ls-files', '--others', '--exclude-standard', '-z').split(b'\0')
        for name in names:
            if name and not omitted(name.decode('utf-8', 'surrogateescape')):
                git(self.workspace, 'add', '-N', '--', name.decode('utf-8', 'surrogateescape'))
        response = execute(['node', str(self.control / 'kit-tools.mjs'), 'fingerprint', '--base',
                            'origin/' + self.config['integration_branch']], self.workspace, self.run['deadline'], check=False)
        if response.returncode:
            if b'empty diff' in response.stderr:
                return 'none (no reviewable change)'
            raise Incomplete('cannot establish the candidate diff fingerprint')
        return response.stdout.decode().strip()

    def validate_stage(self, stage, workspace, ticket):
        record = self.state / {'triage': 'triage.md', 'operate': 'self-review.md', 'post-op': 'post-op.md'}[stage]
        if not record.is_file():
            raise Incomplete('stage record is missing: ' + record.name)
        text = record.read_text()
        if stage == 'triage':
            errors = self.records.problems(str(workspace), 'triage', ticket)
            if errors:
                raise Incomplete('; '.join(errors))
            approved = self.root / 'contract.json'
            if not approved.exists():
                controller = self.factory()
                try:
                    controller.current(ticket)  # implementation cannot precede the frozen plan
                finally:
                    controller.close()
                review_path = self.root / 'contract-review.json'
                proposed = self.root / 'contract-intent.json'
                intent = {'rows': contract_intent(text), 'plan_check': json.loads((self.state / 'plan-check.json').read_text())}
                if proposed.exists() and json.loads(proposed.read_text()) == intent:
                    review = json.loads(review_path.read_text())
                else:
                    controller = self.factory()
                    try:
                        prior = [dict(row) for row in controller.db.execute('SELECT * FROM findings WHERE run=?', (ticket,))]
                        review = self.runtime.review(workspace, prior, self.deadline, ticket + ':contract',
                            contract=self.review_context(text), mode='contract')
                        write_json(review_path, review)
                        # Baseline defects belong to implementation. Persist every report before
                        # deciding plan readiness; pre-code review never grants code approval.
                        for finding in review['findings']:
                            identity = finding['id']
                            if not controller.db.execute('SELECT 1 FROM findings WHERE run=? AND id=?', (ticket, identity)).fetchone():
                                identity = 'contract-' + digest({key: value for key, value in finding.items() if key != 'id'})[:16]
                            controller.db.execute('INSERT OR REPLACE INTO findings VALUES(?,?,?,?)',
                                (ticket, identity, 'unresolved', json.dumps({'phase': 'contract', 'report': finding})))
                            path = self.root / 'repairs' / (digest(identity) + '.json')
                            write_json(path, {'id': identity, 'report': finding, 'status': 'unresolved',
                                             'organization': 'separate repair'})
                        controller.event(ticket, contract_review=review)
                    finally:
                        controller.close()
                    if review.get('plan_status') != 'ready' or review.get('plan_issues') != []:
                        raise Incomplete('revise the proposed plan: ' + '; '.join(review.get('plan_issues', [])))
                    write_json(proposed, intent)
                if any(vector not in text for vector in review['vectors']):
                    raise Incomplete('incorporate the independent contract vectors into triage.md, then request triage again')
                write_json(approved, {'rows': contract_rows(text), 'vectors': review['vectors'], 'plan_check': intent['plan_check']})
            elif contract_rows(text) != json.loads(approved.read_text())['rows']:
                raise Incomplete('the frozen acceptance contract changed')
        else:
            frozen = json.loads((self.root / 'contract.json').read_text())
            if contract_rows((self.state / 'triage.md').read_text()) != frozen['rows']:
                raise Incomplete('acceptance requirements changed after triage')
            if json.loads((self.state / 'plan-check.json').read_text()) != frozen['plan_check']:
                raise Incomplete('the approved plan-check changed after triage')
            current = self.diff_fingerprint()
            if stage == 'operate':
                errors = [] if current.startswith('none ') else self.records.problems(str(workspace), 'operate', ticket)
                last = re.findall(r'^Fingerprint:\s*(.+)$', text, re.M)
                if not last or last[-1].strip() != current:
                    errors.append('self-review does not cover the candidate diff')
            else:
                errors = self.records.gate_problems(text, current, 'clean', independent_pending=True)
                rounds = self.state / 'review-rounds.md'
                if rounds.is_file():
                    reported = rounds.read_text()
                    if len(reported) > 262144:
                        raise Incomplete('review record exceeds the supported evidence size')
                    controller = self.factory()
                    try:
                        for identity in set(re.findall(r'\bR[0-9]+-[0-9]+\b', reported)):
                            controller.db.execute('INSERT OR IGNORE INTO findings VALUES(?,?,?,?)',
                                (ticket, identity, 'unresolved', json.dumps({'worker_report': reported})))
                    finally:
                        controller.close()
            if errors:
                raise Incomplete('; '.join(errors))
            if stage == 'operate' and not (self.root / 'first-draft.json').exists():
                patch = git(self.workspace, 'diff', '--binary', 'HEAD')
                (self.root / 'first-draft.patch').write_bytes(patch)
                write_json(self.root / 'first-draft.json', {'fingerprint': self.source_fingerprint(workspace),
                                                         'diff_fingerprint': current, 'time': time.time()})
        return True

    def review_context(self, triage):
        return ('Original immutable ticket request:\n' + (self.state / 'ticket.md').read_text() +
                '\nRecorded owner decisions:\n' + (self.state / 'decisions.md').read_text() +
                '\nProposed acceptance contract and proof:\n' + triage +
                '\nPlan-check record:\n' + (self.state / 'plan-check.json').read_text())

    def review(self, workspace, prior, deadline, key):
        contract = self.review_context((self.state / 'triage.md').read_text())
        if ':review:' in key:
            controller = self.factory()
            try:
                cached = controller.current(self.ticket['id'])['review']
            finally:
                controller.close()
            if cached is not None:
                cached = json.loads(cached)
                if cached.get('review_mode') == 'final':
                    return cached
        prior_reports = []
        for row in prior:
            try:
                detail = json.loads(row['evidence'])
            except (ValueError, TypeError):
                detail = {'previous_evidence': row['evidence']}
            prior_reports.append({'id': row['id'], 'status': row['status'], 'report': detail})
        result = self.runtime.review(workspace, prior_reports, deadline, key, contract=contract)
        for finding in result['findings']:
            identity = finding.get('id') or digest(finding)
            path = self.root / 'repairs' / (digest(identity) + '.json')
            if not path.exists():
                write_json(path, {'id': identity, 'report': finding, 'status': 'unresolved',
                                  'organization': 'separate repair' if finding.get('origin') == 'pre-existing' else 'ticket repair'})
        for resolution in result['resolutions']:
            path = self.root / 'repairs' / (digest(resolution['id']) + '.json')
            if path.exists():
                repair = json.loads(path.read_text())
                repair.update(resolution)
                write_json(path, repair)
        return result

    def effects(self):
        controller = self.factory()
        try:
            current = controller.current(self.ticket['id'])
            expected, deadline = current['fingerprint'], current['deadline']
        finally:
            controller.close()
        if self.config['delivery']['mode'] == 'local':
            return [local_delivery(self.workspace, self.delivered, self.root / 'provider.git', expected,
                                   self.source_fingerprint, deadline, verify_delivered=self.verify_delivered)]
        from workflow_github import github_effects
        return github_effects(self, expected, deadline)

    def verify_delivered(self, root):
        self.attach_dependencies(root)
        controller = self.factory()
        try:
            controller.verify(self.ticket['id'], root, 'before-publication')
        finally:
            controller.close()

    def review_accepted(self, report):
        """Write the manual-session rendering only after the host accepted actual review evidence."""
        controller = self.factory()
        try:
            current = controller.current(self.ticket['id'])
            findings = [dict(row) for row in controller.db.execute('SELECT * FROM findings WHERE run=?', (self.ticket['id'],))]
        finally:
            controller.close()
        diff = self.diff_fingerprint()
        text = (self.state / 'post-op.md').read_text()
        lines = []
        for line in text.splitlines():
            if line.strip().startswith('| Code review'):
                line = '| Code review | ✅ Clear | host-validated independent review on ' + current['fingerprint'] + ' |'
            if not line.startswith(('Fingerprint:', 'Result:')):
                lines.append(line)
        (self.state / 'post-op.md').write_text('\n'.join(lines) + '\nFingerprint: ' + diff + '\nResult: clean\n')
        review = {'status': 'complete', 'independent': True, 'fingerprint': diff,
                  'evidence': 'host-owned validated review of source ' + current['fingerprint']}
        if diff.startswith('none '):
            review = {'status': 'not_required'}
        write_json(self.state / 'completion.json', {'fingerprint': diff, 'review': review,
            'findings': [{'id': finding['id'], 'status': finding['status'], 'evidence': finding['evidence']} for finding in findings]})
        problems = self.records.problems(str(self.workspace), 'post-op', self.ticket['id'])
        if problems:
            raise Incomplete('; '.join(problems))


class TicketHost(SymphonyHost):
    def __init__(self, ticket):
        self.adapter = ticket
        deadline = min(ticket.run['deadline'], time.time() + ticket.config.get('ticket_seconds', 900))
        super().__init__(ticket.factory, ticket.ticket['id'], ticket.workspace, ticket.delivered,
            ticket.review, ticket.effects, deadline, title=ticket.ticket['title'],
            description=(ticket.state / 'ticket.md').read_text(), validate_stage=ticket.validate_stage,
            peer_reviewer=ticket.review if ticket.config.get('optional_peer_review') else None,
            review_accepted=ticket.review_accepted)

    def status(self):
        result = super().status()
        pending_question = self.adapter.root / 'question.json'
        if pending_question.exists():
            result.update(status='waiting_on_owner', state='Waiting', question=json.loads(pending_question.read_text()))
        contract_review = self.adapter.root / 'contract-review.json'
        if contract_review.exists() and result['stage'] in (None, 'triage'):
            result['contract_review'] = json.loads(contract_review.read_text())
            if not result.get('latest_feedback'):
                result['latest_feedback'] = result['contract_review']
        return result

    def graphql(self, payload):
        query = payload.get('query', '')
        if 'trialFingerprint' in query:
            return {'data': {'trialFingerprint': self.adapter.diff_fingerprint()}}
        if 'trialQuestion' in query:
            variables = payload.get('variables') or {}
            if self.status().get('pending'):
                return {'errors': [{'message': 'wait for the active host check before parking the ticket'}]}
            question = variables.get('question')
            if not isinstance(question, str) or not question.strip():
                return {'errors': [{'message': 'a concrete missing product decision is required'}]}
            write_json(self.adapter.root / 'question.json', {'question': question, 'options': variables.get('options', []),
                       'context': variables.get('context', ''), 'time': time.time()})
            return {'data': {'trialQuestion': {'status': 'waiting_on_owner'}}}
        return super().graphql(payload)


def workflow_text(ticket, port, token, proxy_config):
    run = ticket.run
    command = shlex.join([run['runtime']['python'], '-B', str(ticket.control / 'symphony_run.py'),
                          'worker-proxy', str(proxy_config)])
    return '\n'.join([
        '---', 'tracker:', '  kind: linear', '  provider:',
        '    endpoint: ' + json.dumps('http://127.0.0.1:' + str(port) + '/graphql'),
        '    api_key: ' + json.dumps('Bearer ' + token), '    project_slug: local-workflow',
        '  active_states: [Todo, In Progress]', '  terminal_states: [Cancelled]',
        '  required_labels: [local-workflow]', 'polling:', '  interval_ms: 1000',
        'workspace:', '  root: ' + json.dumps(str(Path(run['directory']) / 'workspaces')),
        'agent:', '  max_concurrent_agents: 1', '  max_turns: ' + str(run['max_turns']),
        'codex:', '  command: ' + json.dumps(command), '  approval_policy: never',
        '  thread_sandbox: workspace-write', '  read_timeout_ms: 60000',
        '  turn_timeout_ms: ' + str(max(1, int(ticket.deadline - time.time())) * 1000),
        '  stall_timeout_ms: 120000', '---',
        '<!-- Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License). -->',
        'Ticket {{ issue.identifier }}: {{ issue.title }}', '{{ issue.description }}',
        'Read AGENTS.md, CLAUDE.md and the installed commands. Follow triage, operate, post-op, optional peer review, discharge continuously.',
        'This is an isolated checkout. No live services, tracker writes, commit, push, merge or secret files. The host performs delivery.',
        'Ticket ops read .claude/state/' + ticket.ticket['id'] + '/ticket.md; proposed comments go to that directory/outbox.md.',
        'Read .claude/state/' + ticket.ticket['id'] + '/decisions.md for owner answers. Do not ask an answered question again.',
        'Use installed core command records. The host runs independent pre-code contract review and final Codex review; never start a nested reviewer or claim its result.',
        'Use linear_graphql with `mutation TrialStage($stage: String!, $note: String!) { trialStage(stage: $stage, note: $note) { status stage message } }`.',
        'Stage order: triage, operate, post-op, peer-review, discharge. Write each stage record before requesting it.',
        'Read authoritative status with `query { trialStatus }`. Work is asynchronous; while checking poll after 5 seconds and do not edit source.',
        'Use `query { trialFingerprint }` before writing each self-review Fingerprint line; the host handles intended new files and frozen base refs.',
        'Do not fetch origin or change source-control metadata; the trusted host prepared the integration base.',
        'A rejected or repair-required stage is incomplete: inspect error, latest_feedback and verification_failures, reproduce and repair, then retry the stage.',
        'After any code repair or stale review, update self-review and gates and request post-op again, including after optional peer review.',
        'Every confirmed defect, including discovered pre-existing bugs, requires repair and verification. No follow-up tickets or silent omissions.',
        'For post-op write all gate rows, with Code review pending host verification. Independent review and required check evidence are collected by the host.',
        'Request peer-review after post-op: the host records the configured optional review or explicit skip. Then request discharge.',
        'For an actually missing product decision use `mutation TrialQuestion($question: String!) { trialQuestion(question: $question) { status } }`, then stop this ticket.',
        'Only host status complete establishes authorized delivery. Never end merely to announce the next executable stage.',
    ]) + '\n'


def execute_ticket(run, description):
    import secrets
    adapter = Ticket(run, description)
    if str(adapter.host.status().get('error') or '').startswith('delivery dependency failed:'):
        adapter.host.request('discharge', 'Reconcile a recorded delivery dependency before resuming implementation.')
    # Reconcile durable host work before another implementation runtime can be launched.
    adapter.host.resume()
    last_recovery_report = 0
    while adapter.host.status().get('pending'):
        if time.time() >= adapter.deadline:
            raise Incomplete('original ticket deadline exhausted during recovery')
        if time.time() - last_recovery_report >= 30:
            print(json.dumps({'ticket': description['id'], 'status': 'reconciling persisted host work',
                              'user_action': 'none'}), flush=True)
            last_recovery_report = time.time()
        time.sleep(0.05)
    if adapter.host.status()['status'] == 'complete':
        return
    if adapter.host.status()['status'] == 'waiting_on_owner':
        raise WaitingOnOwner('a recorded product decision is missing')
    if str(adapter.host.status().get('error') or '').startswith('delivery dependency failed:'):
        raise Incomplete(adapter.host.status()['error'])
    token = secrets.token_urlsafe(32)
    server = adapter.host.server(token)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    settings = {key: value for key, value in adapter.settings.items() if key != 'fingerprint'}
    proxy_config = adapter.root / 'worker.json'
    write_json(proxy_config, settings)
    path = adapter.root / 'WORKFLOW.md'
    path.write_text(workflow_text(adapter, server.server_address[1], token, proxy_config))
    environment = adapter.runtime.environment()
    environment['SYMPHONY_INSTALL_DIR'] = str(adapter.root / 'engine-install')
    log = (adapter.root / 'engine.log').open('ab')
    process = None
    previous, last_report = None, 0
    try:
        process = GuardedProcess([run['runtime']['symphony'],
            '--i-understand-that-this-will-be-running-without-the-usual-guardrails',
            '--logs-root', str(adapter.root / 'engine-logs'), str(path)], deadline=adapter.deadline,
            cwd=adapter.root, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        while time.time() < adapter.deadline:
            state = adapter.host.status()
            summary = (state['stage'], state['status'], state.get('error'))
            if summary != previous or time.time() - last_report >= 30:
                print(json.dumps({'ticket': description['id'], 'stage': state['stage'], 'status': state['status'],
                                  'error': state.get('error'), 'user_action': 'answer the recorded product question' if state['status'] == 'waiting_on_owner' else 'none'}), flush=True)
                previous, last_report = summary, time.time()
            if state['status'] == 'complete':
                # Let the already-running turn emit its last usage/turn event; never launch another turn.
                grace = min(adapter.deadline, time.time() + 2)
                while time.time() < grace:
                    with adapter.budget.connect() as db:
                        worker = db.execute('SELECT status FROM model_requests WHERE key=?',
                                            (description['id'] + ':implementation',)).fetchone()
                    if worker is None or worker[0] == 'idle' or process.poll() is not None:
                        break
                    time.sleep(0.05)
                write_json(adapter.root / 'delivery.json', state)
                return
            if state['status'] == 'waiting_on_owner':
                raise WaitingOnOwner(state['question']['question'])
            if str(state.get('error') or '').startswith('delivery dependency failed:'):
                raise Incomplete(state['error'])
            if process.poll() is not None:
                raise Incomplete('Symphony exited before verified completion; work and session identity are preserved')
            time.sleep(0.5)
        raise Incomplete('recorded run budget exhausted; unfinished work is preserved')
    finally:
        if process is not None:
            stop(process)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        if adapter.host.thread is not None:
            adapter.host.thread.join(timeout=max(0, min(5, adapter.deadline - time.time())))
        log.close()


def supervise(directory):
    # Defined below with the concrete ticket adapter; all queue entries call the same one-ticket engine.
    record = read_run(directory)
    def interrupted(signum, frame):
        raise Interrupted('operator stopped the run; owned processes stopped and unfinished work is preserved')
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[signum] = signal.signal(signum, interrupted)
    try:
      with repository_lock(Path(record['project']) / '.claude/state/symphony', directory):
        for ticket in record['configuration']['tickets']:
            stopped = False
            try:
                if (Path(directory) / 'tickets' / ticket['id'] / 'answer-pending.json').is_file():
                    finish_owner_answer(record, ticket['id'])
                with sqlite3.connect(Path(directory) / 'queue.sqlite') as db:
                    status = db.execute('SELECT status FROM queue WHERE id=?', (ticket['id'],)).fetchone()[0]
                if status in ('complete', 'waiting_on_owner'):
                    continue
                if time.time() >= record['deadline']:
                    break
                with sqlite3.connect(Path(directory) / 'queue.sqlite') as db:
                    db.execute('UPDATE queue SET status=?,error=NULL WHERE id=?', ('running', ticket['id']))
                execute_ticket(record, ticket)
                state, error = 'complete', None
            except WaitingOnOwner as exception:
                state, error = 'waiting_on_owner', str(exception)
            except (Interrupted, KeyboardInterrupt) as exception:
                state, error, stopped = 'incomplete', str(exception) or 'operator stopped the run', True
            except Incomplete as exception:
                state, error = 'incomplete', str(exception)
            with sqlite3.connect(Path(directory) / 'queue.sqlite') as db:
                db.execute('UPDATE queue SET status=?,error=? WHERE id=?', (state, error, ticket['id']))
            print(json.dumps({'ticket': ticket['id'], 'status': state, 'error': error}), flush=True)
            if stopped:
                break
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    result = run_report(directory)
    write_json(Path(directory) / 'report.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    for name in ('init', 'check', 'run'):
        sub = subparsers.add_parser(name)
        sub.add_argument('--project', default='.')
        sub.add_argument('--config')
        if name == 'run':
            sub.add_argument('--name', required=True)
            sub.add_argument('--seconds', type=int, required=True)
            sub.add_argument('--sessions', type=int, required=True)
            sub.add_argument('--turns', type=int, required=True)
    for name in ('resume', 'status', 'report'):
        sub = subparsers.add_parser(name)
        sub.add_argument('directory')
    sub = subparsers.add_parser('answer')
    sub.add_argument('directory')
    sub.add_argument('--ticket', required=True)
    sub.add_argument('--text', required=True)
    sub = subparsers.add_parser('worker-proxy')
    sub.add_argument('configuration')
    args = parser.parse_args(argv)
    try:
        if args.command == 'worker-proxy':
            from workflow_codex import proxy
            return proxy(args.configuration)
        if args.command == 'answer':
            print(json.dumps(answer_ticket(Path(args.directory).resolve(), args.ticket, args.text), indent=2))
            return 0
        if args.command == 'init':
            project = Path(args.project).resolve(strict=True)
            target = Path(args.config).resolve() if args.config else project / CONFIG_NAME
            if target.exists():
                raise Incomplete('configuration already exists; preserve it and edit the recorded project settings')
            write_json(target, initial_config(project))
            print(json.dumps({'configuration': str(target), 'status': 'configured; add ticket inputs and required checks'}))
            return 0
        if args.command == 'check':
            project, config = read_config(args.project, args.config)
            settings = runtime_settings(project, config)
            evidence = native_probe(settings, project / '.claude/state/symphony/preflight')
            if config['delivery']['mode'] == 'github_pr':
                from workflow_github import preflight as github_preflight
                revision = config.get('source_revision') or 'refs/heads/' + config['integration_branch']
                github_preflight(project, config, git(project, 'rev-parse', '--verify', revision).decode().strip(), time.time() + 20)
            print(json.dumps({'status': 'configuration valid', 'runtime': settings['codex'],
                              'model_requests_started': 0, 'tickets': len(config['tickets']), 'isolation': evidence}))
            return 0
        if args.command == 'run':
            project, config = read_config(args.project, args.config)
            directory = create_run(project, config, args.name, args.seconds, args.sessions, args.turns)
            print(json.dumps({'run': str(directory), 'status': 'starting'}), flush=True)
            # The controller executes its immutable host copy, never mutable project code on resume.
            os.execv(sys.executable, [sys.executable, '-B', str(directory / 'control/symphony_run.py'), 'resume', str(directory)])
        if args.command == 'resume':
            directory = Path(args.directory).resolve()
            record = read_run(directory)
            if HERE != directory / 'control':
                os.execv(sys.executable, [sys.executable, '-B', str(directory / 'control/symphony_run.py'), 'resume', str(directory)])
            result = supervise(Path(args.directory).resolve())
        else:
            result = run_report(Path(args.directory).resolve())
        print(json.dumps(result, indent=2))
        return 0 if result['status'] == 'complete' else 1
    except (Incomplete, OSError, ValueError) as error:
        print(json.dumps({'status': 'incomplete', 'error': str(error)}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
