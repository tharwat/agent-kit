# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""Built-in GitHub branch/PR effects; only the host holds CLI credentials."""
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import time
from urllib.parse import quote, urlencode

from workflow_controller import Effect, Incomplete, digest
from workflow_workspace import execute, git, local_delivery, omitted, secret_path, host_environment


class Missing(Incomplete):
    pass


class GitHub:
    def __init__(self, directory, deadline):
        self.directory, self.deadline = Path(directory), deadline
        self.executable = shutil.which('gh')
        if not self.executable:
            raise Incomplete('GitHub delivery requires the authenticated gh CLI')

    def call(self, method, path, data=None):
        args = [self.executable, 'api', '--method', method, '-H', 'Accept: application/vnd.github+json',
                '-H', 'X-GitHub-Api-Version: 2026-03-10', path]
        if data is not None:
            args += ['--input', '-']
        environment = host_environment()
        environment.update({name: os.environ[name] for name in ('GH_TOKEN', 'GITHUB_TOKEN') if name in os.environ})
        response = execute(args, self.directory, self.deadline, environment=environment,
                           input=json.dumps(data).encode() if data is not None else None, check=False)
        if response.returncode:
            if re.search(rb'HTTP\s+404', response.stderr):
                raise Missing('GitHub resource not found')
            raise Incomplete('GitHub request failed; no delivery is assumed')
        return json.loads(response.stdout) if response.stdout.strip() else None


def policy(config):
    delivery = config['delivery']
    repository = delivery.get('repository', '')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise Incomplete('GitHub delivery needs an explicit owner/repository')
    if delivery.get('authorize_writes') is not True or not str(delivery.get('authorization', '')).strip():
        raise Incomplete('hosted delivery needs a recorded scoped write authorization')
    if delivery['mode'] != 'github_pr':
        raise Incomplete('automatic hosted merge is not enabled before the application-quality and pilot gates pass')
    return delivery, repository


def preflight(project, config, revision, deadline, client=None):
    """Check configured repository access before any paid work; perform no hosted write."""
    delivery, repository = policy(config)
    api = client or GitHub(project, deadline)
    prefix = '/repos/' + repository
    information = api.call('GET', prefix)
    if information.get('permissions', {}).get('push') is not True:
        raise Incomplete('configured GitHub identity lacks repository write access; no model was started')
    api.call('GET', prefix + '/git/ref/heads/' + quote(config['integration_branch'], safe=''))
    api.call('GET', prefix + '/git/commits/' + revision)
    return {'repository': repository, 'target': config['integration_branch'], 'source_revision': revision,
            'writes_performed': 0}


