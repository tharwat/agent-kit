#!/usr/bin/env python3
# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Test executable only: deterministic Codex protocol responses, never a model or installable runtime."""
import json
import os
from pathlib import Path
import sys
import subprocess
import time


def main():
    arguments = sys.argv[1:]
    if '--version' in arguments:
        print('codex-cli 0.166.0')
        return 0
    if 'sandbox' in arguments:
        # The fixture executes trusted test commands. Native isolation is tested separately on the actual CLI.
        index = arguments.index('--cd')
        return subprocess.run(arguments[index + 2:], cwd=arguments[index + 1]).returncode
    if 'exec' in arguments:
        output = Path(arguments[arguments.index('-o') + 1])
        behavior_path = Path(__file__).with_suffix('.review.json')
        behavior = json.loads(behavior_path.read_text()) if behavior_path.is_file() else {}
        log = Path(__file__).with_suffix('.invocations.jsonl')
        count = len(log.read_text().splitlines()) if log.is_file() else 0
        with log.open('a') as stream:
            stream.write(json.dumps(arguments) + '\n')
        report = {'findings': [], 'resolutions': [], 'vectors': []}
        schema = json.loads(Path(arguments[arguments.index('--output-schema') + 1]).read_text())
        if 'plan_status' in schema.get('properties', {}):
            report.update(plan_status='ready', plan_issues=[])
        output.write_text('{' if behavior.get('partial') else json.dumps(report))
        thread = arguments[-2] if 'resume' in arguments else 'fixture-review-' + str(time.time_ns())
        print(json.dumps({'type': 'thread.started', 'thread_id': thread}), flush=True)
        print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 11, 'cached_input_tokens': 3, 'output_tokens': 2}}), flush=True)
        if behavior.get('fail_first') and count == 0:
            return 1
        return 0
    if 'app-server' not in arguments:
        raise RuntimeError('unexpected fixture invocation')
    forms = json.loads(Path(__file__).with_suffix('.forms.json').read_text())
    counter = [100]
    workspace = [Path.cwd()]

    def send(value):
        print(json.dumps(value), flush=True)

    def tool(query, variables=None):
        counter[0] += 1
        request = counter[0]
        send({'id': request, 'method': 'item/tool/call', 'params': {'name': 'linear_graphql',
              'arguments': {'query': query, 'variables': variables or {}}}})
        for line in sys.stdin:
            response = json.loads(line)
            if response.get('id') == request:
                blocks = response['result'].get('contentItems') or response['result'].get('content') or []
                return json.loads(next(block['text'] for block in blocks if 'text' in block))
        raise RuntimeError('fixture tool channel closed')

    def operate():
        while True:
            state = tool('query { trialStatus }')['data']['trialStatus']
            if state['status'] == 'complete':
                return
            if state['status'] == 'checking':
                time.sleep(0.05)
                continue
            if state['status'] == 'repair required':
                raise RuntimeError('fixture host error: ' + str(state['error']))
            ticket = state['ticket']
            directory = workspace[0] / '.claude/state' / ticket
            if state['stage'] is None:
                stage = 'triage'
                (directory / 'triage.md').write_text(forms['triage'].replace('ABC-12', ticket))
                (directory / 'plan-check.json').write_text(json.dumps(dict(forms['plan'], ticket=ticket)))
            elif state['stage'] == 'triage':
                stage = 'operate'
                (workspace[0] / 'main.py').write_text('value = 1\n')
                fingerprint = tool('query { trialFingerprint }')['data']['trialFingerprint']
                (directory / 'inventory.json').write_text(json.dumps(dict(forms['inventory'], ticket=ticket)))
                (directory / 'self-review.md').write_text(forms['operate'].replace('ABC-12', ticket).replace(forms['fingerprint'], fingerprint))
            elif state['stage'] == 'operate':
                stage = 'post-op'
                (directory / 'post-op.md').write_text(forms['gates'].replace('✅ Clear', 'pending host review'))
            elif state['stage'] == 'post-op':
                stage = 'peer-review'
            else:
                stage = 'discharge'
            tool('mutation TrialStage($stage: String!, $note: String!) { trialStage(stage: $stage, note: $note) { status stage message } }',
                 {'stage': stage, 'note': 'Deterministic protocol fixture; no model session.'})

    for line in sys.stdin:
        request = json.loads(line)
        method = request.get('method')
        if method == 'initialize':
            send({'id': request['id'], 'result': {'capabilities': {}}})
        elif method in ('thread/start', 'thread/resume'):
            if request.get('params', {}).get('cwd'):
                workspace[0] = Path(request['params']['cwd'])
            send({'id': request['id'], 'result': {'thread': {'id': 'fixture-worker'}}})
        elif method == 'turn/start':
            send({'id': request['id'], 'result': {'turn': {'id': 'fixture-turn'}}})
            operate()
            send({'method': 'turn/completed', 'params': {'threadId': 'fixture-worker',
                   'turn': {'id': 'fixture-turn', 'status': 'completed'}}})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
