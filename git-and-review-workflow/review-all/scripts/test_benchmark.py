import json
from pathlib import Path
import tempfile
import unittest

import benchmark


class BenchmarkTests(unittest.TestCase):
    def test_blind_pairs_and_adjudication(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "cases"
            benchmark.prepare(directory)
            key = json.loads((directory / "key.json").read_text())
            self.assertEqual(len(key), 8)
            self.assertEqual(sum(map(len, key.values())), 4)
            rows = []
            for case, answers in key.items():
                packet = json.loads((directory / "inputs" / f"{case}.json").read_text())
                self.assertEqual(set(packet), {"project", "contract", "before", "after"})
                for version in ("baseline", "candidate"):
                    found = list(answers) * 2
                    if version == "candidate" and "invoice" in answers:
                        found = ["invented"]
                    rows.append(dict(version=version, case=case, trial=1, findings=found))
            report = benchmark.score(key, rows)
            self.assertEqual(report["baseline"]["precision"], 1)
            self.assertEqual(report["candidate"]["recall"], 0.75)
            self.assertEqual(report["candidate"]["precision"], 0.75)
            self.assertEqual(report["lost_catches"][0][-1], "invoice")
            self.assertEqual(report["candidate"]["measurements"], {})
            for invalid in (rows[:-1], rows + rows[:1]):
                with self.assertRaises(ValueError):
                    benchmark.score(key, invalid)
