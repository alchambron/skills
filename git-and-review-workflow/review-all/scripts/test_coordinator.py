"""Cross-stage tests with private history, local git objects and fake GitHub reads."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import coordinator
import history
import ledger
import render_results
from test_collect_reviews import FakeGitHub, metadata
from test_render_results import ledger as fixture

REPO = "Example/Application"


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, REVIEW_STATE_DIR=str(self.root / "state"))
        env.start()
        self.addCleanup(env.stop)
        deps = patch.object(coordinator, "require_dependencies", return_value=True)
        deps.start()
        self.addCleanup(deps.stop)
        self.source = self.root / "old/results.json"
        self.source.parent.mkdir()
        self.data = fixture()
        self.pr = self.data["prs"][0]
        self.pr.update(pr_state="open", github_updated_at="2026-10-14T11:59:00Z")
        self.api = FakeGitHub()
        self.current = metadata(REPO, 7, requested_reviewers=[{"login": "reviewer"}],
                                updated_at=self.pr["github_updated_at"])
        self.api.responses[f"repos/{REPO}/pulls/7"] = self.current
        self.target = self.root / "new"
        self.save_prior()

    def save_prior(self):
        ledger.save(self.source, self.data)
        render_results.render(self.source, self.source.parent / "report")
        history.record(self.source)
        entry = history.read_state(history.state_dir())["prs"][REPO + "#7"]
        kind, basis = history.classify(entry, self.pr["head_sha"], False)
        self.selection = {"login": "reviewer", "searchComplete": True, "selected": [
            {"kind": kind, "basis": basis, "repository": REPO, "number": 7,
             "base": self.pr["base_sha"], "head": self.pr["head_sha"]}]}

    def test_single_pr_decision_from_batch_preserves_relative_evidence(self):
        self.data["prs"].append(dict(self.pr, repository="Other/Project",
                                    url="https://github.com/Other/Project/pull/7"))
        (self.source.parent / "item.csv").write_text("name\nexample")
        self.pr["scenarios"][0]["exports"] = [{"file_name": "item.csv", "path": "item.csv",
                                               "verification": "Read header and value"}]
        self.save_prior()
        original = self.source.read_bytes()
        result = coordinator.decision(self.selection, self.target, self.api)
        self.assertEqual(result["incomplete"], [])
        self.assertEqual(original, self.source.read_bytes())
        report = self.target / "report"
        (shown,) = ledger.read(report / "results.json")["prs"]
        self.assertEqual(shown["review_request"]["status"], "requested")
        self.assertEqual(shown["live"]["reused_from"]["run"], str(self.source.parent))
        self.assertEqual((report / shown["scenarios"][0]["exports"][0]["path"]).read_text(), "name\nexample")
        self.assertIn("Prior review evidence reused", (report / "summary.md").read_text())
        self.assertFalse(any(endpoint.endswith("/files") for endpoint, _ in self.api.calls))

    def test_fallback_leaves_output_free(self):
        for change in ({"draft": True}, {"state": "closed"}, {"requested_reviewers": []},
                       {"updated_at": "2026-11-01T00:00:00Z"}, {"head": {"sha": "c" * 40}}):
            with self.subTest(change=change), patch.dict(self.current, change):
                self.assertIsNone(coordinator.decision(self.selection, self.target, self.api))
                self.assertFalse(self.target.exists())
        self.pr["scenarios"][0]["screenshots"] = ["lost.png"]
        self.save_prior()
        self.assertIsNone(coordinator.decision(self.selection, self.target, self.api))
        self.assertFalse(self.target.exists())

    def test_cleanup_or_partial_scenario_prevents_reuse(self):
        for changed in ({"pending_cleanup": [{"head_sha": "a" * 40}]},
                        {"live": {**self.pr["live"], "cleanup": {}}},
                        {"scenarios": [dict(self.pr["scenarios"][0], status="partial")]}):
            with self.subTest(changed=changed), patch.dict(self.pr, changed):
                ledger.save(self.source, self.data)
                self.assertIsNone(coordinator.decision(self.selection, self.target, self.api))

    def test_scenario_evidence_gap_prevents_recording_completion(self):
        self.pr["scenarios"][0]["screenshots"] = ["missing.png"]
        ledger.save(self.source, self.data)
        result = coordinator.finalize(self.source, self.api)
        self.assertEqual(result["incomplete"], [REPO + "#7"])
        self.assertFalse(history.read_state(history.state_dir())["prs"][REPO + "#7"]["complete"])

    def test_escalation_keeps_reason(self):
        self.pr.update(review={"status": "issues", "findings": [{"title": "Clock mismatch"}]},
                       publication={"status": "not_requested", "reason": "Needs human decision"},
                       live={"status": "not_required", "reason": "Escalated"}, scenarios=[])
        self.save_prior()
        coordinator.decision(self.selection, self.target, self.api)
        self.assertIn("Needs human decision", (self.target / "report/summary.md").read_text())

    def test_runtime_requires_plan_or_focused_reproduction(self):
        def gate(reason=None):
            ledger.save(self.source, self.data)
            return coordinator.runtime_gate(self.source, REPO, 7, self.api, reason)
        self.pr["live"] = {"status": "pending"}
        self.pr["review"]["status"] = "pending"
        with self.assertRaises(ValueError):
            gate()
        self.assertEqual(gate("Confirm OR callback")["purpose"], "Confirm OR callback")
        self.pr["review"]["status"] = "issues"
        with self.assertRaises(ValueError):
            gate()
        self.pr["review"]["status"] = "clean"
        with self.assertRaises(ValueError):
            gate()
        self.pr["scenarios"][0]["status"] = "blocked"
        self.assertEqual(gate()["purpose"], "acceptance")
        self.current["base"]["sha"] = "e" * 40
        with self.assertRaises(ValueError):
            gate()

    def test_prepare_indexes_missing_patch_from_local_objects(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=Test",
                                            "-c", "user.email=test@example.org", *args]).decode().strip()
        git("init", "-q")
        git("commit", "-qm", "base", "--allow-empty")
        self.pr["base_sha"] = git("rev-parse", "HEAD")
        (self.root / "new.txt").write_text("content")
        git("add", "new.txt")
        git("commit", "-qm", "head")
        self.pr["head_sha"] = git("rev-parse", "HEAD")
        self.pr["coverage"] = {"missing_patches": ["new.txt"]}
        ledger.save(self.source, self.data)
        ledger.save(self.source.parent / "snapshot.json", self.data)
        result = coordinator.prepare(self.source, REPO, 7, self.root, ["AGENTS.md"], ["PR body"])
        index = json.loads(Path(result["index"]).read_text())
        self.assertEqual(index["files"], index["missing_patches"])
        self.assertEqual(index["commits"], [self.pr["head_sha"]])
        self.assertIn("+content", Path(index["diff"]).read_text())

    def test_resume_does_not_backdate_review_to_a_later_comment(self):
        self.current["updated_at"] = "2026-10-14T12:20:00Z"
        ledger.resume(self.source, api=self.api)
        self.assertIsNone(coordinator.decision(self.selection, self.target, self.api))

    def test_conflicting_exclusion_precedes_live_lookup(self):
        self.selection["skipped"] = [{"key": REPO + "#7", "reason": "excluded"}]
        self.assertIsNone(coordinator.decision(self.selection, self.target, self.api))
        self.assertFalse(self.api.calls)

    def test_incomplete_inventory_cannot_be_an_empty_success(self):
        self.data["prs"] = []
        self.data["collection"] = {"complete": False, "warnings": ["selection interrupted"]}
        ledger.save(self.source, self.data)
        self.assertIn("selection", coordinator.finalize(self.source, self.api)["incomplete"])

    def test_pending_cleanup_prevents_second_runtime(self):
        self.pr["live"].update(status="blocked", cleanup={})
        self.pr["scenarios"][0]["status"] = "blocked"
        ledger.save(self.source, self.data)
        with self.assertRaisesRegex(ValueError, "cleanup"):
            coordinator.runtime_gate(self.source, REPO, 7, self.api)
