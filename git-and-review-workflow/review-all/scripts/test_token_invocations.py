"""Offline interval accounting with synthetic cumulative Codex counters."""
import contextlib
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path

import token_usage as tokens


def at(minute):
    return f"2026-01-01T00:{minute:02}:00Z"


def count(minute, n):
    return {"timestamp": at(minute), "type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": {"input_tokens": n * 5, "cached_input_tokens": n * 2, "output_tokens": n * 3,
                              "reasoning_output_tokens": n, "total_tokens": n * 8}}}}


def message(minute, text):
    return {"timestamp": at(minute), "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"text": text}]}}


class InvocationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sessions = self.root / "sessions"
        self.day = self.sessions / "2026/01/01"
        self.day.mkdir(parents=True)
        for name in ("a", "b"):
            path = self.root / name
            path.mkdir()
            (path / "results.json").write_text(json.dumps({"collected_at": at(3 if name == 'a' else 8),
                "prs": [{"repository": "org/code", "number": i} for i in (1, 2, 3)]}))

    def session(self, name, *events, day=None, parent=None):
        source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "cli"
        meta = {"timestamp": at(0), "type": "session_meta", "payload": {"id": name, "source": source}}
        path = (day or self.day) / f"rollout-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in (meta,) + events))
        return path

    def cli(self, name, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            result = tokens.main(["--run-dir", str(self.root / name), "--sessions-root", str(self.sessions), *args])
        self.assertEqual(result, code, err.getvalue())
        return out.getvalue()

    def start(self, name, start):
        self.cli(name, "--start", at(start), "--coordinator", "root")

    def report(self, name, cutoff=None, *args):
        self.cli(name, *(["--close", "--cutoff", at(cutoff)] if cutoff else []), *args)
        return json.loads((self.root / name / "token-usage.json").read_text())

    def test_sequential_legacy_batches_and_followup(self):
        self.session("root", count(0, 0), message(1, "$review-all"), message(1, f"<tool> {self.root}/a/results.json"),
                     count(3, 10), message(5, "$review-all"), message(5, f"<tool> {self.root}/b/results.json"),
                     count(8, 21), message(9, "human follow-up"), count(10, 50))
        self.session("dispatcher", message(0, f"Look at {self.root}/a/results.json"), count(4, 100))
        self.assertEqual(self.report("a")["total"]["total_tokens"], 80)
        self.assertEqual(self.report("b")["total"]["total_tokens"], 88)

    def test_exact_ownership_older_child_reuse_and_interruption(self):
        root = self.session("root", count(1, 5), count(2, 8), count(2, 8), count(4, 10), count(5, 12),
                            message(6, "private human follow-up"), count(6, 100), count(7, 103))
        worker = self.session("worker", count(1, 50), count(3, 55), count(7, 65), day=self.sessions / "2025/12/01")
        worker.with_suffix(".jsonl.gz").write_bytes(gzip.compress(worker.read_bytes()))
        worker.unlink()
        self.session("old", count(2, 90), parent="root")
        self.session("unrelated", message(1, str(self.root / "a")), count(2, 200))
        self.start("a", 2)
        self.cli("a", "--child", "worker", "--pr", "org/code#2")
        report = self.report("a", 5)
        self.assertEqual(report["coverage"]["status"], "complete")
        self.assertEqual(report["total"], {"input_tokens": 50, "cached_input_tokens": 20, "uncached_input_tokens": 30,
                                           "output_tokens": 30, "total_tokens": 80, "reasoning_output_tokens": 10})
        self.assertEqual(report["prs"][1]["direct"]["total_tokens"], 40)
        self.assertEqual(sum(row["withSharedSplit"]["total_tokens"] for row in report["prs"]), 80)
        self.assertEqual(report["invocation"]["phaseSeconds"], {"preparation": 180})
        self.assertNotIn("private", (self.root / "a/token-invocations.json").read_text())
        with root.open("a") as stream:
            stream.write(json.dumps(count(9, 2000)) + "\n")
        self.assertEqual(self.report("a")["total"], report["total"])
        self.assertEqual(self.report("a", 5)["total"], report["total"])
        self.cli("a", "--start", at(4), code=2)
        self.start("a", 7)
        self.cli("a", "--child", "worker", "--pr", "org/code#1")
        resumed = self.report("a", 8, "--aggregate")
        self.assertEqual(resumed["total"]["total_tokens"], 104)
        self.assertEqual(resumed["aggregate"]["total"]["total_tokens"], 184)
        self.assertEqual(resumed["prs"][0]["direct"]["total_tokens"], 80)

    def test_overlapping_jobs_count_coordinator_once_across_reexports(self):
        self.session("root", count(1, 1), count(3, 4), count(4, 7), count(5, 10), count(6, 11))
        self.start("a", 2)
        self.start("b", 4)
        a, b = self.report("a", 6), self.report("b", 7)
        self.assertEqual(a["total"]["total_tokens"], 48)
        self.assertEqual(b["total"]["total_tokens"], 32)
        self.assertEqual(a["coverage"]["status"], "partial")
        self.assertEqual(a["total"], self.report("a")["total"])
        for key, value in count(1, 10)["payload"]["info"]["total_token_usage"].items():
            self.assertEqual(a["shared"][key] + b["shared"][key], value)

    def test_missing_and_reset_counters(self):
        self.session("root", count(1, 40), count(2, 42), count(3, 2), count(4, 3))
        self.start("a", 2)
        self.cli("a", "--child", "missing")
        report = self.report("a", 5)
        self.assertEqual(report["total"]["total_tokens"], 24)
        self.assertEqual(report["coverage"]["status"], "partial")
        self.assertEqual(len(report["coverage"]["issues"]), 2)
        self.start("b", 6)
        self.assertIsNone(self.report("b", 7)["total"]["total_tokens"])

    def test_missing_access_and_bad_ownership_do_not_claim_free_run(self):
        self.start("a", 2)
        self.cli("a", "--child", "root", code=2)
        self.cli("a", "--child", "unknown", "--pr", "other/code#1", code=2)
        report = self.report("a", 6)
        self.assertEqual(report["coverage"]["status"], "unavailable")
        self.assertIsNone(report["total"]["total_tokens"])
        self.assertIn("unavailable", self.cli("a", "--markdown"))

    def test_closed_export_survives_rotation_and_late_overlap(self):
        path = self.session("root", count(1, 1), count(3, 3), count(4, 5), count(5, 7))
        self.start("a", 2)
        a = self.report("a", 5)
        self.start("b", 4)
        b = self.report("b", 6)
        self.assertEqual(a["total"]["total_tokens"] + b["total"]["total_tokens"], 48)
        path.unlink()
        self.assertEqual(self.report("a")["total"], a["total"])

    def test_repeated_event_archives_and_phase_timing(self):
        from unittest import mock
        path = self.session("root", count(1, 1), count(2, 2), count(4, 3))
        path.with_suffix(".jsonl.gz").write_bytes(gzip.compress(path.read_bytes()))
        self.start("a", 2)
        with mock.patch.object(tokens.inv, "now", return_value=at(3)):
            self.cli("a", "--phase", "review")
        report = self.report("a", 5)
        self.assertEqual(report["total"]["total_tokens"], 16)
        self.assertEqual(report["invocation"]["phaseSeconds"], {"preparation": 60, "review": 120})
        for pr in report["prs"]:
            usage = pr["withSharedSplit"]
            self.assertEqual(usage["input_tokens"] + usage["output_tokens"], usage["total_tokens"])
            self.assertLessEqual(usage["reasoning_output_tokens"], usage["output_tokens"])

    def test_missing_baseline_or_partial_counter_does_not_charge_lifetime(self):
        incomplete = count(4, 52)
        del incomplete["payload"]["info"]["total_token_usage"]["output_tokens"]
        self.session("root", count(2, 50), count(3, 51), incomplete)
        self.start("a", 2)
        report = self.report("a", 5)
        self.assertEqual(report["coverage"]["status"], "partial")
        self.assertEqual(report["total"]["total_tokens"], 8)

    def test_no_ledger_no_marker_or_directory(self):
        self.cli("future", "--start", at(1), code=2)
        self.assertFalse((self.root / "future").exists())

    def test_registered_id_from_metadata_and_account_wide_weekly_limit(self):
        first, last = count(2, 5), count(3, 10)
        for row, used in ((first, 25), (last, 29)):
            row["payload"]["rate_limits"] = {"primary": {"used_percent": 10, "window_minutes": 300},
                                             "secondary": {"used_percent": used, "window_minutes": 10080}}
        self.session("root", count(1, 1), first, last).rename(self.day / "rollout-older-format.jsonl")
        self.start("a", 2)
        report = self.report("a", 4)
        self.assertEqual(report["weeklyLimitPercent"]["delta"], 4)
        self.assertIn("account-wide", report["weeklyLimitPercent"]["note"])
        self.assertEqual(report["coverage"]["measuredSessions"], 1)

    def test_zstd_if_installed(self):
        import shutil
        import subprocess
        if not shutil.which("zstd"):
            self.skipTest("zstd unavailable")
        path = self.session("root", count(1, 1), count(2, 2))
        subprocess.run(["zstd", "-q", str(path)], check=True)
        path.unlink()
        self.start("a", 2)
        self.assertEqual(self.report("a", 4)["total"]["total_tokens"], 8)


if __name__ == "__main__":
    unittest.main()
