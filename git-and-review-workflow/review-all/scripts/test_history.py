#!/usr/bin/env python3
"""Offline tests for cross-run review history: selection of PRs that still need work, and recording."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import collect_reviews as collector
import history
from test_collect_reviews import FakeGitHub, hit, metadata

HEAD, BASE, NEW_HEAD = "b" * 40, "a" * 40, "c" * 40


def pull(number=10, repository="EnerZam/JouleMV", head=HEAD, requested=("reviewer",), **overrides):
    value = metadata(repository, number, **overrides)
    value["number"] = number
    value["head"]["sha"] = head
    value["requested_reviewers"] = [{"login": login} for login in requested]
    value["created_at"] = value["updated_at"] = f"2026-11-0{number % 9 + 1}T00:00:00Z"
    return value


def results_pr(number=10, review="clean", publication="not_required", live="complete", fresh=True, head=HEAD):
    return {"repository": "EnerZam/JouleMV", "number": number, "url": f"https://github.com/EnerZam/JouleMV/pull/{number}",
            "title": "Feature", "base_sha": BASE, "head_sha": head,
            "current_base_sha": BASE if fresh else None, "current_head_sha": head if fresh else None,
            "review": {"status": review}, "publication": {"status": publication}, "live": {"status": live},
            "scenarios": []}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        patcher = patch.dict(os.environ, {"REVIEW_STATE_DIR": str(self.root / "state")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def state(self, prs):
        history.save_json(history.state_dir() / "state.json", {"version": 1, "prs": prs})

    def select(self, api, force=False):
        scratch = self.root / "scratch"
        scratch.mkdir(exist_ok=True)
        with history.locked() as directory:
            state = history.read_state(directory)
        return history.select(api, state, [], force, scratch)

    def api(self, pulls):
        api = FakeGitHub([hit(number=value["number"]) for value in pulls])
        for value in pulls:
            api.responses[f"repos/EnerZam/JouleMV/pulls/{value['number']}"] = value
        return api

    def test_complete_pr_still_requested_is_included_without_repeating_analysis(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": True,
                                           "outcome": "clean", "runDir": "/runs/earlier"}})
        result = self.select(self.api([pull(10), pull(11)]))
        self.assertEqual([c["key"] for c in result["selected"]], ["EnerZam/JouleMV#10", "EnerZam/JouleMV#11"])
        self.assertEqual(result["selected"][0]["basis"], {"mode": "decision", "fromHead": HEAD,
                                                          "fromBase": BASE, "previousRun": "/runs/earlier"})
        self.assertEqual(result["skipped"], [])

    def test_same_head_with_changed_or_missing_base_requires_full_review(self):
        for base in (NEW_HEAD, None):
            with self.subTest(base=base):
                self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": base,
                                                   "complete": True, "outcome": "clean"}})
                item = self.select(self.api([pull(10)]))["selected"][0]
                self.assertEqual((item["kind"], item["basis"]["mode"]), ("moved", "full"))

    def test_completed_pr_leaves_decision_queue_when_request_clears(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE,
                                           "complete": True, "outcome": "clean"}})
        result = self.select(self.api([pull(10, requested=())]))
        self.assertEqual(result["selected"], [])
        self.assertEqual(result["skipped"][0]["reason"], "request_no_longer_current")

    def test_moved_head_is_incremental_and_listed_first(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": True,
                                           "outcome": "clean"}})
        api = self.api([pull(11), pull(10, head=NEW_HEAD)])
        api.responses[f"repos/EnerZam/JouleMV/compare/{HEAD}...{NEW_HEAD}"] = {
            "status": "ahead", "files": [{"filename": "src/main/App.java"}]}
        result = self.select(api)
        self.assertEqual([c["kind"] for c in result["selected"]], ["moved", "new"])
        self.assertEqual(result["selected"][0]["basis"], {"mode": "incremental", "fromHead": HEAD, "fromBase": BASE,
                                                          "previousOutcome": "clean", "previousRun": None})

    def moved(self, compare, complete=True):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": complete,
                                           "outcome": "issues", "publication": "reused", "runDir": "/runs/earlier"}})
        api = self.api([pull(10, head=NEW_HEAD)])
        if compare is not None:
            api.responses[f"repos/EnerZam/JouleMV/compare/{HEAD}...{NEW_HEAD}"] = compare
        return self.select(api)

    def test_documentation_only_delta_carries_the_earlier_outcome(self):
        result = self.moved({"status": "ahead", "behind_by": 0, "ahead_by": 1, "total_commits": 1,
                             "base_commit": {"sha": HEAD}, "merge_base_commit": {"sha": HEAD},
                             "commits": [{"sha": NEW_HEAD}],
                             "files": [{"status": "modified", "filename": "README.md", "patch": "change"}]})
        basis = result["selected"][0]["basis"]
        self.assertEqual((basis["mode"], basis["fromHead"], basis["previousRun"]), ("carry", HEAD, "/runs/earlier"))
        self.assertEqual(basis["changedFiles"], ["README.md"])

    def test_code_rebase_failed_compare_or_unfinished_history_stay_incremental(self):
        cases = [({"status": "ahead", "files": [{"filename": "docs/a.md"}, {"filename": "src/app.ts"}]}, True),
                 ({"status": "ahead", "files": [{"filename": "src/help/guide.md"}]}, True),
                 ({"status": "ahead", "files": [{"filename": "notes.md", "previous_filename": "app.py"}]}, True),
                 ({"status": "diverged", "files": [{"filename": "docs/a.md"}]}, True),
                 ({"status": "ahead", "files": [{"filename": f"docs/{i}.md"} for i in range(300)]}, True),
                 ({"status": "ahead", "files": [{"filename": "docs/a.md"}]}, False)]
        for compare, complete in cases:
            with self.subTest(compare=str(compare)[:80], complete=complete):
                self.assertEqual(self.moved(compare, complete)["selected"][0]["basis"]["mode"], "incremental")
        result = self.moved(collector.CollectionError("compare unavailable"))
        self.assertEqual(result["selected"][0]["basis"]["mode"], "incremental")
        self.assertTrue(any("compare" in warning for warning in result["warnings"]))

    def test_rerequest_only_after_a_submitted_request_changes(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": True, "outcome": "issues",
                                           "publication": "verified"},
                    "EnerZam/JouleMV#11": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": True, "outcome": "issues",
                                           "publication": "reused"}})
        result = self.select(self.api([pull(10), pull(11)]))
        self.assertEqual([(c["key"], c["kind"]) for c in result["selected"]],
                         [("EnerZam/JouleMV#10", "rerequested"), ("EnerZam/JouleMV#11", "awaiting_decision")])

    def test_incomplete_attempt_is_retried(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": False, "outcome": "clean"}})
        self.assertEqual(self.select(self.api([pull(10)]))["selected"][0]["kind"], "retry")

    def test_unfinished_live_test_resumes_after_request_cleared(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": False, "outcome": "issues",
                                           "liveStatus": "pending"},
                    "EnerZam/JouleMV#12": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": False, "outcome": "issues",
                                           "liveStatus": "blocked"}})
        api = self.api([])
        api.responses["repos/EnerZam/JouleMV/pulls/10"] = pull(10, requested=())
        api.responses["repos/EnerZam/JouleMV/pulls/12"] = pull(12, requested=())
        result = self.select(api)
        self.assertEqual([(c["key"], c["basis"]["stage"]) for c in result["selected"]],
                         [("EnerZam/JouleMV#10", "live"), ("EnerZam/JouleMV#12", "live")])

    def test_unfinished_history_obeys_explicit_repository_scope(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "complete": False, "liveStatus": "blocked"}})
        api = self.api([])
        with history.locked() as directory:
            state = history.read_state(directory)
        result = history.select(api, state, ["Other/Repository"], False, self.root / "scoped")
        self.assertEqual(result["selected"], [])
        self.assertFalse(any(endpoint == "repos/EnerZam/JouleMV/pulls/10" for endpoint, _ in api.calls))

    def test_cleared_request_with_unfinished_work_revalidates_a_changed_base(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": NEW_HEAD,
                                           "complete": False, "liveStatus": "blocked"}})
        api = self.api([])
        api.responses["repos/EnerZam/JouleMV/pulls/10"] = pull(10, requested=())
        self.assertEqual(self.select(api)["selected"][0]["basis"]["mode"], "full")

    def test_changed_base_also_invalidates_discussion_and_documentation_carry(self):
        for head in (HEAD, NEW_HEAD):
            with self.subTest(head=head):
                self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": NEW_HEAD,
                                                   "complete": True, "outcome": "issues", "publication": "verified"}})
                item = self.select(self.api([pull(10, head=head)]))["selected"][0]
                self.assertEqual(item["basis"]["mode"], "full")

    def test_drafts_and_stale_requests_are_skipped(self):
        result = self.select(self.api([pull(10, draft=True), pull(11, requested=())]))
        self.assertEqual(result["selected"], [])
        self.assertEqual({s["reason"] for s in result["skipped"]}, {"draft", "request_no_longer_current"})

    def test_all_flag_ignores_history(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "complete": True, "outcome": "clean"}})
        result = self.select(self.api([pull(10)]), force=True)
        self.assertEqual(result["selected"][0]["basis"], {"mode": "full"})

    def test_select_cli_keeps_completed_request_visible(self):
        self.state({"EnerZam/JouleMV#10": {"reviewedHead": HEAD, "reviewedBase": BASE, "complete": True, "outcome": "clean"}})
        with patch.object(history, "GitHub", return_value=self.api([pull(10)])), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(history.main(["select"]), 0)
        printed = json.loads(out.getvalue())
        self.assertEqual((printed["selected"], printed["skipped"]), (["EnerZam/JouleMV#10 awaiting_decision"], {}))

    def test_select_cli_reports_nothing_when_no_request_remains(self):
        with patch.object(history, "GitHub", return_value=self.api([])), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(history.main(["select"]), history.NOTHING_NEW)

    def write_results(self, prs):
        run = self.root / "run"
        run.mkdir(exist_ok=True)
        path = run / "results.json"
        path.write_text(json.dumps({"version": 1, "login": "reviewer", "collected_at": "x", "prs": prs}))
        return path

    def test_record_marks_complete_fresh_outcomes(self):
        changes = history.record(self.write_results([results_pr(10), results_pr(11, review="issues", publication="verified")]))
        state = history.read_state(history.state_dir())["prs"]
        self.assertTrue(all(c["complete"] for c in changes))
        self.assertEqual(state["EnerZam/JouleMV#10"]["reviewedHead"], HEAD)
        self.assertEqual(state["EnerZam/JouleMV#11"]["outcome"], "issues")

    def test_record_blocked_live_keeps_review_but_stays_incomplete(self):
        history.record(self.write_results([results_pr(10, live="blocked")]))
        entry = history.read_state(history.state_dir())["prs"]["EnerZam/JouleMV#10"]
        self.assertEqual((entry["reviewedHead"], entry["complete"], entry["liveStatus"]), (HEAD, False, "blocked"))

    def test_record_unfinished_or_stale_review_is_not_reviewed(self):
        history.record(self.write_results([results_pr(10, review="pending", publication="pending", live="pending"),
                                           results_pr(11, fresh=False)]))
        state = history.read_state(history.state_dir())["prs"]
        self.assertNotIn("reviewedHead", state["EnerZam/JouleMV#10"])
        self.assertNotIn("reviewedHead", state["EnerZam/JouleMV#11"])


class SelectionCollectionTests(unittest.TestCase):
    def test_collector_uses_selection_without_search_and_keeps_basis(self):
        with tempfile.TemporaryDirectory() as temporary:
            api = FakeGitHub([])
            api.responses["repos/EnerZam/JouleMV/pulls/10"] = pull()
            selection = {"login": "reviewer", "host": api.host, "searchComplete": True,
                         "selected": [{"base": BASE, "head": HEAD, "key": "EnerZam/JouleMV#10", "repository": "EnerZam/JouleMV", "number": 10,
                                       "url": "https://github.com/EnerZam/JouleMV/pull/10", "kind": "moved",
                                       "basis": {"mode": "incremental", "fromHead": HEAD}}]}
            snapshot, _ = collector.collect(api, Path(temporary) / "run", selection=selection)
            self.assertFalse(any(endpoint == "search/issues" for endpoint, _ in api.calls))
            self.assertEqual(snapshot["prs"][0]["review_basis"], {"mode": "incremental", "fromHead": HEAD, "kind": "moved"})
            self.assertTrue(snapshot["collection"]["complete"])


if __name__ == "__main__":
    unittest.main()
