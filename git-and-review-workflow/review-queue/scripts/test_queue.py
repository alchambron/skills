from contextlib import redirect_stdout
from threading import Barrier, Thread
import copy
import importlib.util
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('review_queue', Path(__file__).with_name('queue.py'))
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)

sys.path.insert(0, str(queue.ROOT.parent / 'review-all/scripts'))
import history
import render_results


HEAD, BASE = 'a' * 40, 'b' * 40
JOULE = 'EnerZam/JouleMV'
FRONT = 'EnerZam/WebSynco_React_Front'
BACKEND = 'EnerZam/WebSynco'
NATIVE = 'EnerZam/WebSynco_React_Native'


def pull(number, reviewer='alchambron', head=HEAD, base=BASE, draft=False, repo=JOULE, state='open'):
    reviewers = [{'login': reviewer}] if reviewer else []
    return {
        'number': number,
        'state': state,
        'draft': draft,
        'head': {'sha': head},
        'base': {'sha': base, 'repo': {'full_name': repo}},
        'requested_reviewers': reviewers,
        'html_url': f'https://github.com/{repo}/pull/{number}',
        'title': f'Example change {repo}#{number}',
        'created_at': f'2026-11-{(number % 20) + 1:02d}T10:00:00Z',
        'updated_at': f'2026-11-{(number % 20) + 1:02d}T12:00:00Z',
    }


def search_hit(pr):
    repo = pr['base']['repo']['full_name']
    number = pr['number']
    return {
        'number': number,
        'html_url': pr['html_url'],
        'repository_url': f'https://api.github.com/repos/{repo}',
        'pull_request': {'url': f'https://api.github.com/repos/{repo}/pulls/{number}'},
    }


def changes_requested_reviews(number, count):
    return [
        {
            'id': n, 'user': {'login': 'alchambron'}, 'state': 'CHANGES_REQUESTED',
            'commit_id': f'{n:040x}', 'submitted_at': f'2026-11-23T10:{n:02d}:00Z',
            'html_url': f'https://github.com/{JOULE}/pull/{number}#pullrequestreview-{n}',
            'body': f'Round {n}',
        }
        for n in range(1, count + 1)
    ]


def finding(number, review, comment, body='Fix formatter', path='src/format.ts', resolved=False, repo=JOULE):
    return {
        'path': path,
        'isResolved': resolved,
        'comments': {'nodes': [{
            'body': body,
            'url': f'https://github.com/{repo}/pull/{number}#discussion_r{comment}',
            'pullRequestReview': {'databaseId': review},
        }]},
    }


