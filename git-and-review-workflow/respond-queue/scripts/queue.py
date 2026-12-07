#!/usr/bin/env python3
"""Fail-closed response queue planning, durable reservations and digest export.

SKILL.md owns dispatch and pushes. Publication commands use respond’s verified publisher.

Batch states: queued -> active(analysis) -> analyzed -> active(fix) ->
waiting_ci -> ci_settled -> active(fix) ... ; a fix without a push finishes
as no_push. Only `complete` reaches completed (from ci_settled with passed
exact-head CI, or no_push). completed, handoff and skipped are terminal.
"""
import argparse
from contextlib import contextmanager
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = 'EnerZam/JouleMV'
LOGIN = 'alchambron'
DEFAULT_DRAFTS = 'skip'
DRAFT_MODES = ('skip', 'handle', 'handle_no_rerequest')
DEFAULT_AUTO_SPLIT = False
STOP_PRS = frozenset(f'{REPOSITORY}#{n}' for n in (1601, 1845, 1903, 1905))
ESCALATION_REASONS = {
    'conflicting_feedback': 'reviewers gave conflicting requests',
    'product_decision': 'feedback needs a product or design decision',
    'question_for_author': 'reviewer has a question for alexis',
    'out_of_scope': 'requested change is outside this pr and cannot be split safely',
    'rounds_exhausted': 'two fixer rounds exhausted',
    'pr_ci_failed': 'ci still fails for a pr-caused reason after two fixer rounds',
    'merge_conflict': 'merge conflict cannot be resolved safely',
    'stop_list': 'pr is on the stop list',
    'mixed_stack': 'stack ownership is mixed or ambiguous',
    'request_failed': 'review request verification failed twice',
    'split_disabled': 'reviewer requested a split and auto_split is disabled',
}
TORONTO = ZoneInfo('America/Toronto')
DEFAULT_STATE = Path.home()/'.codex/review-state/respond-queue'
REVIEW_STATE = DEFAULT_STATE.with_name('review-queue')
PROJECTS = Path('/Users/alchambron/Documents/Projects')
DEFAULT_CHECKOUTS = {
    REPOSITORY: PROJECTS/'Joule_MV/JouleMV',
    'EnerZam/WebSynco_React_Front': PROJECTS/'WebSynco/WebSynco_React_Front',
    'EnerZam/WebSynco': PROJECTS/'WebSynco/WebSynco',
    'EnerZam/WebSynco_React_Native': PROJECTS/'WebSynco/WebSynco_React_Native',
    'EnerZam/EnerZam_UI_React': PROJECTS/'EnerZam/EnerZam_UI_React',
}
REPO_NAMES = {repo.casefold(): repo for repo in DEFAULT_CHECKOUTS}
INTEGRATION_BRANCHES = ('work',)
REPOSITORY_INTEGRATION_BRANCHES = {
    'EnerZam/EnerZam_UI_React': ('feat/joulemv-consumption',),
}
TERMINAL = ('completed', 'handoff', 'skipped')
SETTLED_CI = ('passed', 'failed', 'missing')
HANDOFF_KINDS = ('external_hold', 'infra_blocked', 'needs_decision')
SKIP_LIMIT = 200
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
SHA = re.compile(r'[0-9a-f]{40}')
SLUG = re.compile(r'[A-Za-z0-9_.-]+')
PR_URL = re.compile(r'https://github\.com/([^/]+/[^/]+)/pull/([0-9]+)', re.IGNORECASE)
EXCLUSION_REASON = 'excluded by the local response queue policy'
# Pure policy sign-off holds explicitly approve from the reviewer's side and set
# Request changes solely because the PR touches a sign-off-gated file. Any extra
# comments, questions, or fix wording falls through to full analysis (fail-closed).
SIGN_OFF_HOLD = re.compile(
    r"\AApproved from my side\.\s+"
    r"I(?:'|\u2019)?m setting this to Request changes because it touches\s+[^?\n]+\.?\Z",
    re.IGNORECASE,
)
HOLD_REASON = 'Pure sign-off hold (no code change requested); awaiting human sign-off.'
EXTERNAL_HOLD_RE = re.compile(
    r'sign-off hold|approval hold|pure sign-off hold|awaiting human sign-off|'
    r'names no (?:code|change|repair)|named no repair|identified no code correction',
    re.IGNORECASE,
)
INFRA_BLOCKED_RE = re.compile(
    r'billing|spending limit|ci (?:is )?missing|hosted (?:github actions )?ci is missing|'
    r'zero workflow runs|zero actions runs|infrastructure|offline|mac busy|host unavailable|github unavailable',
    re.IGNORECASE,
)
PR_DEFAULTS = dict(repository=None, number=None, pr_key=None)
BATCH_DEFAULTS = dict(**PR_DEFAULTS, feedback_batch=None, head=None, fix_rounds=0, status='unknown',
                      actions=[], commits=[], replies=[], re_request={}, ci={'state': 'unknown'},
                      handoff_reason=None, handoff_kind=None)
JOB_DEFAULTS = dict(**PR_DEFAULTS, phase=None, head=None, batch_key=None, run_dir=None, thread=None,
                    status='unknown', started_at=None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(Path(__file__).resolve().parent))
publication = load('respond_queue_publication', Path(__file__).with_name('publication.py'))
feedback = importlib.import_module('feedback')
shared_slots = load('review_response_shared_slots', Path(__file__).with_name('shared_slots.py'))


def normalize_repo(value):
    parts = value.strip().split('/') if isinstance(value, str) else []
    if len(parts) != 2 or any(not SLUG.fullmatch(part) or part in ('.', '..') for part in parts):
        raise ValueError(f'invalid repository identity: {value!r}')
    # GitHub repository identities are case-insensitive.
    return REPO_NAMES.get('/'.join(parts).casefold(), '/'.join(parts).casefold())


def pr_key(repository, number):
    return f'{normalize_repo(repository)}#{int(number)}'


def pr_fields(repository, number):
    return dict(repository=normalize_repo(repository), number=int(number), pr_key=pr_key(repository, number))


def batch_key(repository, number, batch):
    return f'{pr_key(repository, number)}:{batch}'


def pull_url(repository, number):
    return f'https://github.com/{repository}/pull/{number}'


def url_identity(url):
    match = PR_URL.fullmatch(url or '')
    if not match:
        raise ValueError(f'invalid pull request URL: {url!r}')
    repository, number = match.groups()
    return normalize_repo(repository), int(number)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


def load_policy(root, config=None):
    path = Path(config).expanduser() if config else root/'config.json'
    values = json.loads(path.read_text()) if config else read_json(path, {})
    if not isinstance(values, dict) or set(values) - {'drafts', 'auto_split'}:
        raise ValueError(f'{path} accepts only drafts and auto_split')
    drafts = values.get('drafts', DEFAULT_DRAFTS)
    auto_split = values.get('auto_split', DEFAULT_AUTO_SPLIT)
    if drafts not in DRAFT_MODES or type(auto_split) is not bool:
        raise ValueError(f'{path} needs drafts={DRAFT_MODES} and boolean auto_split')
    return {'drafts': drafts, 'auto_split': auto_split}


def load_checkout_map(config=None):
    explicit = config or os.environ.get('REVIEW_QUEUE_REPOS_CONFIG')
    path = Path(explicit).expanduser() if explicit else REVIEW_STATE/'repos.json'
    payload = json.loads(path.read_text()) if explicit else read_json(path, DEFAULT_CHECKOUTS)
    mapping = payload.get('repositories', payload) if isinstance(payload, dict) else None
    if not isinstance(mapping, dict):
        raise ValueError(f'{path} must map repositories to local checkout paths')
    checkouts = {}
    for repository, checkout in mapping.items():
        if checkout is not None and not isinstance(checkout, (str, Path)):
            raise ValueError(f'invalid checkout path for {repository} in {path}')
        checkouts[normalize_repo(repository)] = checkout
    return checkouts


