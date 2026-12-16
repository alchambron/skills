"""Offline regression cases. Each test creates its own disposable Git repository."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import plan


class TestPlan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.home = Path(tmp.name) / "home"
        self.home.mkdir()
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.history = self.home / ".codex/review-state/pre-review/EnerZam/JouleMV/history.csv"
        self.git("init", "-q")
        self.git("config", "core.hooksPath", "/dev/null")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write("base", "original")
        self.commit()
        self.git("tag", "baseline")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo)

    def commit(self):
        self.git("add", ".")
        self.git("-c", "commit.gpgsign=false", "commit", "-qm", "fixture")

    def write(self, name, content="fixture"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def run_plan(self, *args, base="baseline", fail=False):
        result = subprocess.run([sys.executable, plan.__file__, "--base", base, *args],
                                cwd=self.repo, capture_output=True)
        if fail:
            self.assertNotEqual(result.returncode, 0)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_scope_and_freshness(self):
        self.assertEqual(self.run_plan()["level"], "empty")
        self.write("src/main/energy.py")
        self.git("add", ".")
        self.write("test with space.py", "sensitive fixture content")
        index = self.repo / ".git/index"
        before = index.read_bytes()
        first = self.run_plan()
        self.assertEqual(index.read_bytes(), before)
        self.assertNotIn("sensitive fixture content", str(first))
        self.assertEqual(first["untracked"], ["test with space.py"])
        self.assertEqual(first["tracked"], ["src/main/energy.py"])
        self.assertEqual(first["level"], "deep")
        self.assertEqual(first["examples"], {})
        self.assertEqual(first, self.run_plan())
        self.write("test with space.py", "different")
        second = self.run_plan()
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.write("src/main/energy.py", "new")
        self.assertNotEqual(second["fingerprint"], self.run_plan()["fingerprint"])
        self.assertEqual(self.run_plan("--head", "HEAD")["level"], "empty")

    def test_index_only(self):
        self.write("base", "staged")
        self.git("add", "base")
        self.write("base", "original")
        data = self.run_plan()
        self.assertEqual(data["staged_vs_head"], ["base"])
        self.assertNotEqual(data["level"], "empty")

    def test_stack_parent(self):
        self.write("parent")
        self.commit()
        self.git("tag", "parent-tip")
        self.write("src/main/sql/update-tenant.sql")
        self.commit()
        self.write("unrelated")
        result = self.run_plan("--head", "HEAD", base="parent-tip")
        self.assertEqual(result["tracked"], ["src/main/sql/update-tenant.sql"])
        self.assertEqual(result["untracked"], [])
        self.assertIn("migration", result["topics"])
        self.assertNotIn("time", result["topics"])
        self.assertNotEqual(result["fingerprint"], self.run_plan("--head", "HEAD")["fingerprint"])

    def test_moving_target(self):
        self.write("target-only")
        self.commit()
        self.git("tag", "new-target")
        self.git("checkout", "-qb", "feature", "baseline")
        self.write("feature-only")
        self.commit()
        first = self.run_plan()
        second = self.run_plan(base="new-target")
        self.assertEqual(first["merge_base"], second["merge_base"])
        self.assertEqual(first["tracked"], second["tracked"])
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])

    def test_scope_guards(self):
        self.run_plan(base="missing", fail=True)
        self.git("remote", "add", "origin", "git@github.com:EnerZam/JouleMV.git")
        self.run_plan()
        self.git("remote", "set-url", "origin", "https://github.com/EnerZam/Other.git")
        self.run_plan(fail=True)

    def test_scenario_routing(self):
        copy = plan.plan(["frontend/src/locales/fr.json"], [])
        self.assertEqual(copy["topics"], ["core", "locale"])
        self.assertEqual(len(copy["roles"]), 2)
        path = "frontend/src/screens/Reports/ExportTable.tsx"
        report = plan.plan([path], ["parser"])
        self.assertEqual(report["examples"], {})
        self.assertTrue({"locale", "state", "ui", "parser"} <= set(report["topics"]))
        self.assertEqual(len(report["roles"]), 5)

    def test_optional_history(self):
        self.history.parent.mkdir(parents=True)
        self.history.write_text(
            "topic,pr,comment,file,subject\n"
            "retired,10,11,energy.py,Retired topic\n"
            "tests,12,13,other.py,Zero fixture masks a wrong total\n"
            "calculation,14,15,energy.py,Unit mismatch\n"
            "core,16,invalid,energy.py,Invalid row\n"
        )
        self.write("energy.py")
        hits = self.run_plan()["examples"]
        self.assertEqual(set(hits), {"tests", "calculation"})
        self.assertTrue(hits["tests"]["source"].endswith("/12#discussion_r13"))
        local = self.home / ".codex/skills/pre-review/references/history.csv"
        local.parent.mkdir(parents=True)
        self.history.rename(local)
        self.assertEqual(self.run_plan()["examples"], hits)

    def test_catalog(self):
        guide = (plan.REFS / "checks.md").read_text()
        self.assertEqual(set(re.findall(r"^## (\w+)", guide, re.M)), {"core", "tests", *plan.TOPICS})


if __name__ == "__main__":
    unittest.main()
