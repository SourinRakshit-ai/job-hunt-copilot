"""Weekly hunt figures for /html-report, computed from synthetic temp roots."""
import collections
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import html_report  # noqa: E402
import report_data  # noqa: E402

D = datetime.date
TODAY = D(2026, 12, 18)  # a Friday; its week starts Monday 2026-12-14


def entry(first_seen, portal="linkedin-search", url=None, rank_date=None, rank_score=None):
    e = {"first_seen": first_seen, "portal": portal, "url": url or f"https://x.test/{first_seen}/{portal}"}
    if rank_score is not None:
        e["rank_score"] = rank_score
        e["rank_date"] = rank_date or first_seen
    return e


def row(date, status="applied", source="", company="Co", role="Dev"):
    return {"date": date, "company": company, "role": role, "status": status, "source": source}


class HuntTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def store(self, entries, raw=None):
        d = Path(self.root, "job_scraper")
        d.mkdir(exist_ok=True)
        text = raw if raw is not None else json.dumps({"seen": {f"k{i}": e for i, e in enumerate(entries)}})
        (d / "seen_jobs.json").write_text(text, encoding="utf-8")

    def hunt(self, rows=()):
        return report_data.hunt(self.root, list(rows), TODAY)

    # Review focus 1
    def test_store_missing_empty_or_unreadable_gives_none(self):
        self.assertIsNone(self.hunt())
        self.store([], raw=json.dumps({"seen": {}}))
        self.assertIsNone(self.hunt())
        self.store([], raw="{not json")
        self.assertIsNone(self.hunt())
        self.store([], raw="[1, 2]")
        self.assertIsNone(self.hunt())

    def test_hunt_counts_by_rule(self):
        self.store([
            entry("2026-12-15", "linkedin-search", rank_score=70, rank_date="2026-12-16"),
            entry("2026-12-16", "freehire-search", rank_score=40, rank_date="2026-12-16"),
            entry("2026-12-08", "career-ops"),
            entry("2026-12-09", "career-ops-history"),
            entry("2026-12-10", "jobindex"),
        ])
        h = self.hunt([row("2026-12-15", "drafted"), row("2026-12-16", "applied"),
                       row("2026-12-09", "rejected")])
        this, last = h["this_week"], h["last_week"]
        self.assertEqual(this["start"], D(2026, 12, 14))
        self.assertEqual((this["found"], this["scored"], this["drafted"], this["sent"]), (2, 2, 2, 1))
        self.assertEqual(last["start"], D(2026, 12, 7))
        self.assertEqual((last["found"], last["scored"], last["drafted"], last["sent"]), (3, 0, 1, 1))
        self.assertEqual(h["weeks"][-1], this)
        src = {s["name"]: s for s in h["sources"]}
        self.assertEqual([s["name"] for s in h["sources"]], ["LinkedIn", "freehire", "Career pages", "Other"])
        self.assertEqual((src["LinkedIn"]["found"], src["LinkedIn"]["scored"], src["LinkedIn"]["shortlisted"]), (1, 1, 1))
        self.assertEqual((src["freehire"]["scored"], src["freehire"]["shortlisted"]), (1, 0))
        self.assertEqual(src["Career pages"]["found"], 2)
        self.assertEqual(src["Other"]["found"], 1)

    def test_threshold_comes_from_search_yml_else_default_60(self):
        self.store([entry("2026-12-15", rank_score=60)])
        self.assertEqual(self.hunt()["sources"][0]["shortlisted"], 1)
        self.store([entry("2026-12-15", rank_score=59)])
        self.assertEqual(self.hunt()["sources"][0]["shortlisted"], 0)
        Path(self.root, "search.yml").write_text("shortlist_min_score: [unclosed\n  - : :", encoding="utf-8")
        self.assertEqual(self.hunt()["sources"][0]["shortlisted"], 0)

    def test_threshold_read_from_a_loadable_search_yml(self):
        text = (ROOT / "search.example.yml").read_text(encoding="utf-8")
        Path(self.root, "search.yml").write_text(
            text.replace("shortlist_min_score: 60", "shortlist_min_score: 50"), encoding="utf-8")
        self.store([entry("2026-12-15", rank_score=55)])
        self.assertEqual(self.hunt()["sources"][0]["shortlisted"], 1)

    # Review focus 2
    def test_week_with_no_activity_appears_as_zero(self):
        self.store([entry("2026-11-02"), entry("2026-12-15")])
        weeks = self.hunt()["weeks"]
        starts = [w["start"] for w in weeks]
        self.assertEqual(starts[0], D(2026, 11, 2))
        self.assertEqual(starts[-1], D(2026, 12, 14))
        self.assertEqual(len(weeks), 7)
        gap = next(w for w in weeks if w["start"] == D(2026, 11, 23))
        self.assertEqual((gap["found"], gap["scored"], gap["drafted"], gap["sent"]), (0, 0, 0, 0))
        self.assertTrue(all(b - a == datetime.timedelta(days=7) for a, b in zip(starts, starts[1:])))

    def test_weeks_cap_at_twelve_and_end_at_today(self):
        self.store([entry("2025-01-06"), entry("2026-12-15")])
        weeks = self.hunt()["weeks"]
        self.assertEqual(len(weeks), 12)
        self.assertEqual(weeks[-1]["start"], D(2026, 12, 14))
        self.assertEqual(weeks[0]["start"], D(2026, 9, 28))

    # Review focus 3
    def test_rate_is_a_dash_under_five_scored(self):
        self.store([entry(f"2026-12-1{i}", rank_score=90) for i in range(4)])
        s = self.hunt()["sources"][0]
        self.assertEqual((s["scored"], s["shortlisted"]), (4, 4))
        self.assertIsNone(s["rate"])
        self.store([entry(f"2026-12-1{i}", rank_score=90 if i < 3 else 10) for i in range(5)])
        s = self.hunt()["sources"][0]
        self.assertEqual(s["rate"], 0.6)

    # Review focus 4
    def test_sent_maps_by_url_else_by_host_and_is_never_dropped(self):
        known = "https://boards.test/job/1"
        self.store([entry("2026-12-15", "career-ops", url=known)])
        h = self.hunt([
            row("2026-12-15", source=f" {known} "),
            row("2026-12-15", source="https://www.linkedin.com/jobs/view/9"),
            row("2026-12-15", source="https://freehire.test/j/2"),
            row("2026-12-15", source="https://elsewhere.test/j/3"),
            row("2026-12-15", source=""),
            row("2026-12-15", status="drafted", source=known),
        ])
        src = {s["name"]: s["sent"] for s in h["sources"]}
        self.assertEqual(src, {"LinkedIn": 1, "freehire": 1, "Career pages": 1, "Other": 2})
        self.assertEqual(sum(src.values()), 5)

    # Review focus 5
    def test_single_week_has_no_last_week(self):
        self.store([entry("2026-12-15")])
        h = self.hunt()
        self.assertEqual(len(h["weeks"]), 1)
        self.assertIsNone(h["last_week"])
        self.assertEqual(h["this_week"]["found"], 1)

    def test_stale_drafts_oldest_first_and_only_drafted(self):
        self.store([entry("2026-12-15")])
        h = self.hunt([row("2026-12-10", "drafted", company="B"), row("2026-11-20", "Drafted", company="A"),
                       row("2026-12-01", "applied", company="C")])
        self.assertEqual([d["company"] for d in h["stale_drafts"]], ["A", "B"])
        self.assertEqual([d["age_days"] for d in h["stale_drafts"]], [28, 8])
        self.assertEqual(h["stale_drafts"][0]["date"], D(2026, 11, 20))

    def test_stale_draft_date_uses_day_slice_and_future_age_clamps_to_zero(self):
        self.store([entry("2026-12-15")])
        h = self.hunt([row("2026-12-10T09:30:00", "drafted", company="A"), row("2026-12-25", "drafted", company="B")])
        by = {d["company"]: d for d in h["stale_drafts"]}
        self.assertEqual((by["A"]["date"], by["A"]["age_days"]), (D(2026, 12, 10), 8))
        self.assertEqual(by["B"]["age_days"], 0)

    def test_first_sweeps_name_sources_that_start_after_the_data_does(self):
        self.store([entry("2026-11-02", "linkedin-search"), entry("2026-11-03", "linkedin-search"),
                    entry("2026-12-14", "career-ops"), entry("2026-12-15", "career-ops"),
                    entry("2026-12-16", "career-ops-history"), entry("2026-12-22", "career-ops"),
                    entry("2026-12-09", "jobindex")])
        h = self.hunt()
        self.assertEqual(h["first_sweeps"], [{"week": D(2026, 12, 14), "source": "Career pages", "count": 3}])

    def test_no_first_sweep_when_every_source_starts_in_week_one(self):
        self.store([entry("2026-11-02", "linkedin-search"), entry("2026-11-04", "career-ops")])
        self.assertEqual(self.hunt()["first_sweeps"], [])

    def test_load_sets_hunt(self):
        Path(self.root, "job_search_tracker.csv").write_text(
            "date,company,role,status\n2026-12-15,Co,Dev,applied\n", encoding="utf-8")
        self.assertIsNone(report_data.load(self.root)["hunt"])
        self.store([entry(datetime.date.today().isoformat())])
        self.assertEqual(report_data.load(self.root)["hunt"]["weeks"][-1]["found"], 1)


