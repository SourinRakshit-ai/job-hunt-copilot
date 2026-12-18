"""Skills calibration: the 10th percentile rule and the tracker-to-posting rules."""

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import calibrate_skills  # noqa: E402

HEADER = "date,company,sector,role,role_type,channel,status,contact_person,fit_rating,notes,cv_file,cover_letter_file,source,deadline\n"


class CalibrateTests(unittest.TestCase):
    def test_calibrate_10th_percentile(self):
        scores = [0.9, 0.8, 0.7, 0.6, 0.5, 0.45, 0.4, 0.35, 0.3, 0.2]
        self.assertEqual(calibrate_skills.calibrate(scores), 0.2)  # ceil(0.1 * 10) = rank 1
        # 21 scores: rank ceil(2.1) = 3 is the third lowest
        many = [i / 100 for i in range(10, 31)]
        self.assertEqual(calibrate_skills.calibrate(many), 0.12)

    def test_calibrate_rounds_down_to_two_decimals(self):
        self.assertEqual(calibrate_skills.calibrate([0.2999999, 0.9]), 0.29)
        self.assertEqual(calibrate_skills.calibrate([0.29, 0.9]), 0.29)  # no float drift to 0.28
        self.assertEqual(calibrate_skills.calibrate([0.0]), 0.0)

    def test_calibrate_single_and_unsorted(self):
        self.assertEqual(calibrate_skills.calibrate([0.5]), 0.5)
        self.assertEqual(calibrate_skills.calibrate([0.9, 0.1, 0.5]), 0.1)

    def test_calibrate_empty_raises(self):
        with self.assertRaises(ValueError):
            calibrate_skills.calibrate([])


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        text = (ROOT / "search.example.yml").read_text(encoding="utf-8")
        text = text.replace("skills_core: []", "skills_core: [SQL, DAX, Power BI]")
        text = text.replace("skills_secondary: []", "skills_secondary: [Tableau]")
        (self.root / "search.yml").write_text(text, encoding="utf-8")
        self.rows = []

    def row(self, company, role, status="applied", fit="70", posting="SQL and DAX and Power BI."):
        self.rows.append(f'2026-01-01,{company},,{role},,portal,{status},,{fit},,,,,\n')
        if posting is not None:
            folder = calibrate_skills.folder_name(company, role)
            d = self.root / "documents" / "applications" / folder
            d.mkdir(parents=True)
            (d / "job_posting.md").write_text(posting, encoding="utf-8")

    def run_cli(self, *args):
        (self.root / "job_search_tracker.csv").write_text(HEADER + "".join(self.rows), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = calibrate_skills.main(["--root", str(self.root), *args])
        return code, out.getvalue()

    def test_selection_rules_and_exclusion_counts(self):
        self.row("Acme", "BI Lead")                                   # usable
        self.row("Beta", "Data Architect", status="drafted", fit="60")  # usable, boundary
        self.row("Gamma", "Analyst", fit="")                          # blank fit
        self.row("Delta", "Manager", fit="n/a")                       # not a number: counted as blank
        self.row("Eps", "Engineer", fit="59")                         # below 60
        self.row("Zeta", "Lead", status="rejected")                   # status not counted
        self.row("Eta", "Architect", posting=None)                    # no posting file
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Excluded for blank fit rating: 2", out)
        self.assertIn("Excluded, no job_posting.md found: 1", out)
        self.assertIn("Usable postings: 2", out)
        self.assertIn("fewer than 5", out)
        self.assertNotIn("Proposed threshold", out)

    def test_five_postings_propose_a_threshold_and_a_pass_count(self):
        self.row("A", "One", posting="SQL DAX Power BI Tableau")        # 1.0
        self.row("B", "Two", posting="SQL DAX Power BI")               # 0.75
        self.row("C", "Three", posting="SQL DAX")                      # 0.5
        self.row("D", "Four", posting="SQL")                           # 0.25
        self.row("E", "Five", posting="pottery")                       # 0.0
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Usable postings: 5", out)
        self.assertIn("Proposed threshold: 0.0", out)
        self.assertIn("5 of 5 past applications would pass", out)

    def test_spelling_variants_in_a_group_score_the_same(self):
        text = (self.root / "search.yml").read_text(encoding="utf-8")
        (self.root / "search.yml").write_text(
            text.replace("skills_core: [SQL, DAX, Power BI]", "skills_core: [SQL, DAX, [Power BI, PowerBI]]"),
            encoding="utf-8")
        for name, body in (("One", "SQL DAX Power BI"), ("Two", "SQL DAX PowerBI"), ("Three", "SQL DAX PowerBI"),
                           ("Four", "SQL DAX Power BI"), ("Five", "SQL DAX PowerBI")):
            self.row("A", name, posting=body)
        _, out = self.run_cli()
        self.assertEqual(out.count("0.75"), 5 + 2)  # five score lines, then threshold and pass line
        self.assertIn("5 of 5 past applications would pass at 0.75", out)

    def test_the_posting_that_sets_the_threshold_passes_it(self):
        core = " ".join(f"core{n}" for n in range(5))
        sec = " ".join(f"sec{n}" for n in range(5))
        text = (self.root / "search.yml").read_text(encoding="utf-8")
        text = text.replace("skills_core: [SQL, DAX, Power BI]", "skills_core: [core0, core1, core2, core3, core4]")
        text = text.replace("skills_secondary: [Tableau]", "skills_secondary: [sec0, sec1, sec2, sec3, sec4]")
        (self.root / "search.yml").write_text(text, encoding="utf-8")
        self.row("A", "One", posting="core0 core1 sec0 sec1 sec2")  # 0.45, raw 0.44999999999999996
        for n, name in enumerate(("Two", "Three", "Four", "Five")):
            self.row("A", name, posting=core + " " + sec)
        _, out = self.run_cli()
        self.assertIn("Proposed threshold: 0.45", out)
        self.assertIn("5 of 5 past applications would pass", out)

    def test_two_rows_for_one_folder_count_once(self):
        for _ in range(2):
            self.rows.append("2026-01-01,Acme,,BI Lead,,portal,applied,,70,,,,,\n")
        self.row("Acme", "BI Lead")
        _, out = self.run_cli()
        self.assertIn("Usable postings: 1", out)

    def test_posting_guard_footer_is_not_scored(self):
        self.row("Acme", "BI Lead", posting="Pottery.\n\n## posting_guard\nverdict: clean. SQL DAX Power BI\n")
        _, out = self.run_cli()
        self.assertIn("0.00", out)

    def test_empty_skills_lists_stop_with_a_message(self):
        (self.root / "search.yml").write_text(
            (ROOT / "search.example.yml").read_text(encoding="utf-8"), encoding="utf-8")
        code, out = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("skills_core is empty", out)

    def test_writes_nothing(self):
        self.row("Acme", "BI Lead")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.run_cli()
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        before[self.root / "job_search_tracker.csv"] = after[self.root / "job_search_tracker.csv"]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