def github_effects(ticket, expected, deadline, client=None):
    """Object creation is content-addressed; visible effects have intent/inspect/receipt boundaries."""
    delivery, repository = policy(ticket.config)
    api = client or GitHub(ticket.root, deadline)
    prefix = '/repos/' + repository
    base = ticket.config['integration_branch']
    marker = digest([ticket.run['name'], ticket.ticket['id'], expected])
    branch = 'workflow/' + ticket.run['name'] + '-' + ticket.ticket['id'].lower() + '-' + marker[:12]
    cache = ticket.root / 'github-prepared.json'
    baseline = json.loads((ticket.root / 'baseline.json').read_text())['snapshot']

    def prepared():
        if not cache.is_file():
            return None
        result = json.loads(cache.read_text())
        if result['fingerprint'] != expected or result['branch'] != branch:
            raise Incomplete('hosted delivery preparation differs from recorded intent')
        return result

    def inspect_branch(key, budget):
        value = prepared()
        try:
            observed = api.call('GET', prefix + '/git/ref/heads/' + quote(branch, safe=''))
        except Missing:
            return None
        if not value or observed['object']['sha'] != value['commit']:
            raise Incomplete('hosted branch does not match the prepared source')
        commit = api.call('GET', prefix + '/git/commits/' + value['commit'])
        if commit['tree']['sha'] != value['tree']:
            raise Incomplete('hosted commit tree does not match delivery intent')
        return {'commit': value['commit'], 'tree': value['tree'], 'branch': branch, 'fingerprint': expected}

    def apply_branch(key, budget):
        value = prepared()
        if value is None:
            api.call('GET', prefix + '/git/ref/heads/' + quote(base, safe=''))  # target must exist
            actual_base = ticket.run['source_revision']
            original = api.call('GET', prefix + '/git/commits/' + actual_base)
            changes = []
            names = git(ticket.workspace, 'diff', '--no-renames', '--name-only', '-z', baseline, deadline=budget).split(b'\0')
            for raw in names:
                if not raw:
                    continue
                name = raw.decode('utf-8', 'surrogateescape')
                if omitted(name) or secret_path(name, ticket.config.get('extra_secret_globs', [])):
                    raise Incomplete('hosted patch includes an excluded or secret-bearing path')
                path = ticket.workspace / name
                if path.is_file() and not path.is_symlink():
                    blob = api.call('POST', prefix + '/git/blobs',
                                    {'encoding': 'base64', 'content': base64.b64encode(path.read_bytes()).decode()})
                    changes.append({'path': name, 'mode': '100755' if path.stat().st_mode & 0o111 else '100644',
                                    'type': 'blob', 'sha': blob['sha']})
                elif not path.exists():
                    changes.append({'path': name, 'mode': '100644', 'type': 'blob', 'sha': None})
                else:
                    raise Incomplete('hosted source requires regular files')
            if not changes:
                raise Incomplete('hosted delivery has no source change')
            tree = api.call('POST', prefix + '/git/trees', {'base_tree': original['tree']['sha'], 'tree': changes})
            author = {'name': 'Workflow Host', 'email': 'workflow@localhost',
                      'date': datetime.fromtimestamp(ticket.run['started'], timezone.utc).isoformat()}
            commit = api.call('POST', prefix + '/git/commits', {'message': ticket.ticket['id'] + ': ' + ticket.ticket['title'] +
                '\n\nVerified workflow delivery ' + key, 'tree': tree['sha'], 'parents': [actual_base],
                'author': author, 'committer': author})
            value = {'commit': commit['sha'], 'tree': tree['sha'], 'branch': branch, 'fingerprint': expected}
            ticket.root.joinpath(cache.name).write_text(json.dumps(value))
        try:
            observed = api.call('GET', prefix + '/git/ref/heads/' + quote(branch, safe=''))
        except Missing:
            api.call('POST', prefix + '/git/refs', {'ref': 'refs/heads/' + branch, 'sha': value['commit']})
            return
        if observed['object']['sha'] != value['commit']:
            raise Incomplete('refusing to replace a different hosted branch')

    def find_pull():
        query = urlencode({'state': 'all', 'head': repository.split('/')[0] + ':' + branch, 'base': base, 'per_page': 100})
        candidates = api.call('GET', prefix + '/pulls?' + query)
        if len(candidates) > 1:
            raise Incomplete('multiple pull requests match the recorded delivery branch')
        if not candidates:
            return None
        return api.call('GET', prefix + '/pulls/' + str(candidates[0]['number']))

    def inspect_pull(key, budget):
        value, pull = prepared(), find_pull()
        if pull is None:
            return None
        if not value or pull['head']['sha'] != value['commit'] or pull['base']['ref'] != base:
            raise Incomplete('pull request does not match the reviewed source and integration target')
        if pull['state'] != 'open' and not pull.get('merged'):
            raise Incomplete('recorded pull request was closed without merging')
        return {'number': pull['number'], 'url': pull['html_url'], 'commit': value['commit'],
                'fingerprint': expected}

    def apply_pull(key, budget):
        if find_pull() is not None:
            return
        api.call('POST', prefix + '/pulls', {'title': ticket.ticket['id'] + ': ' + ticket.ticket['title'],
            'head': branch, 'base': base, 'body': 'Verified source ' + expected +
            '\n\nRequired local checks and independent review completed under the configured workflow.\nDelivery key: ' + key})

    local = local_delivery(ticket.workspace, ticket.delivered, ticket.root / 'provider.git', expected,
                           ticket.source_fingerprint, deadline, verify_delivered=ticket.verify_delivered)
    identity = {'repository': repository, 'branch': branch, 'base': base, 'fingerprint': expected}
    effects = [local, Effect('github-branch', identity, inspect_branch, apply_branch,
                            lambda value, request: value['fingerprint'] == expected, retry_safe=True),
               Effect('github-pr', identity, inspect_pull, apply_pull,
                      lambda value, request: value['fingerprint'] == expected, retry_safe=True)]
    return effects
