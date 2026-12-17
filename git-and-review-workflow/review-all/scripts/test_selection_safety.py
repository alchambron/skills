"""Interactive selection through report handoff with disposable GitHub and history."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import collect_reviews
import history
import ledger
import render_results
from test_render_results import scenario
from test_history import BASE, HEAD, NEW_HEAD, pull, results_pr
from test_collect_reviews import FakeGitHub, hit

NAME = "EnerZam/JouleMV"
ENDPOINT = f"repos/{NAME}/pulls/10"


def comparison():
    return {"status": "ahead", "base_commit": {"sha": HEAD}, "merge_base_commit": {"sha": HEAD},
            "ahead_by": 1, "behind_by": 0, "total_commits": 1, "commits": [{"sha": NEW_HEAD}],
            "files": [{"status": "modified", "filename": "README.md", "patch": "docs"}]}


class SelectionSafety(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ, REVIEW_STATE_DIR=str(self.root / "state"))
        environment.start()
        self.addCleanup(environment.stop)
        self.previous = self.root / "prior/results.json"
        self.path = self.root / "results.json"

    def select(self, retry=False):
        pr = results_pr(live="blocked" if retry else "not_required")
        if retry:
            pr["scenarios"] = [scenario("todo", "blocked")]
        pr.update(pr_state="open", review_request={"status": "requested"})
        pr["live"]["reason"] = "Runtime unavailable" if retry else "No executable changes"
        history.save_json(self.previous, {"version": 1, "login": "reviewer", "host": "github.com",
                                         "collected_at": "2026-12-01T00:00:00Z", "prs": [pr]})
        history.record(self.previous)
        self.api = FakeGitHub([] if retry else [hit()])
        self.api.responses[ENDPOINT] = pull(head=HEAD if retry else NEW_HEAD, requested=() if retry else ("reviewer",))
        if retry:
            self.api.responses[ENDPOINT + "/requested_reviewers", 1] = {"users": [], "teams": []}
        self.api.responses[f"repos/{NAME}/compare/{HEAD}...{NEW_HEAD}"] = comparison()
        self.selection = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
        return self.selection["selected"][0]

    def collect(self):
        self.snapshot, path = collect_reviews.collect(self.api, self.root / "collection", selection=self.selection)
        return ledger.initialize(path, self.path)["prs"]

    def test_readme_then_source_before_collection(self):
        self.assertEqual(self.select()["basis"]["mode"], "carry")
        self.api.responses[ENDPOINT] = pull(head="d" * 40)
        self.collect()
        self.assertFalse(ledger.carry(self.path)["carried"])
        self.assertFalse(self.snapshot["collection"]["complete"])

    def test_unfinished_live_with_cleared_request(self):
        self.select(retry=True)
        pr, = self.collect()
        self.assertTrue(pr["acceptance_only"])
        self.assertEqual(pr["review"]["status"], "clean")
        with self.assertRaisesRegex(ValueError, "acceptance"):
            ledger.record(self.path, NAME, 10, BASE, HEAD, "publication", {"status": "verified"})

    def test_no_saved_retry_plan_requires_reconciliation(self):
        self.select(retry=True)
        previous = ledger.read(self.previous)
        previous["prs"][0]["scenarios"] = []
        ledger.save(self.previous, previous)
        pr, = self.collect()
        self.assertEqual(pr["review"]["status"], "blocked")
        self.assertIn("No saved unfinished scenarios", pr["coverage_gaps"][0])

    def test_retry_only_updates_unfinished_ids(self):
        self.select(retry=True)
        previous = ledger.read(self.previous)
        previous["prs"][0]["scenarios"] = [scenario("todo", "blocked"), scenario("done")]
        ledger.save(self.previous, previous)
        self.collect()
        for identifier in ("extra", "done"):
            with self.assertRaisesRegex(ValueError, "unfinished saved"):
                ledger.record(self.path, NAME, 10, BASE, HEAD, "scenario", scenario(identifier, "blocked"))
        ledger.record(self.path, NAME, 10, BASE, HEAD, "scenario", scenario("todo", "pass"))
        self.assertEqual(ledger.read(self.path)["prs"][0]["scenarios"][0]["status"], "pass")

    def test_verified_documentation_chain_and_history(self):
        self.select()
        self.collect()
        self.assertEqual(len(ledger.carry(self.path)["carried"]), 1)
        pr = ledger.resume(self.path, self.api)["prs"][0]
        self.assertEqual(pr["live"]["carried_from"]["head_sha"], HEAD)
        report = render_results.render(self.path, self.root / "report")
        self.assertEqual(report["pr_count"], 1)
        self.assertTrue(history.record(self.path)[0]["complete"])
        self.assertEqual(history.read_state(history.state_dir())["prs"][f"{NAME}#10"]["reviewedHead"], NEW_HEAD)

    def test_activity_change_cannot_mark_unread_discussion_reviewed(self):
        self.select()
        replies = iter([pull(head=NEW_HEAD), dict(pull(head=NEW_HEAD), updated_at="2026-12-17T14:23:42Z")])
        self.api.responses[ENDPOINT] = lambda: next(replies)
        pr, = self.collect()
        self.assertEqual(pr["review"]["status"], "blocked")
        self.assertIn("activity changed", pr["coverage_gaps"][0])

    def test_drift_during_collection(self):
        self.select()
        replies = iter([pull(head=NEW_HEAD), pull(head="d" * 40)])
        self.api.responses[ENDPOINT] = lambda: next(replies)
        pr, = self.collect()
        self.assertTrue(pr["reselection_required"])
        self.assertNotIn("review_basis", pr)
        self.assertEqual(pr["review"]["status"], "blocked")
        self.assertFalse(ledger.carry(self.path)["carried"])

    def test_drift_during_resume_invalidates_basis_and_retains_cleanup(self):
        self.select()
        self.collect()
        ledger.record(self.path, NAME, 10, BASE, NEW_HEAD, "live",
                      {"status": "blocked", "environment": "unreleased"})
        self.api.responses[ENDPOINT]["base"]["sha"] = "d" * 40
        pr = ledger.resume(self.path, self.api)["prs"][0]
        self.assertNotIn("review_basis", pr)
        self.assertEqual(pr["revision_history"][0]["review_basis"]["mode"], "carry")
        self.assertEqual(pr["pending_cleanup"][0]["head_sha"], NEW_HEAD)
        self.assertFalse(ledger.carry(self.path)["carried"])
        with self.assertRaisesRegex(ValueError, "reselect"):
            ledger.record(self.path, NAME, 10, "d" * 40, NEW_HEAD, "review", {"status": "clean"})

    def test_missing_target_pins(self):
        self.select().pop("head")
        self.assertTrue(self.collect()[0]["reselection_required"])
        self.assertFalse(ledger.carry(self.path)["carried"])

    def test_wrong_previous_reviewer(self):
        self.select()
        data = ledger.read(self.previous)
        data["login"] = "different"
        ledger.save(self.previous, data)
        self.collect()
        self.assertFalse(ledger.carry(self.path)["carried"])

    def test_only_proven_safe_paths(self):
        self.select()
        for change in ({"filename": "docs/tool.py"}, {"filename": "docs/guide.mdx"},
                       {"status": "renamed", "previous_filename": "src/tool.md"},
                       {"status": "renamed"}, {"patch": None}):
            with self.subTest(change=change):
                compare = comparison()
                compare["files"][0].update(change)
                self.api.responses[f"repos/{NAME}/compare/{HEAD}...{NEW_HEAD}"] = compare
                paths = history.changed_paths(self.api, NAME, HEAD, NEW_HEAD)
                self.assertFalse(history.documentation_only(paths, NAME))
        for change in ({"status": "diverged"}, {"merge_base_commit": {"sha": BASE}}, {"commits": []},
                       {"base_commit": {"sha": BASE}}, {"commits": [{"sha": HEAD}]},
                       {"total_commits": 2}, {"files": comparison()["files"] * 300}):
            with self.subTest(change=str(change)[:80]):
                self.api.responses[f"repos/{NAME}/compare/{HEAD}...{NEW_HEAD}"] = {**comparison(), **change}
                self.assertIsNone(history.changed_paths(self.api, NAME, HEAD, NEW_HEAD))
        self.assertFalse(history.documentation_only(["README.md"], "Elsewhere/JouleMV"))

    def test_missing_history_blocks_fabricated_retry(self):
        self.select(retry=True)
        (history.state_dir() / "state.json").unlink()
        self.assertTrue(self.collect()[0]["reselection_required"])
        self.assertFalse(self.snapshot["collection"]["complete"])

    def test_missing_prior_ledger_blocks_retry(self):
        self.select(retry=True)
        self.previous.unlink()
        self.assertTrue(self.collect()[0]["reselection_required"])

    def test_changed_base_blocks_retry(self):
        self.select(retry=True)
        self.api.responses[ENDPOINT]["base"]["sha"] = "d" * 40
        self.assertTrue(self.collect()[0]["reselection_required"])

    def test_changed_account_blocks_retry(self):
        self.select(retry=True)
        self.api.responses["user"] = {"login": "another"}
        self.assertTrue(self.collect()[0]["reselection_required"])

    def test_queue_cannot_enable_interactive_retry(self):
        self.select(retry=True)["previous_attempt"] = None
        self.assertTrue(self.collect()[0]["reselection_required"])

    def test_closed_and_draft_are_dispositions(self):
        self.select(retry=True)
        for key, value in (("state", "closed"), ("draft", True)):
            self.api.responses[ENDPOINT] = pull(requested=(), **{key: value})
            selection = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
            self.assertEqual(selection["skipped"][0]["reason"], "draft" if key == "draft" else "closed")

    def test_explicit_scope_and_incomplete_search_reach_zero_pr_report(self):
        self.select(retry=True)
        self.selection.update(searchComplete=False, warnings=["search failed"])
        snapshot, path = collect_reviews.collect(self.api, self.root / "collection", ["Other/Repo"], self.selection)
        self.assertFalse(snapshot["collection"]["complete"])
        self.assertFalse(ledger.initialize(path, self.path)["prs"])
        report = render_results.render(self.path, self.root / "report")
        markdown = Path(report["markdown"]).read_text()
        self.assertIn("search failed", markdown)
        self.assertIn(NAME + "#10", markdown)
        self.assertIn("outside explicit repository scope", markdown)

    def test_interrupted_completion_is_visible_after_request_clears(self):
        self.select(retry=True)
        previous = ledger.read(self.previous)
        previous["prs"][0]["live"] = {"status": "complete"}
        ledger.save(self.previous, previous)
        history.record(self.previous, incomplete=[NAME + "#10"])
        self.selection = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
        self.assertIn("completion unverified", self.selection["warnings"][0])
        pr, = self.collect()
        self.assertEqual(pr["review"]["status"], "blocked")
        self.assertTrue(any("completion unverified" in gap for gap in pr["coverage_gaps"]))

    def test_ordinary_decision_rechecks_discussion_on_resume(self):
        self.select()
        self.api.responses[ENDPOINT] = pull()
        self.selection = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
        self.collect()
        self.assertEqual(len(ledger.carry(self.path)["carried"]), 1)
        self.api.responses[ENDPOINT]["updated_at"] = "2026-12-12T12:00:00Z"
        pr = ledger.resume(self.path, self.api)["prs"][0]
        self.assertIn("discussion changed", pr["reselection_required"])
        self.assertEqual(pr["review"]["status"], "blocked")
        self.assertFalse(history.record(self.path)[0]["complete"])

    def test_explicit_exclusion_wins_over_conflicting_retry(self):
        self.select(retry=True)
        self.selection["skipped"] = [{"key": NAME + "#10", "reason": "excluded"}]
        self.assertEqual(self.collect(), [])
        self.assertFalse(self.snapshot["collection"]["complete"])

    def test_verified_request_changes_reused_without_new_publication(self):
        self.select(retry=True)
        previous = ledger.read(self.previous)
        source = previous["prs"][0]
        source["review"] = {"status": "issues", "findings": [{"title": "Regression"}]}
        source["publication"] = {"status": "verified", "review_url": source["url"] + "#pullrequestreview-10"}
        ledger.save(self.previous, previous)
        history.record(self.previous)
        self.selection = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
        pr, = self.collect()
        self.assertEqual(pr["publication"]["new_reviews"], 0)
        self.api.responses[ENDPOINT + "/reviews/10"] = {"state": "CHANGES_REQUESTED", "commit_id": HEAD, "id": 10}
        ledger.record(self.path, NAME, 10, BASE, HEAD, "live", {"status": "not_required", "reason": "Blocked by defect"})
        ledger.resume(self.path, self.api)
        self.assertTrue(history.record(self.path)[0]["complete"])
        self.api.hits, self.api.total_count = [hit()], 1
        self.api.responses[ENDPOINT] = pull()
        result = history.select(self.api, history.read_state(history.state_dir()), [], False, self.root)
        self.assertEqual(result["selected"][0]["basis"]["mode"], "discussion")