def require_mapped(repository, checkout_map):
    if repository not in checkout_map:
        raise ValueError(f'{repository} is not in the repository map')
    if repository not in DEFAULT_CHECKOUTS:
        raise ValueError(f'{repository} is outside the standing response authorization')


def resolve_checkout(repository, checkout_map):
    raw = checkout_map.get(repository)
    if not raw:
        return None, f'no local checkout configured for {repository}'
    path = Path(raw).expanduser().resolve()
    if path.is_dir():
        git = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'],
                             capture_output=True, text=True, timeout=10)
        if git.returncode == 0 and Path(git.stdout.strip()).resolve() == path:
            return str(path), None
    return None, f'configured local checkout for {repository} is missing or not a git repository at {path}'


def exclusion_keys(entries, source):
    if not isinstance(entries, list):
        raise ValueError(f'{source} must contain a skip_prs list')
    keys = set()
    for entry in entries:
        repo, sep, number = str(entry).strip().rpartition('#')
        if not sep:
            repo = REPOSITORY
        if type(entry) not in (int, str) or not re.fullmatch(r'[0-9]+', number) or int(number) < 1:
            raise ValueError(f'{source} contains an invalid PR key: {entry!r}')
        keys.add(pr_key(repo, number))
    return keys


def read_exclusion_file(path, required=False):
    payload = json.loads(path.read_text()) if required else read_json(path, {'skip_prs': []})
    return exclusion_keys(payload.get('skip_prs') if isinstance(payload, dict) else None, path)


def exclusions(root, state, review_policy):
    explicit = review_policy or os.environ.get('RESPOND_QUEUE_REVIEW_SKIP_PRS')
    path = Path(explicit).expanduser() if explicit else REVIEW_STATE/'skip-prs.json'
    # A review-queue replacement for an unavailable legacy shared source does
    # not cancel any available respond-queue exclusions.
    inline = state.get('skip_prs')
    return (exclusion_keys([] if inline is None else inline, root/'state.json')
            | read_exclusion_file(root/'skip-prs.json')
            | read_exclusion_file(path, required=bool(explicit)))


def require_not_excluded(root, state, review_policy, repository, number):
    if pr_key(repository, number) in STOP_PRS | exclusions(root, state, review_policy):
        raise ValueError(EXCLUSION_REASON)


def parse_version(value, label):
    if not isinstance(value, str) or not SEMVER.fullmatch(value.strip()):
        raise ValueError(f'{label}: invalid version {value!r}')
    return tuple(map(int, value.strip().split('.')))


def check_versions(respond_all, respond, requirements=None):
    if requirements is None:
        requirements = json.loads((ROOT/'requirements.json').read_text())['requires']
    for name, folder in [('respond-all', respond_all), ('respond', respond)]:
        limits = requirements.get(name)
        if not isinstance(limits, dict):
            raise ValueError(f'{name}: missing version range')
        lower = parse_version(limits.get('minimum'), f'{name} minimum')
        upper = parse_version(limits.get('maximum_exclusive'), f'{name} maximum_exclusive')
        if not lower < upper:
            raise ValueError(f'{name}: empty version range')
        found = parse_version((Path(folder)/'VERSION').read_text(), f'{name} VERSION')
        if not lower <= found < upper:
            raise ValueError(f'{name}: unsupported version {".".join(map(str, found))}')


def companions(respond_all, respond):
    """Return respond-all's collector and history modules and respond's snapshot module."""
    check_versions(respond_all, respond)
    for folder in (respond/'scripts', respond_all/'scripts'):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    return (load('respond_queue_collector', respond_all/'scripts/collect_feedback.py'),
            load('respond_queue_history', respond_all/'scripts/history.py'),
            load('respond_queue_snapshot', respond/'scripts/feedback_snapshot.py'))


def stamp():
    return datetime.now(timezone.utc).isoformat()


def digest_date(timestamp):
    if isinstance(timestamp, str):
        timestamp = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    if timestamp.utcoffset() is None:
        raise ValueError('digest timestamps must include a timezone')
    return timestamp.astimezone(TORONTO).date()


def infer_handoff_kind(reason, explicit=None):
    if explicit is not None:
        if explicit not in HANDOFF_KINDS:
            raise ValueError(f'handoff_kind must be one of {", ".join(HANDOFF_KINDS)}')
        return explicit
    text = str(reason or '')
    if EXTERNAL_HOLD_RE.search(text):
        return 'external_hold'
    if INFRA_BLOCKED_RE.search(text):
        return 'infra_blocked'
    return 'needs_decision'


def api(endpoint):
    result = subprocess.run(['gh', 'api', '--hostname', 'github.com', endpoint],
                            capture_output=True, text=True, timeout=120, check=True)
    return json.loads(result.stdout)


def pages(endpoint):
    found = []
    page = 1
    while True:
        rows = api(f'{endpoint}{"&" if "?" in endpoint else "?"}per_page=100&page={page}')
        if not isinstance(rows, list):
            raise ValueError('invalid inventory response')
        found.extend(rows)
        if len(rows) < 100:
            return found
        page += 1


def human(user):
    login = user.get('login', '').casefold()
    return (user.get('type') == 'User' and bool(login) and login != LOGIN and
            not any(word in login for word in ('[bot]', 'copilot', 'coderabbit')))


def current_requests(reviews):
    """Each human reviewer's latest decisive review, kept only while it requests changes."""
    latest = {}
    for review in sorted(reviews, key=lambda r: r.get('submitted_at') or ''):
        user = review.get('user') or {}
        if human(user) and review.get('state') in ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'):
            latest[user['login'].casefold()] = review
    return [r for r in latest.values() if r['state'] == 'CHANGES_REQUESTED']


def require_eligible_pr(pr, repository, checkout_map, drafts=DEFAULT_DRAFTS):
    require_mapped(repository, checkout_map)
    base_repo = ((pr.get('base') or {}).get('repo') or {}).get('full_name') or ''
    if base_repo.casefold() != repository.casefold():
        raise ValueError(f'PR base repository does not match {repository}')
    if (pr.get('state') != 'open' or (pr.get('draft') and drafts == 'skip') or
            (pr.get('user') or {}).get('login', '').casefold() != LOGIN):
        raise ValueError(f'expected an open, non-draft {repository} PR authored by {LOGIN}')


def eligible(pr, reviews, stack, triggers=None, *, repository=REPOSITORY, checkout_map=None):
    """Return current change requests; with triggers, every batch trigger must still be current."""
    require_eligible_pr(pr, repository, DEFAULT_CHECKOUTS if checkout_map is None else checkout_map)
    if not stack or any((p.get('user') or {}).get('login', '').casefold() != LOGIN for p in stack):
        raise ValueError('mixed or unknown stack ownership')
    requests = current_requests(reviews)
    if not requests:
        raise ValueError('no current human changes-requested review')
    if triggers is not None:
        wanted = [t for t in triggers if t.get('kind') == 'CHANGES_REQUESTED']
        if not wanted:
            raise ValueError('feedback batch has no changes-requested trigger')
        current = {r.get('html_url'): r for r in requests}
        for trigger in wanted:
            review = current.get(trigger.get('url'))
            if (not review or review['user']['login'].casefold() != (trigger.get('author') or '').casefold() or
                    (review.get('submitted_at') or '') > (trigger.get('date') or '')):
                raise ValueError('batch trigger is no longer the reviewer\'s current changes-requested review')
    return requests


