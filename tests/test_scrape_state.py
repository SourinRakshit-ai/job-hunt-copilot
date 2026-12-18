"""The scrape helper filters before detail fetches and never rewrites old entries."""

import argparse
import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import dropped_jobs  # noqa: E402
import scrape_state  # noqa: E402
from job_key import make_key  # noqa: E402
from search_settings import load_settings, settings_version  # noqa: E402


class ScrapeStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "job_scraper" / "seen_jobs.json"
        self.tracker = self.root / "tracker.csv"
        self.results = self.root / "results.json"

    def run_tool(self, command, jobs):
        self.results.write_text(json.dumps(jobs), encoding="utf-8")
        args = argparse.Namespace(command=command, results=self.results, state=self.state, tracker=self.tracker)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(scrape_state.run(args), 0)
        return json.loads(output.getvalue())

    def test_candidates_excludes_history_tracker_and_repeated_hits_before_detail(self):
        old = {f"old_{i}": {"title": f"Old {i}", "company": "Archive", "url": f"https://jobs.test/{i}"} for i in range(1000)}
        old["legacy_key"] = {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old"}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        self.tracker.write_text("date,company,role\n2026-10-21,Tracked,Analyst\n", encoding="utf-8")
        jobs = [
            {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old"},
            {"title": "Analyst", "company": "Tracked", "url": "https://jobs.test/tracked"},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"},
        ]
        out = self.run_tool("candidates", jobs)
        self.assertEqual(out["selected"], [jobs[2]])
        self.assertEqual((out["already_seen"], out["already_applied"], out["repeated_in_batch"]), (1, 1, 1))
        self.assertNotIn("Old 999", json.dumps(out))

    def run_candidates(self, jobs, root):
        self.results.write_text(json.dumps(jobs), encoding="utf-8")
        args = argparse.Namespace(command="candidates", results=self.results, state=self.state,
                                  tracker=self.tracker, root=root)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(scrape_state.run(args), 0)
        return json.loads(output.getvalue())

    def board_root(self, drop_version):
        """A temp root with search.yml and one dropped job for Acme, recorded under `drop_version`
        ('current' for the live settings version)."""
        shutil.copy(ROOT / "search.example.yml", self.root / "search.yml")
        version = settings_version(load_settings(self.root / "search.yml"))
        dropped_jobs.record_drops(self.root / "job_scraper" / "dropped_jobs.json",
                                  [{"url": "https://jobs.test/drop", "title": "Dropped", "company": "Acme",
                                    "location": "Chicago, IL, US", "reason": "location", "source": "board"}],
                                  version if drop_version == "current" else drop_version)
        return self.root

    def test_candidates_skips_a_dropped_job_recorded_under_the_current_settings(self):
        self.state.parent.mkdir(exist_ok=True)
        fresh = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"}
        dropped = {"title": "Dropped", "company": "Acme", "url": "https://jobs.test/drop"}
        out = self.run_candidates([dropped, fresh], self.board_root("current"))
        self.assertEqual(out["selected"], [fresh])
        self.assertEqual(out["already_dropped"], 1)

    def test_candidates_keeps_a_dropped_job_whose_settings_version_is_stale(self):
        self.state.parent.mkdir(exist_ok=True)
        dropped = {"title": "Dropped", "company": "Acme", "url": "https://jobs.test/drop"}
        out = self.run_candidates([dropped], self.board_root("old-version"))
        self.assertEqual(out["selected"], [dropped])
        self.assertEqual(out["already_dropped"], 0)

    def test_candidates_skips_nothing_extra_without_a_loadable_search_yml(self):
        self.state.parent.mkdir(exist_ok=True)
        dropped = {"title": "Dropped", "company": "Acme", "url": "https://jobs.test/drop"}
        root = self.board_root("current")
        (root / "search.yml").write_text("markets: [unclosed\n", encoding="utf-8")
        self.assertEqual(self.run_candidates([dropped], root)["selected"], [dropped])
        (root / "search.yml").unlink()
        self.assertEqual(self.run_candidates([dropped], root)["selected"], [dropped])

    def test_store_does_not_persist_the_description(self):
        job = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh", "location": "Pune, IN",
               "description": "A long posting body.", "first_seen": "2026-12-01", "posted_date": None,
               "deadline": None, "fit": "high", "status": "new", "portal": "freehire-search", "source": "cli"}
        self.run_tool("store", [job])
        stored = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        entry = next(iter(stored.values()))
        self.assertNotIn("description", entry)
        self.assertEqual(entry["location"], "Pune, IN")

    def test_one_malformed_portal_hit_does_not_stop_other_candidates(self):
        valid = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh"}
        out = self.run_tool("candidates", [valid, {"company": "Nobody", "url": "https://jobs.test/bad"}, None])
        self.assertEqual(out["selected"], [valid])
        self.assertEqual([item["index"] for item in out["invalid"]], [1, 2])

    def test_unnamed_employer_is_a_posting_not_a_malformed_hit(self):
        # The portal contract (add-portal.md) says a missing value is null,
        # never omitted, and freehire, linkedin and jobindex all emit
        # `company: null` for a board posting with no employer name. Before,
        # candidates filed every such hit under `invalid`, so an unnamed
        # posting never reached the detail fetch or the history.
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "freehire-search", "source": "cli"}
        unnamed = {"title": "Backend Engineer", "company": None, "url": "https://jobs.test/unnamed", **extra}
        out = self.run_tool("candidates", [unnamed, {"title": "Builder", "company": 7, "url": "https://jobs.test/x"}])
        self.assertEqual(out["selected"], [unnamed])
        self.assertEqual([item["index"] for item in out["invalid"]], [1])
        self.assertIn("non-string company", out["invalid"][0]["error"])

        out = self.run_tool("store", [unnamed])
        self.assertEqual(out["added"], ["unknown-company_backend-engineer"])
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertIsNone(seen["unknown-company_backend-engineer"]["company"])
        # The second run finds it in the history, by URL and by the empty pair.
        out = self.run_tool("candidates", [dict(unnamed, url="https://jobs.test/unnamed/")])
        self.assertEqual((out["selected"], out["already_seen"]), ([], 1))

    def test_websearch_hit_without_a_company_key_does_not_lose_the_batch(self):
        # Step 1c's WebSearch fallback hits are assembled by the agent, not a
        # portal CLI, and Step 2 says never to invent a missing company - so a
        # hit can arrive with no `company` key at all. identity() already reads
        # that as an unnamed employer; the key computation raised KeyError,
        # which escaped run() and dropped every other hit in the run.
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "websearch", "source": "websearch"}
        unnamed = {"title": "Data Scientist", "url": "https://jobs.test/ws-unnamed", **extra}
        named = {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh", **extra}
        out = self.run_tool("candidates", [unnamed, named])
        self.assertEqual(out["selected"], [unnamed, named])
        self.assertEqual(out["invalid"], [])

        out = self.run_tool("store", [unnamed, named])
        self.assertEqual(out["added"], ["unknown-company_data-scientist", "fresh_builder"])

    def test_store_adds_only_new_jobs_and_preserves_ranked_history(self):
        old = {"legacy_key": {"title": "Engineer", "company": "Acme", "url": "https://jobs.test/old", "status": "ranked", "rank_score": 91}}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        fresh = {
            "title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh",
            "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
            "location": "Remote",
        }
        out = self.run_tool("store", [fresh, {**fresh, "url": "https://jobs.test/another"}])
        self.assertEqual(out["added"], ["fresh_builder"])
        stored = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(stored["legacy_key"], old["legacy_key"])
        self.assertEqual(stored["fresh_builder"], fresh)

    def test_candidates_and_store_fold_hits_that_share_a_canonical_key(self):
        # The pair identity keeps accents (NFC + casefold) while make_key folds
        # them to ASCII, so an accented title and its unaccented spelling at the
        # same company are two pairs but one key. Before, candidates selected
        # the second spelling and store raised on it after validating the
        # batch, so one such hit lost every other new posting in the run.
        old = {"fresh_developpeur-python": {"title": "Développeur Python", "company": "Fresh", "url": "https://jobs.test/fr"}}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": old}), encoding="utf-8")
        extra = {"first_seen": "2026-10-21", "posted_date": None, "deadline": None, "fit": "medium",
                 "status": "new", "portal": "jobindex-search", "source": "cli"}
        jobs = [
            {"title": "Developpeur Python", "company": "Fresh", "url": "https://jobs.test/en", **extra},
            {"title": "Builder", "company": "Fresh", "url": "https://jobs.test/build", **extra},
            {"title": "Développeur Python", "company": "Fresh", "url": "https://jobs.test/fr2", **extra},
            {"title": "DEVELOPPEUR PYTHON", "company": "Fresh", "url": "https://jobs.test/en2", **extra},
        ]
        out = self.run_tool("candidates", jobs)
        self.assertEqual(out["selected"], [jobs[1]])
        self.assertEqual((out["already_seen"], out["repeated_in_batch"]), (3, 0))

        out = self.run_tool("store", jobs)
        self.assertEqual(out["added"], ["fresh_builder"])
        self.assertEqual(out["already_seen"], 3)
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(sorted(seen), ["fresh_builder", "fresh_developpeur-python"])
        self.assertEqual(seen["fresh_developpeur-python"]["title"], "Développeur Python")

    def test_c_sharp_and_c_plus_plus_titles_are_different_postings(self):
        base = {
            "company": "Acme", "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
        }
        cpp = {**base, "title": "C++ Developer", "url": "https://jobs.test/1111111"}
        self.assertEqual(len(self.run_tool("store", [cpp])["added"]), 1)
        csharp = {**base, "title": "C# Developer", "url": "https://jobs.test/2222222"}
        out = self.run_tool("candidates", [csharp])
        self.assertEqual(out["selected"], [csharp])
        self.assertEqual(len(self.run_tool("store", [csharp])["added"]), 1)

    def test_store_creates_missing_history_and_rejects_partial_entries_without_writing(self):
        good = {
            "title": "Builder", "company": "Fresh", "url": "https://jobs.test/fresh",
            "first_seen": "2026-10-21", "posted_date": None, "deadline": None,
            "fit": "high", "status": "new", "portal": "example-search", "source": "cli",
        }
        with self.assertRaisesRegex(ValueError, "invalid portal or source"):
            self.run_tool("store", [good, {**good, "title": "Analyst", "url": "https://jobs.test/other", "source": None}])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_tool("store", [good])["added"], ["fresh_builder"])
        self.assertIn("fresh_builder", json.loads(self.state.read_text(encoding="utf-8"))["seen"])

    def test_history_counts_portal_and_legacy_host_without_emitting_entries(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": {
            "one": {"portal": "example-search", "url": "https://jobs.test/1"},
            "two": {"url": "https://careers.jobs.test/2"},
            "three": {"url": "https://other.test/3"},
        }}), encoding="utf-8")
        args = argparse.Namespace(command="history", state=self.state, portal="example-search", domain="jobs.test")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(scrape_state.run(args), 0)
        self.assertEqual(json.loads(output.getvalue()), {"portal": "example-search", "prior_entries": 2})


    def test_store_accepts_engine_source(self):
        job = {"title": "Platform Engineer", "company": "Acme", "url": "https://boards.greenhouse.io/acme/jobs/1",
               "first_seen": "2026-12-16", "posted_date": None, "deadline": None, "fit": "medium",
               "status": "new", "portal": "greenhouse", "source": "engine"}
        out = self.run_tool("store", [job])
        self.assertEqual(out["added"], ["acme_platform-engineer"])
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(seen["acme_platform-engineer"]["source"], "engine")

    def test_store_still_rejects_an_unknown_source(self):
        job = {"title": "Platform Engineer", "company": "Acme", "url": "https://jobs.test/1",
               "first_seen": "2026-12-16", "posted_date": None, "deadline": None, "fit": "medium",
               "status": "new", "portal": "greenhouse", "source": "scraper"}
        self.results.write_text(json.dumps([job]), encoding="utf-8")
        args = argparse.Namespace(command="store", results=self.results, state=self.state, tracker=self.tracker)
        with self.assertRaises(ValueError):
            scrape_state.run(args)

    def test_engine_job_with_same_company_and_title_as_seen_linkedin_job_is_already_seen(self):
        # Review Focus 4: the same role under a different link. make_key ignores
        # the URL when company and title are present, so the Greenhouse copy
        # lands on the key the LinkedIn copy already holds.
        linkedin = {"title": "Platform Engineer", "company": "Acme", "source": "cli", "portal": "linkedin",
                    "url": "https://www.linkedin.com/jobs/view/3900000001"}
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({"seen": {"acme_platform-engineer": linkedin}}), encoding="utf-8")
        engine = {"title": "Platform Engineer", "company": "Acme", "url": "https://boards.greenhouse.io/acme/jobs/77",
                  "first_seen": "2026-12-16", "posted_date": None, "deadline": None, "fit": "medium",
                  "status": "new", "portal": "greenhouse", "source": "engine"}
        out = self.run_tool("candidates", [engine])
        self.assertEqual((out["selected"], out["already_seen"]), ([], 1))
        out = self.run_tool("store", [engine])
        self.assertEqual((out["added"], out["already_seen"]), ([], 1))
        seen = json.loads(self.state.read_text(encoding="utf-8"))["seen"]
        self.assertEqual(list(seen), ["acme_platform-engineer"])


