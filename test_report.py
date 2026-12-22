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

    def test_incomplete_until_all_slots_graded(self):
        rows = [self.row(i, attempt('graded', i%2==0)) for i in range(6)]
        for sample, completed, ungraded, finished in ((rows[:2],2,0,False),
                (rows[:5]+[self.row(5,attempt('budget'))],6,1,False), (rows,6,0,True)):
            with self.subTest(completed=completed,ungraded=ungraded):
                final = report(self.protocol,sample,self.out)['overall']['final']
                self.assertEqual((final['completed'], final['ungraded'], final['fully_graded']),
                                 (completed, ungraded, finished))
                for chart in ('chart.svg','cost.svg'):
                    text=(self.out/chart).read_text()
                    self.assertEqual('INCOMPLETE' in text,not finished)
                    self.assertIn(f'{completed}/6 slots completed',text)
                    self.assertIn(f'{ungraded} ungraded',text)

    def test_empty_run(self):
        self.slots.clear()
        summary = report(self.protocol, [], self.out)
        self.assertIsNone(summary["overall"]["original"]["accuracy"])
        self.assertFalse((self.out / "chart.png").exists())
