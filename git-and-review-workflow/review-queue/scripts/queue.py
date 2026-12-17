#!/usr/bin/env python3
"""Plan directly requested PR reviews across repositories and reserve shared Mac review slots."""
import argparse
import copy
import datetime as dt
from fractions import Fraction
import hashlib
import importlib.util
from itertools import count
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlparse
import uuid

from queue_digest import DEFAULT_REPOSITORY, digest_date, export, review_result, write_atomic

LOGIN = 'alchambron'
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE = Path.home() / '.codex/review-state/review-queue'
# The owner's Air uses this shared policy in place of both remote exclusion lists.
AIR_STATE = Path('/Users/alchambron/.codex/review-state/review-queue')
REPORT = Path('report/scenario-guide.html')
SUMMARY = Path('report/summary.md')
SHA = re.compile(r'[0-9a-f]{40}')
COMPONENT = re.compile(r'[A-Za-z0-9_.-]+\Z')
REMOTE_GITHUB_RE = re.compile(r'(?:github\.com[:/])([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?\Z', re.IGNORECASE)
DEFAULT_CHECKOUTS = {
    'EnerZam/JouleMV': '/Users/alchambron/Documents/Projects/Joule_MV/JouleMV',
    'EnerZam/WebSynco_React_Front': '/Users/alchambron/Documents/Projects/WebSynco/WebSynco_React_Front',
    'EnerZam/WebSynco': '/Users/alchambron/Documents/Projects/WebSynco/WebSynco',
    'EnerZam/WebSynco_React_Native': '/Users/alchambron/Documents/Projects/WebSynco/WebSynco_React_Native',
}
SKIP_LIMIT = 200
EXCLUSION_REASON = 'excluded by the local review-queue policy'
LOOP_THRESHOLD = Fraction(3, 4)
REVIEW_ID_RE = re.compile(r'#pullrequestreview-([0-9]+)\Z', re.IGNORECASE)