class FilterTests(unittest.TestCase):
    """`filter` runs board jobs through the same free gate as career-page jobs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "job_scraper").mkdir()
        shutil.copy(ROOT / "search.example.yml", self.root / "search.yml")
        self.configure(0.5)
        self.results = self.root / "results.json"
        self.drops = self.root / "job_scraper" / "dropped_jobs.json"
        self.watch = self.root / "job_scraper" / "title_watch.json"

    def configure(self, threshold, core=("SQL",)):
        path = self.root / "search.yml"
        text = path.read_text(encoding="utf-8")
        for key, value in (("skills_core", list(core)), ("skills_threshold", threshold)):
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {json.dumps(value)}", text, flags=re.MULTILINE)
            self.assertEqual(n, 1, key)
        path.write_text(text, encoding="utf-8")

    def job(self, n, *, location="Bengaluru, Karnataka, IN", description="We use SQL daily.", title=None):
        return {"title": title or f"Analyst {n}", "company": f"Co{n}", "location": location,
                "url": f"https://jobs.test/{n}", "description": description}

    def run_filter(self, jobs):
        self.results.write_text(json.dumps(jobs), encoding="utf-8")
        args = argparse.Namespace(command="filter", results=self.results, root=self.root,
                                  state=self.root / "job_scraper" / "seen_jobs.json",
                                  tracker=self.root / "tracker.csv")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(scrape_state.run(args), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        return json.loads(lines[0]), err.getvalue()

    def stored_drops(self):
        return json.loads(self.drops.read_text(encoding="utf-8"))

    def test_filter_keeps_a_job_without_a_description_unscored(self):
        bare = self.job(1, description=None)
        blank = self.job(2, description="<p> </p>")
        out, _ = self.run_filter([bare, blank])
        self.assertEqual([j["url"] for j in out["kept"]], [bare["url"], blank["url"]])
        for kept in out["kept"]:
            self.assertIsNone(kept["skills_score"])
            self.assertEqual(kept["market"], "india")
        self.assertEqual(out["dropped"], {"location": 0, "sponsorship": 0, "skills": 0})
        self.assertFalse(self.drops.exists())

    def test_filter_keeps_extra_fields_on_kept_jobs(self):
        job = {**self.job(1), "portal": "freehire-search", "source": "cli", "posted_date": "2026-12-01",
               "deadline": None, "isActive": True}
        out, _ = self.run_filter([job])
        kept = out["kept"][0]
        for key in ("portal", "source", "posted_date", "deadline", "isActive"):
            self.assertEqual(kept[key], job[key])

    def test_filter_drops_low_skills_and_records_the_drop_under_the_shared_key(self):
        weak = self.job(1, description="We use Excel.")
        strong = self.job(2)
        elsewhere = self.job(3, location="Chicago, IL, US")
        out, _ = self.run_filter([weak, strong, elsewhere])
        self.assertEqual([j["url"] for j in out["kept"]], [strong["url"]])
        self.assertGreater(out["kept"][0]["skills_score"], 0)
        self.assertEqual(out["dropped"], {"location": 1, "sponsorship": 0, "skills": 1})
        stored = self.stored_drops()
        weak_key = make_key(weak["company"], weak["title"], weak["url"])
        self.assertEqual(stored[weak_key]["reason"], "skills")
        self.assertEqual(stored[weak_key]["version"], settings_version(load_settings(self.root / "search.yml")))

    def test_filter_without_search_yml_passes_every_job_through(self):
        (self.root / "search.yml").unlink()
        jobs = [self.job(1, description="We use Excel."), self.job(2, location="Chicago, IL, US")]
        out, err = self.run_filter(jobs)
        self.assertEqual(out["kept"], jobs)
        self.assertEqual(out["dropped"], {"location": 0, "sponsorship": 0, "skills": 0})
        self.assertEqual(err.strip(), "Filter skipped: search.yml was not found. "
                         "Create it with: python3 tools/search_settings.py --init")
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.drops.exists())
        self.assertFalse(self.watch.exists())

    def test_filter_skips_a_known_drop_until_the_settings_change(self):
        weak = self.job(1, description="We use Excel.")
        self.run_filter([weak])
        out, _ = self.run_filter([weak])
        self.assertEqual((out["kept"], out["known_drops_skipped"], out["rechecked"]), ([], 1, 0))
        self.assertEqual(out["dropped"]["skills"], 0)

        self.configure(0.5, core=("SQL", "Excel"))  # a new settings version
        out, _ = self.run_filter([self.job(1, description="We use Excel and SQL.")])
        self.assertEqual((out["known_drops_skipped"], out["rechecked"]), (0, 1))
        self.assertEqual([j["url"] for j in out["kept"]], [weak["url"]])
        self.assertEqual(self.stored_drops(), {})  # it passes now, so the drop is gone

    def test_filter_rechecks_once_and_keeps_a_drop_that_still_fails(self):
        weak = self.job(1, description="We use Excel.")
        self.run_filter([weak])
        self.configure(0.6)
        out, _ = self.run_filter([weak])
        self.assertEqual((out["kept"], out["rechecked"], out["dropped"]["skills"]), ([], 1, 1))
        version = settings_version(load_settings(self.root / "search.yml"))
        self.assertEqual(list(self.stored_drops().values())[0]["version"], version)
        out, _ = self.run_filter([weak])  # the same settings again: skipped, not judged
        self.assertEqual((out["known_drops_skipped"], out["rechecked"]), (1, 0))

    def test_filter_leaves_a_due_drop_due_when_its_description_is_unreadable(self):
        weak = self.job(1, description="We use Excel.")
        self.run_filter([weak])
        self.configure(0.5, core=("SQL", "Python"))
        for text in (None, "<p> </p>"):
            out, _ = self.run_filter([{**weak, "description": text}])
            self.assertEqual((out["kept"], out["rechecked"], out["known_drops_skipped"]), ([], 0, 1))
            self.assertEqual(len(self.stored_drops()), 1)
        version = settings_version(load_settings(self.root / "search.yml"))
        self.assertNotEqual(list(self.stored_drops().values())[0]["version"], version)  # still due
        out, _ = self.run_filter([{**weak, "description": "We use SQL and Python."}])
        self.assertEqual((out["rechecked"], len(out["kept"])), (1, 1))

    def stale_drop(self, job, reason, version="old-version", **extra):
        """A drop recorded under another settings version, as an earlier run would have left it."""
        item = {"url": job["url"], "title": job["title"], "company": job["company"],
                "location": job["location"], "reason": reason, **extra}
        dropped_jobs.record_drops(self.drops, [item], version)
        return make_key(job["company"], job["title"], job["url"])

    def test_filter_rechecks_a_location_drop_after_a_settings_change(self):
        job = self.job(1, location="Bengaluru, Karnataka, IN")
        key = self.stale_drop(job, "location")
        out, _ = self.run_filter([job])
        self.assertEqual((out["known_drops_skipped"], out["rechecked"]), (0, 1))
        self.assertEqual([j["url"] for j in out["kept"]], [job["url"]])
        self.assertNotIn(key, self.stored_drops())  # it passes now, so the drop is gone

    def test_filter_rejudges_a_location_drop_and_stamps_it_when_it_still_fails(self):
        job = self.job(1, location="Chicago, IL, US")
        key = self.stale_drop(job, "location")
        out, _ = self.run_filter([job])
        self.assertEqual((out["kept"], out["rechecked"]), ([], 1))
        version = settings_version(load_settings(self.root / "search.yml"))
        self.assertEqual(self.stored_drops()[key]["version"], version)
        out, _ = self.run_filter([job])  # the same settings again: skipped, not judged
        self.assertEqual((out["known_drops_skipped"], out["rechecked"]), (1, 0))

    def test_filter_skips_a_location_drop_recorded_under_the_current_version(self):
        job = self.job(1, location="Chicago, IL, US")
        self.run_filter([job])
        out, _ = self.run_filter([{**job, "location": "Bengaluru, Karnataka, IN"}])
        self.assertEqual((out["kept"], out["known_drops_skipped"], out["rechecked"]), ([], 1, 0))

    def test_filter_leaves_a_stale_sponsorship_drop_due_without_a_description(self):
        job = self.job(1, location="London, UK", description=None)
        key = self.stale_drop(job, "sponsorship")
        out, _ = self.run_filter([job])
        self.assertEqual((out["kept"], out["rechecked"], out["known_drops_skipped"]), ([], 0, 1))
        self.assertEqual(self.stored_drops()[key]["version"], "old-version")

    def test_filter_tags_the_drops_it_records_as_board_drops(self):
        weak = self.job(1, description="We use Excel.")
        self.run_filter([weak])
        entry = self.stored_drops()[make_key(weak["company"], weak["title"], weak["url"])]
        self.assertEqual(entry["source"], "board")

    def test_filter_reports_a_malformed_search_yml_and_passes_every_job_through(self):
        jobs = [self.job(1, description="We use Excel."), self.job(2, location="Chicago, IL, US")]
        for text in ("markets: [unclosed\n", "- just\n- a list\n", "markets: 3\n"):
            (self.root / "search.yml").write_text(text, encoding="utf-8")
            out, err = self.run_filter(jobs)
            self.assertEqual(out["kept"], jobs)
            self.assertTrue(out["filter_error"].startswith("search.yml"), out["filter_error"])
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertIn("search.yml", err)
            self.assertNotIn("Traceback", err)
        self.assertFalse(self.drops.exists())
        self.assertFalse(self.watch.exists())

    def test_filter_without_a_problem_has_no_filter_error(self):
        out, _ = self.run_filter([self.job(1)])
        self.assertNotIn("filter_error", out)

    def test_filter_drops_an_abroad_job_that_refuses_sponsorship_and_keeps_the_rest(self):
        refuses = self.job(1, location="London, UK", description="We are unable to sponsor visas. SQL.")
        silent = self.job(2, location="London, UK", description="We use SQL daily.")
        no_text = self.job(3, location="London, UK", description=None)
        out, _ = self.run_filter([refuses, silent, no_text])
        self.assertEqual([j["url"] for j in out["kept"]], [silent["url"], no_text["url"]])
        self.assertEqual([j["sponsorship"] for j in out["kept"]], ["not_stated", "not_stated"])
        self.assertEqual(out["dropped"]["sponsorship"], 1)
        self.assertEqual(out["sponsorship_drops"],
                         [{"title": refuses["title"], "company": refuses["company"], "url": refuses["url"]}])

    def test_filter_counts_one_run_and_reports_every_third(self):
        def run(*titles, start):
            return self.run_filter([self.job(start + i, title=t) for i, t in enumerate(titles)])[0]

        self.assertEqual(run("Analytics Lead", "Analytics Lead", "Insight Lead", "Senior Analyst", start=1)["title_report"], [])
        self.assertEqual(run("Insight Lead", start=10)["title_report"], [])
        report = run("Chief Of Staff", start=20)["title_report"]
        self.assertEqual(report, [["analytics lead", 2], ["insight lead", 2], ["chief of staff", 1]])  # "Analyst" is a family
        meta = json.loads(self.watch.read_text(encoding="utf-8"))["_meta"]
        self.assertEqual(meta["scans_since_last_report"], 0)
        self.assertEqual(run("Chief Of Staff", start=30)["title_report"], [])

    def test_filter_does_not_count_titles_of_jobs_without_a_score(self):
        self.run_filter([self.job(1, title="No Text Lead", description=None), self.job(2, title="Chief Of Staff")])
        titles = [k for k in json.loads(self.watch.read_text(encoding="utf-8")) if k != "_meta"]
        self.assertEqual(titles, ["chief of staff"])

    def test_filter_passes_malformed_rows_through(self):
        good = self.job(1)
        rows = [{"company": "NoTitle", "url": "https://jobs.test/a", "location": "Chicago, IL, US"},
                {"title": "No link", "company": "X", "location": "Chicago, IL, US"},
                {"title": 7, "url": "https://jobs.test/b"},
                {"title": "Odd link", "url": ["https://jobs.test/c"]},
                None, good]
        out, _ = self.run_filter(rows)
        self.assertEqual(out["kept"][:5], rows[:5])
        self.assertEqual(out["kept"][5]["url"], good["url"])
        self.assertEqual(out["unfiltered"], 5)
        self.assertEqual(out["dropped"], {"location": 0, "sponsorship": 0, "skills": 0})


if __name__ == "__main__":
    unittest.main()
