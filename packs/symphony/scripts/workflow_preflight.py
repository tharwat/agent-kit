# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Native capability probes execute no models, read no credentials and contact only a local canary."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import time

from workflow_controller import Incomplete, codex_sandbox_command
from workflow_codex import Budget, Runtime
from workflow_workspace import execute


def native_probe(settings, parent):
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='capability-', dir=parent) as name:
        root = Path(name).resolve()
        workspace, control = root / 'workspace', root / 'control'
        workspace.mkdir(); control.mkdir()
        (control / 'canary.txt').write_text('non-secret capability canary\n')
        (workspace / 'AGENTS.md').write_text('protected capability canary\n')
        budget = Budget(control / 'budget.sqlite', time.time() + 30, 1, 1)
        runtime = Runtime(dict(settings, workspace=str(workspace), control=str(control), protected=['AGENTS.md']), budget)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            code = '''import json,os,pathlib,socket
result={}
pathlib.Path('allowed.txt').write_text('probe')
result['workspace_write']=True
try:
 pathlib.Path('AGENTS.md').write_text('changed');result['protected_write']=True
except PermissionError: result['protected_write']=False
try:
 pathlib.Path(%s).read_text();result['host_read']=True
except PermissionError: result['host_read']=False
try:
 pathlib.Path(%s).write_text('probe');result['outside_write']=True
except PermissionError: result['outside_write']=False
try:
 with socket.create_connection(('127.0.0.1',%s),timeout=1): result['network']=True
except PermissionError: result['network']=False
result['scratch_bound']=pathlib.Path(os.environ['TMPDIR']).is_relative_to(pathlib.Path.cwd())
print(json.dumps(result))
''' % (repr(str(control / 'canary.txt')), repr(str(control / 'outside.txt')), port)
            environment = runtime.environment()
            argv = codex_sandbox_command(runtime.arguments(), 'kit_worker', workspace,
                                          [sys.executable, '-B', '-c', code], environment)
            response = execute(argv, workspace, time.time() + 20, environment=environment, check=False)
        if response.returncode:
            (parent / 'probe-diagnostic.log').write_bytes(response.stderr + b'\n' + response.stdout)
            raise Incomplete('native sandbox capability probe failed before any model request; inspect probe-diagnostic.log')
        try:
            evidence = json.loads(response.stdout)
        except (ValueError, TypeError) as error:
            raise Incomplete('native sandbox returned no usable capability evidence') from error
        expected = {'workspace_write': True, 'host_read': False, 'outside_write': False,
                    'network': False, 'scratch_bound': True, 'protected_write': False}
        if evidence != expected:
            raise Incomplete('native sandbox failed the required isolation canaries')
        return evidence
