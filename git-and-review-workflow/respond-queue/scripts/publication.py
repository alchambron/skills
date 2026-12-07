"""Validate worker evidence and adapt selected feedback to the shared publisher."""

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from feedback import feedback_key
from split_patch import verify_split as verify_patch

SHA = re.compile(r'[0-9a-f]{40}')
KEY = re.compile(r'[A-Za-z0-9._:-]+')
OUTCOMES = {'fixed', 'already_fixed', 'split', 'no_change', 'covered', 'escalate'}


def require_ancestor(checkout, commit, head):
    if not isinstance(commit, str) or not SHA.fullmatch(commit) or not SHA.fullmatch(head):
        raise ValueError('full fixing commit and head SHAs are required')
    if subprocess.run(['git', '-C', str(checkout), 'merge-base', '--is-ancestor', commit, head],
                      capture_output=True, check=False).returncode != 0:
        raise ValueError(f'fixing commit {commit} is not reachable from {head}')


def validate_manifest(manifest, items, reasons, checkout, head, policy):
    rows = manifest['results']
    if not isinstance(rows, dict) or set(rows) != set(items):
        raise ValueError('publication requires a result for every frozen feedback ID')
    for key, row in rows.items():
        item, outcome = items[key], row['outcome']
        if outcome not in OUTCOMES or not str(row.get('evidence') or '').strip():
            raise ValueError(f'{key} requires an outcome and verification evidence')
        if outcome == 'covered':
            target = row.get('coveredBy')
            linked = items.get(target, {})
            if (not item.get('reviewWrapper') or linked.get('reviewId') != item['id']
                    or linked.get('author') != item['author'] or not linked
                    or rows[target]['outcome'] == 'covered'):
                raise ValueError(f'{key} must point to a result for its own inline finding')
        if outcome == 'escalate' and row.get('reasonCode') not in reasons:
            raise ValueError(f'{key} requires an allowed escalation reason')
        if outcome in ('fixed', 'already_fixed', 'split'):
            if not str(row.get('reply') or '').strip():
                raise ValueError(f'{key} requires a reply')
            require_ancestor(checkout, row.get('fixingSha'), head)
        if outcome == 'split' and (not policy['auto_split'] or not item.get('splitRequested')):
            raise ValueError(f'{key} requires an authorized explicit split request')
    return rows


def check_split_patch(info, pr, checkout, repo, original_head, *, require_pinned_base=True):
    base = pr['base']
    if ((base.get('repo') or {}).get('full_name', '').casefold() != repo.casefold()
            or not (pr['head'].get('repo') or {}).get('full_name')
            or not base.get('ref') or not base.get('sha')):
        raise ValueError('split requires unambiguous same-repository base and original head')
    if info['baseSha'] != base['sha']:
        if require_pinned_base:
            raise ValueError('split base moved before the write; revalidate the isolated patch')
        require_ancestor(checkout, info['baseSha'], base['sha'])
    patch = Path(info['patch']).read_bytes()
    if info['originalSha'] != original_head:
        require_ancestor(checkout, original_head, info['originalSha'])
        verify_patch(checkout, info['baseSha'], original_head, patch)
    return verify_patch(checkout, info['baseSha'], info['originalSha'], patch,
                        split=info['splitSha'], remaining=info['remainingSha'])


def verify_split(row, pr, checkout, api, repo, viewer, original_head):
    info = row['split']
    match = re.fullmatch(r'https://github\.com/([^/]+/[^/]+)/pull/([1-9]\d*)', info['url'])
    if not match or match[1].casefold() != repo.casefold() or int(match[2]) == pr['number']:
        raise ValueError('split PR must be a separate PR in the same repository')
    new = api(f'repos/{repo}/pulls/{match[2]}')
    if (new.get('number') != int(match[2]) or new.get('state') != 'open'
            or (new.get('user') or {}).get('login', '').casefold() != viewer.casefold()
            or (new['head'].get('repo') or {}).get('full_name', '').casefold() != repo.casefold()
            or (new['base'].get('repo') or {}).get('full_name', '').casefold() != repo.casefold()
            or new['base']['ref'] != pr['base']['ref']
            or new['head']['sha'] != info['splitSha'] or new.get('draft')
            or row['fixingSha'] != info['remainingSha']
            or f'https://github.com/{repo}/pull/{pr["number"]}'.casefold() not in (new.get('body') or '').casefold()):
        raise ValueError('split PR identity, pinned base, head, or link to original did not verify')
    check_split_patch(info, pr, checkout, repo, original_head, require_pinned_base=False)
    return info['url'], new


def reply_for(item, row, repo):
    body = row['reply'].strip()
    commit = row['fixingSha']
    body += f'\n\nVerified in [{commit}](https://github.com/{repo}/commit/{commit}).'
    if row['outcome'] == 'split':
        body += f'\n\nMoved to {row["split"]["url"]}.'
    target = item.get('inReplyTo')
    if not target:
        body += f'\n\nIn response to {item["url"]}.'
    version = hashlib.sha256(f'{item["url"]}@{item["date"]}'.encode()).hexdigest()
    return {'key': f'queue:{version}:{feedback_key(item)}',
            'kind': 'inline' if target else 'conversation', 'inReplyTo': target, 'body': body}


def review_target(snapshotter, fetch_snapshot, url, repo, number, head):
    analyzed_at = datetime.now(timezone.utc).isoformat()
    snapshot = fetch_snapshot(snapshotter, number, repository=repo, url=url, ignore_known_bots=True)
    return {'expectedHeadSha': head, 'analyzedAt': analyzed_at, 'humanFeedbackSnapshot': snapshot}


def publish_action(publisher, directory, key, url, head, source, *, viewer,
                   replies=(), reviewers=(), allow_draft=True, before_write=None):
    if not KEY.fullmatch(key):
        raise ValueError('unsafe queue publication action key')
    path = directory/f'{key}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    plan = {'url': url, 'expectedHeadSha': head, 'analyzedAt': source['analyzedAt'],
            'humanFeedbackSnapshot': source['humanFeedbackSnapshot'], 'replies': list(replies),
            'reviewers': list(reviewers), 'requirePendingReviewers': True, 'stableReplyMarkers': True,
            'allowDraftReviewRequests': allow_draft}
    path.write_text(json.dumps(plan, indent=2) + '\n')
    loaded = publisher.load_plan(path)
    journal_dir = str(path.parent/'journals')
    publisher.publish(loaded, viewer, False, journal_dir, before_write=before_write)
    return json.loads(publisher.publication_journal_path(path, url, journal_dir).read_text())