def stack_members(pr, inventory=None):
    """Connected open stack through same-repository head branches, ancestors and descendants.

    Integration/default branches never link PRs, fork heads never link, and a
    branch heading two open PRs is ambiguous and fails closed.
    """
    base_repo = pr['base']['repo']
    repository = normalize_repo(base_repo.get('full_name'))
    if inventory is None:
        inventory = pages(f'repos/{repository}/pulls?state=open')
    default = base_repo.get('default_branch')
    if not default:
        raise ValueError('unknown default branch; stack cannot be resolved')
    blocked = {default, *INTEGRATION_BRANCHES, *REPOSITORY_INTEGRATION_BRANCHES.get(repository, ())}
    by_number = {p['number']: p for p in inventory}
    by_number[pr['number']] = pr

    def local_head(p):
        head = p.get('head') or {}
        return ((head.get('repo') or {}).get('full_name', '').casefold() == repository.casefold() and
                head.get('ref') not in blocked and bool(head.get('ref')))

    heads = {}
    for p in by_number.values():
        if local_head(p):
            heads.setdefault(p['head']['ref'], []).append(p['number'])

    def owner(ref):
        owners = heads.get(ref, [])
        if len(owners) > 1:
            raise ValueError(f'ambiguous stack: branch {ref} heads PRs {sorted(owners)}')
        return owners

    group, frontier = {pr['number']}, [pr['number']]
    while frontier:
        member = by_number[frontier.pop()]
        linked = list(owner(member['base']['ref'])) if member['base']['ref'] not in blocked else []
        if local_head(member):
            owner(member['head']['ref'])
            linked += [n for n, p in by_number.items() if p['base']['ref'] == member['head']['ref']]
        for number in linked:
            if number not in group:
                group.add(number); frontier.append(number)
    return [by_number[n] for n in sorted(group)]


def feedback_inventory(repository, number):
    base = f'repos/{repository}'
    return (pages(f'{base}/pulls/{number}/reviews'),
            pages(f'{base}/pulls/{number}/comments'),
            pages(f'{base}/issues/{number}/comments'))


def select_feedback(repository, number, snapshotter):
    return feedback.select_feedback(*feedback_inventory(repository, number),
                                    is_known_bot=snapshotter.is_known_bot)


def validate_triggers(triggers, current):
    available = {feedback.feedback_key(row): row for row in current}
    for row in triggers:
        live = available.get(feedback.feedback_key(row))
        if not live or any(live.get(k) != row.get(k) for k in ('kind', 'date', 'author', 'url', 'body')):
            raise ValueError('batch trigger changed or is no longer actionable; refresh analysis')


def snapshot(number, triggers, *, repository, checkout_map, drafts, snapshotter):
    pr = api(f'repos/{repository}/pulls/{number}')
    if pr.get('number') != number:
        raise ValueError('PR number does not match the requested number')
    require_eligible_pr(pr, repository, checkout_map, drafts)
    stack = stack_members(pr)
    if any((p.get('user') or {}).get('login', '').casefold() != LOGIN for p in stack):
        raise ValueError('mixed or unknown stack ownership')
    if not triggers:
        return pr
    if all('id' in row for row in triggers):
        validate_triggers(triggers, select_feedback(repository, number, snapshotter))
    else:
        # Resume reservations created before feedback IDs were stored.
        eligible(pr, pages(f'repos/{repository}/pulls/{number}/reviews'), stack, triggers,
                 repository=repository, checkout_map=checkout_map)
    return pr


def live_feedback(snapshotter, number, *, repository=REPOSITORY, url=None, ignore_known_bots=False):
    reviews, inline, issue = feedback_inventory(repository, number)
    return snapshotter.build_snapshot(url or pull_url(repository, number), LOGIN, issue, inline, reviews,
                                      ignore_known_bots=ignore_known_bots)


def frozen_snapshot(path):
    data = json.loads(Path(path).read_text())
    data = data.get('humanFeedbackSnapshot', data) if isinstance(data, dict) else data
    if not isinstance(data, dict) or data.get('schemaVersion') != 1 or not data.get('sha256'):
        raise ValueError('original humanFeedbackSnapshot required')
    return data


def batch_id(items, head=None):
    if items and all('id' in item for item in items):
        payload = [head, sorted(feedback.feedback_key(item) for item in items)]
    else:
        payload = sorted((item['url'], item['date']) for item in items)
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def ledger_entry(ledger_module, run_dir, number, batch, *, repository=REPOSITORY):
    entries = ledger_module.read(run_dir)['prs']
    url = pull_url(repository, number).casefold()
    entry = next((row for key, row in entries.items() if key.casefold() == url), None)
    if not entry:
        raise ValueError('PR missing from respond ledger')
    if batch_id(entry.get('untouched', []), entry.get('initialHeadSha')) != batch:
        raise ValueError('batch does not match frozen respond ledger')
    return entry


def read_state(root):
    state = read_json(root/'state.json', {'schema_version': 2})
    for key, value in (('jobs', {}), ('batches', {}), ('skips', []), ('pending_digest_dates', []),
                       ('escalations', {}), ('pending_review_requests', {})):
        state.setdefault(key, value)
    version = state.get('schema_version', 1)
    if version == 2:
        return state
    if version != 1:
        raise ValueError(f'unsupported response queue state schema {version!r}')
    state['batches'] = {
        f'{REPOSITORY}#{key}': {**row, **pr_fields(REPOSITORY, key.split(':', 1)[0])}
        for key, row in state['batches'].items()
    }
    for job in state['jobs'].values():
        job.update(pr_fields(REPOSITORY, job['number']))
        if job.get('batch_key'):
            job['batch_key'] = f"{REPOSITORY}#{job['batch_key']}"
    for row in state['skips']:
        match = PR_URL.fullmatch(row.get('url') or '') if isinstance(row, dict) else None
        if match:
            row.update(pr_fields(*match.groups()))
    state['schema_version'] = 2
    return state


@contextmanager
def locked(root):
    with shared_slots.locked(root):
        state = read_state(root)
        yield state
        state['skips'] = state['skips'][-SKIP_LIMIT:]
        save(root/'state.json', state)


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    with temp.open('w') as handle:
        handle.write(text); handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


def save(path, data):
    write_atomic(path, json.dumps(data, indent=2) + '\n')


def is_signoff_hold(untouched, requests):
    """True only when every untouched item is a pure sign-off hold review with no edits requested."""
    if not untouched or any(item.get('kind') != 'CHANGES_REQUESTED' for item in untouched):
        return False
    by_url = {r.get('html_url'): r for r in requests}
    for item in untouched:
        review = by_url.get(item.get('url'))
        if not review:
            return False
        body = ' '.join((review.get('body') or '').split())
        if not body or '?' in body or not SIGN_OFF_HOLD.fullmatch(body):
            return False
    return True


def add_skips(state, rows, *, dedupe=False):
    existing = list(state['skips'])
    if not dedupe:
        state['skips'] = (existing + list(rows))[-SKIP_LIMIT:]
        return
    for row in rows:
        key = (row.get('url'), row.get('command'), row.get('reason'), row.get('head'))
        matched = next(
            (i for i in range(len(existing) - 1, -1, -1)
             if isinstance(existing[i], dict)
             and (existing[i].get('url'), existing[i].get('command'),
                  existing[i].get('reason'), existing[i].get('head')) == key),
            None,
        )
        if matched is not None:
            existing[matched] = {**existing[matched], 'at': row.get('at', existing[matched].get('at'))}
        else:
            existing.append(row)
    state['skips'] = existing[-SKIP_LIMIT:]


def active_jobs(state):
    return [j for j in state['jobs'].values() if j.get('status') == 'active']


