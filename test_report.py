import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from report import report


def attempt(status, resolved=None, cost=1, missing=0):
    return dict(status=status, resolved=resolved, cost=cost, missing_usage=missing,
                requests=2, seconds=3.5, input=10, output=5, cache_read=4, cache_write=1,
                log="PRIVATE")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory(dir="."))) / "public"
        self.enterContext(patch("report.shutil.which", return_value=None))
        self.slots = [{"arm": arm, "pass": 1, "task": task, "extra": "PRIVATE"}
                      for arm in ("base", "pocket", "roam") for task in ("a", "b")]
        self.protocol = dict(run_id="test", model="A&B", labels={"base": "Base <Pi>",
                             "pocket": "Pi Pocket", "roam": "Pi Roam"}, slots=self.slots, key="PRIVATE")

    def row(self, index, *attempts):
        return dict(self.slots[index], attempts=attempts)

    def test_all_slots_and_all_costs(self):
        rows = [self.row(4, attempt("infra"), attempt("error")),
                self.row(2, attempt("graded", False)),
                self.row(3, attempt("human_block")),
                self.row(1, attempt("budget")),
                self.row(0, attempt("infra", cost=.25, missing=1), attempt("graded", True))]
        summary = report(self.protocol, rows, self.out)
        self.assertEqual(summary, json.loads((self.out / "summary.json").read_text()))
        first, last = (summary["overall"][stage] for stage in ("original", "final"))
        self.assertEqual((first["cost"], first["accuracy"], first["statuses"]["infra"]), (4.25, 0, 2))
        self.assertEqual(last["statuses"], {"graded": 2, "infra": 0, "budget": 1,
                                          "human-block": 1, "error": 1, "not_run": 1})
        self.assertEqual(last["accuracy"], 1/6)
        self.assertEqual(summary["arms"]["base"]["final"]["accuracy"], .5)
        self.assertTrue(last["usage_lower_bound"])
        self.assertEqual([last[k] for k in ("cost", "seconds", "attempts", "requests", "missing_usage",
                                            "input", "output", "cache_read", "cache_write")],
                         [6.25, 24.5, 7, 14, 1, 70, 35, 28, 7])
        trials = json.loads((self.out / "trials.json").read_text())
        self.assertEqual(len(trials), 6)
        self.assertEqual([a["status"] for a in trials[0]["attempts"]], ["infra", "graded"])
        self.assertEqual(trials[-1]["attempts"], [])
        chart = ElementTree.parse(self.out / "chart.svg")
        self.assertIn("Base <Pi>", list(chart.getroot().itertext()))
        for file in self.out.iterdir():
            self.assertNotIn("PRIVATE", file.read_text())

    def test_invalid_rows(self):
        row = self.row(0, attempt("graded", True))
        for rows in ([row, row], [dict(row, task="other")], [self.row(0)],
                     [self.row(0, attempt("graded", False), attempt("graded", True))],
                     [self.row(0, attempt("graded", cost=float("nan")))]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                report(self.protocol, rows, self.out)
        self.slots.append(self.slots[0])
        with self.assertRaises(ValueError):
            report(self.protocol, [], self.out)

    def test_empty_run(self):
        self.slots.clear()
        summary = report(self.protocol, [], self.out)
        self.assertIsNone(summary["overall"]["original"]["accuracy"])
        self.assertFalse((self.out / "chart.png").exists())
