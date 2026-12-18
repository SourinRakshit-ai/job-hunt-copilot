"""The shortlist: selection, ordering, one apply link, a saved dated file."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import shortlist  # noqa: E402

NEXT_LINE = "Next: tell me the numbers you want to apply to."


def row(title="Data Analyst", score=70, **extra):
    base = {
        "key": title, "title": title, "company": "Acme", "location": "Berlin, Germany",
        "url": "https://boards.example.com/1", "score": score, "verdict": "Good Fit",
        "market": "abroad", "sponsorship": "not_stated", "salary_text": None,
        "strengths": ["SQL depth"], "gaps": ["No dbt"],
    }
    base.update(extra)
    return base


class OrderTests(unittest.TestCase):
    def test_sorts_by_score_descending(self):
        out = shortlist.order_rows([row("a", 61), row("b", 90), row("c", 75)])
        self.assertEqual([r["title"] for r in out], ["b", "c", "a"])

    def test_tie_break_prefers_sponsorship_stated(self):
        rows = [
            row("none", 70, market="india", sponsorship=None),
            row("not", 70, sponsorship="not_stated"),
            row("yes", 70, sponsorship="stated"),
        ]
        out = shortlist.order_rows(rows)
        self.assertEqual([r["title"] for r in out], ["yes", "not", "none"])

    def test_tie_break_is_flagged_only_where_it_decided_the_order(self):
        out = shortlist.order_rows([
            row("not", 70), row("yes", 70, sponsorship="stated"),
            row("solo", 80, sponsorship="stated"),
        ])
        flags = {r["title"]: r.get("tie_break", False) for r in out}
        self.assertEqual(flags, {"solo": False, "yes": True, "not": False})

    def test_order_does_not_mutate_input(self):
        rows = [row("a", 70), row("b", 70, sponsorship="stated")]
        shortlist.order_rows(rows)
        self.assertNotIn("tie_break", rows[1])
        self.assertEqual(rows[0]["title"], "a")


class SelectTests(unittest.TestCase):
    def test_cap_at_max_items(self):
        rows = [row(f"j{i}", 99 - i) for i in range(30)]
        out = shortlist.select_rows(rows, 60, 20)
        self.assertEqual(len(out), 20)
        self.assertEqual(out[0]["title"], "j0")
        self.assertEqual(out[-1]["title"], "j19")

    def test_below_min_score_excluded(self):
        out = shortlist.select_rows([row("a", 59), row("b", 60), row("c", 61)], 60, 20)
        self.assertEqual([r["title"] for r in out], ["c", "b"])

    def test_fewer_than_cap_is_fine(self):
        self.assertEqual(len(shortlist.select_rows([row("a", 80)], 60, 20)), 1)


class ApplyLinkTests(unittest.TestCase):
    def test_one_apply_link_prefers_employer_url(self):
        r = row(employer_url="https://acme.example/careers/1")
        self.assertEqual(shortlist.apply_link(r), "https://acme.example/careers/1")

    def test_falls_back_to_board_url(self):
        self.assertEqual(shortlist.apply_link(row()), "https://boards.example.com/1")
        self.assertEqual(shortlist.apply_link(row(employer_url="")), "https://boards.example.com/1")
        self.assertEqual(shortlist.apply_link(row(employer_url=None)), "https://boards.example.com/1")

    def test_no_link_at_all_does_not_crash(self):
        self.assertEqual(shortlist.apply_link({"title": "x"}), "")


class RenderTests(unittest.TestCase):
    def rows(self):
        return shortlist.select_rows([
            row("Abroad stated", 80, sponsorship="stated", salary_text="EUR 70k"),
            row("Abroad unsure", 80),
            row("India job", 72, market="india", sponsorship=None, location="Pune, India"),
            row("Unknown market", 65, market=None, sponsorship=None),
        ], 60, 20)

    def test_render_ends_with_next_line(self):
        out = shortlist.render(self.rows(), "2026-12-17")
        self.assertEqual(out.rstrip().splitlines()[-1], NEXT_LINE)

    def test_render_has_no_em_dash(self):
        out = shortlist.render(self.rows(), "2026-12-17")
        self.assertNotIn("—", out)
        self.assertNotIn("—", shortlist.render([], "2026-12-17"))

    def test_empty_selection_message(self):
        out = shortlist.render([], "2026-12-17")
        self.assertIn("No ranked job reached 60 or higher this run.", out)
        self.assertNotIn(NEXT_LINE, out)
        self.assertNotIn("| # |", out)

    def test_table_header_and_cells(self):
        out = shortlist.render(self.rows(), "2026-12-17")
        self.assertIn("| # | Score | Verdict | Title | Company | Location | Pay | Sponsorship | Apply |", out)
        lines = {l.split("|")[4].strip(): l for l in out.splitlines() if l.startswith("| ") and l[2].isdigit()}
        cells = lambda t: [c.strip() for c in lines[t].strip("|").split("|")]
        self.assertEqual(cells("Abroad stated")[6:8], ["EUR 70k", "stated"])
        self.assertEqual(cells("Abroad unsure")[6:8], ["not stated", "not stated ⚠"])
        self.assertEqual(cells("India job")[7], "")
        self.assertEqual(cells("Unknown market")[7], "")

    def test_apply_cell_is_one_clickable_link(self):
        out = shortlist.render([row(employer_url="https://acme.example/j/1")], "2026-12-17")
        self.assertIn("[Apply](https://acme.example/j/1)", out)
        self.assertNotIn("boards.example.com", out)

    def test_pipe_in_title_cannot_break_the_table(self):
        out = shortlist.render([row("Data | Analytics Lead", company="A|B")], "2026-12-17")
        line = next(l for l in out.splitlines() if l.startswith("| 1 "))
        self.assertIn("Data \\| Analytics Lead", line)
        self.assertEqual(line.replace("\\|", "").count("|"), 10)

    def test_unsafe_url_is_not_linked_and_parens_are_encoded(self):
        out = shortlist.render([row(url="javascript:alert(1)")], "2026-12-17")
        self.assertNotIn("](javascript", out)
        out = shortlist.render([row(url="https://x.example/a(b) c")], "2026-12-17")
        self.assertIn("[Apply](https://x.example/a%28b%29%20c)", out)

    def test_why_line_names_the_tie_break(self):
        ordered = shortlist.order_rows([row("a", 70), row("b", 70, sponsorship="stated")])
        out = shortlist.render(ordered, "2026-12-17")
        why = [l for l in out.splitlines() if l.startswith("**1.")][0]
        self.assertIn("same score", why)
        self.assertIn("sponsorship is stated", why)
        self.assertNotIn("same score", [l for l in out.splitlines() if l.startswith("**2.")][0])

    def test_missing_fields_never_crash(self):
        out = shortlist.render([{"title": "Bare", "score": 61}], "2026-12-17")
        self.assertIn("Bare", out)
        self.assertIn("not stated", out)

    def test_title_marked_for_flags(self):
        out = shortlist.render([row("Flagged", guard="⚠ 1 instruction-like line")], "2026-12-17")
        self.assertIn("Flagged ⚠", out)
        out = shortlist.render([row("Clean", guard="clean")], "2026-12-17")
        self.assertNotIn("Clean ⚠", out)


def live_links(text):
    """Targets of `](http...` whose `]` is not backslash-escaped (even run of backslashes before it)."""
    return [m.group(2) for m in re.finditer(r"(\\*)\]\((https?://[^)\s]*)\)", text) if len(m.group(1)) % 2 == 0]


class FixRound1Tests(unittest.TestCase):
    def test_flags_and_notes_reach_title_and_why_line(self):
        prior = {"company": "Acme A/S", "status": "rejected", "role": "SOC Lead", "date": "2026-03-02"}
        r = row("Flagged", 75, prior_outcome=prior, core_function_gate="FLAG",
                core_function_note="3 yrs Kafka required", language_gate="FLAG", language_note="B2 German",
                guard="\u26a0 1 instruction-like line", employer_check="3.2 Glassdoor, BORDERLINE",
                employment_type="contract")
        out = shortlist.render([r], "2026-12-17")
        table = next(l for l in out.splitlines() if l.startswith("| 1 "))
        why = next(l for l in out.splitlines() if l.startswith("**1."))
        self.assertIn("Flagged \u26a0", table)
        for needle in ("earlier application at Acme A/S - SOC Lead, rejected, 2026-03-02", "3 yrs Kafka required",
                       "B2 German", "1 instruction-like line", "Employer check: 3.2 Glassdoor, BORDERLINE",
                       "\u00b7 contract"):
            self.assertIn(needle, why)

    def test_prior_outcome_alone_marks_the_title(self):
        out = shortlist.render([row("Solo", prior_outcome={"company": "X", "status": None, "date": None})], "d")
        self.assertIn("Solo \u26a0", out)
        self.assertIn("status unknown, date unknown", out)

    def test_markdown_in_title_cannot_form_a_link(self):
        evil = "Data Eng [Apply](https://evil.example) <b>x</b> `c`"
        out = shortlist.render([row(evil, strengths=["see [x](https://evil.example)"])], "2026-12-17")
        self.assertNotIn("[Apply](https://evil", out)
        self.assertNotIn("[x](https://evil", out)
        self.assertIn("\\[Apply\\]", out)
        self.assertNotIn("<b>", out)
        self.assertEqual(live_links(out), ["https://boards.example.com/1"])  # only our own apply link

    def test_backslash_prefixed_bracket_title_cannot_form_a_link(self):
        evil = "\\[Apply\\](https://evil.example) *bold* _it_"
        out = shortlist.render([row(evil, strengths=[evil], company=evil)], "2026-12-17")
        self.assertEqual(live_links(out), ["https://boards.example.com/1"])
        table = next(l for l in out.splitlines() if l.startswith("| 1 "))
        why = next(l for l in out.splitlines() if l.startswith("**1."))
        for line in (table, why):
            self.assertEqual(live_links(line), ["https://boards.example.com/1"] if line is table else [])
            self.assertIn("\\\\\\[Apply\\\\\\]", line)
            self.assertIn("\\*bold\\*", line)

    def test_apply_cell_link_still_renders(self):
        out = shortlist.render([row("Plain")], "2026-12-17")
        self.assertIn("| [Apply](https://boards.example.com/1) |", out)

    def test_tie_break_note_only_against_abroad_not_stated(self):
        india = shortlist.order_rows([row("in", 70, market="india", sponsorship=None),
                                      row("yes", 70, sponsorship="stated")])
        self.assertNotIn("same score", shortlist.render(india, "d"))
        abroad = shortlist.order_rows([row("no", 70), row("yes", 70, sponsorship="stated")])
        self.assertIn("same score", shortlist.render(abroad, "d"))


class CliTests(unittest.TestCase):
    def run_cli(self, tmp, payload, settings=True):
        (tmp / "tools").mkdir(exist_ok=True)
        data = tmp / "apply.json"
        data.write_text(json.dumps(payload), encoding="utf-8")
        if settings:
            (tmp / "search.yml").write_text("", encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "shortlist.py"), "--input", str(data),
             "--date", "2026-12-17", "--root", str(tmp), "--min-score", "60", "--max-items", "2"],
            capture_output=True, text=True,
        )

    def test_cli_prints_and_saves_dated_file(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            res = self.run_cli(tmp, {"ranked": [row("a", 90), row("b", 80), row("c", 70), row("d", 10)]})
            self.assertEqual(res.returncode, 0, res.stderr)
            saved = (tmp / "shortlists" / "2026-12-17.md").read_text(encoding="utf-8")
            self.assertTrue(res.stdout.startswith(saved))
            self.assertIn("Saved to shortlists/2026-12-17.md", res.stdout)
            self.assertIn("| 2 |", saved)
            self.assertNotIn("| 3 |", saved)

    def test_same_day_rerun_keeps_both_files(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            first = self.run_cli(tmp, {"ranked": [row("a", 90)]})
            second = self.run_cli(tmp, {"ranked": [row("b", 90)]})
            third = self.run_cli(tmp, {"ranked": [row("c", 90)]})
            names = sorted(p.name for p in (tmp / "shortlists").iterdir())
            self.assertEqual(names, ["2026-12-17-2.md", "2026-12-17-3.md", "2026-12-17.md"])
            self.assertIn("Saved to shortlists/2026-12-17-2.md", second.stdout)
            self.assertIn("Saved to shortlists/2026-12-17-3.md", third.stdout)
            self.assertIn(" a ", (tmp / "shortlists" / "2026-12-17.md").read_text(encoding="utf-8"))

    def test_malformed_search_yml_is_a_one_line_error(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            data = tmp / "apply.json"
            data.write_text(json.dumps({"ranked": [row("a", 90)]}), encoding="utf-8")
            (tmp / "search.yml").write_text("shortlist_min_score: [unclosed\n  - : :", encoding="utf-8")
            res = subprocess.run([sys.executable, str(ROOT / "tools" / "shortlist.py"), "--input", str(data),
                                  "--date", "2026-12-17", "--root", str(tmp)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1)
            self.assertNotIn("Traceback", res.stderr)
            self.assertEqual(len(res.stderr.strip().splitlines()), 1)

    def test_max_items_below_one_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            data = tmp / "apply.json"
            data.write_text(json.dumps({"ranked": []}), encoding="utf-8")
            res = subprocess.run([sys.executable, str(ROOT / "tools" / "shortlist.py"), "--input", str(data),
                                  "--date", "2026-12-17", "--root", str(tmp), "--min-score", "60",
                                  "--max-items", "0"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1)
            self.assertNotIn("Traceback", res.stderr)
            self.assertIn("at least 1", res.stderr)

    def test_cli_empty_still_saves_message(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            res = self.run_cli(tmp, {"ranked": [row("a", 10)]})
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("No ranked job reached", (tmp / "shortlists" / "2026-12-17.md").read_text(encoding="utf-8"))

    def test_cli_bad_input_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as d:
            res = self.run_cli(Path(d), {"nope": 1})
            self.assertNotEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()