def reserve(state, phase, number, head, batch, run_dir, thread, host_ready, *,
            state_root, repository=REPOSITORY, items=()):
    if not host_ready:
        raise ValueError('Mac busy, offline or status unknown')
    shared_slots.check_capacity(state_root, 'respond-queue', phase, number, active_jobs(state), repository=repository)
    identity = pr_fields(repository, number)
    key = batch_key(repository, number, batch)
    prior = state['batches'].get(key)
    if items and all('id' in item for item in items):
        claimed = {feedback.feedback_key(item) for item in items}
        for other_key, other in state['batches'].items():
            if (other_key != key and other.get('pr_key') == identity['pr_key']
                    and head in (other.get('head'), other.get('initial_head'))
                    and claimed.intersection(other.get('feedback_ids', []))):
                raise ValueError('feedback id already claimed at this head; resume saved run')
    else:
        claimed = set()
    if prior and prior['status'] in TERMINAL:
        raise ValueError('feedback batch already terminal')
    if phase == 'fix':
        waiting = [k for k, r in state['batches'].items()
                   if r.get('pr_key') == identity['pr_key'] and r.get('status') == 'waiting_ci']
        if waiting:
            raise ValueError(f'CI pending for {waiting[0]}; settle it before another fixer on this PR')
        if not prior or prior['status'] not in ('analyzed', 'ci_settled', 'no_push'):
            raise ValueError('fix requires a finished analysis or settled CI')
        if prior['fix_rounds'] >= 2:
            raise ValueError('two fix rounds exhausted; hand off to Alexis')
        if prior['commits']:
            ci = prior.get('ci') or {}
            if ci.get('state') not in ('passed', 'failed') or ci.get('head') != prior['head']:
                raise ValueError('settled exact-head CI required before another fixer')
            if head != prior['head']:
                raise ValueError('claim head differs from the CI-observed pushed head')
    elif prior and prior['status'] not in ('queued', 'analyzed'):
        raise ValueError(f'analysis not allowed while batch is {prior["status"]}')
    record = state['batches'].setdefault(key, dict(copy.deepcopy(BATCH_DEFAULTS), **identity,
                                                   feedback_batch=batch, head=head, initial_head=head, status='queued',
                                                   run_dir=str(run_dir), feedback_ids=sorted(claimed)))
    if phase == 'fix':
        record['fix_rounds'] += 1
    token = uuid.uuid4().hex
    state['jobs'][token] = dict(token=token, **identity, phase=phase, head=head, batch_key=key,
        run_dir=str(run_dir), thread=thread, status='active', started_at=stamp())
    record['status'] = 'active'
    return token


def finish(state, token, outcome, cleanup):
    job = state['jobs'].get(token)
    if not job:
        raise ValueError('unknown reservation token')
    if job['status'] != 'active':
        raise ValueError('reservation already finished')
    if not cleanup:
        raise ValueError('verify worker and runtime cleanup before release')
    if job.get('purpose') == 'draft_review_request':
        if outcome.get('status') != 'no_push' or outcome.get('commits') or outcome.get('reason_code'):
            raise ValueError('draft request cleanup requires no_push and no commits or escalation')
        job.update(status='finished', finished_at=stamp())
        return
    record = state['batches'][job['batch_key']]
    status = outcome.get('status')
    allowed = {'analysis': ('analyzed', 'handoff', 'skipped'),
               'fix': ('waiting_ci', 'no_push', 'handoff', 'skipped')}[job['phase']]
    if status not in allowed:
        raise ValueError(f'{job["phase"]} reservations finish as one of {", ".join(allowed)}; '
                         'use complete after settled CI')
    if status in ('handoff', 'skipped') and not str(outcome.get('reason') or '').strip():
        raise ValueError('handoffs/skips require a reason')
    ci = outcome.get('ci')
    commits = outcome.get('commits', [])
    if status == 'waiting_ci':
        head = outcome.get('head')
        if (not isinstance(head, str) or not SHA.fullmatch(head) or not commits or head not in commits or
                not isinstance(ci, dict) or ci.get('state') != 'pending' or ci.get('head') != head):
            raise ValueError('waiting_ci requires the pushed 40-hex head in commits and pending CI on that head')
    if status == 'no_push':
        if commits or not isinstance(ci, dict) or ci.get('state') != 'not_required':
            raise ValueError('no_push requires no commits and ci.state not_required')
        if outcome.get('head', record['head']) != record['head']:
            raise ValueError('no_push cannot move the head')
        ci = {**ci, 'head': record['head']}
    for field in ('actions', 'commits', 'replies'):
        record[field].extend(outcome.get(field, []))
    if status == 'waiting_ci' or (status == 'handoff' and outcome.get('head') in commits):
        record['head'] = outcome['head']
    if 're_request' in outcome and not record.get('feedback_ids'):
        record['re_request'] = outcome['re_request']
    if isinstance(ci, dict):
        record['ci'] = ci
    if status == 'handoff':
        kind = infer_handoff_kind(outcome.get('reason'), outcome.get('handoff_kind'))
        record.update(status=status, handoff_reason=outcome.get('reason'), handoff_kind=kind, updated_at=stamp())
    else:
        record.update(status=status, handoff_reason=record.get('handoff_reason'), updated_at=stamp())
    if status == 'skipped':
        record['skip_reason'] = outcome['reason']
    job.update(status='finished', finished_at=stamp())


def require_idle(state, repository, number):
    if any(j['pr_key'] == pr_key(repository, number) for j in active_jobs(state)):
        raise ValueError('worker still active; retain reservation')


def batch_record(state, repository, number, batch):
    record = state['batches'].get(batch_key(repository, number, batch))
    if not record:
        raise ValueError('unknown feedback batch')
    return record


def observe_ci(state, number, batch, head, ci, *, repository=REPOSITORY):
    require_idle(state, repository, number)
    record = batch_record(state, repository, number, batch)
    if record['status'] != 'waiting_ci':
        raise ValueError(f'CI observation requires waiting_ci, batch is {record["status"]}')
    pending = record.get('ci') or {}
    if (not isinstance(ci, dict) or ci.get('state') not in SETTLED_CI or ci.get('head') != head or
            record['head'] != head or pending.get('head') != head):
        raise ValueError('settled exact-head CI evidence required')
    record.update(ci=ci, status='ci_settled', updated_at=stamp())


def handoff(state, number, batch, reason, kind=None, *, repository=REPOSITORY):
    require_idle(state, repository, number)
    record = batch_record(state, repository, number, batch)
    if record['status'] in TERMINAL:
        raise ValueError(f'batch already terminal ({record["status"]})')
    if not reason.strip():
        raise ValueError('handoff reason required')
    resolved_kind = infer_handoff_kind(reason, kind)
    record.update(status='handoff', handoff_reason=reason, handoff_kind=resolved_kind, updated_at=stamp())


def complete(state, number, batch, entry, settled, *, repository=REPOSITORY):
    require_idle(state, repository, number)
    record = batch_record(state, repository, number, batch)
    ci = record.get('ci') or {}
    if record['status'] == 'ci_settled':
        if ci.get('state') != 'passed' or ci.get('head') != record['head']:
            raise ValueError('completion requires passed CI on the exact pushed head')
    elif record['status'] == 'no_push':
        if ci.get('state') != 'not_required' or record['commits']:
            raise ValueError('no_push completion requires no pushed commits')
    else:
        raise ValueError(f'completion requires ci_settled or no_push, batch is {record["status"]}')
    head = entry.get('currentHeadSha') or entry.get('publishedHeadSha') or entry.get('initialHeadSha')
    if entry.get('status') == 'skipped' or head != record['head'] or not settled(entry):
        raise ValueError('completion requires a matching settled respond ledger on the recorded head')
    if record.get('feedback_ids') and (not record.get('publication_settled')
                                       or record.get('publication_head') != record['head']):
        raise ValueError('completion requires the queue publication readbacks for this batch')
    record.update(status='completed', updated_at=stamp())


def normalized(rows, defaults, key=None):
    result = []
    for name, row in rows:
        row = row if isinstance(row, dict) else {'invalid': row}
        merged = {**copy.deepcopy(defaults), **row}
        if key:
            merged.setdefault(key, name)
        if merged.get('status') == 'handoff' and not merged.get('handoff_kind'):
            merged['handoff_kind'] = infer_handoff_kind(merged.get('handoff_reason'))
        result.append(merged)
    return result


def handoffs_grouped(prs):
    grouped = {kind: [] for kind in HANDOFF_KINDS}
    for row in prs:
        if row.get('status') == 'handoff':
            kind = row.get('handoff_kind') if row.get('handoff_kind') in grouped else infer_handoff_kind(row.get('handoff_reason'))
            grouped[kind].append(row)
    return grouped