def week(start, found=0, scored=0, drafted=0, sent=0):
    return {"start": start, "found": found, "scored": scored, "drafted": drafted, "sent": sent}


def hunt_data(**kw):
    weeks = [week(D(2026, 12, 7), 321, 5, 2, 1), week(D(2026, 12, 14), 1317, 9, 4, 3)]
    h = {"weeks": weeks, "this_week": weeks[-1], "last_week": weeks[-2],
         "sources": [{"name": "LinkedIn", "found": 900, "scored": 120, "shortlisted": 65, "sent": 10, "rate": 65 / 120},
                     {"name": "Career pages", "found": 1500, "scored": 3, "shortlisted": 1, "sent": 2, "rate": None},
                     {"name": "Other", "found": 0, "scored": 0, "shortlisted": 0, "sent": 4, "rate": None}],
         "stale_drafts": [{"company": "Acme <b>", "role": "Dev", "date": D(2026, 11, 20), "age_days": 28},
                          {"company": "Beta", "role": "Ops", "date": D(2026, 12, 10), "age_days": 8},
                          {"company": "Gamma", "role": "QA", "date": D(2026, 12, 17), "age_days": 1}],
         "first_sweeps": [{"week": D(2026, 12, 14), "source": "Career pages", "count": 1056}]}
    h.update(kw)
    return h


