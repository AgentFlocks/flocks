#!/usr/bin/env python3
"""Build reviewed-requirement PR metadata; dispatch only with --dispatch.

Reads GitHub APIs only. Never checks out PR code, downloads artifacts, executes
tests or authorizes fork execution. Self-contained Python standard library.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

API_BASE = 'https://api.github.com'
REPOSITORIES = frozenset({'AgentFlocks/flocksdev', 'AgentFlocks/flocks'})
DISPATCH_PATH = '/repos/AgentFlocks/flocks_autotest/dispatches'
MAX_BYTES = 60 * 1024  # Stay below GitHub's 64 KiB repository_dispatch limit.
MAX_RESPONSE = 8 * 1024 * 1024
ASSOCIATIONS = frozenset({'COLLABORATOR', 'CONTRIBUTOR', 'FIRST_TIMER', 'FIRST_TIME_CONTRIBUTOR',
                          'MANNEQUIN', 'MEMBER', 'NONE', 'OWNER'})
VERIFY_ASSOCIATIONS = frozenset({'MEMBER', 'OWNER', 'COLLABORATOR'})
DISPATCH_TYPES = ('adaptive-change', 'adaptive-pr-verify')
ORIGIN_FIELDS = frozenset({'repository', 'pr_number', 'head_sha', 'base_sha', 'target_base_sha',
                           'source_run_id', 'head_repository', 'author_association', 'fork', 'draft'})
EVENT_FIELDS = frozenset({'source', 'event_id', 'base_sha', 'head_sha', 'changed_files',
                          'requirements', 'new_capabilities'})


def _text(value, label, maximum, *, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise ValueError(f'{label} must be a bounded string')
    if any(ord(c) < 32 and c not in '\n\r\t' for c in value):
        raise ValueError(f'{label} contains control characters')
    value.encode('utf-8')
    return value


def _integer(value, label, *, optional=False):
    if value is None and optional:
        return value
    if type(value) is not int or not 1 <= value <= 10**16:
        raise ValueError(f'{label} must be a positive integer')
    return value


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})', value):
        raise ValueError('GitHub must report a full commit SHA')
    return value.lower()


def _repository(value, *, source=False):
    if source:
        if not isinstance(value, str) or value not in REPOSITORIES:
            raise ValueError('Source repository is not allowlisted')
    elif not isinstance(value, str) or len(value) > 200 or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
        raise ValueError('Invalid head repository name')
    return value


def _path(value):
    _text(value, 'changed file', 512)
    if (value.startswith('/') or any(c in value for c in '\\:\n\r\t')
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('Changed files must be repository-relative paths')
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON keys are not supported')
        result[key] = value
    return result


def _nonfinite(_value):
    raise ValueError('Non-finite JSON numbers are not supported')


def _json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_nonfinite)
    except (RecursionError, json.JSONDecodeError) as exc:
        raise ValueError('Invalid or excessively nested JSON') from exc


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubAPI:
    def __init__(self, token=None):
        if token is not None and (not isinstance(token, str) or not token or len(token) > 1000
                                  or not re.fullmatch(r'[A-Za-z0-9_.-]+', token)):
            raise ValueError('Invalid GitHub credential format')
        self._token = token
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _request(self, path, *, body=None):
        if not isinstance(path, str) or not path.startswith('/repos/') or any(c in path for c in '\r\n\\#'):
            raise ValueError('Invalid GitHub API path')
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'flocks-autotest-adaptive-metadata'}
        if self._token:
            headers['Authorization'] = 'Bearer ' + self._token
        if body is not None:
            if path != DISPATCH_PATH:
                raise ValueError('Only the fixed autotest dispatch endpoint can be mutated')
            headers['Content-Type'] = 'application/json'
        request = Request(API_BASE + path, headers=headers,
                          data=_encoded(body) if body is not None else None,
                          method='POST' if body is not None else 'GET')
        with self._opener.open(request, timeout=30) as response:
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ValueError('GitHub API response exceeds the bounded read size')
            if body is not None:
                if response.status != 204:
                    raise ValueError('GitHub did not acknowledge the dispatch')
                return None
            if response.status != 200:
                raise ValueError('GitHub did not return the requested metadata')
        return _json(raw)

    def get(self, path):
        return self._request(path)

    def dispatch(self, envelope, dispatch_type='adaptive-change'):
        if not self._token:
            raise ValueError('AUTOTEST_DISPATCH_TOKEN must be configured by an authorized administrator')
        body = dispatch_payload(envelope, dispatch_type)
        if len(_encoded(body)) > MAX_BYTES:
            raise ValueError('Dispatch payload is too large; do not truncate changed files')
        self._request(DISPATCH_PATH, body=body)


def _pr(row, repository, number):
    if not isinstance(row, dict) or type(row.get('number')) is not int or row['number'] != number or row.get('state') != 'open':
        raise ValueError('The requested open PR could not be verified')
    try:
        base_repo = row['base']['repo']['full_name']
        head_repo = row['head']['repo']['full_name']
        base, head = _sha(row['base']['sha']), _sha(row['head']['sha'])
    except (KeyError, TypeError) as exc:
        raise ValueError('PR commit or repository metadata is incomplete') from exc
    if base_repo != repository:
        raise ValueError('PR belongs to a different source repository')
    _repository(head_repo)
    association = row.get('author_association')
    if not isinstance(association, str) or association not in ASSOCIATIONS:
        raise ValueError('PR author association is not recognized')
    if type(row.get('draft')) is not bool:
        raise ValueError('PR draft state is not known')
    count = row.get('changed_files')
    if type(count) is not int or not 0 <= count <= 2000:
        raise ValueError('PR change scope exceeds the supported complete-file limit')
    return {'base': base, 'head': head, 'head_repository': head_repo, 'author_association': association,
            'draft': row['draft'], 'changed_files': count, 'fork': head_repo != repository}


def _run(row, repository, run_id):
    if not isinstance(row, dict) or row.get('id') != run_id or row.get('event') != 'pull_request' \
            or row.get('status') != 'completed':
        raise ValueError('Source run must be a completed pull_request workflow')
    if row.get('repository', {}).get('full_name') != repository:
        raise ValueError('Source run belongs to a different repository')
    # This integration intentionally follows the existing CI workflow only.
    if row.get('path', '').split('@', 1)[0] != '.github/workflows/ci.yml':
        raise ValueError('Source run is not the reviewed CI workflow')
    return _sha(row.get('head_sha'))


def resolve_workflow_event(path, api_get):
    """Use only repository/run identifiers from the envelope; refetch all authority."""
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError('GitHub event file is too large')
    envelope = _json(raw.decode('utf-8-sig'))
    if not isinstance(envelope, dict) or envelope.get('action') != 'completed':
        raise ValueError('Expected a workflow_run completed envelope')
    try:
        repository = _repository(envelope['repository']['full_name'], source=True)
        run_id = _integer(envelope['workflow_run']['id'], 'source_run_id')
    except (KeyError, TypeError) as exc:
        raise ValueError('Workflow event metadata is incomplete') from exc
    run = api_get(f'/repos/{repository}/actions/runs/{run_id}')
    head = _run(run, repository, run_id)
    pulls = run.get('pull_requests', [])
    if not isinstance(pulls, list):
        raise ValueError('Workflow PR association is invalid')
    if not pulls:
        pulls = api_get(f'/repos/{repository}/commits/{head}/pulls?per_page=100')
        if not isinstance(pulls, list) or len(pulls) >= 100:
            raise ValueError('Cannot establish one complete PR association for this run')
        pulls = [p for p in pulls if isinstance(p, dict) and p.get('state') == 'open'
                 and p.get('head', {}).get('sha') == head
                 and p.get('base', {}).get('repo', {}).get('full_name') == repository]
    numbers = {_integer(p.get('number') if isinstance(p, dict) else None, 'PR number') for p in pulls}
    if len(numbers) != 1:
        raise ValueError('Source run must map to exactly one PR')
    return repository, numbers.pop(), run_id, head


def build_envelope(repository, pr_number, api_get, *, source_run_id=None,
                   expected_head_sha=None, requirements='', new_capabilities=None):
    repository = _repository(repository, source=True)
    pr_number = _integer(pr_number, 'PR number')
    source_run_id = _integer(source_run_id, 'source_run_id', optional=True)
    _text(requirements, 'reviewed requirements', 20000, empty=True)
    capabilities = [] if new_capabilities is None else new_capabilities
    if not isinstance(capabilities, list) or len(capabilities) > 100:
        raise ValueError('new_capabilities must be a bounded list')
    capabilities = sorted(set(_text(c, 'new capability', 1000) for c in capabilities))
    prefix = f'/repos/{repository}/pulls/{pr_number}'
    before = _pr(api_get(prefix), repository, pr_number)
    if expected_head_sha is not None and before['head'] != _sha(expected_head_sha):
        raise ValueError('PR head changed since the requested source event')
    if source_run_id is not None:
        run = api_get(f'/repos/{repository}/actions/runs/{source_run_id}')
        if _run(run, repository, source_run_id) != before['head']:
            raise ValueError('Completed CI does not belong to the current PR head')
        run_repo = run.get('head_repository', {}).get('full_name')
        if run_repo != before['head_repository']:
            raise ValueError('Source run head repository does not match the PR')
        associations = run.get('pull_requests', [])
        if associations and pr_number not in [p.get('number') for p in associations if isinstance(p, dict)]:
            raise ValueError('Source run is associated with a different PR')
    comparison = api_get(f"/repos/{repository}/compare/{before['base']}...{before['head']}")
    try:
        merge_base = _sha(comparison['merge_base_commit']['sha'])
    except (KeyError, TypeError) as exc:
        raise ValueError('GitHub did not provide a verified merge-base') from exc
    paths, file_names = set(), set()
    for page in range(1, 22):
        rows = api_get(prefix + f'/files?per_page=100&page={page}')
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError('Invalid PR file listing')
        for row in rows:
            if not isinstance(row, dict) or row.get('status') not in {'added', 'removed', 'modified', 'renamed', 'copied', 'changed', 'unchanged'}:
                raise ValueError('Unsupported PR file record')
            name = _path(row.get('filename'))
            if name in file_names:
                raise ValueError('PR file pagination returned duplicate entries')
            file_names.add(name); paths.add(name)
            if row['status'] == 'renamed':
                paths.add(_path(row.get('previous_filename')))
            if len(paths) > 2000:
                raise ValueError('Changed paths exceed the limit; do not truncate the diff')
        if len(rows) < 100:
            break
    else:
        raise ValueError('PR file pagination did not complete')
    if len(file_names) != before['changed_files']:
        raise ValueError('PR file listing does not cover the complete reported change scope')
    if _pr(api_get(prefix), repository, pr_number) != before:
        raise ValueError('PR metadata changed while reading files; rebuild the event')
    event = {'source': 'pr', 'event_id': f'github:{repository}:pr:{pr_number}:{merge_base}:{before["head"]}',
             'base_sha': merge_base, 'head_sha': before['head'], 'changed_files': sorted(paths),
             'requirements': requirements, 'new_capabilities': capabilities}
    origin = {'repository': repository, 'pr_number': pr_number, 'head_sha': before['head'],
              'base_sha': merge_base, 'target_base_sha': before['base'], 'source_run_id': source_run_id,
              'head_repository': before['head_repository'], 'author_association': before['author_association'],
              'fork': before['fork'], 'draft': before['draft']}
    envelope = {'event': event, 'origin': origin}
    validate_envelope(envelope)
    return envelope


def validate_envelope(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {'event', 'origin'}:
        raise ValueError('Envelope must contain event and origin only')
    event, origin = envelope['event'], envelope['origin']
    if not isinstance(event, dict) or set(event) != EVENT_FIELDS or not isinstance(origin, dict) or set(origin) != ORIGIN_FIELDS:
        raise ValueError('Envelope contains unsupported control fields')
    repo = _repository(origin['repository'], source=True)
    _repository(origin['head_repository'])
    _integer(origin['pr_number'], 'PR number'); _integer(origin['source_run_id'], 'source_run_id', optional=True)
    if (type(origin['fork']) is not bool or origin['fork'] != (repo != origin['head_repository'])
            or type(origin['draft']) is not bool or not isinstance(origin['author_association'], str)
            or origin['author_association'] not in ASSOCIATIONS):
        raise ValueError('Invalid PR origin metadata')
    for key in ('head_sha', 'base_sha', 'target_base_sha'):
        _sha(origin[key])
    if event['source'] != 'pr' or any(event[key] != origin[key] for key in ('head_sha', 'base_sha')):
        raise ValueError('Event and origin must identify the same PR revision')
    expected_id = f'github:{repo}:pr:{origin["pr_number"]}:{origin["base_sha"]}:{origin["head_sha"]}'
    if event['event_id'] != expected_id or len(expected_id) > 200:
        raise ValueError('Event ID must identify the immutable PR revision')
    _text(event['requirements'], 'reviewed requirements', 20000, empty=True)
    if not isinstance(event['changed_files'], list) or len(event['changed_files']) > 2000:
        raise ValueError('Invalid changed file list')
    if event['changed_files'] != sorted(set(_path(p) for p in event['changed_files'])):
        raise ValueError('Changed paths must be unique and sorted')
    if not isinstance(event['new_capabilities'], list) or len(event['new_capabilities']) > 100:
        raise ValueError('Invalid capability list')
    for capability in event['new_capabilities']:
        _text(capability, 'new capability', 1000)
    if len(_encoded({'event_type': 'adaptive-change', 'client_payload': envelope})) > MAX_BYTES:
        raise ValueError('Dispatch payload exceeds the limit; do not truncate requirements or paths')
    return envelope


def dispatch_payload(envelope, dispatch_type='adaptive-change'):
    """Keep legacy planning compatible and gate a separate execution request."""
    validate_envelope(envelope)
    if not isinstance(dispatch_type, str) or dispatch_type not in DISPATCH_TYPES:
        raise ValueError('Unsupported adaptive dispatch type')
    if dispatch_type == 'adaptive-pr-verify':
        origin = envelope['origin']
        if (origin['fork'] or origin['draft'] or origin['author_association'] not in VERIFY_ASSOCIATIONS
                or origin['source_run_id'] is None):
            raise ValueError('Verification dispatch requires a non-fork, non-draft member PR with a verified CI run')
        payload = envelope
    else:
        # The existing planning receiver intentionally accepts event only.
        payload = {'event': envelope['event']}
    return {'event_type': dispatch_type, 'client_payload': payload}


def write_envelope(envelope, output=None):
    encoded = _encoded(envelope)
    if output is None:
        today = datetime.now().astimezone().strftime('%Y-%m-%d')
        output = (Path.home() / '.flocks/workspace/outputs' / today / 'flocks-autotest/adaptive-source-events'
                  / (hashlib.sha256(encoded).hexdigest()[:24] + '.json'))
    path = Path(output).expanduser()
    path = path.parent.resolve() / path.name
    if path.is_symlink():
        raise ValueError('Output cannot be a symbolic link')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('xb') as stream:
            stream.write(encoded)
    except FileExistsError:
        if path.read_bytes() != encoded:
            raise ValueError('Output contains a different event; choose another path')
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', choices=sorted(REPOSITORIES))
    parser.add_argument('--pr', type=int)
    parser.add_argument('--source-run-id', type=int)
    parser.add_argument('--expected-head')
    parser.add_argument('--workflow-event', type=Path, help='GitHub workflow_run completed event file')
    requirements = parser.add_mutually_exclusive_group()
    requirements.add_argument('--reviewed-requirements', default='')
    requirements.add_argument('--reviewed-requirements-file', type=Path)
    parser.add_argument('--new-capability', action='append', default=[])
    parser.add_argument('--output', type=Path)
    parser.add_argument('--dispatch', action='store_true', help='Explicitly submit metadata; no test result is implied')
    parser.add_argument('--dispatch-type', choices=DISPATCH_TYPES, default='adaptive-change',
                        help='Default creates a plan; verification is a separate, gated request')
    args = parser.parse_args(argv)
    workflow_event = args.workflow_event
    if workflow_event is None and os.environ.get('GITHUB_EVENT_NAME') == 'workflow_run':
        location = os.environ.get('GITHUB_EVENT_PATH')
        if location:
            workflow_event = Path(location)
    if workflow_event and any(value is not None for value in (args.repo, args.pr, args.source_run_id, args.expected_head)):
        parser.error('workflow event and explicit PR selectors are mutually exclusive')
    if not workflow_event and (args.repo is None or args.pr is None):
        parser.error('provide --workflow-event or both --repo and --pr')
    try:
        dispatch_token = os.environ.get('AUTOTEST_DISPATCH_TOKEN')
        if args.dispatch and not dispatch_token:
            raise ValueError('AUTOTEST_DISPATCH_TOKEN must be configured by an authorized administrator')
        api = GitHubAPI(os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN'))
        if workflow_event:
            repo, number, run_id, head = resolve_workflow_event(workflow_event, api.get)
        else:
            repo, number, run_id, head = args.repo, args.pr, args.source_run_id, args.expected_head
        requirements_text = args.reviewed_requirements
        if args.reviewed_requirements_file:
            with args.reviewed_requirements_file.open('rb') as stream:
                raw = stream.read(80001)
            if len(raw) > 80000:
                raise ValueError('Reviewed requirements file exceeds the limit')
            requirements_text = raw.decode('utf-8-sig')
        envelope = build_envelope(repo, number, api.get, source_run_id=run_id,
                                  expected_head_sha=head, requirements=requirements_text,
                                  new_capabilities=args.new_capability)
        output = write_envelope(envelope, args.output)
        if args.dispatch:
            GitHubAPI(dispatch_token).dispatch(envelope, args.dispatch_type)
        print(json.dumps({'status': 'submitted' if args.dispatch else 'generated', 'event_file': str(output),
                          'event_id': envelope['event']['event_id'], 'fork': envelope['origin']['fork'],
                          'dispatch_type': args.dispatch_type,
                          'test_result': 'not_reported'}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, UnicodeError, URLError) as exc:
        result = {'status': 'blocked', 'error_type': type(exc).__name__, 'test_result': 'not_reported'}
        if isinstance(exc, HTTPError):
            result['http_status'] = exc.code
        elif isinstance(exc, ValueError):
            result['reason'] = str(exc)
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