def digest(state, day=None):
    jobs = normalized(state.get('jobs', {}).items(), JOB_DEFAULTS, 'token')
    all_prs = normalized(state.get('batches', {}).items(), BATCH_DEFAULTS)
    all_skips = [s if isinstance(s, dict) else {'reason': str(s)} for s in state.get('skips', [])][-SKIP_LIMIT:]
    if day is not None:
        prs = [
            row for row in all_prs
            if row.get('status') not in TERMINAL
            or (row.get('updated_at') and digest_date(row['updated_at']) == day)
        ]
        skips = [s for s in all_skips if s.get('at') and digest_date(s['at']) == day]
        reservations = [j for j in jobs if j.get('status') == 'active']
    else:
        prs, skips, reservations = all_prs, all_skips, jobs
    payload = {'schema_version': 2, 'generated_at': stamp(),
               'prs': prs, 'handoffs_by_kind': handoffs_grouped(prs),
               'reservations': reservations, 'skips': skips,
               'escalations': [row['line'] for row in state.get('escalations', {}).values()
                               if day is None or digest_date(row['at']) == day],
               'source': 'Recorded evidence; not a live CI refresh'}
    if day is not None:
        payload['date'] = day.isoformat()
    return payload


def _pr_line(r):
    ci = r.get('ci') if isinstance(r.get('ci'), dict) else {}
    kind = f" [{r['handoff_kind']}]" if r.get('status') == 'handoff' and r.get('handoff_kind') else ''
    return (f"- {r.get('pr_key')}: {r.get('status')}{kind}; rounds {r.get('fix_rounds')}/2; "
            f"CI {ci.get('state')} {(ci.get('head') or '')[:8]}; {r.get('handoff_reason') or ''}").rstrip()


def digest_markdown(data):
    header = f"# Respond queue for {data['date']}" if data.get('date') else '# Respond queue'
    lines = [header, '', data['generated_at'], '']
    grouped = data.get('handoffs_by_kind') or handoffs_grouped(data.get('prs', []))
    sections = (
        ("Needs Alexis's decision", grouped.get('needs_decision', [])),
        ('Waiting on external sign-off', grouped.get('external_hold', [])),
        ('Blocked by CI / infrastructure', grouped.get('infra_blocked', [])),
    )
    for title, rows in sections:
        if rows:
            lines.extend([f'## {title}', ''])
            lines.extend(_pr_line(r) for r in rows)
            lines.append('')
    if data.get('escalations'):
        lines.extend(['## Escalations', '', *data['escalations'], ''])
    other = [r for r in data.get('prs', []) if r.get('status') != 'handoff']
    if other:
        lines.extend(['## Completed and in progress', ''])
        lines.extend(_pr_line(r) for r in other)
        lines.append('')
    for j in data.get('reservations', []):
        if j.get('status') == 'active':
            lines.append(f"- Active {j.get('phase')} {j.get('pr_key')} thread {j.get('thread')} token {j.get('token')}")
    skips = data.get('skips', [])
    attention = [s for s in skips if s.get('status') == 'needs_attention']
    if attention:
        lines.extend(['', '## Checkout needs attention', ''])
        lines.extend(f"- {s['ping']}" for s in attention)
    other_skips = [s for s in skips if s.get('status') != 'needs_attention']
    for s in other_skips[-20:]:
        label = s.get('pr_key') or s.get('url') or s.get('command') or ''
        lines.append(f"- Skip: {label} {s.get('reason')}".rstrip())
    return '\n'.join(lines).rstrip() + '\n'


def export_dated_digest(root, state, day):
    data = digest(state, day=day)
    directory = root / 'digest'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'{day.isoformat()}.json'
    write_atomic(directory / f'{day.isoformat()}.md', digest_markdown(data))
    save(target, data)
    key = day.isoformat()
    if key in state.get('pending_digest_dates', []):
        state['pending_digest_dates'].remove(key)
    return target


def record_pending_date(state, day):
    key = day.isoformat()
    if key not in state['pending_digest_dates']:
        state['pending_digest_dates'].append(key)


def try_export_today(root, state):
    day = digest_date(datetime.now(timezone.utc))
    record_pending_date(state, day)
    try:
        export_dated_digest(root, state, day)
    except OSError:
        pass


def skip_row(url, reason, **details):
    return {**pr_fields(*url_identity(url)), 'url': url, 'reason': reason, **details}


def escalation(state, code, repository, number, head):
    if code not in ESCALATION_REASONS or not SHA.fullmatch(head or ''):
        raise ValueError('escalation requires a supported reason and exact head')
    key = f'{pr_key(repository, number)}:{head}:{code}'
    if key in state['escalations']:
        return None
    line = f'{pr_key(repository, number).lower()} {head} {ESCALATION_REASONS[code]}'
    state['escalations'][key] = dict(line=line, at=stamp(), **pr_fields(repository, number), head=head)
    return line


def not_claimed(state, row):
    """Preserve same-head batch ownership even when a wake adds another item."""
    all_items = row['untouched']
    records = [(key, r) for key, r in state['batches'].items() if r.get('pr_key') == row['pr_key']]
    # A verified reply settles that version across later pushes. Unfinished
    # feedback can be verified again at a genuinely different head.
    settled = {f'{item["url"]}@{item["date"]}' for _, r in records
               for item in r.get('addressed', {}).values()}
    seen, resumes = set(), []
    ids = {feedback.feedback_key(item) for item in all_items}
    for key, record in records:
        if row['headSha'] not in (record.get('initial_head'), record.get('head')):
            continue
        owned = set(record.get('feedback_ids', []))
        matching = owned & ids
        if not owned and key == batch_key(row['repository'], row['number'], batch_id([
            {k: v for k, v in item.items() if k != 'id'} for item in all_items
        ])):
            matching = ids
        if matching:
            seen.update(matching)
            if record['status'] not in TERMINAL:
                resumes.append(dict(batch=record['feedback_batch'], head=record['head'],
                                    status=record['status'], run_dir=record.get('run_dir'),
                                    **pr_fields(row['repository'], row['number'])))
    return [item for item in all_items if feedback.feedback_key(item) not in seen
            and f'{item["url"]}@{item["date"]}' not in settled], resumes