class GitHub:
    host = 'github.com'

    def __init__(self, prs):
        self.prs = {(pr['base']['repo']['full_name'], pr['number']): pr for pr in prs}
        self.reviews = {}
        self.review_errors = {}
        self.thread_pages = {}
        self.thread_errors = {}
        self.requests = []
        self.search_hits = None

    def add(self, pr):
        self.prs[(pr['base']['repo']['full_name'], pr['number'])] = pr

    def set_reviews(self, number, reviews, repo=JOULE):
        self.reviews[(repo, number)] = list(reviews)

    def set_threads(self, number, *pages, repo=JOULE):
        self.thread_pages[(repo, number)] = pages

    def graphql(self, query, variables):
        repo = f"{variables['owner']}/{variables['name']}"
        number = variables['number']
        self.requests.append(('reviewThreads', variables))
        if (repo, number) in self.thread_errors:
            raise self.thread_errors[(repo, number)]
        pages = self.thread_pages.get((repo, number), ([],))
        index = int(variables['after'] or 0)
        return {'repository': {'pullRequest': {'reviewThreads': {
            'nodes': pages[index],
            'pageInfo': {'hasNextPage': index + 1 < len(pages), 'endCursor': str(index + 1)},
        }}}}

    def get(self, endpoint, parameters=None):
        self.requests.append((endpoint, parameters))
        if endpoint == 'user':
            return {'login': 'alchambron'}
        if endpoint == 'search/issues':
            query = (parameters or {}).get('q', '')
            if self.search_hits is not None:
                hits = list(self.search_hits)
            else:
                hits = []
                for (repo, _), pr in self.prs.items():
                    if f'repo:' in query and f'repo:{repo}' not in query:
                        continue
                    if pr['state'] != 'open' or pr['draft']:
                        continue
                    if 'alchambron' in {u['login'].casefold() for u in pr['requested_reviewers']}:
                        hits.append(search_hit(pr))
            page = (parameters or {}).get('page', 1)
            per_page = (parameters or {}).get('per_page', 100)
            start = (page - 1) * per_page
            return {'total_count': len(hits), 'incomplete_results': False,
                    'items': hits[start:start + per_page]}
        # repos/OWNER/REPO/pulls/NUMBER[/reviews]
        parts = endpoint.split('/')
        repo = f'{parts[1]}/{parts[2]}'
        number = int(parts[4])
        if len(parts) == 6 and parts[5] == 'reviews':
            if (repo, number) in self.review_errors:
                raise self.review_errors[(repo, number)]
            items = self.reviews.get((repo, number), [])
            page = (parameters or {}).get('page', 1)
            per_page = (parameters or {}).get('per_page', 100)
            start = (page - 1) * per_page
            return items[start:start + per_page]
        return self.prs[(repo, number)]


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'review-queue'
        self.selection = self.root / 'selection.json'
        self.run = self.root / 'run'
        self.checkouts = {}
        for repo in (JOULE, FRONT, BACKEND):
            folder = self.root / 'checkouts' / repo.replace('/', '_')
            (folder / '.git').mkdir(parents=True)
            self.checkouts[repo] = str(folder)
        self.repos_config = self.root / 'repos.json'
        queue.save_json(self.repos_config, self.checkouts)
        self.api = GitHub([pull(12)])
        self.start_patch(patch.object(queue, 'load_review', return_value=history))
        self.start_patch(patch.object(history, 'GitHub', return_value=self.api))
        self.start_patch(patch.dict('os.environ', {
            'REVIEW_STATE_DIR': str(self.root / 'review-all'),
            'REVIEW_QUEUE_REPOS_CONFIG': str(self.repos_config),
        }))

    def start_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *args, expected=0):
        output = StringIO()
        with redirect_stdout(output):
            status = queue.main(['--state', str(self.state), *args])
        self.assertEqual(status, expected, output.getvalue())
        return output.getvalue()

    def plan(self, *args):
        stdout = self.cli('plan', '--output', str(self.selection), *args)
        self.last_plan_stdout = json.loads(stdout)
        return json.loads(self.selection.read_text())

    def claim(self, expected=0):
        output = self.cli('claim', '--selection', str(self.selection), '--run-dir', str(self.run),
                          '--thread', 'thread-link', '--host-ready', expected=expected)
        return json.loads(output)

    def test_local_exclusion_skips_event_and_sweep_before_fetching_pr(self):
        self.api.add(pull(12, repo=FRONT))
        queue.save_json(self.state / 'skip-prs.json', {'skip_prs': [f'{JOULE.lower()}#12']})
        event = self.plan('--number', '12')
        self.assertEqual([], event['selected'])
        self.assertEqual(queue.EXCLUSION_REASON, event['skipped'][0]['reason'])
        sweep = self.plan()
        self.assertEqual([f'{FRONT}#12'], [row['key'] for row in sweep['selected']])
        self.assertEqual([f'{JOULE}#12'], [row['key'] for row in sweep['skipped']])
        self.assertNotIn((f'repos/{JOULE}/pulls/12', None), self.api.requests)

    def test_local_exclusion_invalidates_stale_selection_and_active_job(self):
        self.plan('--number', '12')
        config = self.state / 'skip-prs.json'
        queue.save_json(config, {'skip_prs': [f'{JOULE}#12']})
        self.assertEqual(queue.EXCLUSION_REASON, self.claim(expected=2)['reason'])
        queue.save_json(config, {'skip_prs': []})
        token = self.claim()['token']
        queue.save_json(config, {'skip_prs': [f'{JOULE}#12']})
        self.assertEqual(queue.EXCLUSION_REASON, json.loads(
            self.cli('guard', '--token', token, expected=2))['reason'])
        self.cli('park', '--token', token)
        self.assertEqual(queue.EXCLUSION_REASON, json.loads(
            self.cli('claim-live', '--token', token, '--host-ready', expected=2))['reason'])

    def test_malformed_local_exclusions_stop_planning(self):
        queue.save_json(self.state / 'skip-prs.json', {'skip_prs': ['12']})
        self.cli('plan', '--number', '12', '--output', str(self.selection), expected=2)
        self.assertFalse(self.selection.exists())
        self.assertNotIn((f'repos/{JOULE}/pulls/12', None), self.api.requests)

    def ledger(self, number, live, repo=JOULE, review=None, publication=None, review_basis=None, scenarios=None):
        pr = {
            'number': number,
            'repository': repo,
            'title': f'Example change {repo}#{number}',
            'url': self.api.prs[(repo, number)]['html_url'],
            'head_sha': HEAD,
            'base_sha': BASE,
            'current_head_sha': HEAD,
            'current_base_sha': BASE,
            'review': review or {'status': 'clean', 'findings': [], 'standards': [], 'spec': [], 'limits': []},
            'publication': publication or {'status': 'not_required'},
            'live': live,
            'scenarios': scenarios if scenarios is not None else [],
        }
        if review_basis is not None:
            pr['review_basis'] = review_basis
        return {'version': 1, 'prs': [pr], 'login': 'alchambron', 'collected_at': queue.now().isoformat()}

    def render(self, data, run_dir=None):
        target = run_dir or self.run
        ledger_path = target / 'results.json'
        queue.save_json(ledger_path, data)
        render_results.render(ledger_path, target / 'report')

    def write_prior_run(self, folder, number, repo=JOULE, head=HEAD, base=BASE,
                        review_status='clean', live_status='not_required', pub_status='not_required'):
        data = {
            'version': 1,
            'login': 'alchambron',
            'collected_at': queue.now().isoformat(),
            'prs': [{
                'repository': repo,
                'number': number,
                'url': f'https://github.com/{repo}/pull/{number}',
                'title': 'Prior run',
                'head_sha': head,
                'base_sha': base,
                'current_head_sha': head,
                'current_base_sha': base,
                'review': {'status': review_status, 'findings': [], 'standards': [], 'spec': [], 'limits': []},
                'publication': {'status': pub_status,
                                **({'review_url': f'https://github.com/{repo}/pull/{number}#pullrequestreview-1'}
                                   if pub_status == 'verified' else {})},
                'live': {'status': live_status, 'reason': 'Doc only'} if live_status == 'not_required'
                else {'status': live_status, 'scope': 'pr-head-only', 'runtime_commit': head,
                      'environment': 'test', 'cleanup': {'database_dropped': True, 'servers_stopped': True,
                                                         'worktree_removed': True}},
                'scenarios': [] if live_status == 'not_required' else [{
                    'id': 's1', 'title': 'Works', 'preconditions': 'ok', 'route': '/',
                    'steps': ['open'], 'expected': 'ok', 'actual': 'ok', 'status': 'pass',
                    'screenshots': [], 'exports': [], 'cleanup': 'done',
                }],
            }],
        }
        self.render(data, run_dir=folder)

    def test_event_reads_one_pr_directly_and_holds_other_reviewers_and_drafts(self):
        self.api.add(pull(13, 'Kamyar-R'))
        self.api.add(pull(14, draft=True))
        selection = self.plan('--number', '12')
        self.assertEqual([12], [row['number'] for row in selection['selected']])
        self.assertEqual(self.checkouts[JOULE], selection['selected'][0]['checkout'])
        self.assertEqual(
            ['user', f'repos/{JOULE}/pulls/12', f'repos/{JOULE}/pulls/12/reviews'],
            [call[0] for call in self.api.requests],
        )
        for number, expected_msg in (('13', 'no current direct request'), ('14', 'draft PR')):
            before = len(self.api.requests)
            result = self.plan('--number', number)
            self.assertFalse(result['selected'])
            self.assertIn(expected_msg, result['skipped'][0]['reason'])
            self.assertNotIn('ping', self.last_plan_stdout['skipped'][0])
            self.assertFalse(any(ep.endswith('/reviews') for ep, _ in self.api.requests[before:]))

    def test_multi_repo_search_discovers_all_repos_and_flags_unmapped_checkout(self):
        missing_repo = 'EnerZam/Uncloned_Repo'
        self.api.prs = {}
        self.api.add(pull(1892, repo=JOULE))
        self.api.add(pull(132, repo=FRONT))
        self.api.add(pull(131, repo=FRONT))
        self.api.add(pull(80, repo=BACKEND))
        self.api.add(pull(9, repo=missing_repo))
        result = self.plan()
        selected_keys = {row['key'] for row in result['selected']}
        self.assertEqual(
            {f'{JOULE}#1892', f'{FRONT}#132', f'{FRONT}#131', f'{BACKEND}#80'},
            selected_keys,
        )
        by_key = {row['key']: row for row in result['selected']}
        self.assertEqual(self.checkouts[FRONT], by_key[f'{FRONT}#132']['checkout'])
        self.assertIn('EnerZam/WebSynco_React_Front/pr-132-', by_key[f'{FRONT}#132']['run_dir_hint'])
        self.assertEqual(1, len(result['skipped']))
        skipped = result['skipped'][0]
        self.assertEqual(f'{missing_repo}#9', skipped['key'])
        self.assertEqual(f'no local checkout configured for {missing_repo} (unmapped)', skipped['reason'])
        self.assertEqual('needs_attention', skipped['status'])
        self.assertEqual(
            f"https://github.com/{missing_repo}/pull/9 review-queue can't review this pr because there's no "
            "local checkout (unmapped). add a local checkout to the repository map.",
            skipped['ping'],
        )
        self.assertEqual(1, self.last_plan_stdout['skipped_count'])
        self.assertEqual({field: skipped[field] for field in ('key', 'reason', 'status', 'ping')},
                         self.last_plan_stdout['skipped'][0])
        search_calls = [params['q'] for ep, params in self.api.requests if ep == 'search/issues']
        self.assertEqual(['is:pr is:open draft:false user-review-requested:alchambron'], search_calls)

        # Running plan again does not duplicate the skip in state or digest.
        self.plan()
        state = queue.read_state(self.state)
        self.assertEqual({}, state['jobs'])
        plan_skips = [s for s in state['skips'] if s.get('pr_key') == f'{missing_repo}#9']
        self.assertEqual(1, len(plan_skips))
        self.assertEqual(skipped['ping'], plan_skips[0]['ping'])
        today = queue.digest_date(queue.now()).isoformat()
        digest_data = json.loads((self.state / f'digest/{today}.json').read_text())
        self.assertEqual(plan_skips, digest_data['skips'])

    def test_native_checkout_default_and_recovery_after_mapping_is_fixed(self):
        with patch.dict('os.environ', {'REVIEW_QUEUE_REPOS_CONFIG': '', 'REVIEW_QUEUE_T3_PROJECTS': ''}):
            self.assertEqual(
                '/Users/alchambron/Documents/Projects/WebSynco/WebSynco_React_Native',
                queue.load_checkout_map(self.state)[NATIVE.casefold()],
            )

        self.api.add(pull(372, repo=NATIVE))
        path = self.root / 'WebSynco_React_Native'
        queue.save_json(self.repos_config, {**self.checkouts, NATIVE: str(path)})
        result = self.plan('--repo', NATIVE, '--number', '372')
        self.assertEqual([], result['selected'])
        self.assertFalse(path.exists())
        skipped = result['skipped'][0]
        self.assertEqual('needs_attention', skipped['status'])
        self.assertIn(str(path), skipped['reason'])
        self.assertEqual(
            f"https://github.com/{NATIVE}/pull/372 review-queue can't review this pr because there's no local "
            f"checkout at {path}. restore the checkout or update its mapping.",
            skipped['ping'],
        )

        (path / '.git').mkdir(parents=True)
        result = self.plan('--repo', NATIVE, '--number', '372')
        self.assertEqual([], result['skipped'])
        selected = result['selected'][0]
        self.assertEqual(f'{NATIVE}#372', selected['key'])
        self.assertEqual(str(path), selected['checkout'])
        self.assertEqual(str(self.state / 'runs' / NATIVE / 'pr-372-aaaaaaaa'), selected['run_dir_hint'])
        self.assertEqual({}, queue.read_state(self.state)['jobs'])

    def test_t3_projects_list_resolves_checkouts_and_reports_missing_git_dir(self):
        t3_file = self.root / 't3-projects.json'
        broken_dir = self.root / 'not-a-git-repo'
        broken_dir.mkdir()
        queue.save_json(t3_file, {
            'projects': [
                {
                    'title': 'WebSynco_React_Front',
                    'workspaceRoot': self.checkouts[FRONT],
                    'deletedAt': None,
                    'archivedAt': None,
                    'repositoryIdentity': {'displayName': FRONT},
                },
                {
                    'title': 'BrokenRepo',
                    'workspaceRoot': str(broken_dir),
                    'deletedAt': None,
                    'archivedAt': None,
                    'repositoryIdentity': {'owner': 'EnerZam', 'name': 'BrokenRepo'},
                },
            ],
        })
        self.api.prs = {}
        self.api.add(pull(132, repo=FRONT))
        self.api.add(pull(5, repo='EnerZam/BrokenRepo'))
        with patch.dict('os.environ', {'REVIEW_QUEUE_REPOS_CONFIG': ''}):
            result = self.plan('--t3-projects', str(t3_file))
        self.assertEqual([f'{FRONT}#132'], [row['key'] for row in result['selected']])
        self.assertEqual([f'EnerZam/BrokenRepo#5'], [row['key'] for row in result['skipped']])
        self.assertIn('missing or not a git repository', result['skipped'][0]['reason'])
        self.assertEqual('needs_attention', result['skipped'][0]['status'])

    def test_state_migration_is_idempotent_and_preserves_legacy_history(self):
        legacy = {
            'version': 1,
            'jobs': {
                'tok-1844': {
                    'number': 1844,
                    'pins': {'head': HEAD, 'base': BASE},
                    'run_dir': '/legacy/runs/pr-1844.abc',
                    'thread': 't3://1844',
                    'phase': 'live',
                    'status': 'finished',
                    'started_at': '2026-11-24T15:23:35+00:00',
                    'finished_at': '2026-11-24T15:41:56+00:00',
                    'result': {
                        'status': 'completed',
                        'verdict': 'clean',
                        'html_path': '/legacy/runs/pr-1844.abc/report/scenario-guide.html',
                        'reason': None,
                        'live': 'complete',
                        'publication': 'not_required',
                    },
                },
                'tok-old-no-result': {
                    'number': 1601,
                    'pins': {'head': 'c' * 40, 'base': BASE},
                    'run_dir': '/legacy/arrival-1601',
                    'thread': 't3://1601',
                    'phase': 'static',
                    'status': 'finished',
                    'started_at': '2026-11-18T22:15:08+00:00',
                    'finished_at': '2026-11-18T22:28:23+00:00',
                },
            },
            'prs': {
                '1844': {'note': 'legacy bare key'},
            },
            'skips': [
                {'at': '2026-11-23T19:36:46+00:00', 'command': 'claim', 'reason': 'cap reached', 'number': 1721},
            ],
            'pending_digest_dates': [],
        }
        queue.save_json(self.state / 'state.json', legacy)
        first = json.loads(self.cli('migrate'))
        migrated_once = json.loads((self.state / 'state.json').read_text())
        second = json.loads(self.cli('migrate'))
        migrated_twice = json.loads((self.state / 'state.json').read_text())

        self.assertEqual(first, second)
        self.assertEqual(migrated_once, migrated_twice)
        self.assertEqual(2, migrated_once['version'])
        self.assertEqual(JOULE, migrated_once['jobs']['tok-1844']['repository'])
        self.assertEqual(f'{JOULE}#1844', migrated_once['jobs']['tok-1844']['pr_key'])
        self.assertEqual(f'{JOULE}#1844 review ready, check before approving',
                         migrated_once['jobs']['tok-1844']['result']['ping'])
        self.assertIn('tok-old-no-result', migrated_once['jobs'])
        self.assertIn(f'{JOULE}#1844', migrated_once['prs'])
        self.assertNotIn('1844', migrated_once['prs'])
        self.assertEqual('legacy bare key', migrated_once['prs'][f'{JOULE}#1844']['note'])
        self.assertEqual(f'{JOULE}#1721', migrated_once['skips'][0]['pr_key'])

    def test_air_requires_policy_before_plan_claim_and_guards(self):
        with patch.object(queue, 'AIR_STATE', self.state):
            config = self.state / 'skip-prs.json'
            self.cli('plan', '--output', str(self.selection), expected=2)
            self.assertFalse(self.selection.exists())
            queue.save_json(config, {'skip_prs': []})
            self.plan()
            config.unlink()
            self.assertIn('missing required', self.claim(expected=2)['reason'])
            queue.save_json(config, {'skip_prs': []})
            token = self.claim()['token']
            config.unlink()
            self.cli('guard', '--token', token, expected=2)
            self.cli('park', '--token', token)
            self.cli('claim-live', '--token', token, '--host-ready', expected=2)
            self.cli('finish', '--token', token, '--status', 'blocked', '--reason', 'policy missing',
                     '--cleanup-verified')

    def claim_decision(self, escalation=False):
        self.prior = self.root / 'prior'
        prior = self.ledger(12, {'status': 'not_required', 'reason': 'Documentation only'})
        prior['host'] = self.api.host
        row = prior['prs'][0]
        row.update(pr_state='open', draft=False, review_request={'status': 'requested'},
                   github_updated_at=self.api.prs[(JOULE, 12)]['updated_at'])
        if escalation:
            row['review'].update(status='issues', findings=[{
                'severity': 'P2', 'title': 'Numeric export', 'body': 'Still string',
                'path': 'DataTable.tsx', 'line': 8, 'side': 'RIGHT', 'origin': 'static',
            }])
            row['publication'] = {'status': 'not_requested', 'reason': 'Choose the export format'}
        prior['prs'].append(dict(row, repository=FRONT, url=f'https://github.com/{FRONT}/pull/12'))
        self.render(prior, run_dir=self.prior)
        history.record(self.prior / 'results.json')
        self.assertEqual('decision', self.plan()['selected'][0]['basis']['mode'])
        token = self.claim()['token']
        self.decision_args = ['decision', '--selection', str(self.selection), '--token', token]
        return token

    def test_decision_single_pr_report_and_repeated_finish(self):
        token = self.claim_decision()
        before = (self.prior / 'results.json').read_bytes()
        result = json.loads(self.cli(*self.decision_args))
        self.assertEqual('completed', result['outcome'])
        self.assertEqual(str(self.prior), result['reused_from'])
        self.assertEqual(before, (self.prior / 'results.json').read_bytes())
        self.assertEqual([JOULE], [r['repository'] for r in json.loads((self.run / 'results.json').read_text())['prs']])
        self.assertEqual('static', queue.read_state(self.state)['jobs'][token]['phase'])
        self.cli('finish', '--token', token, '--status', 'completed', '--cleanup-verified')
        self.cli('digest')
        self.assertEqual(1, len(json.loads(Path(result['digest']).read_text())['reviews']))
        self.assertEqual('awaiting Alexis decision at current pins', self.plan()['skipped'][0]['reason'])
        (self.run / queue.SUMMARY).unlink()
        self.assertEqual('new', self.plan()['selected'][0]['kind'])

    def test_decision_retains_escalation(self):
        self.claim_decision(escalation=True)
        result = json.loads(self.cli(*self.decision_args))
        self.assertIn('prior findings reused', result['ping'])
        self.assertTrue(result['ping_alexis'])
        self.assertEqual('Choose the export format', result['reason'])

    def test_decision_older_install_and_missing_evidence_handoff(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                self.run = self.root / f'run-{legacy}'
                token = self.claim_decision()
                (self.prior / 'results.json').unlink()
                flags = ['--review-all', str(self.root / 'old')] if legacy else []
                result = json.loads(self.cli(*flags, *self.decision_args, expected=10))
                self.assertEqual('worker_required', result['status'])
                self.assertFalse(self.run.exists())
                self.cli('guard', '--token', token)
                self.cli('finish', '--token', token, '--status', 'blocked', '--reason', 'test end',
                         '--cleanup-verified')

    def test_decision_partial_write_and_lost_request_release_slot(self):
        for drift in (False, True):
            with self.subTest(drift=drift):
                self.run = self.root / f'run-{drift}'
                token = self.claim_decision()

                def partial(data, output, api):
                    output.mkdir()
                    if drift:
                        api.prs[(JOULE, 12)]['requested_reviewers'] = []
                    return None

                with patch.object(queue, 'decision_helper', return_value=partial):
                    result = json.loads(self.cli(*self.decision_args, expected=2))
                self.assertIn('no longer directly requested' if drift else 'partial decision', result['reason'])
                self.assertEqual('blocked', result['outcome'])
                self.assertEqual('finished', queue.read_state(self.state)['jobs'][token]['status'])

    def test_decision_eligibility_rechecked_before_coordinator(self):
        for changed in ('discussion', 'checkout', 'policy'):
            with self.subTest(changed=changed):
                self.run = self.root / f'run-{changed}'
                token = self.claim_decision()
                checkout = Path(self.checkouts[JOULE]) / '.git'
                if changed == 'discussion':
                    self.api.prs[(JOULE, 12)]['updated_at'] = '2026-12-10T13:00:00Z'
                elif changed == 'checkout':
                    checkout.rmdir()
                else:
                    queue.save_json(self.state / 'skip-prs.json', {'skip_prs': [f'{JOULE}#12']})
                with patch.object(queue, 'decision_helper') as helper:
                    result = json.loads(self.cli(*self.decision_args, expected=2))
                    helper.assert_not_called()
                self.assertEqual('blocked', result['outcome'])
                self.assertEqual('finished', queue.read_state(self.state)['jobs'][token]['status'])
                checkout.mkdir(exist_ok=True)

    def test_decision_digest_export_retry_keeps_one_history_result(self):
        token = self.claim_decision()
        with patch.object(queue, 'export', side_effect=OSError('disk full')):
            self.cli(*self.decision_args, expected=2)
        job = queue.read_state(self.state)['jobs'][token]
        self.assertEqual('completed', job['result']['status'])
        self.cli('digest', '--retry-pending')
        self.cli(*self.decision_args, expected=2)
        day = queue.digest_date(queue.now()).isoformat()
        row, = json.loads((self.state / f'digest/{day}.json').read_text())['reviews']
        self.assertEqual(token, row['token'])
        self.assertEqual([], self.plan()['selected'])

    def test_simultaneous_claims_serialize_before_decision(self):
        item = self.plan()['selected'][0]
        slots = queue.load_slots(queue.ROOT.parent / 'respond-queue')
        barrier = Barrier(2)

        def contender(index):
            barrier.wait(timeout=5)
            with slots.locked(self.state):
                state = queue.read_state(self.state)
                try:
                    token = queue.claim(self.state, slots, state, item, self.root / str(index),
                                        f'thread-{index}', item['review_rounds'])
                except ValueError as exc:
                    self.assertIn('newer attempt', str(exc))
                    return None
                queue.save_state(self.state, state)
                return token

        outcomes = []
        workers = [Thread(target=lambda i=i: outcomes.append(contender(i))) for i in (1, 2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertEqual(2, len(outcomes))
        self.assertEqual(1, outcomes.count(None))
        self.assertEqual(1, len(queue.read_state(self.state)['jobs']))

    def test_decision_rejects_changed_selection_and_duplicate_claim(self):
        token = self.claim_decision()
        self.claim(expected=2)
        data = json.loads(self.selection.read_text())
        data['selected'][0]['head'] = 'c' * 40
        queue.save_json(self.selection, data)
        result = json.loads(self.cli(*self.decision_args, expected=2))
        self.assertIn('selection changed', result['reason'])
        self.assertEqual('finished', queue.read_state(self.state)['jobs'][token]['status'])

    def test_1892_bug_no_review_at_head_or_unpinged_review_is_selected_not_silently_skipped(self):
        # Case A: review-all history claims complete at head, but no finished review ledger exists at that head.
        fake_run = self.root / 'fake-run-no-ledger'
        queue.save_json(fake_run / queue.REPORT, {'stub': True})
        history.save_json(history.state_dir() / 'state.json', {'prs': {
            f'{JOULE}#1892': {
                'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True,
                'outcome': 'clean', 'publication': 'not_required', 'runDir': str(fake_run),
            },
        }})
        self.api.prs = {}
        self.api.add(pull(1892, repo=JOULE))
        result_a = self.plan()
        self.assertEqual([f'{JOULE}#1892'], [row['key'] for row in result_a['selected']])
        self.assertEqual('new', result_a['selected'][0]['kind'])
        self.assertEqual('full', result_a['selected'][0]['basis']['mode'])
        self.assertEqual([], result_a['skipped'])

        # Case B: Exact 2026-11-24 #1892 case — review-all history has a finished review ledger at exact head/base
        # from an external batch run, but review-queue NEVER ran it and NEVER pinged Alexis.
        real_prior = self.root / 'prior-batch-1892'
        self.write_prior_run(real_prior, 1892, repo=JOULE, head=HEAD, base=BASE)
        history.save_json(history.state_dir() / 'state.json', {'prs': {
            f'{JOULE}#1892': {
                'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True,
                'outcome': 'clean', 'publication': 'not_required', 'runDir': str(real_prior),
            },
        }})
        result_b = self.plan()
        self.assertEqual([f'{JOULE}#1892'], [row['key'] for row in result_b['selected']])
        self.assertEqual('not_pinged_at_current_pins', result_b['selected'][0]['basis']['reason'])
        self.assertEqual([], result_b['skipped'])

        # Case C: Once review-queue finishes and emits a ping at exact head/base, PR IS skipped as awaiting decision
        # and that skip is reported once in both plan output and digest.
        token = self.claim()['token']
        self.render(self.ledger(1892, {'status': 'not_required', 'reason': 'Doc only'}, repo=JOULE))
        self.cli('finish', '--token', token, '--status', 'completed', '--cleanup-verified')
        result_c = self.plan()
        self.assertEqual([], result_c['selected'])
        self.assertEqual(1, len(result_c['skipped']))
        self.assertEqual(f'{JOULE}#1892', result_c['skipped'][0]['key'])
        self.assertEqual('awaiting Alexis decision at current pins', result_c['skipped'][0]['reason'])
        # Repeat sweep: skip stays deduplicated (reported once in digest).
        self.plan()
        today = queue.digest_date(queue.now()).isoformat()
        digest_skips = json.loads((self.state / f'digest/{today}.json').read_text())['skips']
        matching = [s for s in digest_skips if s.get('pr_key') == f'{JOULE}#1892']
        self.assertEqual(1, len(matching))

    def test_rerequest_at_same_head_cannot_resolve_silently_as_reused(self):
        # Prior run published verified REQUEST_CHANGES at HEAD/BASE; author re-requested at exact same HEAD.
        prior_run = self.root / 'prior-1601'
        self.write_prior_run(prior_run, 1601, repo=JOULE, head=HEAD, base=BASE,
                             review_status='issues', live_status='not_required', pub_status='verified')
        history.save_json(history.state_dir() / 'state.json', {'prs': {
            f'{JOULE}#1601': {
                'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True,
                'outcome': 'issues', 'publication': 'verified', 'runDir': str(prior_run),
            },
        }})
        self.api.prs = {}
        self.api.add(pull(1601, repo=JOULE))
        selection = self.plan()
        self.assertEqual([f'{JOULE}#1601'], [row['key'] for row in selection['selected']])
        self.assertEqual('rerequested', selection['selected'][0]['kind'])
        self.assertEqual('discussion', selection['selected'][0]['basis']['mode'])

        token = self.claim()['token']
        reused_ledger = self.ledger(
            1601,
            {'status': 'not_required', 'reason': 'Static findings remain'},
            repo=JOULE,
            review={'status': 'issues', 'findings': [{
                'severity': 'P2', 'title': 'Numeric export', 'body': 'Still string',
                'path': 'DataTable.tsx', 'line': 8, 'side': 'RIGHT', 'origin': 'static',
            }], 'standards': [], 'spec': [], 'limits': []},
            publication={
                'status': 'reused',
                'reused_threads': [f'https://github.com/{JOULE}/pull/1601#discussion_r1'],
            },
            review_basis={'mode': 'discussion', 'kind': 'rerequested'},
        )
        self.render(reused_ledger)

        # Silent publication: reused MUST fail closed.
        rejected = json.loads(self.cli('finish', '--token', token, '--status', 'completed',
                                       '--cleanup-verified', expected=2))
        self.assertIn('cannot resolve silently as publication: reused', rejected['reason'])

        # --ping-alexis without --reason is also rejected.
        self.cli('finish', '--token', token, '--status', 'completed', '--cleanup-verified',
                 '--ping-alexis', expected=2)

        # Passing --ping-alexis with a concrete reason succeeds and emits an explicit Alexis ping.
        finished = json.loads(self.cli(
            'finish', '--token', token, '--status', 'completed', '--cleanup-verified',
            '--ping-alexis', '--reason', 'Author pushed no new commits; existing threads still stand',
        ))
        self.assertEqual(f'{JOULE}#1601 re-requested at reviewed head, needs Alexis decision', finished['ping'])
        self.assertTrue(finished['ping_alexis'])

        # Alternative path: posting a fresh review (publication: verified) succeeds without --ping-alexis.
        self.run = self.root / 'run-fresh'
        self.api.prs = {}
        self.api.add(pull(1602, repo=FRONT))
        prior_front = self.root / 'prior-front-1602'
        self.write_prior_run(prior_front, 1602, repo=FRONT, head=HEAD, base=BASE,
                             review_status='issues', live_status='not_required', pub_status='verified')
        history.save_json(history.state_dir() / 'state.json', {'prs': {
            f'{FRONT}#1602': {
                'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True,
                'outcome': 'issues', 'publication': 'verified', 'runDir': str(prior_front),
            },
        }})
        self.plan('--repo', FRONT, '--number', '1602')
        tok2 = self.claim()['token']
        fresh_ledger = self.ledger(
            1602,
            {'status': 'not_required', 'reason': 'Static findings published'},
            repo=FRONT,
            review={'status': 'issues', 'findings': [{
                'severity': 'P2', 'title': 'Fix null', 'body': 'Null crash',
                'path': 'src/App.tsx', 'line': 12, 'side': 'RIGHT', 'origin': 'static',
            }], 'standards': [], 'spec': [], 'limits': []},
            publication={
                'status': 'verified',
                'review_url': f'https://github.com/{FRONT}/pull/1602#pullrequestreview-999',
            },
            review_basis={'mode': 'discussion', 'kind': 'rerequested'},
        )
        self.render(fresh_ledger)
        fresh_done = json.loads(self.cli('finish', '--token', tok2, '--status', 'completed', '--cleanup-verified'))
        self.assertEqual(f'{FRONT}#1602 changes requested, see report', fresh_done['ping'])
        self.assertEqual(f'https://github.com/{FRONT}/pull/1602#pullrequestreview-999', fresh_done['review_url'])

    def test_cross_repo_same_pr_number_isolation_and_combined_concurrency_caps(self):
        self.api.prs = {}
        self.api.add(pull(12, repo=JOULE))
        self.api.add(pull(12, repo=FRONT))
        self.api.add(pull(12, repo=BACKEND))

        self.plan('--repo', JOULE, '--number', '12')
        self.run = self.root / 'run-joule-12'
        tok1 = self.claim()['token']

        # Same PR number (#12) in WebSynco_React_Front is distinct and takes the 2nd static slot.
        self.plan('--repo', FRONT, '--number', '12')
        self.run = self.root / 'run-front-12'
        tok2 = self.claim()['token']

        # 3rd static slot across repos is blocked by combined cap of 2.
        self.plan('--repo', BACKEND, '--number', '12')
        self.run = self.root / 'run-backend-12'
        self.assertIn('shared static resource cap', self.claim(expected=2)['reason'])

        # Park both and verify live cap of 1 applies across repos combined.
        self.cli('park', '--token', tok1)
        self.cli('park', '--token', tok2)
        self.cli('claim-live', '--token', tok1, '--host-ready')
        self.assertIn('shared live resource cap', self.cli('claim-live', '--token', tok2, '--host-ready', expected=2))

    def test_sweep_pages_and_queues_missed_changed_and_failed_runs(self):
        self.api.prs = {}
        for number in range(1, 102):
            self.api.add(pull(number, repo=JOULE))
        self.api.add(pull(102, repo=JOULE))
        self.api.add(pull(103, head='c' * 40, repo=JOULE))
        self.api.add(pull(104, repo=JOULE))
        original = self.root / 'review-all-run'
        self.write_prior_run(original, 102, repo=JOULE, head=HEAD, base=BASE)
        prior_102 = {'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True, 'runDir': str(original)}
        prior_103 = {'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True, 'runDir': str(original)}
        prior_104 = {'reviewedHead': HEAD, 'reviewedBase': BASE, 'complete': True, 'runDir': str(original)}
        history.save_json(history.state_dir() / 'state.json', {'prs': {
            history.key_of(JOULE, 102): prior_102,
            history.key_of(JOULE, 103): prior_103,
            history.key_of(JOULE, 104): prior_104,
        }})
        queue.save_state(self.state, {'version': 2, 'jobs': {
            'done-102': {
                'repository': JOULE, 'number': 102, 'pr_key': f'{JOULE}#102', 'status': 'finished',
                'pins': {'head': HEAD, 'base': BASE}, 'run_dir': str(original), 'thread': 't',
                'phase': 'static', 'finished_at': queue.now().isoformat(),
                'result': {'status': 'completed', 'verdict': 'clean', 'html_path': str(original / queue.REPORT),
                           'ping': f'{JOULE}#102 review ready, check before approving'},
            },
            'failed': {
                'repository': JOULE, 'number': 104, 'pr_key': f'{JOULE}#104', 'status': 'finished',
                'pins': {'head': HEAD, 'base': BASE}, 'run_dir': '/tmp/f', 'thread': 't',
                'phase': 'static', 'finished_at': queue.now().isoformat(),
                'result': {'status': 'failed', 'verdict': 'pending', 'html_path': None},
            },
        }})
        with patch.object(history, 'carry_basis', side_effect=lambda api, name, entry, head, basis, warnings: basis):
            result = self.plan()
        selected_kinds = {row['number']: row['kind'] for row in result['selected']}
        self.assertEqual('new', selected_kinds[101])
        self.assertEqual('moved', selected_kinds[103])
        self.assertEqual('new', selected_kinds[104])
        self.assertEqual(102, result['skipped'][0]['number'])
        search_pages = [params['page'] for ep, params in self.api.requests if ep == 'search/issues']
        self.assertEqual([1, 2], search_pages)

    def test_park_releases_static_capacity_and_waits_for_shared_fixer(self):
        self.plan('--number', '12')
        token = self.claim()['token']
        self.assertFalse(self.plan('--number', '12')['selected'])
        self.cli('park', '--token', token)
        respond = self.root / 'respond-queue/state.json'
        queue.save_json(respond, {'jobs': {'fixer': {'status': 'active', 'phase': 'fix', 'number': 99}}})
        self.assertIn('shared live resource cap', self.cli('claim-live', '--token', token, '--host-ready', expected=2))
        job = queue.read_state(self.state)['jobs'][token]
        self.assertEqual('waiting_live', job['phase'])
        self.assertIn('shared live resource cap', job['defer_reason'])
        self.api.add(pull(13))
        self.plan('--number', '13')
        self.run = self.root / 'other-run'
        self.assertIn('token', self.claim())
        respond.unlink()
        self.cli('claim-live', '--token', token, '--host-ready')
        self.api.prs[(JOULE, 12)]['requested_reviewers'] = [{'login': 'Kamyar-R'}]
        self.assertIn('no longer directly requested', self.cli('guard', '--token', token, expected=2))

    def test_update_from_work_live_slot_gates_review_queue_live_and_same_pr(self):
        updater = self.root / 'update-from-work/state.json'
        queue.save_json(updater, {'jobs': {'upd': {'status': 'active', 'phase': 'update', 'number': 12}}})
        self.plan('--number', '12')
        self.assertIn('reserved by update-from-work', self.claim(expected=2)['reason'])

        queue.save_json(updater, {'jobs': {'upd': {'status': 'active', 'phase': 'update', 'number': 99}}})
        token = self.claim()['token']
        self.cli('park', '--token', token)
        self.assertIn('shared live resource cap', self.cli('claim-live', '--token', token, '--host-ready', expected=2))
        updater.unlink()
        self.cli('claim-live', '--token', token, '--host-ready')

    def test_changes_in_pins_and_stale_attempts_require_replanning(self):
        self.plan('--number', '12')
        self.api.prs[(JOULE, 12)]['head']['sha'] = 'c' * 40
        self.assertIn('head or base moved', self.claim(expected=2)['reason'])
        self.plan('--number', '12')
        token = self.claim()['token']
        self.cli('finish', '--token', token, '--status', 'failed', '--reason', 'worker exited',
                 '--cleanup-verified')
        self.assertIn('selection predates a newer attempt', self.claim(expected=2)['reason'])
        self.assertEqual('c' * 40, self.plan('--number', '12')['selected'][0]['head'])

    def test_finish_requires_cleaned_up_worker_and_renderer_validated_evidence_and_renders_summary(self):
        self.plan('--number', '12')
        token = self.claim()['token']
        args = ['finish', '--token', token, '--status', 'completed']
        self.cli(*args, expected=2)
        self.cli(*args, '--cleanup-verified', expected=2)
        data = self.ledger(12, {'status': 'complete'})
        self.render(data)
        self.cli(*args, '--cleanup-verified', expected=2)
        data['prs'][0]['live'] = {'status': 'not_required', 'reason': 'Documentation-only change'}
        self.render(data)
        self.api.prs[(JOULE, 12)]['requested_reviewers'] = []
        result = json.loads(self.cli(*args, '--cleanup-verified'))
        written = json.loads(Path(result['digest']).read_text())['reviews'][0]
        self.assertEqual((JOULE, f'{JOULE}#12', 12, HEAD, 'completed', str(self.run / queue.REPORT)),
                         (written['repository'], written['pr_key'], written['pr'],
                          written['head_sha'], written['outcome'], written['html_path']))
        self.assertEqual(str(self.run / queue.SUMMARY), written['summary_path'])
        self.assertEqual(f'{JOULE}#12 review ready, check before approving', written['ping'])

        # Coordinator inline summary command prints rendered Markdown.
        inline_md = self.cli('summary', '--token', token)
        self.assertIn(f'{JOULE}#12', inline_md)
        self.assertIn('Documentation-only change', inline_md)
        self.assertIn(str(self.run / queue.REPORT), inline_md)

        with patch.object(queue, 'load_review', side_effect=AssertionError('offline')):
            repeat = json.loads(self.cli(*args, '--cleanup-verified'))
        self.assertEqual(written['finished_at'], repeat['finished_at'])

    def test_invalid_state_returns_deferred_without_overwriting(self):
        self.state.mkdir()
        path = self.state / 'state.json'
        path.write_text('[]\n')
        result = json.loads(self.cli('digest', expected=2))
        self.assertEqual('deferred', result['status'])
        self.assertIn('invalid review queue state', result['reason'])
        self.assertEqual('[]\n', path.read_text())

    def test_malformed_evidence_blocks_completion_but_releases_failed_job_offline(self):
        self.plan('--number', '12')
        token = self.claim()['token']
        data = self.ledger(12, {'status': 'not_required'})
        self.render(data)
        data['prs'][0].update(review=None, live=[], publication={'status': []})
        queue.save_json(self.run / 'results.json', data)
        rendered = self.run / queue.REPORT.with_name('results.json')
        report_data = json.loads(rendered.read_text())
        report_data['prs'][0].update(live=None, publication=[])
        queue.save_json(rendered, report_data)
        args = ['finish', '--token', token, '--cleanup-verified', '--status']
        self.cli(*args, 'completed', expected=2)
        with patch.object(queue, 'load_review', side_effect=AssertionError('offline')):
            result = json.loads(self.cli(*args, 'failed', '--reason', 'worker exited'))
        self.assertEqual(('failed', 'pending'), (result['outcome'], result['verdict']))
        self.assertIsNone(result['live'])
        self.assertIsNone(result['publication'])
        self.assertEqual('finished', queue.read_state(self.state)['jobs'][token]['status'])

    def test_finish_reports_stale_head_or_base_as_blocked(self):
        for number, revision in ((12, 'head'), (13, 'base')):
            with self.subTest(revision=revision):
                self.api.add(pull(number))
                self.run = self.root / f'run-{number}'
                self.plan('--number', str(number))
                token = self.claim()['token']
                self.render(self.ledger(number, {'status': 'not_required'}))
                self.api.prs[(JOULE, number)][revision]['sha'] = 'c' * 40
                result = json.loads(self.cli('finish', '--token', token, '--status', 'completed', '--cleanup-verified'))
                self.assertEqual(('blocked', HEAD, BASE), (result['outcome'], result['head_sha'], result['base_sha']))
                self.assertEqual(f'{JOULE}#{number} review blocked, see report', result['ping'])
                self.assertEqual('finished', queue.read_state(self.state)['jobs'][token]['status'])

    def test_pending_digest_is_retried_offline_for_original_toronto_date(self):
        self.plan('--number', '12')
        token = self.claim()['token']
        before_midnight = queue.dt.datetime.fromisoformat('2026-11-20T04:59:59+00:00')
        with patch.object(queue, 'now', return_value=before_midnight), patch.object(queue, 'export', side_effect=OSError('disk full')):
            self.cli('finish', '--token', token, '--status', 'failed', '--reason', 'worker exited',
                     '--cleanup-verified', expected=2)
        state = queue.read_state(self.state)
        self.assertEqual('finished', state['jobs'][token]['status'])
        self.assertEqual(['2026-11-19'], state['pending_digest_dates'])
        after_midnight = queue.dt.datetime.fromisoformat('2026-11-20T05:00:01+00:00')
        with patch.object(queue, 'now', return_value=after_midnight), patch.object(queue, 'load_review', side_effect=AssertionError('offline')):
            result = json.loads(self.cli('digest', '--retry-pending'))
            self.assertEqual([], json.loads(self.cli('digest', '--retry-pending'))['exports'])
        path = self.state / 'digest/2026-11-19.json'
        self.assertEqual({'exports': [str(path)], 'failures': {}}, result)
        self.assertEqual(before_midnight.isoformat(), json.loads(path.read_text())['reviews'][0]['finished_at'])

    def test_review_loop_threshold_uses_new_findings_head_and_unresolved_threads(self):
        reviews = changes_requested_reviews(12, 2)
        self.api.set_reviews(12, reviews)
        head = reviews[-1]['commit_id']
        self.api.add(pull(12, head=head))
        first = finding(12, 1, 1)
        repeat = finding(12, 2, 2, body='Fix  formatter')
        new = finding(12, 2, 3, body='Handle negative values')
        third = finding(12, 2, 4, body='Handle empty values')
        for threads, expected, escalate in (
            ([first, repeat, new, third], 2 / 3, False),
            ([first, repeat, new], .75, False),
            ([first, repeat], 1.0, True),
            ([first, {**repeat, 'isResolved': True}], .70, False),
            ([first, new], .20, False),
        ):
            with self.subTest(score=expected):
                self.api.set_threads(12, threads[:1], threads[1:])
                plan = self.plan('--number', '12')
                row, = plan['skipped' if escalate else 'selected']
                score = row['review_rounds']['loop']
                self.assertAlmostEqual(expected, score['score'])
                self.assertEqual(escalate, score['escalate'])
                if escalate:
                    self.assertEqual('needs_attention', row['status'])
                    self.assertTrue(row['ping_alexis'])
                    self.assertIn('Alexis, please review this PR yourself.', row['ping'])
                    self.assertEqual(row['ping'], self.last_plan_stdout['skipped'][0]['ping'])

        # An unreviewed head lowers the score. Repeated open findings can still show a loop across pushes.
        self.api.add(pull(12))
        self.api.set_threads(12, [first, repeat, new])
        plan = self.plan('--number', '12')
        self.assertEqual(.55, plan['selected'][0]['review_rounds']['loop']['score'])
        self.api.set_threads(12, [first, repeat])
        plan = self.plan('--number', '12')
        self.assertEqual(.80, plan['skipped'][0]['review_rounds']['loop']['score'])
        self.plan('--number', '12')
        today = queue.digest_date(queue.now()).isoformat()
        digest_json = json.loads((self.state / f'digest/{today}.json').read_text())
        self.assertEqual(2, len(digest_json['skips']))  # One escalation per head.
        digest_md = (self.state / f'digest/{today}.md').read_text()
        self.assertIn('## Needs attention', digest_md)
        for review in reviews:
            self.assertIn(review['html_url'], digest_md)

    def test_many_rounds_with_progress_and_deprecated_overrides(self):
        reviews = changes_requested_reviews(12, 12)
        other_user_reviews = [
            {**reviews[0], 'user': {'login': 'other-dev'}, 'id': i}
            for i in range(100, 200)
        ]
        self.api.set_reviews(12, [*other_user_reviews, *reviews])
        self.api.set_threads(12, [
            finding(12, review['id'], review['id'],
                    body='Old repeat' if review['id'] <= 10 else f"Finding {review['id']}")
            for review in reviews
        ])
        with patch.dict('os.environ', {'REVIEW_QUEUE_MAX_ROUNDS': '1'}):
            plan = self.plan('--number', '12', '--max-rounds', '1')
            rounds = plan['selected'][0]['review_rounds']
            self.assertEqual(12, rounds['count'])
            self.assertEqual(0, rounds['loop']['score'])
            token = json.loads(self.cli(
                'claim', '--selection', str(self.selection), '--run-dir', str(self.run),
                '--thread', 'thread-link', '--host-ready', '--max-rounds', '1',
            ))['token']
            self.cli('guard', '--token', token, '--max-rounds', '1')
            self.cli('park', '--token', token)
            self.cli('claim-live', '--token', token, '--host-ready', '--max-rounds', '1')

    def test_fewer_than_two_rounds_score_zero_even_at_reviewed_head(self):
        review, = changes_requested_reviews(12, 1)
        self.api.add(pull(12, head=review['commit_id']))
        self.api.set_reviews(12, [review])
        self.api.set_threads(12, [finding(12, 1, 1)])
        row, = self.plan('--number', '12')['selected']
        self.assertEqual(0, row['review_rounds']['loop']['score'])
        self.assertFalse(any(endpoint == 'reviewThreads' for endpoint, _ in self.api.requests))

    def test_durable_verified_rounds_deduplicate_and_can_supply_loop_evidence(self):
        self.api.prs = {}
        self.api.add(pull(1845, repo=JOULE, head='e' * 40))
        url1 = f'https://github.com/{JOULE}/pull/1845#pullrequestreview-101'

        # 1 verified REQUEST_CHANGES in queue state with trailing slash / host casing variation
        # + same review ID on GitHub must NOT double-count.
        url1_variant = f'https://GitHub.com/{JOULE}/pull/1845/#pullrequestreview-101'
        queue.save_state(self.state, {'version': 2, 'jobs': {
            'tok-1': {
                'repository': JOULE, 'number': 1845, 'pr_key': f'{JOULE}#1845', 'status': 'finished',
                'pins': {'head': '1' * 40, 'base': BASE}, 'run_dir': '/r1', 'thread': 't1', 'phase': 'static',
                'finished_at': '2026-11-23T10:00:00+00:00',
                'result': {'status': 'completed', 'verdict': 'issues', 'publication': 'verified',
                           'review_url': url1_variant, 'html_path': '/r1/report/scenario-guide.html',
                           'ping': f'{JOULE}#1845 changes requested, see report'},
            },
        }})
        self.api.set_reviews(1845, [{
            'id': 101, 'user': {'login': 'alchambron'}, 'state': 'CHANGES_REQUESTED',
            'commit_id': '1' * 40, 'submitted_at': '2026-11-23T10:00:00Z', 'html_url': url1, 'body': 'Round 1',
        }])
        deduped = self.plan('--repo', JOULE, '--number', '1845')
        self.assertEqual([f'{JOULE}#1845'], [row['key'] for row in deduped['selected']])
        self.assertEqual(1, deduped['selected'][0]['review_rounds']['count'])

        # A verified job can retain a reused finding even if GitHub omits its review from REST history.
        state = queue.read_state(self.state)
        reused = finding(1845, 101, 1)
        state['jobs']['tok-2'] = {
            'repository': JOULE, 'number': 1845, 'pr_key': f'{JOULE}#1845', 'status': 'finished',
            'pins': {'head': '2' * 40, 'base': BASE}, 'run_dir': '/r2', 'thread': 't2', 'phase': 'static',
            'finished_at': '2026-11-24T10:00:00+00:00',
            'result': {'status': 'completed', 'verdict': 'issues', 'publication': 'verified',
                       'review_url': f'https://github.com/{JOULE}/pull/1845#pullrequestreview-102',
                       'reused_threads': [reused['comments']['nodes'][0]['url']]},
        }
        queue.save_state(self.state, state)
        self.api.set_threads(1845, [reused])
        skipped, = self.plan('--repo', JOULE, '--number', '1845')['skipped']
        self.assertEqual(2, skipped['review_rounds']['count'])
        self.assertEqual(.80, skipped['review_rounds']['loop']['score'])

        # Legacy verified jobs can recover the same reuse from their exact pinned ledger.
        legacy = state['jobs']['tok-2']
        legacy_run = self.root / 'legacy-review'
        legacy['run_dir'] = str(legacy_run)
        reused_urls = legacy['result'].pop('reused_threads')
        queue.save_json(legacy_run / 'results.json', {'prs': [{
            'repository': JOULE,
            'number': 1845,
            'head_sha': legacy['pins']['head'],
            'base_sha': legacy['pins']['base'],
            'publication': {'review_url': legacy['result']['review_url'], 'reused_threads': reused_urls},
        }]})
        queue.save_state(self.state, state)
        skipped, = self.plan('--repo', JOULE, '--number', '1845')['skipped']
        self.assertEqual(.80, skipped['review_rounds']['loop']['score'])

        # An approval resets both durable rounds for plan and claim.
        self.api.set_reviews(1845, [
            {'id': 101, 'user': {'login': 'alchambron'}, 'state': 'CHANGES_REQUESTED',
             'commit_id': '1' * 40, 'submitted_at': '2026-11-23T10:00:00Z', 'html_url': url1, 'body': 'R1'},
            {'id': 105, 'user': {'login': 'alchambron'}, 'state': 'APPROVED',
             'commit_id': '5' * 40, 'submitted_at': '2026-11-27T10:00:00Z', 'html_url': f'https://github.com/{JOULE}/pull/1845#pullrequestreview-105', 'body': 'LGTM'},
        ])
        after_approval = self.plan('--repo', JOULE, '--number', '1845')
        self.assertEqual([f'{JOULE}#1845'], [row['key'] for row in after_approval['selected']])
        self.assertEqual(0, after_approval['selected'][0]['review_rounds']['count'])
        claimed = self.claim()
        self.assertIn('token', claimed)
        self.cli('finish', '--token', claimed['token'], '--status', 'failed', '--reason', 'reset test cleanup',
                 '--cleanup-verified')

    def test_claim_guard_and_claim_live_recheck_loop_score(self):
        reviews = changes_requested_reviews(12, 2)
        self.api.set_threads(12, [finding(12, 1, 1), finding(12, 2, 2)])

        self.api.set_reviews(12, reviews[:1])
        self.plan('--number', '12')
        self.api.set_reviews(12, reviews)
        blocked_claim = self.claim(expected=2)
        self.assertEqual('needs_attention', blocked_claim['status'])

        self.api.set_reviews(12, reviews[:1])
        self.plan('--number', '12')
        token = self.claim()['token']
        self.api.set_reviews(12, reviews)
        blocked_guard = json.loads(self.cli('guard', '--token', token, expected=2))
        self.assertEqual(blocked_claim['ping'], blocked_guard['ping'])

        self.cli('park', '--token', token)
        blocked_live = json.loads(self.cli('claim-live', '--token', token, '--host-ready', expected=2))
        self.assertEqual(blocked_claim['ping'], blocked_live['ping'])
        self.assertEqual('waiting_live', queue.read_state(self.state)['jobs'][token]['phase'])
        today = queue.digest_date(queue.now()).isoformat()
        digest = json.loads((self.state / f'digest/{today}.json').read_text())
        self.assertEqual([blocked_claim['ping']], [skip['ping'] for skip in digest['skips']])

    def test_review_history_and_thread_fetch_failures_are_explicit_skips(self):
        self.api.add(pull(1846, repo=JOULE, head=HEAD))
        self.api.review_errors[(JOULE, 1846)] = RuntimeError('GitHub 502 request-id-1')
        failed_plan = self.plan('--repo', JOULE, '--number', '1846')
        self.assertEqual([], failed_plan['selected'])
        self.assertEqual('failed to fetch PR review history', failed_plan['skipped'][0]['reason'])
        self.assertTrue(any('GitHub 502 request-id-1' in w for w in failed_plan['warnings']))
        self.api.review_errors[(JOULE, 1846)] = RuntimeError('GitHub 502 request-id-2')
        self.plan('--repo', JOULE, '--number', '1846')
        skips_1846 = [s for s in queue.read_state(self.state)['skips'] if s.get('pr_key') == f'{JOULE}#1846']
        self.assertEqual(1, len(skips_1846))

        self.api.review_errors.clear()
        self.api.set_reviews(1846, changes_requested_reviews(1846, 2))
        self.api.thread_errors[(JOULE, 1846)] = RuntimeError('GitHub review-thread timeout')
        failed_threads = self.plan('--repo', JOULE, '--number', '1846')
        self.assertEqual([], failed_threads['selected'])
        self.assertEqual('failed to evaluate review loop', failed_threads['skipped'][0]['reason'])
        self.assertIn('GitHub review-thread timeout', failed_threads['warnings'][0])

    def test_unpublished_issues_escalation_requires_ping_alexis_and_emits_escalated_ping(self):
        self.api.prs = {}
        self.api.add(pull(1845, repo=JOULE, head=HEAD))
        self.api.set_reviews(1845, changes_requested_reviews(1845, 3))
        self.plan('--repo', JOULE, '--number', '1845')
        token = self.claim()['token']
        escalated_ledger = self.ledger(
            1845,
            {'status': 'not_required', 'reason': 'Escalated to Alexis instead of posting another REQUEST_CHANGES'},
            repo=JOULE,
            review={'status': 'issues', 'findings': [{
                'severity': 'P2', 'title': 'Formatter boundary needed',
                'body': 'Chasing per-call-site floats causes whack-a-mole; fix at formatter boundary',
                'path': 'src/numberUtils.ts', 'line': 10, 'side': 'RIGHT', 'origin': 'static',
            }], 'standards': [], 'spec': [], 'limits': []},
            publication={
                'status': 'not_requested',
                'reason': 'Whack-a-mole float loop; escalating to Alexis with architectural recommendation',
            },
            review_basis={'mode': 'incremental', 'kind': 'moved'},
        )
        self.render(escalated_ledger)

        # Completing without --ping-alexis must fail closed.
        rejected = json.loads(self.cli('finish', '--token', token, '--status', 'completed',
                                       '--cleanup-verified', expected=2))
        self.assertIn('unpublished issues escalation requires --ping-alexis', rejected['reason'])

        # --ping-alexis without --reason must fail closed.
        self.cli('finish', '--token', token, '--status', 'completed', '--cleanup-verified',
                 '--ping-alexis', expected=2)

        # --ping-alexis with --reason succeeds and emits escalated ping.
        finished = json.loads(self.cli(
            'finish', '--token', token, '--status', 'completed', '--cleanup-verified',
            '--ping-alexis', '--reason', 'Whack-a-mole float fixes belong at formatter boundary',
        ))
        self.assertEqual(f'{JOULE}#1845 review escalated, needs Alexis decision', finished['ping'])
        self.assertTrue(finished['ping_alexis'])

        # Three real rounds and two unpublished escalations used to reach five in the planner.
        state = queue.read_state(self.state)
        state['jobs']['older-escalation'] = copy.deepcopy(state['jobs'][token])
        state['jobs']['older-escalation']['pins']['head'] = 'e' * 40
        queue.save_state(self.state, state)
        self.api.prs[(JOULE, 1845)]['head']['sha'] = 'f' * 40
        row, = self.plan('--repo', JOULE, '--number', '1845')['selected']
        self.assertEqual([1, 2, 3], [r['id'] for r in row['review_rounds']['rounds']])
        self.assertEqual(0, row['review_rounds']['local_count'])
        self.assertEqual(0, row['review_rounds']['loop']['score'])

        # With only unpublished escalations, there are no rounds or loop evidence.
        self.api.set_reviews(1845, [])
        row, = self.plan('--repo', JOULE, '--number', '1845')['selected']
        self.assertEqual([], row['review_rounds']['rounds'])
        self.assertEqual(0, row['review_rounds']['loop']['score'])

    def test_pre_approval_review_finished_after_approval_and_dismissed_reviews_are_not_readded(self):
        self.api.prs = {}
        self.api.add(pull(1845, repo=JOULE, head='f' * 40))
        url101 = f'https://github.com/{JOULE}/pull/1845#pullrequestreview-101'
        url104 = f'https://github.com/{JOULE}/pull/1845#pullrequestreview-104'
        queue.save_state(self.state, {'version': 2, 'jobs': {
            'tok-published-before-approval': {
                'repository': JOULE, 'number': 1845, 'pr_key': f'{JOULE}#1845', 'status': 'finished',
                'pins': {'head': '1' * 40, 'base': BASE}, 'run_dir': '/r101', 'thread': 't101', 'phase': 'static',
                # Finished AFTER approval (10:00:30Z), though review #101 was submitted BEFORE approval (10:00:00Z).
                'finished_at': '2026-11-25T10:01:00+00:00',
                'result': {'status': 'completed', 'verdict': 'issues', 'publication': 'verified',
                           'review_url': url101, 'html_path': '/r101/report/scenario-guide.html',
                           'ping': f'{JOULE}#1845 changes requested, see report'},
            },
            'tok-dismissed': {
                'repository': JOULE, 'number': 1845, 'pr_key': f'{JOULE}#1845', 'status': 'finished',
                'pins': {'head': '4' * 40, 'base': BASE}, 'run_dir': '/r104', 'thread': 't104', 'phase': 'static',
                'finished_at': '2026-11-25T12:01:00+00:00',
                'result': {'status': 'completed', 'verdict': 'issues', 'publication': 'verified',
                           'review_url': url104, 'html_path': '/r104/report/scenario-guide.html',
                           'ping': f'{JOULE}#1845 changes requested, see report'},
            },
        }})
        self.api.set_reviews(1845, [
            {'id': 101, 'user': {'login': 'alchambron'}, 'state': 'CHANGES_REQUESTED',
             'commit_id': '1' * 40, 'submitted_at': '2026-11-25T10:00:00Z', 'html_url': url101, 'body': 'Pre-approval'},
            {'id': 102, 'user': {'login': 'alchambron'}, 'state': 'APPROVED',
             'commit_id': '2' * 40, 'submitted_at': '2026-11-25T10:00:30Z',
             'html_url': f'https://github.com/{JOULE}/pull/1845#pullrequestreview-102', 'body': 'LGTM'},
            {'id': 103, 'user': {'login': 'alchambron'}, 'state': 'CHANGES_REQUESTED',
             'commit_id': '3' * 40, 'submitted_at': '2026-11-25T11:00:00Z',
             'html_url': f'https://github.com/{JOULE}/pull/1845#pullrequestreview-103', 'body': 'Post-approval round 1'},
            {'id': 104, 'user': {'login': 'alchambron'}, 'state': 'DISMISSED',
             'commit_id': '4' * 40, 'submitted_at': '2026-11-25T12:00:00Z', 'html_url': url104, 'body': 'Dismissed'},
        ])
        result = self.plan('--repo', JOULE, '--number', '1845')
        self.assertEqual([f'{JOULE}#1845'], [row['key'] for row in result['selected']])
        self.assertEqual(1, result['selected'][0]['review_rounds']['count'])
        self.assertEqual([103], [r['id'] for r in result['selected'][0]['review_rounds']['rounds']])


if __name__ == '__main__':
    unittest.main()
