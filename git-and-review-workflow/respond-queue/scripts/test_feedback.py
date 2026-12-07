import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('respond_queue_feedback', Path(__file__).with_name('feedback.py'))
feedback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(feedback)
respond = Path(__file__).resolve().parents[2]/'respond/scripts/feedback_snapshot.py'
spec = importlib.util.spec_from_file_location('respond_queue_feedback_bots', respond)
snapshotter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshotter)

URL = 'https://github.com/EnerZam/JouleMV/pull/1'
DATE = '2026-12-07T16:17:00Z'
LATER = '2026-12-07T18:10:00Z'
HEAD = 'a' * 40
MOVED = 'b' * 40


def actor(login='alice', kind='User'):
    return {'login': login, 'type': kind}


def review(ident=1, body='', state='COMMENTED', *, date=DATE, user=None, head=HEAD):
    return {'id': ident, 'body': body, 'state': state, 'submitted_at': date, 'commit_id': head,
            'user': user or actor(), 'html_url': f'{URL}#pullrequestreview-{ident}'}


def inline(ident=2, body='Please add a regression test.', *, parent=None, review_id=1, user=None):
    return {'id': ident, 'body': body, 'commit_id': MOVED, 'original_commit_id': HEAD,
            'created_at': DATE, 'updated_at': LATER, 'user': user or actor(),
            'in_reply_to_id': parent, 'pull_request_review_id': review_id, 'html_url': f'{URL}#discussion_r{ident}'}


def issue(ident=3, body='Please update the documentation.', *, user=None):
    return {'id': ident, 'body': body, 'created_at': DATE,
            'user': user or actor(), 'html_url': f'{URL}#issuecomment-{ident}'}


def select(reviews=(), inline_comments=(), issues=()):
    return feedback.select_feedback(reviews, inline_comments, issues,
                                    is_known_bot=snapshotter.is_known_bot)


class FeedbackTests(unittest.TestCase):
    def test_commented_review_triggers_on_nonblocking_story_request(self):
        body = 'No correctness defects found. Nonblocking: please add stories for the loading and retry states.'
        row, = select(reviews=[review(body=body)])
        self.assertEqual(row['kind'], 'COMMENTED')
        self.assertEqual(row['body'], body)
        self.assertEqual(row['feedbackHead'], HEAD)
        self.assertEqual(feedback.feedback_key(row), 'review:1')

    def test_standalone_inline_feedback_triggers_and_preserves_original_head_and_thread(self):
        row, = select(reviews=[review()], inline_comments=[inline(parent=12)])
        self.assertEqual(row['kind'], 'inline')
        self.assertEqual(row['reviewId'], 1)
        self.assertEqual(row['inReplyTo'], 12)
        self.assertEqual(row['feedbackHead'], HEAD)
        self.assertEqual(row['date'], LATER)

    def test_pr_issue_comment_triggers_independently(self):
        row, = select(issues=[issue()])
        self.assertEqual(row['kind'], 'comment')
        self.assertEqual(row['id'], 3)
        self.assertIsNone(row['feedbackHead'])

    def test_bot_types_suffix_known_robot_user_and_author_are_ignored_on_every_feed(self):
        for excluded in (actor('automated', 'Bot'), actor('summary[bot]'), actor('Codex'), actor('AlChamBron'),
                         actor('github-actions'), actor('sentry'), actor('copilot'), actor('vercel'),
                         actor('coderabbit')):
            with self.subTest(excluded=excluded):
                self.assertEqual(select([review(user=excluded, state='CHANGES_REQUESTED')],
                                        [inline(user=excluded)], [issue(user=excluded)]), [])

    def test_praise_acknowledgement_and_pure_questions_are_ignored(self):
        for body in ('Looks good, thanks for the update!', 'Acknowledged.', 'No actionable findings.',
                     'Do we have coverage already?', 'Could you explain why this setting exists?',
                     'What happens when the author removes the flag?', '> Please add tests\n\nThanks!'):
            with self.subTest(body=body):
                self.assertEqual(select(reviews=[review(body=body)], inline_comments=[inline(body=body)],
                                        issues=[issue(body=body)]), [])

    def test_direct_question_to_alexis_is_marked_as_a_decision_only(self):
        row, = select(issues=[issue(body='@alchambron, which default should this screen use?')])
        self.assertTrue(row['decisionQuestion'])
        row, = select(issues=[issue(body='Alexis, could you add a story for the default mode?')])
        self.assertFalse(row['decisionQuestion'])

    def test_indirect_nits_are_actionable(self):
        for body in ('A small shared helper would keep the two paths from drifting.',
                     'Reusing that key would mean one less string to translate.',
                     'A name like `priceAsElectric` would match.', 'Nit: Can you add missing stories?',
                     'Should this use the shared helper?', 'Could we remove the unused property?',
                     'Could you explain the choice? Please document the tradeoff.',
                     'This covers loading.\n- Add a test for the fatal error.',
                     'Peux-tu déplacer ce fichier ?', '```suggestion\nreturn existingKey;\n```'):
            with self.subTest(body=body):
                self.assertEqual(len(select(inline_comments=[inline(body=body)])), 1)

    def test_explicit_split_request_alone_is_detected(self):
        row, = select(inline_comments=[inline(body='Please move the build setting to its own PR.')])
        self.assertTrue(row['splitRequested'])
        row, = select(inline_comments=[inline(body='Please move the helper into the shared module.')])
        self.assertFalse(row['splitRequested'])

    def test_blank_change_request_triggers_and_linked_review_wrappers_are_folded(self):
        source = review(state='CHANGES_REQUESTED')
        row, = select(reviews=[source])
        self.assertFalse(row['reviewWrapper'])
        rows = select(reviews=[source], inline_comments=[inline()])
        self.assertEqual([row['kind'] for row in rows], ['CHANGES_REQUESTED', 'inline'])
        self.assertTrue(rows[0]['reviewWrapper'])

    def test_duplicate_commented_review_summary_is_folded_into_inline_comment(self):
        body = 'Please add a regression test.'
        row, = select(reviews=[review(body=body)], inline_comments=[inline(body=body)])
        self.assertEqual(row['kind'], 'inline')

    def test_later_decisive_review_retires_change_request_without_hiding_independent_comments(self):
        requests = [review(state='CHANGES_REQUESTED'), review(4, state='APPROVED', date=LATER)]
        row, = select(reviews=requests, inline_comments=[inline()])
        self.assertEqual(row['kind'], 'inline')

    def test_later_commented_review_does_not_retire_unresolved_change_request(self):
        rows = select(reviews=[review(state='CHANGES_REQUESTED'), review(4, date=LATER)])
        self.assertEqual([row['kind'] for row in rows], ['CHANGES_REQUESTED'])

    def test_pending_review_comments_are_ignored(self):
        self.assertEqual(select(reviews=[review(state='PENDING', date=None)], inline_comments=[inline()]), [])

    def test_feedback_identity_scopes_id_to_source_and_deduplicates_inventory(self):
        rows = select(reviews=[review(1, state='CHANGES_REQUESTED')],
                      inline_comments=[inline(1), inline(1)], issues=[issue(1)])
        self.assertCountEqual([feedback.feedback_key(row) for row in rows], ['review:1', 'inline:1', 'comment:1'])


if __name__ == '__main__':
    unittest.main()