def plan(args, collector, history, checkout_map, repository, snapshotter, policy):
    repositories = [repository] if repository else [repo for repo in checkout_map if repo in DEFAULT_CHECKOUTS]
    for repo in repositories:
        require_mapped(repo, checkout_map)
    if repository and args.number:
        candidates = [pull_url(repository, args.number)]
    else:
        candidates = [pr['url'] for pr in collector.discover(LOGIN, repositories)] if repositories else []
    state = read_state(args.state)
    excluded = exclusions(args.state, state, args.review_skip_prs)
    stack_inventories, checkouts = {}, {}
    rows, skipped, pings, resumes, ready_requests = [], [], [], [], []
    history_state = history.read_state(history.state_dir())
    report = {'viewer': LOGIN, 'scanned': 0, 'matches': [], 'excluded': [], 'complete': True}
    for url in dict.fromkeys(candidates):
        repo, number = url_identity(url)
        if repo not in repositories or (args.number is not None and number != args.number):
            continue
        identity = pr_fields(repo, number)
        explicit_stop = identity['pr_key'] in STOP_PRS
        if identity['pr_key'] in excluded and not explicit_stop:
            skipped.append(skip_row(url, EXCLUSION_REASON))
            continue
        pr = api(f'repos/{repo}/pulls/{number}')
        if pr.get('number') != number:
            raise ValueError('PR number does not match the requested number')
        try:
            require_eligible_pr(pr, repo, checkout_map, 'handle' if explicit_stop else policy['drafts'])
        except ValueError as exc:
            skipped.append(skip_row(url, str(exc), head=pr['head']['sha']))
            continue
        report['scanned'] += 1
        items = select_feedback(repo, number, snapshotter)
        pending = state['pending_review_requests'].get(identity['pr_key'])
        if not items and not pending:
            skipped.append(skip_row(url, 'no current actionable human feedback'))
            continue
        head = pr['head']['sha']
        if explicit_stop:
            rows.append((None, 'stop_list', url, head))
            continue
        if repo not in stack_inventories:
            stack_inventories[repo] = pages(f'repos/{repo}/pulls?state=open')
        try:
            stack = stack_members(pr, stack_inventories[repo])
        except ValueError:
            rows.append((None, 'mixed_stack', url, head))
            continue
        if any((p.get('user') or {}).get('login', '').casefold() != LOGIN for p in stack):
            rows.append((None, 'mixed_stack', url, head))
            continue
        if pending and not pr.get('draft'):
            ready_requests.append({**identity, 'url': url, 'headSha': head})
        if not items:
            continue
        if repo not in checkouts:
            checkouts[repo] = resolve_checkout(repo, checkout_map)
        checkout, error = checkouts[repo]
        if error:
            skipped.append(skip_row(url, error, head=head))
            continue
        match = {**identity, 'url': url, 'title': pr.get('title'), 'headSha': head,
                 'checkout': checkout, 'labels': [label['name'] for label in pr.get('labels', [])],
                 'draft': bool(pr.get('draft')), 'drafts': policy['drafts'], 'auto_split': policy['auto_split'],
                 'signal': 'actionable', 'feedback': items[-1], 'untouched': items}
        report['matches'].append(match)
        rows.append((match, None, url, head))
    save(args.state/'discovery.json', report)
    remaining = []
    with locked(args.state) as state:
        excluded = exclusions(args.state, state, args.review_skip_prs)
        for row, code, url, head in rows:
            repo, number = url_identity(url)
            if code:
                line = escalation(state, code, repo, number, head)
                if line:
                    pings.append(line)
                skipped.append(skip_row(url, ESCALATION_REASONS[code], head=head))
                continue
            if row['pr_key'] in excluded:
                skipped.append(skip_row(url, EXCLUSION_REASON, head=head))
                continue
            items, resume = not_claimed(state, row)
            resumes.extend(resume)
            # The legacy publisher recorded completed feedback and explicit skips.
            # Keep its history for previously seen items; never use author pushes
            # or approval status as a substitute for per-item verification.
            handled = set(history_state['prs'].get(url, {}).get('handled', []))
            items = [item for item in items if history.item_key(item) not in handled]
            if not items:
                if row['untouched']:
                    skipped.append(skip_row(url, 'resume saved run' if resume else 'feedback already recorded', head=head))
                continue
            # Route explicit author questions and disabled splits to one durable
            # escalation. Keep other findings runnable in the same wake.
            actionable = []
            for item in items:
                code = ('question_for_author' if item.get('decisionQuestion') else
                        'split_disabled' if item.get('splitRequested') and not policy['auto_split'] else None)
                if code:
                    line = escalation(state, code, repo, number, head)
                    if line:
                        pings.append(line)
                else:
                    actionable.append(item)
            wrapper_ids = {item.get('reviewId') for item in actionable if item['kind'] == 'inline'}
            blocked_ids = {item.get('reviewId') for item in items if item not in actionable and item['kind'] == 'inline'}
            actionable = [item for item in actionable if not (
                item.get('reviewWrapper') and item['id'] in blocked_ids - wrapper_ids)]
            if not actionable:
                continue
            batch = batch_id(actionable, head)
            hold = is_signoff_hold(actionable, [{'html_url': item['url'], 'body': item['body']}
                                                for item in actionable if item['kind'] == 'CHANGES_REQUESTED'])
            if hold:
                state['batches'][batch_key(repo, number, batch)] = dict(
                    copy.deepcopy(BATCH_DEFAULTS), **pr_fields(repo, number), feedback_batch=batch,
                    head=head, initial_head=head, status='handoff', handoff_reason=HOLD_REASON,
                    handoff_kind='external_hold', feedback_ids=[feedback.feedback_key(i) for i in actionable],
                    updated_at=stamp(),
                )
                skipped.append(skip_row(url, HOLD_REASON, head=head))
            else:
                remaining.append({**row, 'untouched': actionable, 'feedback': actionable[-1], 'feedback_batch': batch})
        add_skips(state, ({**s, 'at': stamp(), 'command': 'plan'} for s in skipped), dedupe=True)
    save(args.output, {**report, 'matches': remaining, 'skips': skipped,
                       'resumes': resumes, 'ready_review_requests': ready_requests, 'escalations': pings})
    return {'selection': str(args.output), 'count': len(remaining), 'escalations': pings}


def verify_job(args, token, head, expected, checkout_map, policy, history, snapshotter):
    state = read_state(args.state)
    job = state['jobs'].get(token)
    if not job or job['status'] != 'active' or job['phase'] != 'fix':
        raise ValueError('mutation requires active fixer reservation')
    repository, number = job['repository'], job['number']
    require_not_excluded(args.state, state, args.review_skip_prs, repository, number)
    batch = state['batches'][job['batch_key']]['feedback_batch']
    entry = ledger_entry(history.ledger, job['run_dir'], number, batch, repository=repository)
    pr = snapshot(number, entry['untouched'], repository=repository, checkout_map=checkout_map,
                  drafts=policy['drafts'], snapshotter=snapshotter)
    if pr['head']['sha'] != head:
        raise ValueError('remote head moved; stop mutation')
    if url_identity(expected['url']) != (repository, number):
        raise ValueError('feedback snapshot belongs to a different PR')
    if live_feedback(snapshotter, number, repository=repository, url=expected['url'],
                     ignore_known_bots=expected.get('ignoreKnownBots', False)) != expected:
        raise ValueError('human feedback changed since analysis; stop mutation')
    with locked(args.state) as state:
        require_not_excluded(args.state, state, args.review_skip_prs, repository, number)
        if state['jobs'].get(token) != job:
            raise ValueError('reservation changed during guard; stop mutation')
    return job, entry, pr