def page(hunt):
    rows = [{"date": "2026-12-15", "company": "Co", "role": "Dev", "sector": "", "channel": "", "status": "applied",
             "fit_rating": "", "notes": "", "source": "", "deadline": "", "_b": "Active", "_a": None, "_stage": 0}]
    d = {"today": "2026-12-18", "rows": rows, "sent": rows, "counts": {"Active": 1}, "sector": collections.Counter(),
         "channel": collections.Counter(), "timeline": ("week", []), "funnel": [("Applied", 1), ("Interview", 0), ("Offer", 0), ("Hired", 0)],
         "rejected": 0, "final": 0, "rejection_rate": "n/a", "progress_rate": "n/a", "unknown": set(), "archives": {}, "hunt": hunt}
    return html_report.render(d)


class HuntRenderTests(unittest.TestCase):
    def test_section_is_first_with_its_four_parts_and_nav_link(self):
        out = page(hunt_data())
        self.assertLess(out.index("id='hunt'"), out.index('id="overview"'))
        self.assertLess(out.index('href="#hunt"'), out.index('href="#overview"'))
        for part in ("This week so far", "Weekly flow", "Where good jobs come from, all time", "Drafts never sent"):
            self.assertIn(part, out)
        for label in ("Found per week", "Scored per week", "Drafted per week", "Sent per week"):
            self.assertIn(label, out)

    def test_omitted_with_no_nav_link_when_hunt_is_none(self):
        out = page(None)
        self.assertNotIn("id='hunt'", out)
        self.assertNotIn('href="#hunt"', out)
        self.assertIn('id="overview"', out)

    def test_adds_no_network_url_and_escapes_names(self):
        out = page(hunt_data())
        start = out.index("id='hunt'")
        sec = out[start:out.index('id="overview"')]
        self.assertNotIn("http", sec)
        self.assertIn("Acme &lt;b&gt;", sec)
        self.assertNotIn("Acme <b>", sec)

    def test_first_sweep_is_named_in_the_chart_note_and_the_strip(self):
        out = page(hunt_data())
        self.assertIn("Week of 14 Dec includes the first sweep of career pages (1,056 jobs)", out)
        self.assertIn("Includes the first sweep of career pages (1,056 jobs)", out)
        self.assertNotIn("first sweep", page(hunt_data(first_sweeps=[])))

    def test_strip_notes_a_sweep_in_last_week(self):
        weeks = [week(D(2026, 12, 14), 1317), week(D(2026, 12, 21), 300)]
        out = page(hunt_data(weeks=weeks, this_week=weeks[1], last_week=weeks[0]))
        self.assertIn("down 1,017 from 1,317", out)
        self.assertIn("Last week included the first sweep of career pages (1,056 jobs), so this is not a change in pace.", out)
        self.assertNotIn("Includes the first sweep", out)

    def test_strip_markers_and_no_previous_week(self):
        out = page(hunt_data())
        self.assertIn("up 996 from 321", out)
        weeks = [week(D(2026, 12, 14), 4, 0, 0, 0)]
        out = page(hunt_data(weeks=weeks, this_week=weeks[0], last_week=None, first_sweeps=[]))
        self.assertIn("no earlier week to compare", out)

    def test_source_table_dash_and_notes(self):
        out = page(hunt_data())
        self.assertIn("54%", out)
        self.assertIn("not enough scored jobs", out)
        self.assertIn("Counts since the job store began; the weekly chart shows the last 12 weeks.", out)
        self.assertIn("Sent includes applications made outside the job store", out)

    def test_drafts_grouped_by_age(self):
        out = page(hunt_data())
        self.assertIn("Over 2 weeks", out)
        self.assertIn("1 to 2 weeks", out)
        self.assertIn("1 day<", out)
        self.assertIn("28 days", out)


if __name__ == "__main__":
    unittest.main()