def _parse_iso_dt(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed


def _summarize_body(body, limit=120):
    if not isinstance(body, str):
        return ''
    first_line = ''
    for line in body.splitlines():
        cleaned = ' '.join(line.split())
        if cleaned:
            first_line = cleaned
            break
    if len(first_line) > limit:
        return first_line[:limit - 1].rstrip() + '…'
    return first_line


def fetch_pr_reviews(api, repository, number):
    repo = normalize_repo(repository)
    endpoint = f'repos/{repo}/pulls/{int(number)}/reviews'
    reviews, page_ends = [], set()
    for page in count(1):
        payload = api.get(endpoint, {'per_page': 100, 'page': page})
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise ValueError('incomplete GitHub PR reviews response')
        reviews.extend(payload)
        if len(payload) < 100:
            return reviews
        last_id = payload[-1].get('id')
        if last_id is None or last_id in page_ends:
            raise ValueError('GitHub PR reviews pagination did not advance')
        page_ends.add(last_id)


def _review_id_from_url(url):
    if not isinstance(url, str):
        return None
    match = REVIEW_ID_RE.search(url.strip())
    return int(match.group(1)) if match else None


def _normalize_review_url(url):
    if not isinstance(url, str) or not url.strip():
        return ''
    text = url.strip()
    parsed = urlparse(text)
    if not parsed.scheme or not parsed.netloc:
        return text.casefold()
    path = parsed.path.rstrip('/')
    fragment = parsed.fragment.casefold()
    base = f'{parsed.scheme.casefold()}://{parsed.netloc.casefold()}{path.casefold()}'
    return f'{base}#{fragment}' if fragment else base


def count_changes_requested_rounds(github_reviews, state, key, login=LOGIN):
    """Collect published CHANGES_REQUESTED rounds after the latest approval."""
    reviewer = (login or LOGIN).casefold()
    own_reviews = [
        item for item in (github_reviews or [])
        if isinstance(item, dict)
        and isinstance((item.get('user') or {}).get('login'), str)
        and item['user']['login'].casefold() == reviewer
    ]
    own_reviews.sort(key=lambda item: (str(item.get('submitted_at') or ''), int(item.get('id') or 0)))
    last_approved_idx = -1
    last_approved_at = None
    for idx, item in enumerate(own_reviews):
        if item.get('state') == 'APPROVED':
            last_approved_idx = idx
            last_approved_at = item.get('submitted_at')
    last_approved_dt = _parse_iso_dt(last_approved_at)

    github_rounds = []
    for item in own_reviews[last_approved_idx + 1:]:
        if item.get('state') != 'CHANGES_REQUESTED':
            continue
        github_rounds.append({
            'source': 'github',
            'id': item.get('id'),
            'commit_id': item.get('commit_id'),
            'submitted_at': item.get('submitted_at'),
            'review_url': item.get('html_url'),
            'summary': _summarize_body(item.get('body')),
        })

    lower = key.casefold()
    local_jobs = [
        job for job in (state or {}).get('jobs', {}).values()
        if isinstance(job, dict)
        and str(job.get('pr_key') or '').casefold() == lower
        and job.get('status') == 'finished'
        and isinstance(job.get('result'), dict)
        and job['result'].get('status') == 'completed'
        and job['result'].get('verdict') == 'issues'
        and job['result'].get('publication') == 'verified'
    ]
    local_jobs.sort(key=lambda job: str(job.get('finished_at') or job.get('started_at') or ''))

    excluded_ids, excluded_urls, unmatched_excluded_commits = set(), set(), []
    for idx, item in enumerate(own_reviews):
        if idx > last_approved_idx and item.get('state') != 'DISMISSED':
            continue
        if isinstance(item.get('id'), int) and not isinstance(item.get('id'), bool):
            excluded_ids.add(item['id'])
        rid = _review_id_from_url(item.get('html_url'))
        if rid is not None:
            excluded_ids.add(rid)
        norm = _normalize_review_url(item.get('html_url'))
        if norm:
            excluded_urls.add(norm)
        if item.get('state') in ('CHANGES_REQUESTED', 'DISMISSED') and item.get('commit_id'):
            unmatched_excluded_commits.append(str(item['commit_id']).casefold())

    seen_ids = {}
    for r in github_rounds:
        if isinstance(r.get('id'), int) and not isinstance(r.get('id'), bool):
            seen_ids[r['id']] = r
        rid = _review_id_from_url(r.get('review_url'))
        if rid is not None:
            seen_ids[rid] = r
    seen_urls = {
        _normalize_review_url(r['review_url']): r
        for r in github_rounds if r.get('review_url')
    }
    unmatched_gh_commits = [
        str(r.get('commit_id') or '').casefold()
        for r in github_rounds if r.get('commit_id')
    ]
    jobs_by_round = {}
    local_matching_count = 0
    local_extra_rounds = []
    for job in local_jobs:
        finished_at = job.get('finished_at')
        finished_dt = _parse_iso_dt(finished_at)
        result = job['result']
        url = str(result.get('review_url') or '').strip()
        rid = _review_id_from_url(url)
        norm_url = _normalize_review_url(url)
        head = str((job.get('pins') or {}).get('head') or '').casefold()
        if (rid is not None and rid in excluded_ids) or (norm_url and norm_url in excluded_urls):
            if head and head in unmatched_excluded_commits:
                unmatched_excluded_commits.remove(head)
            continue
        existing = seen_ids.get(rid) or seen_urls.get(norm_url)
        if existing is not None:
            jobs_by_round.setdefault(id(existing), []).append(job)
            local_matching_count += 1
            if head and head in unmatched_gh_commits:
                unmatched_gh_commits.remove(head)
            continue
        if rid is None and head:
            if head in unmatched_gh_commits:
                local_matching_count += 1
                unmatched_gh_commits.remove(head)
                continue
            if head in unmatched_excluded_commits:
                unmatched_excluded_commits.remove(head)
                continue
        if last_approved_dt is not None and (finished_dt is None or finished_dt <= last_approved_dt):
            continue
        local_matching_count += 1
        round_entry = {
            'source': 'queue_state',
            'id': rid,
            'commit_id': (job.get('pins') or {}).get('head'),
            'submitted_at': finished_at,
            'review_url': url or None,
            'summary': _summarize_body(result.get('reason')),
        }
        if rid is not None:
            seen_ids[rid] = round_entry
        if norm_url:
            seen_urls[norm_url] = round_entry
        jobs_by_round[id(round_entry)] = [job]
        local_extra_rounds.append(round_entry)

    earliest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    combined = sorted(
        github_rounds + local_extra_rounds,
        key=lambda item: (_parse_iso_dt(item.get('submitted_at')) or earliest, int(item.get('id') or 0)),
    )
    for round_entry in combined[-2:]:
        reused = set().union(*(reused_thread_urls(job) for job in jobs_by_round.get(id(round_entry), [])))
        if reused:
            round_entry['reused_threads'] = sorted(reused)
    return {
        'count': len(combined),
        'github_count': len(github_rounds),
        'local_count': local_matching_count,
        'rounds': combined,
        'last_approved_at': last_approved_at,
    }


def reused_thread_urls(job):
    urls = job['result'].get('reused_threads')
    if urls is None and job.get('run_dir'):
        ledger = read_result(Path(job['run_dir']) / 'results.json', job)
        if all(ledger.get(f'{side}_sha') == job['pins'][side] for side in ('head', 'base')):
            publication = ledger.get('publication') or {}
            if _normalize_review_url(publication.get('review_url')) == _normalize_review_url(job['result'].get('review_url')):
                urls = publication.get('reused_threads')
    return {_normalize_review_url(url) for url in urls or [] if isinstance(url, str) and url.strip()}


def fetch_finding_threads(api, repository, number):
    owner, name = repository.split('/')
    query = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
      repository(owner: $owner, name: $name) { pullRequest(number: $number) {
        reviewThreads(first: 100, after: $after) {
          pageInfo { hasNextPage endCursor }
          nodes { path isResolved comments(first: 1) {
            nodes { body url pullRequestReview { databaseId } }
          } }
        }
      } }
    }"""
    threads, cursor, seen = [], None, set()
    while True:
        data = api.graphql(query, {'owner': owner, 'name': name, 'number': number, 'after': cursor})
        connection = data['repository']['pullRequest']['reviewThreads']
        threads.extend(connection['nodes'])
        page = connection['pageInfo']
        if not page['hasNextPage']:
            return threads
        cursor = page['endCursor']
        if not cursor or cursor in seen:
            raise ValueError('review-thread cursor did not advance')
        seen.add(cursor)


def score_review_loop(rounds, head, threads):
    repeat = unresolved = Fraction(0)
    same_head = False
    if len(rounds) >= 2:
        previous, latest = rounds[-2:]
        same_head = latest['commit_id'] == head
        findings = [set(), set()]
        open_findings = [set(), set()]
        reused_urls = [set(r.get('reused_threads') or []) for r in (previous, latest)]
        for thread in threads:
            roots = thread['comments']['nodes']
            if not roots:
                continue
            root, = roots
            root_review = (root.get('pullRequestReview') or {}).get('databaseId')
            url = _normalize_review_url(root['url'])
            body = ' '.join(root['body'].split())
            if not body:
                continue
            fingerprint = (thread['path'], body)
            for idx, rnd in enumerate((previous, latest)):
                if (root_review is not None and root_review == rnd['id']) or url in reused_urls[idx]:
                    findings[idx].add(fingerprint)
                    if thread['isResolved'] is False:
                        open_findings[idx].add(fingerprint)
        shared = findings[0] & findings[1]
        if shared:
            repeat = Fraction(len(shared), len(findings[0] | findings[1]))
            unresolved = Fraction(len(open_findings[0] & open_findings[1]), len(shared))
    score = (50 * repeat + 30 * unresolved + 20 * same_head) / 100
    return {
        'score': float(score),
        'threshold': float(LOOP_THRESHOLD),
        'repeated_findings': float(repeat),
        'unresolved_repeats': float(unresolved),
        'same_head': same_head,
        'escalate': score > LOOP_THRESHOLD,
    }


def review_loop_report(api, repository, number, head, github_reviews, state):
    info = count_changes_requested_rounds(github_reviews, state, pr_key(repository, number))
    threads = fetch_finding_threads(api, repository, number) if info['count'] >= 2 else []
    info['loop'] = score_review_loop(info['rounds'], head, threads)
    return info


def loop_escalation(item, round_info):
    percentage = f"{100 * round_info['loop']['score']:.6f}".rstrip('0').rstrip('.')
    reason = 'automated review loop score exceeds 75%'
    return {
        **item,
        'status': 'needs_attention',
        'ping_alexis': True,
        'reason': reason,
        'ping': f"{item['url']} Alexis, please review this PR yourself. The automated review loop score is {percentage}%.",
        'review_rounds': round_info,
    }


class ReviewLoopDetected(ValueError):
    def __init__(self, row):
        super().__init__(row['reason'])
        self.row = row


def normalize_repo(value):
    if not isinstance(value, str):
        raise ValueError('repository must be an owner/name string')
    parts = value.strip().split('/')
    if len(parts) != 2 or any(not COMPONENT.fullmatch(part) or part in ('.', '..') for part in parts):
        raise ValueError(f'invalid repository identity: {value!r}')
    return f'{parts[0]}/{parts[1]}'


def pr_key(repository, number):
    return f'{normalize_repo(repository)}#{int(number)}'


def parse_pr_key(key):
    repo, sep, num = str(key).rpartition('#')
    if not sep or not num.isdigit():
        raise ValueError(f'invalid PR key: {key!r}')
    return normalize_repo(repo), int(num)


def load_exclusions(root):
    if root is None:
        return set()
    root = Path(root).resolve()
    path = root / 'skip-prs.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        if root == AIR_STATE.resolve() or path.is_symlink():
            raise ValueError(f'missing required review exclusions: {path}')
        return set()
    entries = data.get('skip_prs') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f'{path} must contain a skip_prs list of owner/repo#number strings')
    exclusions = set()
    for entry in entries:
        if not isinstance(entry, str):
            raise ValueError(f'{path} contains an invalid PR key: {entry!r}')
        repository, number = parse_pr_key(entry)
        if number < 1:
            raise ValueError(f'{path} contains an invalid PR key: {entry!r}')
        exclusions.add(pr_key(repository, number).casefold())
    return exclusions


def require_not_excluded(root, repository, number):
    if pr_key(repository, number).casefold() in load_exclusions(root):
        raise ValueError(EXCLUSION_REASON)


def repo_slug_parts(repository):
    owner, name = normalize_repo(repository).split('/')
    return owner, name


def suggested_run_dir(root, repository, number, head_sha):
    owner, name = repo_slug_parts(repository)
    return Path(root) / 'runs' / owner / name / f'pr-{int(number)}-{str(head_sha)[:8]}'


def load_slots(respond_queue):
    path = respond_queue.resolve() / 'scripts/shared_slots.py'
    spec = importlib.util.spec_from_file_location('review_queue_slots', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_review(path, respond_queue):
    scripts = str(path.resolve() / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import check_dependencies
    import history
    import skill_versions

    limits = skill_versions.requirements(ROOT, ('review-all', 'respond-queue'))
    for name, folder in (('review-all', path), ('respond-queue', respond_queue)):
        _, error = skill_versions.version_status(folder, limits[name])
        if error:
            raise ValueError(f'{name} at {folder}: {error}')
    skill_versions.parse_version(skill_versions.read_version(ROOT))
    result = check_dependencies.check(skill_dir=path)
    if not result['ok']:
        raise ValueError(check_dependencies.notice(result))
    return history


def load_renderer(review_all_path):
    scripts = str(Path(review_all_path).resolve() / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import render_results
    return render_results


def now():
    return dt.datetime.now(dt.timezone.utc)


def _extract_repo_from_project(project):
    identity = project.get('repositoryIdentity')
    if isinstance(identity, dict):
        display = identity.get('displayName')
        if isinstance(display, str) and '/' in display:
            try:
                return normalize_repo(display)
            except ValueError:
                pass
        owner, name = identity.get('owner'), identity.get('name')
        if isinstance(owner, str) and isinstance(name, str):
            try:
                return normalize_repo(f'{owner}/{name}')
            except ValueError:
                pass
        canonical = identity.get('canonicalKey')
        if isinstance(canonical, str):
            match = REMOTE_GITHUB_RE.search(canonical)
            if match:
                try:
                    return normalize_repo(f'{match.group(1)}/{match.group(2)}')
                except ValueError:
                    pass
        locator = identity.get('locator')
        if isinstance(locator, dict) and isinstance(locator.get('remoteUrl'), str):
            match = REMOTE_GITHUB_RE.search(locator['remoteUrl'])
            if match:
                try:
                    return normalize_repo(f'{match.group(1)}/{match.group(2)}')
                except ValueError:
                    pass
    return None


def _parse_t3_projects(payload):
    projects = payload.get('projects') if isinstance(payload, dict) else payload
    if not isinstance(projects, list):
        raise ValueError('T3 projects file must be a list or an object with a projects array')
    resolved = {}
    for project in projects:
        if not isinstance(project, dict) or project.get('deletedAt') or project.get('archivedAt'):
            continue
        workspace = project.get('workspaceRoot')
        if not isinstance(workspace, str) or not workspace.strip():
            continue
        repo = _extract_repo_from_project(project)
        if not repo:
            continue
        key = repo.casefold()
        if key not in resolved or (not Path(resolved[key]).is_dir() and Path(workspace).is_dir()):
            resolved[key] = workspace
    return resolved


def _parse_repos_config(payload):
    if not isinstance(payload, dict):
        raise ValueError('repos config must be a JSON object')
    raw = payload.get('repositories', payload)
    if not isinstance(raw, dict):
        raise ValueError('repos config repositories field must be a JSON object')
    resolved = {}
    for repo, path in raw.items():
        norm = normalize_repo(repo)
        if path is None or path == '':
            resolved[norm.casefold()] = None
        elif isinstance(path, str):
            resolved[norm.casefold()] = path
        else:
            raise ValueError(f'checkout path for {norm} must be a string or null')
    return resolved


def load_checkout_map(root, repos_config=None, t3_projects=None):
    """Resolve repo -> local checkout path from config map, T3 project list, or Air defaults."""
    explicit_config = repos_config or (Path(os.environ['REVIEW_QUEUE_REPOS_CONFIG'])
                                       if os.environ.get('REVIEW_QUEUE_REPOS_CONFIG') else None)
    state_config = Path(root) / 'repos.json'
    explicit_t3 = t3_projects or (Path(os.environ['REVIEW_QUEUE_T3_PROJECTS'])
                                  if os.environ.get('REVIEW_QUEUE_T3_PROJECTS') else None)

    mapping = {}
    used_source = False
    if explicit_t3 is not None:
        mapping.update(_parse_t3_projects(json.loads(Path(explicit_t3).read_text(encoding='utf-8'))))
        used_source = True
    if explicit_config is not None:
        mapping.update(_parse_repos_config(json.loads(Path(explicit_config).read_text(encoding='utf-8'))))
        used_source = True
    elif state_config.is_file():
        mapping.update(_parse_repos_config(json.loads(state_config.read_text(encoding='utf-8'))))
        used_source = True

    if not used_source:
        mapping = {repo.casefold(): path for repo, path in DEFAULT_CHECKOUTS.items()}
    return mapping


def resolve_checkout(repository, checkout_map):
    """Return (resolved_path, None) or (None, failure_reason)."""
    norm = normalize_repo(repository)
    raw = (checkout_map or {}).get(norm.casefold())
    if not raw:
        return None, f'no local checkout configured for {norm} (unmapped)'
    path = Path(raw).expanduser()
    if not path.is_dir() or not (path / '.git').exists():
        return None, f'configured local checkout for {norm} is missing or not a git repository at {path}'
    return str(path.resolve()), None


def _job_repo(job):
    if isinstance(job.get('repository'), str) and job['repository'].strip():
        return normalize_repo(job['repository'])
    if isinstance(job.get('pr_key'), str) and '#' in job['pr_key']:
        return parse_pr_key(job['pr_key'])[0]
    return DEFAULT_REPOSITORY


def migrate_state(raw_state):
    """Idempotently migrate v1 single-repo state to v2 repo+number-keyed state without losing history."""
    if (not isinstance(raw_state, dict) or raw_state.get('version') not in (1, 2)
            or not isinstance(raw_state.get('jobs'), dict)
            or not isinstance(raw_state.get('skips', []), list)
            or not isinstance(raw_state.get('pending_digest_dates', []), list)
            or not isinstance(raw_state.get('prs', {}), dict)):
        raise ValueError('invalid review queue state')

    state = copy.deepcopy(raw_state)
    state.setdefault('skips', [])
    state.setdefault('pending_digest_dates', [])

    migrated_jobs = {}
    for token, raw_job in state['jobs'].items():
        if not isinstance(raw_job, dict):
            raise ValueError('invalid review queue state')
        job = dict(raw_job)
        repo = _job_repo(job)
        job['repository'] = repo
        if isinstance(job.get('number'), int):
            job['pr_key'] = pr_key(repo, job['number'])
            job.setdefault('url', f'https://github.com/{repo}/pull/{job["number"]}')
        result = job.get('result')
        if job.get('status') == 'finished' and isinstance(result, dict):
            result = dict(result)
            if (result.get('status') == 'completed' and result.get('html_path')
                    and not result.get('ping') and job.get('pins') and job.get('finished_at')):
                computed = review_result(token, job, result)
                result['ping'] = computed['ping']
                result.setdefault('pinged_at', job['finished_at'])
            job['result'] = result
        migrated_jobs[token] = job
    state['jobs'] = migrated_jobs

    migrated_skips = []
    for raw_skip in state['skips']:
        if not isinstance(raw_skip, dict):
            continue
        skip = dict(raw_skip)
        if skip.get('number') is not None:
            repo = _job_repo(skip)
            skip['repository'] = repo
            skip['pr_key'] = pr_key(repo, skip['number'])
        migrated_skips.append(skip)
    state['skips'] = migrated_skips[-SKIP_LIMIT:]

    migrated_prs = {}
    raw_prs = state.get('prs', {})
    # First preserve already-qualified repo#number entries.
    for key, value in raw_prs.items():
        if isinstance(key, str) and '#' in key and isinstance(value, dict):
            repo, num = parse_pr_key(key)
            canon = pr_key(repo, num)
            entry = dict(value)
            entry.setdefault('repository', repo)
            entry.setdefault('number', num)
            entry['pr_key'] = canon
            migrated_prs[canon] = entry
    # Then migrate legacy bare-number keys (JouleMV) without overwriting qualified entries.
    for key, value in raw_prs.items():
        if isinstance(key, str) and key.isdigit() and isinstance(value, dict):
            num = int(key)
            canon = pr_key(DEFAULT_REPOSITORY, num)
            if canon not in migrated_prs:
                entry = dict(value)
                entry['repository'] = entry.get('repository') or DEFAULT_REPOSITORY
                entry['number'] = entry.get('number') or num
                entry['pr_key'] = canon
                migrated_prs[canon] = entry

    # Backfill/sync per-PR state from durable jobs in chronological order.
    ordered_jobs = sorted(
        state['jobs'].items(),
        key=lambda pair: (pair[1].get('finished_at') or pair[1].get('started_at') or '', pair[0]),
    )
    for token, job in ordered_jobs:
        key = job.get('pr_key')
        if not key:
            continue
        entry = migrated_prs.setdefault(key, {
            'pr_key': key,
            'repository': job['repository'],
            'number': job['number'],
        })
        entry['last_token'] = token
        entry['last_job_status'] = job.get('status')
        if job.get('pins'):
            entry['last_pins'] = copy.deepcopy(job['pins'])
        result = job.get('result')
        if job.get('status') == 'finished' and isinstance(result, dict):
            entry['last_finished_at'] = job.get('finished_at')
            entry['last_outcome'] = result.get('status')
            entry['last_verdict'] = result.get('verdict')
            entry['last_publication'] = result.get('publication')
            entry['last_live'] = result.get('live')
            entry['last_html_path'] = result.get('html_path')
            if result.get('status') == 'completed' and result.get('ping') and job.get('pins'):
                if not (job.get('kind') == 'rerequested' and result.get('publication') == 'reused'
                        and not result.get('ping_alexis')):
                    entry['pinged_pins'] = copy.deepcopy(job['pins'])
                    entry['pinged_at'] = result.get('pinged_at') or job.get('finished_at')
                    entry['last_ping'] = result['ping']
                    entry['pinged_token'] = token
    state['prs'] = migrated_prs
    state['version'] = 2
    return state


def read_state(root):
    path = Path(root) / 'state.json'
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raw = {'version': 2, 'jobs': {}, 'prs': {}, 'skips': [], 'pending_digest_dates': []}
    return migrate_state(raw)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(data, indent=2) + '\n')


def save_state(root, state):
    save_json(Path(root) / 'state.json', migrate_state(state))


def eligibility_reason(pr, expected_repo=None):
    if pr.get('state') != 'open':
        return 'PR is not open'
    if pr.get('draft'):
        return 'draft PR'
    reviewers = pr.get('requested_reviewers')
    if not isinstance(reviewers, list):
        raise ValueError('incomplete direct reviewer inventory')
    base_repo = ((pr.get('base') or {}).get('repo') or {}).get('full_name')
    if not isinstance(base_repo, str) or not base_repo.strip():
        raise ValueError('missing base repository on PR metadata')
    norm = normalize_repo(base_repo)
    if expected_repo is not None and norm.casefold() != normalize_repo(expected_repo).casefold():
        return f'PR repository {norm} does not match expected {expected_repo}'
    if LOGIN not in {user['login'].casefold() for user in reviewers if isinstance(user, dict) and user.get('login')}:
        return 'no current direct request on an open non-draft PR'
    return None


def eligible(pr, expected_repo=None):
    return eligibility_reason(pr, expected_repo) is None


def pins(pr):
    revision = {key: pr[key]['sha'] for key in ('head', 'base')}
    if any(not isinstance(sha, str) or not SHA.fullmatch(sha) for sha in revision.values()):
        raise ValueError('missing or invalid GitHub head/base pin')
    return revision


def fetch_pr(api, repository, number):
    repo = normalize_repo(repository)
    pr = api.get(f'repos/{repo}/pulls/{int(number)}')
    if pr['number'] != int(number):
        raise ValueError('GitHub returned a different PR number')
    return pr


def authenticated_api(history):
    api = history.GitHub()
    if api.get('user')['login'].casefold() != LOGIN:
        raise ValueError('authenticated account must be alchambron')
    return api


def _hit_identity(hit):
    pr_url = ((hit.get('pull_request') or {}).get('url') or hit.get('url') or '')
    if pr_url:
        components = urlparse(pr_url).path.strip('/').split('/')
        if components[:2] == ['api', 'v3']:
            components = components[2:]
        if len(components) == 5 and components[0] == 'repos' and components[3] in ('pulls', 'issues') and components[4].isdigit():
            return normalize_repo(f'{components[1]}/{components[2]}'), int(components[4])
    repo_url = hit.get('repository_url') or ''
    if repo_url and isinstance(hit.get('number'), int):
        components = urlparse(repo_url).path.strip('/').split('/')
        if components[:2] == ['api', 'v3']:
            components = components[2:]
        if len(components) == 3 and components[0] == 'repos':
            return normalize_repo(f'{components[1]}/{components[2]}'), hit['number']
    html_url = hit.get('html_url') or ''
    if html_url:
        components = urlparse(html_url).path.strip('/').split('/')
        if len(components) == 4 and components[2] == 'pull' and components[3].isdigit():
            return normalize_repo(f'{components[0]}/{components[1]}'), int(components[3])
    raise ValueError(f'search hit missing PR identity: {hit.get("html_url") or hit.get("url")!r}')


def search_open_requests(api, repository=None):
    query = f'is:pr is:open draft:false user-review-requested:{LOGIN}'
    if repository:
        query += f' repo:{normalize_repo(repository)}'
    hits, seen, warnings = [], set(), []
    search_complete = True
    received = 0
    total_count = 0
    for page in range(1, 11):
        payload = api.get('search/issues', {'q': query, 'per_page': 100, 'page': page})
        if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
            raise ValueError('incomplete GitHub search response')
        total_count = payload.get('total_count')
        if not isinstance(total_count, int):
            raise ValueError('GitHub search omitted total_count')
        if payload.get('incomplete_results'):
            search_complete = False
            warnings.append('GitHub marked search incomplete_results')
        items = payload['items']
        for item in items:
            if not isinstance(item, dict):
                continue
            repo, num = _hit_identity(item)
            key = pr_key(repo, num).casefold()
            if key not in seen:
                seen.add(key)
                hits.append((repo, num, item.get('html_url')))
        received += len(items)
        if len(items) < 100 or received >= min(total_count, 1000):
            break
    if total_count > 1000:
        search_complete = False
        warnings.append('GitHub search exposes at most 1000 results; narrow with --repo')
    if received < min(total_count, 1000):
        search_complete = False
        warnings.append('GitHub search count exceeds received results')
    return hits, search_complete, warnings


def inventory(api, number=None, repository=None, exclusions=None):
    if number is not None:
        repo = normalize_repo(repository or DEFAULT_REPOSITORY)
        hits, search_complete, warnings = [(repo, number, None)], True, []
    else:
        hits, search_complete, warnings = search_open_requests(api, repository=repository)
    prs, fetch_skips = [], []
    for repo, num, url in hits:
        key = pr_key(repo, num)
        if exclusions and key.casefold() in exclusions:
            fetch_skips.append({'key': key, 'repository': repo, 'number': num,
                                'url': url or f'https://github.com/{repo}/pull/{num}',
                                'reason': EXCLUSION_REASON})
            continue
        if number is not None:
            prs.append(fetch_pr(api, repo, num))
            continue
        try:
            prs.append(fetch_pr(api, repo, num))
        except Exception as exc:
            warnings.append(f'{key}: {exc}')
            fetch_skips.append({
                'key': key,
                'repository': repo,
                'number': num,
                'url': url or f'https://github.com/{repo}/pull/{num}',
                'reason': f'failed to fetch PR metadata: {exc}',
            })
    return prs, search_complete, warnings, fetch_skips


def _lookup_prior(prior, key):
    prs = (prior or {}).get('prs') or {}
    if key in prs:
        return prs[key]
    lower = key.casefold()
    for candidate_key, entry in prs.items():
        if isinstance(candidate_key, str) and candidate_key.casefold() == lower:
            return entry
    return None


def evidence_field(row, section, key='status'):
    evidence = row.get(section)
    value = evidence.get(key) if isinstance(evidence, dict) else None
    return value if isinstance(value, str) else None


def finished_review(basis, repository, number, revision, pr):
    """A ping is reusable only while both the source and its reports still agree."""
    previous_run = basis.get('previousRun')
    if not previous_run:
        return False
    try:
        run = Path(previous_run)
        for path in (run / REPORT, run / SUMMARY, run / 'report/inline-report.html'):
            if not path.is_file() or not path.stat().st_size:
                return False
        import ledger
        account = {'host': 'github.com', 'login': LOGIN}
        if hasattr(ledger, 'reuse_source'):
            _, raw = ledger.reuse_source(account, {
                'repository': repository, 'number': number, 'url': pr['html_url'],
                'head_sha': revision['head'], 'base_sha': revision['base'],
                'selection': {**account, 'repository': repository, 'number': number, **revision},
                'review_basis': basis, 'review_request': {'status': 'requested'},
                'pr_state': pr['state'], 'draft': pr.get('draft'), 'github_updated_at': pr.get('updated_at'),
            })
        else:
            # Compatible older review-all. Keep its worker workflow and verify both reports locally.
            prior = ledger.read(run / 'results.json')
            if prior.get('host', 'github.com') != 'github.com' or prior['login'].casefold() != LOGIN:
                return False
            raw, = (row for row in prior['prs'] if row['repository'] == repository and row['number'] == number)
            source_time = _parse_iso_dt(raw.get('refreshed_at') or prior.get('collected_at'))
            current_time = _parse_iso_dt(pr.get('updated_at'))
            if not source_time or not current_time or current_time > source_time:
                return False
        rendered_data = ledger.read(run / 'report/results.json')
        if rendered_data.get('host', 'github.com') != 'github.com' or rendered_data['login'].casefold() != LOGIN:
            return False
        rendered, = (row for row in rendered_data['prs'] if row['repository'] == repository and row['number'] == number)
        for row in (raw, rendered):
            if any(row.get(f'{key}_sha') != sha or row.get(f'current_{key}_sha') != sha
                   for key, sha in revision.items()):
                return False
        return (rendered.get('freshness') == 'current' and not raw.get('pending_cleanup')
                and evidence_field(rendered, 'live', 'cleanup_status') != 'pending'
                and evidence_field(raw, 'review') == evidence_field(rendered, 'review') in ('clean', 'issues')
                and evidence_field(raw, 'live') == evidence_field(rendered, 'live', 'display_status')
                in ('complete', 'not_required')
                and evidence_field(raw, 'publication') == evidence_field(rendered, 'publication', 'display_status')
                in ('verified', 'reused', 'not_required', 'not_requested'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def was_pinged_at_pins(state, key, revision):
    """True only when review-queue completed a review and emitted an Alexis ping at this exact head/base."""
    lower = key.casefold()
    matching_jobs = [
        job for job in state.get('jobs', {}).values()
        if isinstance(job, dict) and str(job.get('pr_key') or '').casefold() == lower
    ]
    if matching_jobs:
        last = matching_jobs[-1]
        if last.get('pins') == revision and (last.get('result') or {}).get('status') in ('blocked', 'failed'):
            return False
        for job in reversed(matching_jobs):
            if job.get('status') != 'finished' or job.get('pins') != revision:
                continue
            result = job.get('result') or {}
            if result.get('status') != 'completed' or not result.get('ping'):
                continue
            if (job.get('kind') == 'rerequested' and result.get('publication') == 'reused'
                    and not result.get('ping_alexis')):
                continue
            return True
        return False

    prs = state.get('prs') or {}
    for candidate_key, entry in prs.items():
        if isinstance(candidate_key, str) and candidate_key.casefold() == lower and isinstance(entry, dict):
            return entry.get('pinged_pins') == revision and bool(entry.get('last_ping'))
    return False


def _latest_attempt(state, key):
    lower = key.casefold()
    found = (None, {})
    for token, job in state.get('jobs', {}).items():
        if isinstance(job, dict) and str(job.get('pr_key') or '').casefold() == lower:
            found = (token, job)
    return found


def add_plan_skips(state, skipped):
    """Record each plan skip once in state['skips'] (deduplicated by PR, command, reason, pins)."""
    existing = list(state.get('skips', []))
    known = {
        (row.get('pr_key'), row.get('command'), row.get('reason'), row.get('head'), row.get('base'))
        for row in existing if isinstance(row, dict)
    }
    added = False
    timestamp = now().isoformat()
    for row in skipped:
        record = {
            'at': timestamp,
            'command': 'plan',
            'repository': row.get('repository'),
            'number': row.get('number'),
            'pr_key': row.get('key'),
            'url': row.get('url'),
            'head': row.get('head'),
            'base': row.get('base'),
            'reason': row['reason'],
            **{field: row[field] for field in ('status', 'ping', 'ping_alexis', 'review_rounds') if field in row},
        }
        identity = (record['pr_key'], record['command'], record['reason'], record['head'], record['base'])
        if identity in known:
            continue
        known.add(identity)
        existing.append(record)
        added = True
    state['skips'] = existing[-SKIP_LIMIT:]
    return added


def record_skips(root, state, skipped):
    added = add_plan_skips(state, skipped)
    today = digest_date(now())
    if added and today.isoformat() not in state['pending_digest_dates']:
        state['pending_digest_dates'].append(today.isoformat())
    save_state(root, state)
    if added:
        try:
            export_digest(root, state, today)
        except OSError:
            pass


def plan_reviews(api, history, prior, state, number=None, repository=None, checkout_map=None, root=None):
    selected, skipped, warnings = [], [], []
    prs, search_complete, inv_warnings, fetch_skips = inventory(
        api, number=number, repository=repository, exclusions=load_exclusions(root),
    )
    warnings.extend(inv_warnings)
    skipped.extend(fetch_skips)
    active = {
        str(job.get('pr_key') or '').casefold()
        for job in state['jobs'].values()
        if job.get('status') == 'active'
    }
    expected_repo = normalize_repo(repository) if (number is not None and repository) else None
    for pr in prs:
        repo = normalize_repo(((pr.get('base') or {}).get('repo') or {}).get('full_name') or repository or DEFAULT_REPOSITORY)
        pr_number = pr['number']
        key = pr_key(repo, pr_number)
        item = {'key': key, 'number': pr_number, 'repository': repo, 'url': pr['html_url']}
        ineligible = eligibility_reason(pr, expected_repo=expected_repo)
        if ineligible is not None:
            skipped.append({**item, 'reason': ineligible})
            continue
        revision = pins(pr)
        if key.casefold() in active:
            skipped.append({**item, **revision, 'reason': 'resume existing reservation'})
            continue
        checkout, checkout_error = resolve_checkout(repo, checkout_map)
        if checkout_error is not None:
            configured_path = (checkout_map or {}).get(repo.casefold())
            if configured_path:
                path = ' '.join(str(Path(configured_path).expanduser()).splitlines())
                location = f'at {path}'
                action = 'restore the checkout or update its mapping.'
            else:
                location = '(unmapped)'
                action = 'add a local checkout to the repository map.'
            skipped.append({
                **item,
                **revision,
                'status': 'needs_attention',
                'reason': checkout_error,
                'ping': (f"{item['url']} review-queue can't review this pr because there's no local checkout "
                         f"{location}. {action}"),
            })
            continue
        entry = _lookup_prior(prior, key)
        kind, basis = history.classify(entry, revision['head'], False)
        if entry and entry.get('reviewedHead') and entry.get('reviewedBase') != revision['base']:
            kind, basis = 'moved', {'mode': 'full', 'previousRun': entry.get('runDir'),
                                    'reason': 'base_changed_or_unrecorded'}
        if kind == 'moved' and basis['mode'] == 'incremental':
            basis = history.carry_basis(api, repo, entry, revision['head'], basis, warnings)
        token, _ = _latest_attempt(state, key)
        if kind == 'awaiting_decision':
            has_finished = finished_review(basis, repo, pr_number, revision, pr)
            pinged = was_pinged_at_pins(state, key, revision)
            if has_finished and pinged:
                skipped.append({**item, **revision, 'reason': 'awaiting Alexis decision at current pins'})
                continue
            if not has_finished:
                kind, basis = 'new', {'mode': 'full', 'reason': 'no_finished_review_at_current_pins'}
            else:
                basis = {**basis, 'reason': 'not_pinged_at_current_pins'}
        try:
            github_reviews = fetch_pr_reviews(api, repo, pr_number)
        except Exception as exc:
            warnings.append(f'{key}: failed to fetch PR review history: {exc}')
            skipped.append({**item, **revision, 'reason': 'failed to fetch PR review history'})
            continue
        try:
            round_info = review_loop_report(api, repo, pr_number, revision['head'], github_reviews, state)
        except Exception as exc:
            warnings.append(f'{key}: failed to evaluate review loop: {exc}')
            skipped.append({**item, **revision, 'reason': 'failed to evaluate review loop'})
            continue
        if round_info['loop']['escalate']:
            skipped.append(loop_escalation({**item, **revision}, round_info))
            continue
        row = {
            **item,
            **revision,
            'kind': kind,
            'basis': basis,
            'previous_attempt': token,
            'checkout': checkout,
            'title': pr.get('title'),
            'updatedAt': pr.get('updated_at'),
            'createdAt': pr.get('created_at'),
            'review_rounds': round_info,
        }
        if root is not None:
            row['run_dir_hint'] = str(suggested_run_dir(root, repo, pr_number, revision['head']))
        selected.append(row)
    selected.sort(key=lambda row: (history.PRIORITY[row['kind']], row['createdAt'] or '', row['repository'].casefold(), row['number']))
    return {'host': 'github.com', 'login': LOGIN, 'searchComplete': search_complete, 'selected': selected, 'skipped': skipped, 'warnings': warnings}


def recheck(api, repository, number, expected, state, updated_at=None):
    repo = normalize_repo(repository)
    pr = fetch_pr(api, repo, number)
    reason = eligibility_reason(pr, expected_repo=repo)
    if reason is not None:
        raise ValueError('PR no longer directly requested, open and non-draft')
    if updated_at and pr.get('updated_at') != updated_at:
        raise ValueError('request or discussion changed since selection, replan')
    if pins(pr) != expected:
        raise ValueError('head or base moved; replan the current revision')
    github_reviews = fetch_pr_reviews(api, repo, number)
    round_info = review_loop_report(api, repo, number, expected['head'], github_reviews, state)
    if round_info['loop']['escalate']:
        item = {'key': pr_key(repo, number), 'number': number, 'repository': repo, 'url': pr['html_url']}
        raise ReviewLoopDetected(loop_escalation({**item, **expected}, round_info))
    return round_info


def selection_digest(selection):
    return hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()


def claim(root, slots, state, selection, run_dir, thread, round_info):
    repo = normalize_repo(selection['repository'])
    number = int(selection['number'])
    require_not_excluded(root, repo, number)
    key = pr_key(repo, number)
    run_dir = str(run_dir.resolve())
    attempts = [
        (token, job) for token, job in state['jobs'].items()
        if str(job.get('pr_key') or '').casefold() == key.casefold()
    ]
    if (attempts[-1][0] if attempts else None) != selection.get('previous_attempt'):
        raise ValueError('selection predates a newer attempt; replan')
    jobs = [job for job in state['jobs'].values() if job['status'] == 'active']
    slots.check_capacity(root, 'review-queue', 'static', number, jobs, repository=repo)
    if any(job['run_dir'] == run_dir for job in state['jobs'].values()):
        raise ValueError('start each attempt in a new run directory; resume active reservations with their token')
    token = uuid.uuid4().hex
    state['jobs'][token] = {
        'repository': repo,
        'number': number,
        'pr_key': key,
        'url': selection.get('url') or f'https://github.com/{repo}/pull/{number}',
        'pins': {k: selection[k] for k in ('head', 'base')},
        'kind': selection.get('kind'),
        'basis_mode': (selection.get('basis') or {}).get('mode'),
        'selection_digest': selection_digest(selection),
        'prior_changes_requested_rounds': round_info['count'],
        'checkout': selection.get('checkout'),
        'run_dir': run_dir,
        'thread': thread,
        'phase': 'static',
        'status': 'active',
        'started_at': now().isoformat(),
    }
    return token


def active_job(state, token):
    job = state['jobs'].get(token)
    if not job or job['status'] != 'active':
        raise ValueError('active review reservation required')
    return job


def defer(state, command, reason, number=None, token=None, repository=None):
    repo = normalize_repo(repository) if repository else None
    if token:
        job = state['jobs'].get(token)
        if job:
            number = job.get('number')
            repo = job.get('repository') or repo
            if job.get('status') == 'active' and job.get('decision_dispatch') != 'running':
                job['defer_reason'] = reason
    if number is not None and repo is None:
        repo = DEFAULT_REPOSITORY
    entry = {
        'at': now().isoformat(),
        'command': command,
        'reason': reason,
        'number': number,
    }
    if repo is not None:
        entry['repository'] = repo
    if repo is not None and number is not None:
        entry['pr_key'] = pr_key(repo, number)
    state['skips'].append(entry)
    state['skips'] = state['skips'][-SKIP_LIMIT:]


def read_result(path, job):
    try:
        (pr,) = json.loads(path.read_text(encoding='utf-8'))['prs']
        if str(pr['repository']).casefold() == _job_repo(job).casefold() and pr['number'] == job['number']:
            if all(pr.get(f'{key}_sha') in (None, sha) for key, sha in job['pins'].items()):
                return pr
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return {}


def run_result(job):
    run = Path(job['run_dir'])
    report = run / REPORT
    ledger = read_result(run / 'results.json', job)
    rendered = read_result(report.with_name('results.json'), job)
    try:
        if rendered and report.is_file() and report.stat().st_size:
            return ledger, rendered, str(report)
    except OSError:
        pass
    return ledger, {}, None


def _is_same_head_rerequest(job, pr):
    if job.get('kind') == 'rerequested' or job.get('basis_mode') == 'discussion':
        return True
    basis = pr.get('review_basis') if isinstance(pr, dict) else None
    return isinstance(basis, dict) and (basis.get('mode') == 'discussion' or basis.get('kind') == 'rerequested')


def finish(state, token, status, reason, cleanup, ping_alexis=False):
    job = state['jobs'].get(token)
    if not job:
        raise ValueError('unknown reservation token')
    if job.get('result'):
        return job
    if not cleanup:
        raise ValueError('verify worker and owned runtime cleanup before release')
    pr, rendered, report = run_result(job)
    verdict = evidence_field(pr, 'review') or 'pending'
    raw_live = evidence_field(pr, 'live')
    raw_publication = evidence_field(pr, 'publication')
    rendered_live = evidence_field(rendered, 'live', 'display_status')
    rendered_publication = evidence_field(rendered, 'publication', 'display_status')
    origin = pr['live'].get('reused_from') if isinstance(pr.get('live'), dict) else None
    if status == 'completed':
        if (not report or verdict not in ('clean', 'issues') or raw_live not in ('complete', 'not_required')
                or raw_publication not in ('verified', 'reused', 'not_required', 'not_requested')
                or rendered_live != raw_live or rendered_publication != raw_publication
                or evidence_field(rendered, 'live', 'cleanup_status') == 'pending'
                or rendered.get('freshness') != 'current' or evidence_field(rendered, 'review') != verdict
                or pr.get('pending_cleanup')
                or any(not path.is_file() or not path.stat().st_size for path in
                       (Path(report).with_name('inline-report.html'), Path(report).with_name('summary.md')))
                or pr.get('current_head_sha') != job['pins']['head']
                or pr.get('current_base_sha') != job['pins']['base']):
            raise ValueError('completion requires the matching fresh review-all ledger, settled publication and runtime, and HTML')
        if _is_same_head_rerequest(job, pr) and raw_publication == 'reused':
            if not ping_alexis:
                raise ValueError(
                    'same-head re-request cannot resolve silently as publication: reused; '
                    'post a fresh review or pass --ping-alexis with a --reason to ping Alexis'
                )
        if verdict == 'issues' and raw_publication == 'not_requested' and not ping_alexis:
            raise ValueError(
                'unpublished issues escalation requires --ping-alexis with a --reason explaining why Alexis needs to intervene'
            )
        if ping_alexis and (not reason or not reason.strip()):
            raise ValueError('--ping-alexis requires a concrete --reason explaining why Alexis needs to decide')
    elif not reason or not reason.strip():
        raise ValueError('blocked and failed reviews require a reason')

    finished_at = now().isoformat()
    summary_file = Path(report).with_name('summary.md') if report else None
    summary_path = str(summary_file) if summary_file and summary_file.is_file() else None
    pub_obj = pr.get('publication') if isinstance(pr.get('publication'), dict) else {}
    rendered_pub = rendered.get('publication') if isinstance(rendered.get('publication'), dict) else {}
    review_url = pub_obj.get('review_url') or rendered_pub.get('review_url')

    result = {
        'status': status,
        'verdict': verdict,
        'html_path': report,
        'summary_path': summary_path,
        'review_url': review_url,
        'reused_threads': pub_obj.get('reused_threads') or rendered_pub.get('reused_threads') or [],
        'reason': reason,
        'live': rendered_live or raw_live,
        'publication': rendered_publication or raw_publication,
        'ping_alexis': bool(ping_alexis),
    }
    if status == 'completed' and isinstance(origin, dict) and origin.get('run'):
        result['reused_from'] = origin['run']
        carried = pr['live'].get('carried_from') or {}
        if raw_live == 'complete' and isinstance(carried, dict):
            result['tested_head'] = carried.get('head_sha')
    job.update(status='finished', finished_at=finished_at, result=result)
    computed = review_result(token, job, result)
    result['ping'] = computed['ping']
    if status == 'completed' or ping_alexis:
        result['pinged_at'] = finished_at
    job.pop('defer_reason', None)

    key = job['pr_key']
    prs = state.setdefault('prs', {})
    entry = prs.setdefault(key, {'pr_key': key, 'repository': job['repository'], 'number': job['number']})
    entry.update(
        last_token=token,
        last_job_status='finished',
        last_pins=copy.deepcopy(job['pins']),
        last_finished_at=finished_at,
        last_outcome=status,
        last_verdict=verdict,
        last_publication=result['publication'],
        last_live=result['live'],
        last_html_path=report,
    )
    if status == 'completed':
        entry.update(
            pinged_pins=copy.deepcopy(job['pins']),
            pinged_at=finished_at,
            last_ping=result['ping'],
            pinged_token=token,
        )
    return job


def export_digest(root, state, day):
    path = export(root, state, day)
    key = day.isoformat()
    if key in state['pending_digest_dates']:
        state['pending_digest_dates'].remove(key)
        save_state(root, state)
    return path


def save_finish(root, state, token, job):
    day = digest_date(dt.datetime.fromisoformat(job['finished_at']))
    key = day.isoformat()
    if key not in state['pending_digest_dates']:
        state['pending_digest_dates'].append(key)
    save_state(root, state)
    path = export_digest(root, state, day)
    return {'digest': str(path), **review_result(token, job, job['result'])}


def finish_command(args, root, slots):
    status, reason = args.status, args.reason
    if status == 'completed' and args.cleanup_verified:
        with slots.locked(root):
            job = read_state(root)['jobs'].get(args.token)
        if job is None:
            raise ValueError('unknown reservation token')
        if not job.get('result'):
            api = authenticated_api(load_review(args.review_all, args.respond_queue))
            if pins(fetch_pr(api, job['repository'], job['number'])) != job['pins']:
                status, reason = 'blocked', 'head or base moved since review; replan the current revision'

    with slots.locked(root):
        state = read_state(root)
        job = finish(state, args.token, status, reason, args.cleanup_verified, ping_alexis=args.ping_alexis)
        return save_finish(root, state, args.token, job)


def render_inline_summary(root, review_all_path, token=None, run_dir=None):
    if run_dir is None:
        job = read_state(root)['jobs'].get(token)
        if not job:
            raise ValueError('unknown reservation token')
        run_dir = Path(job['run_dir'])
    else:
        run_dir = Path(run_dir).resolve()
    summary_file = run_dir / SUMMARY
    if summary_file.is_file():
        return summary_file.read_text(encoding='utf-8')
    renderer = load_renderer(review_all_path)
    report_dir = run_dir / 'report'
    prepared = report_dir / 'results.json'
    if prepared.is_file():
        data = json.loads(prepared.read_text(encoding='utf-8'))
        return renderer.render_markdown(data, report_dir)
    ledger = run_dir / 'results.json'
    if ledger.is_file():
        data = renderer.prepare(json.loads(ledger.read_text(encoding='utf-8')), run_dir, report_dir)
        return renderer.render_markdown(data, report_dir)
    raise ValueError(f'no review results found under {run_dir}')


def claim_selection(data):
    (selected,) = data['selected']
    if (data.get('host', 'github.com') != 'github.com' or data['login'] != LOGIN
            or data['searchComplete'] is not True or data.get('authority') == 'interactive'):
        raise ValueError('claim requires a complete, single-PR queue selection')
    normalize_repo(selected['repository'])
    return selected


def decision_helper(review_all):
    if not (review_all / 'scripts/coordinator.py').is_file():
        return None
    import coordinator
    return getattr(coordinator, 'decision', None)


def guard_decision(root, slots, token, job, api, updated_at):
    require_not_excluded(root, job['repository'], job['number'])
    with slots.locked(root):
        state = read_state(root)
    recheck(api, job['repository'], job['number'], job['pins'], state, updated_at)
    with slots.locked(root):
        if active_job(read_state(root), token) != job:
            raise ValueError('reservation changed during decision check')
        require_not_excluded(root, job['repository'], job['number'])
        _, error = resolve_checkout(job['repository'], {job['repository'].casefold(): job['checkout']})
        if error:
            raise ValueError(error)


def decision_command(args, root, slots):
    """Claimed, static, worker-free dispatch. Only an explicit fallback keeps the slot."""
    token = args.token
    with slots.locked(root):
        state = read_state(root)
        job = active_job(state, token)
        if (job['phase'] != 'static' or job.get('kind') != 'awaiting_decision'
                or job.get('basis_mode') != 'decision' or job.get('decision_dispatch')):
            raise ValueError('requires an unused static decision reservation')
        job['decision_dispatch'] = 'running'
        save_state(root, state)
    try:
        data = json.loads(args.selection.read_text(encoding='utf-8'))
        item = claim_selection(data)
        if selection_digest(item) != job['selection_digest']:
            raise ValueError('selection changed since claim')
        output = Path(job['run_dir'])
        if output.exists():
            raise ValueError('decision requires a fresh run directory')
        api = authenticated_api(load_review(args.review_all, args.respond_queue))
        guard_decision(root, slots, token, job, api, item['updatedAt'])
        helper = decision_helper(args.review_all)
        report = helper(data, output, api) if helper else None
        guard_decision(root, slots, token, job, api, item['updatedAt'])
        with slots.locked(root):
            state = read_state(root)
            current = active_job(state, token)
            if current != job:
                raise ValueError('reservation changed before decision handoff')
            require_not_excluded(root, current['repository'], current['number'])
            if report is None:
                if output.exists():
                    raise ValueError('partial decision output, replan in a fresh run')
                current['decision_dispatch'] = 'worker'
                save_state(root, state)
                return 10, {'status': 'worker_required', 'token': token, 'run_dir': str(output)}
            pr, _, _ = run_result(job)
            publication = pr.get('publication') or {}
            origin = pr.get('live', {}).get('reused_from') or {}
            if (origin.get('run') != item['basis']['previousRun']
                    or any(origin.get(f'{key}_sha') != sha for key, sha in job['pins'].items())
                    or publication.get('status') == 'verified' or publication.get('new_reviews')
                    or evidence_field(pr, 'review_request') != 'requested'):
                raise ValueError('missing or conflicting decision provenance')
            escalation = publication.get('status') == 'not_requested'
            finish(state, token, 'completed', publication.get('reason'), True, ping_alexis=escalation)
            current['decision_dispatch'] = 'completed'
            return 0, save_finish(root, state, token, current)
    except Exception as exc:
        # This path owns no child or runtime. Release only this attempt, even on partial writes.
        with slots.locked(root):
            state = read_state(root)
            if state['jobs'].get(token) != job:
                raise
            if isinstance(exc, ReviewLoopDetected):
                add_plan_skips(state, [exc.row])
            current = finish(state, token, 'blocked', str(exc) or type(exc).__name__, True)
            current['decision_dispatch'] = 'blocked'
            return 2, save_finish(root, state, token, current)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-all', type=Path, default=ROOT.parent / 'review-all')
    parser.add_argument('--respond-queue', type=Path, default=ROOT.parent / 'respond-queue')
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE)
    commands = parser.add_subparsers(dest='command', required=True)
    plan = commands.add_parser('plan')
    plan.add_argument('--repo', help='Repository owner/name (optional filter on sweep; defaults to EnerZam/JouleMV with --number)')
    plan.add_argument('--number', type=int, help='Plan the PR named in a review-request event')
    plan.add_argument('--repos-config', type=Path, help='JSON file mapping owner/name to local checkout path')
    plan.add_argument('--t3-projects', type=Path, help='JSON file exported from t3_project_list for checkout resolution')
    plan.add_argument('--output', type=Path, required=True)
    start = commands.add_parser('claim')
    start.add_argument('--selection', type=Path, required=True)
    start.add_argument('--run-dir', type=Path, required=True)
    start.add_argument('--thread', required=True)
    start.add_argument('--host-ready', action='store_true')
    decision = commands.add_parser('decision', help='Try a claimed decision before dispatching a worker')
    decision.add_argument('--token', required=True)
    decision.add_argument('--selection', type=Path, required=True)
    commands.add_parser('park').add_argument('--token', required=True)
    guard_cmd = commands.add_parser('guard')
    guard_cmd.add_argument('--token', required=True)
    live = commands.add_parser('claim-live')
    live.add_argument('--token', required=True)
    live.add_argument('--host-ready', action='store_true')
    for command in (plan, start, guard_cmd, live):
        command.add_argument('--max-rounds', type=int, help='Deprecated and ignored')
    release = commands.add_parser('finish')
    release.add_argument('--token', required=True)
    release.add_argument('--status', choices=('completed', 'blocked', 'failed'), required=True)
    release.add_argument('--reason')
    release.add_argument('--cleanup-verified', action='store_true')
    release.add_argument('--ping-alexis', action='store_true',
                         help='Emit an explicit Alexis decision/escalation ping (same-head re-request or loop/architectural escalation)')
    wait = commands.add_parser('defer')
    wait.add_argument('--repo', help='Repository owner/name for --number')
    wait.add_argument('--number', type=int)
    wait.add_argument('--token')
    wait.add_argument('--reason', required=True)
    digest = commands.add_parser('digest').add_mutually_exclusive_group()
    digest.add_argument('--date', type=dt.date.fromisoformat)
    digest.add_argument('--retry-pending', action='store_true')
    summary_cmd = commands.add_parser('summary', help='Print inline Markdown review summary for a token or run dir')
    summary_group = summary_cmd.add_mutually_exclusive_group(required=True)
    summary_group.add_argument('--token')
    summary_group.add_argument('--run-dir', type=Path)
    commands.add_parser('migrate', help='Idempotently migrate state.json to v2 repo+number keys')
    args = parser.parse_args(argv)
    root = args.state.resolve()
    slots = None
    number = getattr(args, 'number', None)
    repository = getattr(args, 'repo', None)
    token = getattr(args, 'token', None)
    try:
        slots = load_slots(args.respond_queue)
        if args.command == 'decision':
            code, result = decision_command(args, root, slots)
            print(json.dumps(result))
            return code
        if args.command == 'finish':
            print(json.dumps(finish_command(args, root, slots)))
            return 0
        if args.command == 'summary':
            print(render_inline_summary(root, args.review_all, token=args.token, run_dir=args.run_dir), end='')
            return 0
        if args.command == 'migrate':
            with slots.locked(root):
                state = read_state(root)
                save_state(root, state)
            print(json.dumps({'version': state['version'], 'jobs': len(state['jobs']), 'prs': len(state['prs'])}))
            return 0
        if args.command in ('digest', 'defer', 'park'):
            with slots.locked(root):
                state = read_state(root)
                if args.command == 'digest':
                    if args.retry_pending:
                        exports, failures = [], {}
                        for key in list(state['pending_digest_dates']):
                            try:
                                exports.append(str(export_digest(root, state, dt.date.fromisoformat(key))))
                            except OSError as exc:
                                failures[key] = str(exc)
                        print(json.dumps({'exports': exports, 'failures': failures}))
                        return 2 if failures else 0
                    save_state(root, state)
                    print(export_digest(root, state, args.date or digest_date(now())))
                    return 0
                if args.command == 'park':
                    job = active_job(state, token)
                    if job.get('decision_dispatch') == 'running':
                        raise ValueError('decision dispatch cannot acquire runtime')
                    if job['phase'] != 'static':
                        raise ValueError('only a static reservation can wait for runtime')
                    job['phase'] = 'waiting_live'
                else:
                    defer(state, 'defer', args.reason, number, token, repository=repository)
                save_state(root, state)
            return 0

        history = load_review(args.review_all, args.respond_queue)
        api = authenticated_api(history)
        if args.command == 'plan':
            checkout_map = load_checkout_map(root, repos_config=args.repos_config, t3_projects=args.t3_projects)
            with slots.locked(root):
                state = read_state(root)
            with history.locked() as directory:
                prior = history.read_state(directory)
            selection = plan_reviews(
                api, history, prior, state,
                number=number, repository=repository, checkout_map=checkout_map, root=root,
            )
            save_json(args.output, selection)
            with slots.locked(root):
                state = read_state(root)
                record_skips(root, state, selection['skipped'])
            print(json.dumps({
                'selection': str(args.output),
                'count': len(selection['selected']),
                'skipped_count': len(selection['skipped']),
                'skipped': [
                    {field: row[field] for field in ('key', 'reason', 'status', 'ping', 'ping_alexis', 'review_rounds') if field in row}
                    for row in selection['skipped']
                ],
            }))
            return 0

        if args.command in ('claim', 'claim-live') and not args.host_ready:
            raise ValueError('Mac busy, offline or availability unknown')
        if args.command == 'claim':
            selection = claim_selection(json.loads(args.selection.read_text(encoding='utf-8')))
            number = selection['number']
            repository = selection['repository']
            require_not_excluded(root, repository, number)
            with slots.locked(root):
                pre_state = read_state(root)
            round_info = recheck(
                api, repository, number, {key: selection[key] for key in ('head', 'base')},
                state=pre_state,
            )
            with slots.locked(root):
                state = read_state(root)
                token = claim(
                    root, slots, state, selection, args.run_dir, args.thread,
                    round_info,
                )
                save_state(root, state)
            print(json.dumps({'token': token, 'repository': repository, 'pr_key': pr_key(repository, number)}))
            return 0

        with slots.locked(root):
            pre_state = read_state(root)
            reservation = active_job(pre_state, token)
            require_not_excluded(root, reservation['repository'], reservation['number'])
        recheck(
            api, reservation['repository'], reservation['number'], reservation['pins'],
            state=pre_state,
        )
        with slots.locked(root):
            state = read_state(root)
            job = active_job(state, token)
            if job != reservation:
                raise ValueError('reservation changed during GitHub check; retry')
            require_not_excluded(root, job['repository'], job['number'])
            if args.command == 'claim-live':
                if job['phase'] != 'waiting_live':
                    raise ValueError('park the static reservation before claiming runtime')
                peers = [other for key, other in state['jobs'].items() if key != token and other['status'] == 'active']
                slots.check_capacity(root, 'review-queue', 'live', job['number'], peers, repository=job['repository'])
                job['phase'] = 'live'
                job.pop('defer_reason', None)
                save_state(root, state)
            elif job['phase'] not in ('static', 'live'):
                raise ValueError('publication requires a static or live slot')
        print(json.dumps({
            'eligible': True,
            'repository': job['repository'],
            'pr_key': job['pr_key'],
            'number': job['number'],
            'phase': job['phase'],
            **job['pins'],
        }))
        return 0
    except Exception as exc:  # CLI boundary, including dependency and GitHub failures.
        escalation = exc.row if isinstance(exc, ReviewLoopDetected) else None
        if slots is not None and args.command != 'decision':
            try:
                with slots.locked(root):
                    state = read_state(root)
                    if escalation is not None:
                        record_skips(root, state, [escalation])
                    else:
                        defer(state, args.command, str(exc), number, token, repository=repository)
                        save_state(root, state)
            except (OSError, ValueError, TypeError):
                pass
        print(json.dumps(escalation or {'status': 'deferred', 'command': args.command, 'repository': repository,
                                       'number': number, 'token': token, 'reason': str(exc)}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