def publish_batch(args, checkout_map, policy, history, snapshotter):
    manifest = json.loads(args.manifest.read_text())
    head = manifest['expectedHeadSha']
    expected = frozen_snapshot(args.manifest)
    guard = lambda: verify_job(args, args.token, head, expected, checkout_map, policy, history, snapshotter)
    job, entry, pr = guard()
    repo, number = job['repository'], job['number']
    items = {feedback.feedback_key(item): item for item in entry['untouched']}
    rows = publication.validate_manifest(manifest, items, ESCALATION_REASONS, args.checkout, head, policy)
    publisher = load('respond_queue_publisher', args.respond/'scripts/publish.py')
    batch = read_state(args.state)['batches'][job['batch_key']]
    path = Path(job['run_dir'])/'queue-publication'/repo/str(number)/batch['feedback_batch']
    replies, reviewers, pings = {}, set(), []
    blocked = False

    def escalate(code):
        with locked(args.state) as state:
            line = escalation(state, code, repo, number, head)
        if line:
            pings.append(line)

    def record(item_key, result, split=None):
        with locked(args.state) as state:
            current = state['batches'][job['batch_key']]
            addressed = current.setdefault('addressed', {})
            if not addressed.get(item_key, {}).get('reply'):
                addressed[item_key] = result
            if result['reply']:
                if result['reply'] not in current['replies']:
                    current['replies'].append(result['reply'])
                defer_request(state, job['pr_key'], items[item_key]['author'], job['batch_key'])
                if split:
                    defer_request(state, pr_key(repo, split[1]['number']), items[item_key]['author'],
                                  job['batch_key'], split_key=item_key)

    def request(reviewer, url, target_number, target_head, target, *, allow_draft, split_key=None):
        key = pr_key(repo, target_number)
        with locked(args.state) as state:
            current = state['batches'][job['batch_key']]
            previous = (current.get('split_review_requests', {}).get(split_key, {}) if split_key
                        else current['re_request'].get(reviewer, {}))
            if previous.get('headSha') == target_head and (
                    previous.get('pendingVerified') or previous.get('exhausted')):
                return previous
            pending = defer_request(state, key, reviewer, job['batch_key'], split_key=split_key)
        result = publication.publish_action(
            publisher, request_path(args.state, repo, target_number, pending, target_head),
            f'reviewer-{reviewer.casefold()}', url, target_head, target, reviewers=[reviewer],
            viewer=LOGIN, allow_draft=allow_draft, before_write=guard)
        readback = reviewer_readback(result, reviewer)
        with locked(args.state) as state:
            if readback.get('exhausted'):
                line = escalation(state, 'request_failed', repo, target_number, target_head)
                if line:
                    pings.append(line)
            if readback.get('exhausted') or readback.get('status') == 'verified':
                settle_pending(state, key, reviewer.casefold(), readback)
        return readback

    for key, row in rows.items():
        item = items[key]
        outcome = row['outcome']
        if outcome == 'escalate':
            escalate(row['reasonCode'])
            continue
        if outcome == 'no_change':
            record(key, {'url': item['url'], 'date': item['date'], 'reply': None, 'outcome': outcome})
            continue
        if outcome == 'covered':
            continue
        if outcome == 'split':
            guard()
            split = publication.verify_split(row, pr, args.checkout, api, repo, LOGIN, job['head'])
        else:
            split = None
        existing = batch.get('addressed', {}).get(key)
        if existing and existing.get('reply'):
            replies[key] = existing['reply']
        else:
            guard()
            reply = publication.reply_for(item, row, repo)
            result = publication.publish_action(publisher, path, key, entry['url'], head, manifest,
                                                replies=[reply], viewer=LOGIN, before_write=guard)
            readback = result.get('replies', {}).get(reply['key'], {})
            if result['status'] == 'stale' or readback.get('status') != 'verified':
                blocked = True
                continue
            replies[key] = readback['url']
            record(key, {'url': item['url'], 'date': item['date'], 'reply': readback['url']}, split)
        reviewers.add(item['author'])
        if split:
            guard()
            split_url, split_pr = split
            observed_head = split_pr['head']['sha']
            target = publication.review_target(snapshotter, live_feedback, split_url, repo,
                                               split_pr['number'], observed_head)
            readback = request(item['author'], split_url, split_pr['number'], observed_head, target,
                               allow_draft=False, split_key=key)
            if not readback.get('exhausted') and readback.get('status') != 'verified':
                blocked = True

    requests = {}
    # Materialize the union from verified replies, including a replay after a
    # crash between publication and the final checkpoint.
    for login in sorted(reviewers, key=str.casefold):
        _, _, current_pr = guard()
        if current_pr.get('draft') and policy['drafts'] == 'handle_no_rerequest':
            with locked(args.state) as state:
                defer_request(state, job['pr_key'], login, job['batch_key'])
            requests[login] = {'status': 'deferred_draft', 'headSha': head}
            continue
        readback = request(login, entry['url'], number, head, manifest, allow_draft=policy['drafts'] == 'handle')
        requests[login] = readback
        if not readback.get('exhausted') and readback.get('status') != 'verified':
            blocked = True
    with locked(args.state) as state:
        record = state['batches'][job['batch_key']]
        record['re_request'].update(requests)
        record['publication_head'] = head
        needs_decision = any(row['outcome'] == 'escalate' for row in rows.values()) or any(
            r.get('exhausted') for r in (*requests.values(), *record.get('split_review_requests', {}).values()))
        record['publication_settled'] = not blocked and not needs_decision
    status = 'retry' if blocked else 'needs_decision' if needs_decision else 'published'
    return {'status': status, 'replies': replies,
            're_request': requests, 'escalations': pings}


def reviewer_readback(result, login):
    if result['status'] == 'stale':
        return {'status': 'stale', 'reason': result.get('reason')}
    return result.get('reviewers', {}).get(login, {'status': result['status']})


def defer_request(state, key, login, batch, *, split_key=None):
    pending = state['pending_review_requests'].setdefault(key, {})
    row = pending.setdefault(login.casefold(), {
        'login': login, 'request_id': uuid.uuid4().hex, 'targets': [], 'at': stamp(),
    })
    target = {'batch': batch, 'split_key': split_key}
    if target not in row['targets']:
        row['targets'].append(target)
    return row


def request_path(root, repository, number, row, head):
    return root/'review-requests'/repository/str(number)/row['request_id']/head


def settle_pending(state, key, login, readback):
    pending = state['pending_review_requests'].get(key, {})
    row = pending.pop(login, None)
    if row:
        for target in row['targets']:
            batch = state['batches'].get(target['batch'])
            if not batch:
                continue
            if target['split_key']:
                batch.setdefault('split_review_requests', {})[target['split_key']] = readback
            else:
                batch['re_request'][row['login']] = readback
    if not pending:
        state['pending_review_requests'].pop(key, None)


def request_ready(args, repository, number, checkout_map, snapshotter):
    identity = pr_fields(repository, number)
    key = identity['pr_key']
    require_mapped(repository, checkout_map)
    if not args.host_ready:
        raise ValueError('Mac busy, offline or status unknown')
    token = uuid.uuid4().hex
    with locked(args.state) as state:
        require_not_excluded(args.state, state, args.review_skip_prs, repository, number)
        pending = dict(state['pending_review_requests'].get(key, {}))
        if not pending:
            return {'status': 'nothing_pending', 'escalations': []}
        shared_slots.check_capacity(args.state, 'respond-queue', 'fix', number, active_jobs(state),
                                    repository=repository)
        state['jobs'][token] = dict(token=token, **identity, phase='fix', status='active',
                                    thread=args.thread, started_at=stamp(), purpose='draft_review_request')
    pings, requests = [], {}
    try:
        publisher = load('respond_queue_publisher', args.respond/'scripts/publish.py')
        pr = snapshot(number, [], repository=repository, checkout_map=checkout_map,
                      drafts='handle', snapshotter=snapshotter)
        if pr.get('draft'):
            return {'status': 'deferred_draft', 'escalations': []}
        head = pr['head']['sha']
        url = pull_url(repository, number)
        target = publication.review_target(snapshotter, live_feedback, url, repository, number, head)
        def guard_ready():
            with locked(args.state) as state:
                require_not_excluded(args.state, state, args.review_skip_prs, repository, number)
                if state['jobs'].get(token, {}).get('status') != 'active':
                    raise ValueError('draft review request reservation changed')
            current = snapshot(number, [], repository=repository, checkout_map=checkout_map,
                               drafts='handle', snapshotter=snapshotter)
            if current.get('draft') or current['head']['sha'] != head:
                raise ValueError('draft status or head changed; retry on a later wake')

        for login, row in pending.items():
            guard_ready()
            path = request_path(args.state, repository, number, row, head)
            result = publication.publish_action(
                publisher, path, f'reviewer-{login}', url, head, target,
                reviewers=[row['login']], viewer=LOGIN, allow_draft=False, before_write=guard_ready)
            readback = reviewer_readback(result, row['login'])
            requests[row['login']] = readback
            with locked(args.state) as state:
                if readback.get('exhausted'):
                    line = escalation(state, 'request_failed', repository, number, head)
                    if line:
                        pings.append(line)
                if readback.get('status') == 'verified' or readback.get('exhausted'):
                    settle_pending(state, key, login, readback)
        return {'status': 'recorded', 're_request': requests, 'escalations': pings}
    finally:
        with locked(args.state) as state:
            state['jobs'][token].update(status='finished', finished_at=stamp())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--respond-all', type=Path, default=ROOT.parent/'respond-all')
    parser.add_argument('--respond', type=Path, default=ROOT.parent/'respond')
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE)
    parser.add_argument('--config', help='Override the respond-queue config.json')
    parser.add_argument('--repos-config', type=Path, help='Override the shared review-queue repository map')
    parser.add_argument('--review-skip-prs', type=Path, help='Override the read-only review-queue skip policy')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan'); p.add_argument('--output', type=Path, required=True)
    p.add_argument('--repo', metavar='OWNER/REPO', help='Restrict to one mapped repository (default: all mapped repos)')
    p.add_argument('--number', type=int, metavar='N', help='Restrict to this PR number in the selected repositories')
    per_pr = argparse.ArgumentParser(add_help=False)
    per_pr.add_argument('--repo', metavar='OWNER/REPO', default=REPOSITORY,
                        help=f'Repository of this PR (default: {REPOSITORY})')
    per_pr.add_argument('--number', type=int, required=True)
    per_pr.add_argument('--batch', required=True)
    p = sub.add_parser('claim', parents=[per_pr]); p.add_argument('--phase', choices=['analysis', 'fix'], required=True)
    p.add_argument('--head', required=True); p.add_argument('--run-dir', type=Path, required=True)
    p.add_argument('--thread', required=True); p.add_argument('--host-ready', action='store_true')
    p = sub.add_parser('guard'); p.add_argument('--token', required=True); p.add_argument('--head', required=True)
    p.add_argument('--snapshot', type=Path, required=True,
                   help='analysis/publication plan or snapshot file holding the original humanFeedbackSnapshot')
    p = sub.add_parser('guard-split')
    p.add_argument('--token', required=True)
    p.add_argument('--head', required=True)
    p.add_argument('--snapshot', type=Path, required=True)
    p.add_argument('--spec', type=Path, required=True)
    p.add_argument('--checkout', type=Path, required=True)
    p = sub.add_parser('publish'); p.add_argument('--token', required=True)
    p.add_argument('--manifest', type=Path, required=True)
    p.add_argument('--checkout', type=Path, required=True)
    p = sub.add_parser('request-ready')
    p.add_argument('--repo', default=REPOSITORY)
    p.add_argument('--number', type=int, required=True)
    p.add_argument('--host-ready', action='store_true')
    p.add_argument('--thread', required=True)
    p = sub.add_parser('finish'); p.add_argument('--token', required=True)
    p.add_argument('--outcome', type=Path, required=True); p.add_argument('--cleanup-verified', action='store_true')
    p = sub.add_parser('observe-ci', parents=[per_pr])
    p.add_argument('--head', required=True); p.add_argument('--ci', type=Path, required=True)
    p = sub.add_parser('complete', parents=[per_pr])
    p.add_argument('--run-dir', type=Path, required=True)
    p = sub.add_parser('handoff', parents=[per_pr])
    p.add_argument('--reason', required=True)
    p.add_argument('--kind', choices=HANDOFF_KINDS)
    p.add_argument('--reason-code', choices=ESCALATION_REASONS)
    d = sub.add_parser('digest').add_mutually_exclusive_group()
    d.add_argument('--date', type=date.fromisoformat)
    d.add_argument('--retry-pending', action='store_true')
    args = parser.parse_args(argv)
    identity = {}
    try:
        repository = normalize_repo(args.repo) if getattr(args, 'repo', None) is not None else None
        number = getattr(args, 'number', None)
        if number is not None and number < 1:
            raise ValueError('PR number must be positive')
        if repository and number:
            identity = pr_fields(repository, number)
        if args.command == 'digest':
            with locked(args.state) as state:
                if args.retry_pending:
                    exports, failures = [], {}
                    for key in list(state['pending_digest_dates']):
                        try:
                            exports.append(str(export_dated_digest(args.state, state, date.fromisoformat(key))))
                        except OSError as exc:
                            failures[key] = str(exc)
                    print(json.dumps({'exports': exports, 'failures': failures}))
                    return 2 if failures else 0
                data = digest(state)
                save(args.state/'digest-index.json', data)
                write_atomic(args.state/'digest.md', digest_markdown(data))
                target_day = args.date or digest_date(datetime.now(timezone.utc))
                dated_path = export_dated_digest(args.state, state, target_day)
            print(dated_path if args.date else args.state/'digest-index.json'); return 0
        if args.command == 'observe-ci':
            ci = json.loads(args.ci.read_text())
            with locked(args.state) as state:
                observe_ci(state, number, args.batch, args.head, ci, repository=repository)
                try_export_today(args.state, state)
            return 0
        if args.command == 'handoff':
            with locked(args.state) as state:
                record = batch_record(state, repository, number, args.batch)
                handoff(state, number, args.batch, args.reason, args.kind, repository=repository)
                line = escalation(state, args.reason_code, repository, number, record['head']) if args.reason_code else None
                try_export_today(args.state, state)
            if line:
                print(line)
            return 0
        if args.command == 'complete':
            _, history, _ = companions(args.respond_all, args.respond)
            entry = ledger_entry(history.ledger, args.run_dir, number, args.batch, repository=repository)
            with locked(args.state) as state:
                complete(state, number, args.batch, entry, history.settled, repository=repository)
                try_export_today(args.state, state)
            return 0
        if args.command == 'finish':
            outcome = json.loads(args.outcome.read_text())
            if not isinstance(outcome, dict):
                raise ValueError('outcome must be a JSON object')
            with locked(args.state) as state:
                job = state['jobs'].get(args.token)
                if job:
                    identity = pr_fields(job['repository'], job['number'])
                finish(state, args.token, outcome, args.cleanup_verified)
                line = None
                if outcome.get('reason_code'):
                    if outcome['status'] != 'handoff':
                        raise ValueError('escalation reason requires a handoff')
                    record = state['batches'][job['batch_key']]
                    line = escalation(state, outcome['reason_code'], job['repository'], job['number'], record['head'])
                try_export_today(args.state, state)
            if line:
                print(line)
            return 0
        checkout_map = load_checkout_map(args.repos_config)
        policy = load_policy(args.state, args.config)
        collector, history, snapshotter = companions(args.respond_all, args.respond)
        if api('user').get('login', '').casefold() != LOGIN:
            raise ValueError('authenticated account must be alchambron')
        if args.command == 'plan':
            print(json.dumps(plan(args, collector, history, checkout_map, repository, snapshotter, policy))); return 0
        if args.command == 'publish':
            result = publish_batch(args, checkout_map, policy, history, snapshotter)
            print(json.dumps(result)); return 3 if result['status'] == 'retry' else 0
        if args.command == 'request-ready':
            print(json.dumps(request_ready(args, repository, number, checkout_map, snapshotter)))
            return 0
        if args.command == 'claim':
            if not args.host_ready:
                raise ValueError('Mac busy, offline or status unknown')
            require_mapped(repository, checkout_map)
            require_not_excluded(args.state, read_state(args.state), args.review_skip_prs, repository, number)
            _, error = resolve_checkout(repository, checkout_map)
            if error:
                raise ValueError(error)
            entry = ledger_entry(history.ledger, args.run_dir, number, args.batch, repository=repository)
            pr = snapshot(number, entry['untouched'], repository=repository, checkout_map=checkout_map,
                          drafts=policy['drafts'], snapshotter=snapshotter)
            if pr['head']['sha'] != args.head:
                raise ValueError('head moved; refresh analysis')
            with locked(args.state) as state:
                require_not_excluded(args.state, state, args.review_skip_prs, repository, number)
                token = reserve(state, args.phase, number, args.head, args.batch, args.run_dir.resolve(),
                                args.thread, args.host_ready, state_root=args.state, repository=repository,
                                items=entry['untouched'])
            print(json.dumps({'token': token})); return 0
        # Resolve identity for diagnostics even when eligibility fails.
        job = read_state(args.state)['jobs'].get(args.token)
        if job:
            identity = pr_fields(job['repository'], job['number'])
        job, entry, pr = verify_job(args, args.token, args.head, frozen_snapshot(args.snapshot),
                                    checkout_map, policy, history, snapshotter)
        if args.command == 'guard-split':
            spec = json.loads(args.spec.read_text())
            item = next((i for i in entry['untouched'] if 'id' in i
                         and feedback.feedback_key(i) == spec['feedbackKey']), None)
            if not policy['auto_split'] or not item or not item.get('splitRequested'):
                raise ValueError('split requires auto_split and a frozen explicit reviewer request')
            if args.head != job['head']:
                raise ValueError('split writes require the original claimed head; re-analyze the moved head')
            trees = publication.check_split_patch(spec, pr, args.checkout, job['repository'], job['head'])
            print(json.dumps({'eligible': True, 'head': args.head, **trees})); return 0
        print(json.dumps({'eligible': True, 'head': args.head})); return 0
    except Exception as exc:
        failure = {**identity, 'reason': str(exc)}
        with locked(args.state) as state:
            add_skips(state, [{**failure, 'at': stamp(), 'command': args.command}])
        print(json.dumps({'status': 'skipped', **failure})); return 2


if __name__ == '__main__':
    sys.exit(main())
