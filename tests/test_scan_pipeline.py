"""/scan orchestrator: a fake engine in, a funnel and a stored job list out."""

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "tools"))
import dropped_jobs  # noqa: E402
import engine_config  # noqa: E402
import engine_run  # noqa: E402
import scan_pipeline  # noqa: E402
import scan_rotation  # noqa: E402
from engine_run import EngineError, EngineJob, ScanResult  # noqa: E402
from job_key import make_key  # noqa: E402
from search_settings import load_settings, settings_version  # noqa: E402

RECEIPT_VERSION = "careerops.scan.receipt@1"
TODAY = "2026-12-16"


def job(n, location, company="Acme", title=None, **kw):
    return EngineJob(
        url=f"https://jobs.test/{n}", company=company, title=title or f"Data Engineer {n}",
        location=location, salary_text=kw.get("salary_text"), posted=kw.get("posted"),
        years_label=None)


class FakeEngine:
    """Stands in for the engine_run module."""

    EngineError = EngineError

    def __init__(self, jobs=(), descriptions=None, *, found=None, failed_boards=(),
                 errors=(), exit_code=0, unmatched=(), error=None, fetch_error=None):
        self.jobs, self.descriptions = list(jobs), dict(descriptions or {})
        self.found = len(self.jobs) if found is None else found
        self.failed_boards, self.errors = list(failed_boards), list(errors)
        self.exit_code, self.unmatched = exit_code, list(unmatched)
        self.error, self.fetch_error = error, fetch_error
        self.scans, self.fetches = 0, []
        self.scan_kwargs, self.fetch_kwargs = [], []

    def run_scan(self, engine_dir, **kwargs):
        self.scans += 1
        self.scan_kwargs.append(kwargs)
        if self.error:
            raise self.error
        receipt = {"version": RECEIPT_VERSION, "found": self.found,
                   "added_urls": [j.url for j in self.jobs]}
        return ScanResult(receipt=receipt, jobs=list(self.jobs),
                          failed_boards=self.failed_boards, errors=self.errors,
                          exit_code=self.exit_code, unmatched_urls=self.unmatched)

    def fetch_descriptions(self, engine_dir, urls, **kwargs):
        self.fetches.append(list(urls))
        self.fetch_kwargs.append(kwargs)
        if self.fetch_error:
            raise self.fetch_error
        return {u: self.descriptions.get(u) for u in urls}


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy(ROOT / "search.example.yml", self.root / "search.yml")
        text = (self.root / "search.yml").read_text(encoding="utf-8")
        (self.root / "engine").mkdir()  # the engine folder stays inside the temporary repo
        text = text.replace("engine_dir: ../scan-engine", "engine_dir: engine")
        text = re.sub(r"(?m)^scan_batch_size:.*$", "scan_batch_size: 1000", text)  # one batch unless a test splits it
        (self.root / "search.yml").write_text(text, encoding="utf-8")
        (self.root / "job_scraper").mkdir()
        (self.root / "config").mkdir()
        shutil.copy(FIXTURES / "scan_companies.yml", self.root / "config" / "scan_companies.yml")
        self.settings = load_settings(self.root / "search.yml")
        self.version = settings_version(self.settings)

    def run_scan(self, engine):
        return scan_pipeline.run(self.root, engine=engine, today=TODAY)

    def seen(self):
        path = self.root / "job_scraper" / "seen_jobs.json"
        if not path.exists():
            return {}
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc.get("seen", doc)

    def dropped_path(self):
        return self.root / "job_scraper" / "dropped_jobs.json"

    def main(self, engine):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scan_pipeline.main(["--root", str(self.root)], engine=engine, today=TODAY)
        return code, out.getvalue(), err.getvalue()


class StoreAndDropTests(RepoCase):
    def test_india_job_with_no_sponsorship_text_is_stored(self):
        j = job(1, "Bengaluru, Karnataka, IN")
        engine = FakeEngine([j], {j.url: "Great role. We offer no visa sponsorship."})
        result = self.run_scan(engine)
        self.assertEqual(len(result["stored_keys"]), 1)
        entry = self.seen()[result["stored_keys"][0]]
        self.assertEqual(entry["market"], "india")
        self.assertIsNone(entry["sponsorship"])
        self.assertEqual(result["sponsorship_drops"], [])

    def test_unknown_market_job_gets_no_sponsorship_verdict(self):
        j = job(1, None)
        result = self.run_scan(FakeEngine([j], {j.url: "No visa sponsorship."}))
        entry = self.seen()[result["stored_keys"][0]]
        self.assertEqual((entry["market"], entry["sponsorship"]), ("unknown", None))

    def test_abroad_refusal_is_dropped_with_reason(self):
        j = job(1, "London, UK", company="Globex")
        engine = FakeEngine([j], {j.url: "We are unable to sponsor visas."})
        result = self.run_scan(engine)
        self.assertEqual(result["stored_keys"], [])
        self.assertEqual(result["dropped"]["sponsorship"], 1)
        self.assertEqual(result["sponsorship_drops"], [{
            "company": "Globex", "title": j.title, "url": j.url, "location": "London, UK"}])
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        entry = record[make_key("Globex", j.title, j.url)]
        self.assertEqual((entry["reason"], entry["version"]), ("sponsorship", self.version))

    def test_abroad_job_keeps_its_sponsorship_verdict(self):
        j = job(1, "London, UK")
        result = self.run_scan(FakeEngine([j], {j.url: "We offer visa sponsorship."}))
        entry = self.seen()[result["stored_keys"][0]]
        self.assertEqual((entry["market"], entry["sponsorship"]), ("abroad", "stated"))

    def test_other_market_is_dropped_for_location(self):
        j = job(1, "Mumbai, India")
        result = self.run_scan(FakeEngine([j], {j.url: "text"}))
        self.assertEqual(result["stored_keys"], [])
        self.assertEqual(result["dropped"]["location"], 1)
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual([e["reason"] for e in record.values()], ["location"])

    def test_no_description_keeps_the_job_and_marks_it(self):
        india, abroad = job(1, "Bengaluru, IN"), job(2, "London, UK")
        result = self.run_scan(FakeEngine([india, abroad], {}))
        self.assertEqual(len(result["stored_keys"]), 2)
        seen = self.seen()
        by_url = {e["url"]: e for e in seen.values()}
        self.assertIs(by_url[india.url]["description_available"], False)
        self.assertIsNone(by_url[india.url]["sponsorship"])
        self.assertIs(by_url[abroad.url]["description_available"], False)
        self.assertEqual(by_url[abroad.url]["sponsorship"], "not_stated")

    def test_stored_fields(self):
        j = job(1, "Bengaluru, IN", posted="2026-12-01", salary_text="$100k")
        result = self.run_scan(FakeEngine([j], {j.url: "A fine job."}))
        entry = self.seen()[result["stored_keys"][0]]
        for field, want in {
            "source": "engine", "portal": "career-ops", "fit": "medium", "status": "new",
            "first_seen": TODAY, "posted_date": "2026-12-01", "deadline": None,
            "salary_text": "$100k", "description_available": True, "url": j.url,
            "company": "Acme", "title": j.title, "location": "Bengaluru, IN",
        }.items():
            self.assertEqual(entry[field], want, field)

    def test_description_timeout_keeps_every_job_and_names_the_phase(self):
        j = job(1, "London, UK")
        slow = EngineError("it took longer than 2 minutes and was stopped while reading 1 job descriptions")
        result = self.run_scan(FakeEngine([j], fetch_error=slow))
        self.assertEqual(len(result["stored_keys"]), 1)
        self.assertTrue(any("while reading 1 job descriptions" in w for w in result["warnings"]))

    def test_description_fetch_failure_keeps_every_job(self):
        j = job(1, "London, UK")
        engine = FakeEngine([j], fetch_error=EngineError("the description fetcher broke"))
        result = self.run_scan(engine)
        self.assertEqual(len(result["stored_keys"]), 1)
        self.assertTrue(any("description fetcher broke" in w for w in result["warnings"]))


class FunnelTests(RepoCase):
    def test_funnel_numbers_add_up_on_a_fake_engine(self):
        jobs = [
            job(1, "Bengaluru, IN"),            # stored
            job(2, "London, UK"),               # stored (stated)
            job(3, "Dubai - UAE"),              # dropped, sponsorship
            job(4, "Mumbai, India"),            # dropped, location
            job(5, None),                       # stored, no description
        ]
        text = {jobs[0].url: "ok", jobs[1].url: "visa sponsorship offered",
                jobs[2].url: "We will not sponsor."}
        result = self.run_scan(FakeEngine(jobs, text, found=240))
        self.assertEqual(result["funnel"], {
            "checked": 240, "in_markets_and_open": 4, "described": 3,
            "past_sponsorship": 3, "past_skills": 3, "stored": 3, "rechecked": 0})
        self.assertEqual(result["dropped"]["location"], 1)
        self.assertEqual(result["dropped"]["sponsorship"], 1)

    def test_funnel_line_format(self):
        f = {"checked": 1240, "in_markets_and_open": 85, "described": 80,
             "past_sponsorship": 70, "past_skills": 41, "stored": 41, "rechecked": 0}
        self.assertEqual(
            scan_pipeline.format_funnel(f),
            "1,240 checked → 85 in your markets → 41 past skills match → ranking 41")


class RepeatTests(RepoCase):
    def test_second_run_stores_nothing_new(self):
        jobs = [job(1, "Bengaluru, IN"), job(2, "London, UK"), job(3, "Mumbai, India")]
        engine = FakeEngine(jobs, {j.url: "text" for j in jobs})
        first = self.run_scan(engine)
        second = self.run_scan(engine)
        self.assertEqual(len(first["stored_keys"]), 2)
        self.assertEqual(second["stored_keys"], [])
        self.assertEqual(second["funnel"]["stored"], 0)
        self.assertEqual(len(self.seen()), 2)
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual(len(record), 1)

    def test_same_role_with_another_link_is_not_shown_again(self):
        first = job(1, "Bengaluru, IN", company="Acme", title="Data Engineer")
        self.run_scan(FakeEngine([first]))
        copy = EngineJob(url="https://boards.greenhouse.test/acme/9", company="Acme",
                         title="Data Engineer", location="Bengaluru, IN", salary_text=None,
                         posted=None, years_label=None)
        result = self.run_scan(FakeEngine([copy]))
        self.assertEqual(result["stored_keys"], [])
        self.assertEqual(result["dropped"]["already_seen"], 1)

    def test_role_in_the_tracker_is_not_stored(self):
        (self.root / "job_search_tracker.csv").write_text(
            "company,role,status\nAcme,Data Engineer,Applied\n", encoding="utf-8")
        j = job(1, "Bengaluru, IN", company="Acme", title="Data Engineer")
        result = self.run_scan(FakeEngine([j]))
        self.assertEqual(result["stored_keys"], [])
        self.assertEqual(result["dropped"]["already_applied"], 1)

    def unknown(self, n):
        return EngineJob(url=f"https://jobs.test/{n}", company=None, title=engine_run.TITLE_UNKNOWN,
                         location=None, salary_text=None, posted=None, years_label=None)

    def test_unknown_title_jobs_are_each_stored_and_counted(self):
        jobs = [self.unknown(77), self.unknown(78)]
        result = self.run_scan(FakeEngine(jobs, unmatched=[j.url for j in jobs]))
        self.assertEqual(len(result["stored_keys"]), 2)
        self.assertEqual({e["title"] for e in self.seen().values()}, {engine_run.TITLE_UNKNOWN})
        self.assertTrue(any(w.startswith("2 jobs kept with an unknown title") for w in result["warnings"]))

    def test_unknown_title_job_in_a_later_run_is_stored_and_a_repeat_is_not(self):
        self.run_scan(FakeEngine([self.unknown(77)], unmatched=["https://jobs.test/77"]))
        later = self.run_scan(FakeEngine([self.unknown(78)], unmatched=["https://jobs.test/78"]))
        self.assertEqual(len(later["stored_keys"]), 1)
        self.assertEqual(len(self.seen()), 2)
        again = self.run_scan(FakeEngine([self.unknown(78)], unmatched=["https://jobs.test/78"]))
        self.assertEqual(again["stored_keys"], [])
        self.assertEqual(again["dropped"]["already_seen"], 1)
        self.assertFalse(any("unknown title" in w for w in again["warnings"]))


class UnknownTitleTests(RepoCase):
    def unknown(self, url, company=None, location=None):
        return EngineJob(url=url, company=company, title=engine_run.TITLE_UNKNOWN,
                         location=location, salary_text=None, posted=None, years_label=None)

    def test_same_digits_on_two_hosts_are_two_jobs(self):
        a, b = self.unknown("https://a.example/jobs/4012345"), self.unknown("https://b.example/jobs/4012345")
        result = self.run_scan(FakeEngine([a, b]))
        self.assertEqual(len(set(result["stored_keys"])), 2)
        self.assertEqual(len(self.seen()), 2)

    def test_a_ranked_entry_survives_a_later_run_with_the_same_digits(self):
        a = self.unknown("https://a.example/jobs/4012345")
        result = self.run_scan(FakeEngine([a]))
        key = result["stored_keys"][0]
        doc = json.loads((self.root / "job_scraper" / "seen_jobs.json").read_text(encoding="utf-8"))
        doc["seen"][key]["status"] = "ranked"
        (self.root / "job_scraper" / "seen_jobs.json").write_text(json.dumps(doc), encoding="utf-8")
        later = self.run_scan(FakeEngine([self.unknown("https://b.example/jobs/4012345")]))
        self.assertEqual(len(later["stored_keys"]), 1)
        self.assertEqual(self.seen()[key]["status"], "ranked")
        self.assertEqual(len(self.seen()), 2)

    def test_row_with_no_title_gets_its_own_warning_cause(self):
        row = self.unknown("https://jobs.test/1", company="Acme", location="Bengaluru, IN")
        link = self.unknown("https://jobs.test/2")
        result = self.run_scan(FakeEngine([row, link], unmatched=[link.url]))
        self.assertIn("1 job kept with an unknown title (the row had no title).", result["warnings"])
        self.assertIn("1 job kept with an unknown title (the scanner listed the link but not its row).",
                      result["warnings"])
        self.assertEqual({e["title"] for e in self.seen().values()}, {engine_run.TITLE_UNKNOWN})

    def test_dropped_unknown_title_uses_the_display_title_everywhere(self):
        j = self.unknown("https://jobs.test/9", company="Globex", location="London, UK")
        code, out, _ = self.main(FakeEngine([j], {j.url: "We cannot sponsor visas."}))
        self.assertIn(f"Dropped for sponsorship: Globex | (title unknown) | {j.url}", out)
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual([e["title"] for e in record.values()], ["(title unknown)"])

    def test_two_dropped_unknown_title_jobs_at_one_company_keep_separate_records(self):
        jobs = [self.unknown(f"https://jobs.test/{n}", "Globex", "London, UK") for n in (1, 2)]
        self.run_scan(FakeEngine(jobs, {j.url: "We cannot sponsor visas." for j in jobs}))
        self.assertEqual(len(json.loads(self.dropped_path().read_text(encoding="utf-8"))), 2)

    def test_rechecked_unknown_title_job_is_stored_with_the_display_title(self):
        item = {"url": "https://jobs.test/60", "title": "(title unknown)", "company": "Initech",
                "location": "Bengaluru, IN", "reason": "skills"}
        dropped_jobs.record_drops(self.dropped_path(), [item], "old-version")
        result = self.run_scan(FakeEngine([], {item["url"]: "Fine."}))
        self.assertEqual(result["rechecked_stored"], 1)
        self.assertEqual([e["title"] for e in self.seen().values()], ["(title unknown)"])
        self.assertEqual(json.loads(self.dropped_path().read_text(encoding="utf-8")), {})


class SkillsGateTests(RepoCase):
    def configure(self, threshold, core=("SQL", "DAX", "Power BI"), secondary=("Tableau",)):
        path = self.root / "search.yml"
        text = path.read_text(encoding="utf-8")
        for key, value in (("skills_core", list(core)), ("skills_secondary", list(secondary)),
                           ("skills_threshold", threshold)):
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {json.dumps(value)}", text, flags=re.MULTILINE)
            self.assertEqual(n, 1, key)
        path.write_text(text, encoding="utf-8")
        self.settings = load_settings(path)
        self.version = settings_version(self.settings)

    def test_null_threshold_passes_everything(self):
        self.configure(None)
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], {j.url: "Pottery and weaving."}))
        self.assertEqual(result["funnel"]["past_skills"], 1)
        self.assertEqual(result["dropped"]["skills"], 0)
        self.assertIsNone(self.seen()[result["stored_keys"][0]]["skills_score"])

    def test_no_description_always_passes(self):
        self.configure(0.99)
        jobs = [job(1, "Bengaluru, IN"), job(2, "London, UK")]
        result = self.run_scan(FakeEngine(jobs, {}))
        self.assertEqual(len(result["stored_keys"]), 2)
        self.assertEqual(result["dropped"]["skills"], 0)
        for entry in self.seen().values():
            self.assertIs(entry["description_available"], False)
            self.assertIsNone(entry["skills_score"])

    def test_html_only_description_counts_as_no_description(self):
        self.configure(0.99)
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], {j.url: "<div> </div><br/>"}))
        self.assertEqual(len(result["stored_keys"]), 1)

    def test_strong_match_passes_whatever_the_title(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN", title="Chief Happiness Officer")
        result = self.run_scan(FakeEngine([j], {j.url: "You will write SQL, DAX and Power BI."}))
        entry = self.seen()[result["stored_keys"][0]]
        self.assertAlmostEqual(entry["skills_score"], 0.75)
        self.assertEqual(result["funnel"]["past_skills"], 1)

    def test_below_threshold_dropped_with_reason(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], {j.url: "We need SQL and pottery."}))
        self.assertEqual(result["stored_keys"], [])
        self.assertEqual(result["dropped"]["skills"], 1)
        f = result["funnel"]
        self.assertEqual((f["past_sponsorship"], f["past_skills"], f["stored"]), (1, 0, 0))
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        (entry,) = record.values()
        self.assertEqual((entry["reason"], entry["version"]), ("skills", self.version))
        self.assertEqual(entry["matched_core"], ["SQL"])

    def test_score_equal_to_threshold_passes(self):
        self.configure(0.25)
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], {j.url: "SQL, SQL."}))
        self.assertAlmostEqual(0.75 / 3, 0.25)
        self.assertEqual(len(result["stored_keys"]), 1)

    def test_skills_drops_of_unknown_title_jobs_keep_separate_records(self):
        self.configure(0.9)
        jobs = [job(n, "Bengaluru, IN", title=engine_run.TITLE_UNKNOWN, company="Globex") for n in (1, 2)]
        self.run_scan(FakeEngine(jobs, {j.url: "Nothing relevant." for j in jobs}))
        self.assertEqual(len(json.loads(self.dropped_path().read_text(encoding="utf-8"))), 2)

    def test_settings_change_rechecks_a_skills_drop_once_and_stores_it(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        text = {j.url: "We need SQL and pottery."}
        self.run_scan(FakeEngine([j], text))
        self.assertEqual(self.seen(), {})
        self.configure(0.2)  # a looser threshold: new settings version
        result = self.run_scan(FakeEngine([], text))
        self.assertEqual((result["funnel"]["rechecked"], result["rechecked_stored"]), (1, 1))
        self.assertEqual(json.loads(self.dropped_path().read_text(encoding="utf-8")), {})
        self.assertEqual(self.run_scan(FakeEngine([], text))["funnel"]["rechecked"], 0)

    def test_a_job_stored_by_a_settings_recheck_is_unchecked_for_liveness(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        text = {j.url: "We need SQL and pottery."}
        self.run_scan(FakeEngine([j], text))
        self.configure(0.2)
        self.run_scan(FakeEngine([], text))
        (entry,) = self.seen().values()
        self.assertIs(entry["liveness_checked"], False)

    def test_with_frequent_settings_changes_no_drop_is_repeated_before_all_are_rechecked(self):
        records = [{**scan_pipeline._record({**vars(job(i, "London, UK"))}), "reason": "skills",
                    "key": scan_pipeline._drop_key({**vars(job(i, "London, UK"))})} for i in range(400)]
        dropped_jobs.record_drops(self.dropped_path(), records, "old-version")
        text = {r["url"]: "pottery" for r in records}
        touched = {}
        for change in range(3):
            self.configure(0.9 + change / 100)  # nothing passes: each recheck re-drops and stamps
            engine = FakeEngine([], text)
            self.run_scan(engine)
            room = int(scan_pipeline.RECHECK_BUDGET / engine_run.DESCRIPTION_SECONDS_PER_LINK)
            for url in engine.fetches[0]:
                touched[url] = touched.get(url, 0) + 1
            if change < 2:  # until every drop has had a turn, none gets a second one
                self.assertEqual(len(touched), (change + 1) * room)
                self.assertEqual(max(touched.values()), 1)
        self.assertEqual(len(touched), 400)

    def test_a_recheck_whose_descriptions_timed_out_leaves_the_drop_due(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        text = {j.url: "We need SQL and pottery."}
        self.run_scan(FakeEngine([j], text))
        self.configure(0.2)
        slow = EngineError("it took longer than 2 minutes and was stopped while reading 1 job descriptions")
        result = self.run_scan(FakeEngine([], fetch_error=slow))
        self.assertTrue(any("while reading 1 job descriptions" in w for w in result["warnings"]))
        self.assertEqual(self.seen(), {})
        kept = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(result["funnel"]["rechecked"], 0)
        # the next scan, with working descriptions, still finds it due
        again = self.run_scan(FakeEngine([], text))
        self.assertEqual(again["funnel"]["rechecked"], 1)

    def test_recheck_that_still_fails_skills_is_stamped_and_not_due_again(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        text = {j.url: "We need SQL and pottery."}
        self.run_scan(FakeEngine([j], text))
        self.configure(0.6)
        first = self.run_scan(FakeEngine([], text))
        self.assertEqual((first["funnel"]["rechecked"], first["rechecked_stored"]), (1, 0))
        self.assertEqual(self.run_scan(FakeEngine([], text))["funnel"]["rechecked"], 0)

    def test_score_at_the_rounded_threshold_passes(self):
        core = [f"core{n}" for n in range(5)]
        secondary = [f"sec{n}" for n in range(5)]
        self.configure(0.45, core=core, secondary=secondary)  # raw float is 0.44999999999999996
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], {j.url: "core0 core1 sec0 sec1 sec2"}))
        self.assertEqual(len(result["stored_keys"]), 1)
        self.assertEqual(self.seen()[result["stored_keys"][0]]["skills_score"], 0.45)

    def test_markup_only_description_is_not_counted_as_described(self):
        self.configure(0.99)
        jobs = [job(1, "Bengaluru, IN"), job(2, "London, UK")]
        result = self.run_scan(FakeEngine(jobs, {j.url: "<div> </div><br/>&nbsp;" for j in jobs}))
        self.assertEqual(result["funnel"]["described"], 0)
        self.assertEqual(result["funnel"]["stored"], 2)
        for entry in self.seen().values():
            self.assertIs(entry["description_available"], False)
        self.assertEqual(self.seen()[make_key("Acme", jobs[1].title, jobs[1].url)]["sponsorship"],
                         "not_stated")

    def test_recheck_that_still_fails_refreshes_matched_core(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        text = {j.url: "We need SQL and pottery."}
        self.run_scan(FakeEngine([j], text))
        key = make_key("Acme", j.title, j.url)
        record = lambda: json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual(record()[key]["matched_core"], ["SQL"])
        self.configure(0.9, core=("SQL", "pottery", "DAX"))
        self.run_scan(FakeEngine([], text))
        self.assertEqual(record()[key]["matched_core"], ["SQL", "pottery"])
        self.assertEqual(record()[key]["version"], self.version)

    def test_fetch_failure_warning_names_both_checks(self):
        self.configure(0.5)
        j = job(1, "Bengaluru, IN")
        result = self.run_scan(FakeEngine([j], fetch_error=EngineError("down")))
        self.assertTrue(any("without the sponsorship and skills checks" in w for w in result["warnings"]))
        self.assertEqual(len(result["stored_keys"]), 1)


class RecheckTests(RepoCase):
    def drop_skills(self, version, **kw):
        item = {"url": "https://jobs.test/50", "title": "Analytics Engineer",
                "company": "Initech", "location": "Bengaluru, IN", "reason": "skills"}
        item.update(kw)
        dropped_jobs.record_drops(self.dropped_path(), [item], version)
        return make_key(item["company"], item["title"], item["url"])

    def test_due_entry_that_passes_is_stored_cleared_and_counted(self):
        key = self.drop_skills("old-version")
        url = "https://jobs.test/50"
        engine = FakeEngine([], {url: "Fine."})
        result = self.run_scan(engine)
        self.assertEqual(result["funnel"]["rechecked"], 1)
        self.assertEqual(result["rechecked_stored"], 1)
        self.assertEqual(result["stored_total"], 1)
        for field in ("in_markets_and_open", "described", "past_sponsorship", "past_skills", "stored"):
            self.assertEqual(result["funnel"][field], 0, field)
        self.assertEqual(result["stored_keys"], [key])
        self.assertEqual(self.seen()[key]["source"], "engine")
        self.assertNotIn(key, json.loads(self.dropped_path().read_text(encoding="utf-8")))
        self.assertEqual(engine.scans, 1)

    def test_a_due_board_drop_is_not_rechecked_or_stored_by_the_engine_recheck(self):
        item = {"url": "https://www.linkedin.com/jobs/view/1", "title": "Analytics Engineer",
                "company": "Initech", "location": "Bengaluru, IN", "reason": "skills", "source": "board"}
        dropped_jobs.record_drops(self.dropped_path(), [item], "old-version")
        key = make_key(item["company"], item["title"], item["url"])
        engine = FakeEngine([], {item["url"]: "Fine."})
        result = self.run_scan(engine)
        self.assertEqual((result["funnel"]["rechecked"], result["rechecked_stored"]), (0, 0))
        self.assertEqual(self.seen(), {})
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual(record[key]["version"], "old-version")  # still due for the board filter

    def test_an_untagged_drop_still_counts_as_an_engine_drop(self):
        key = self.drop_skills("old-version")
        result = self.run_scan(FakeEngine([], {"https://jobs.test/50": "Fine."}))
        self.assertEqual(result["stored_keys"], [key])

    def test_cli_prints_the_recheck_on_its_own_line(self):
        self.drop_skills("old-version")
        _, out, _ = self.main(FakeEngine([], {"https://jobs.test/50": "Fine."}))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("0 checked → 0 in your markets"))
        self.assertEqual(lines[1], "Re-checked 1 earlier drops after a settings change, 1 now stored")

    def test_engine_error_after_a_recheck_still_reports_the_recheck(self):
        self.drop_skills("old-version")
        engine = FakeEngine(error=EngineError("scanner crashed", startup=True))
        engine.descriptions = {"https://jobs.test/50": "Fine."}
        code, out, err = self.main(engine)
        self.assertEqual(code, 1)
        self.assertIn("Re-checked 1 earlier drops after a settings change, 1 now stored", err)
        self.assertEqual(len(self.seen()), 1)

    def test_due_entry_that_fails_again_is_stamped_and_not_due_twice(self):
        key = self.drop_skills("old-version", location="Mumbai, India")
        result = self.run_scan(FakeEngine([]))
        self.assertEqual(result["funnel"]["rechecked"], 1)
        self.assertEqual(result["stored_keys"], [])
        record = json.loads(self.dropped_path().read_text(encoding="utf-8"))
        self.assertEqual(record[key]["version"], self.version)
        self.assertEqual(record[key]["reason"], "location")
        again = self.run_scan(FakeEngine([]))
        self.assertEqual(again["funnel"]["rechecked"], 0)

    def test_settings_change_rechecks_once(self):
        self.drop_skills("old-version", url="https://jobs.test/51", location="Mumbai, India")
        self.drop_skills("old-version", url="https://jobs.test/52", title="BI Lead", location=None)
        # a location drop is not due; two skills drops are
        first = self.run_scan(FakeEngine([]))
        second = self.run_scan(FakeEngine([]))
        self.assertEqual((first["funnel"]["rechecked"], second["funnel"]["rechecked"]), (2, 0))


class FailureTests(RepoCase):
    def test_engine_error_returns_exit_1_and_message(self):
        err = EngineError("Node.js was not found; install Node 22.13 or newer",
                          exit_code=127, stderr_tail="line one\nline two", startup=True)
        code, out, errtext = self.main(FakeEngine(error=err))
        self.assertEqual(code, 1)
        self.assertIn("Node.js was not found", errtext)
        self.assertIn("line two", errtext)
        self.assertNotIn("checked", out)
        self.assertEqual(self.seen(), {})

    def test_unreadable_pipeline_file_reports_the_lost_jobs_and_still_exits_zero(self):
        partial = ScanResult(
            receipt={"version": RECEIPT_VERSION, "added_urls": ["a", "b", "c"]},
            jobs=[], failed_boards=[], errors=[], exit_code=0)
        err = EngineError("the scanner's pipeline file could not be read", partial)
        code, out, errtext = self.main(FakeEngine(error=err))
        self.assertEqual(code, 0)
        self.assertIn("3 jobs", out)
        self.assertIn("could not be read", out)

    def test_failed_boards_are_reported_not_hidden(self):
        j = job(1, "Bengaluru, IN")
        boards = [{"company": "Globex", "reason": "HTTP 503", "kind": "http"}]
        engine = FakeEngine([j], failed_boards=boards, exit_code=2,
                            errors=[{"company": "Globex", "error": "HTTP 503"}])
        code, out, errtext = self.main(engine)
        self.assertEqual(code, 0)
        self.assertIn("Failed board: Globex | HTTP 503", out)
        self.assertTrue(out.startswith("1 checked → 1 in your markets"))
        payload = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(payload["failed_boards"], boards)
        self.assertEqual(payload["errors"], ["Globex: HTTP 503"])

    def test_error_without_a_failed_board_gets_its_own_line(self):
        engine = FakeEngine([], exit_code=2, errors=[{"company": "Initech", "error": "bad JSON"}])
        _, out, _ = self.main(engine)
        self.assertIn("Scanner error: Initech: bad JSON", out)
        self.assertNotIn("Scanner error: Globex", out)

    def test_nothing_checked_with_failed_boards_is_not_presented_as_a_quiet_scan(self):
        boards = [{"company": "Globex", "reason": "HTTP 503", "kind": "http"}]
        code, out, _ = self.main(FakeEngine([], found=0, failed_boards=boards, exit_code=2))
        self.assertEqual(code, 0)
        self.assertIn("Warning: the scanner checked no postings", out)

    def test_other_non_zero_exit_code_is_named_in_a_warning(self):
        code, out, _ = self.main(FakeEngine([], exit_code=3))
        self.assertEqual(code, 0)
        self.assertIn("exit code 3", out)

    def test_exit_code_2_alone_is_a_normal_run(self):
        result = self.run_scan(FakeEngine([], exit_code=2))
        self.assertFalse(any("exit code" in w for w in result["warnings"]))

    def test_missing_search_yml_is_a_one_line_error(self):
        (self.root / "search.yml").unlink()
        code, out, errtext = self.main(FakeEngine())
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("search.yml", errtext)
        self.assertNotIn("Traceback", errtext)
        self.assertEqual(len(errtext.strip().splitlines()), 1)

    def test_bad_settings_key_is_a_one_line_error(self):
        path = self.root / "search.yml"
        path.write_text(path.read_text(encoding="utf-8").replace("\nskills_threshold:", "\nskills_thresh:", 1),
                        encoding="utf-8")
        code, _, errtext = self.main(FakeEngine())
        self.assertEqual(code, 1)
        self.assertIn("skills_threshold", errtext)
        self.assertNotIn("Traceback", errtext)

    def test_corrupt_job_store_stops_before_the_engine_runs(self):
        (self.root / "job_scraper" / "seen_jobs.json").write_text("{nope", encoding="utf-8")
        engine = FakeEngine([job(1, "Bengaluru, IN")])
        code, _, errtext = self.main(engine)
        self.assertEqual(code, 1)
        self.assertIn("seen_jobs.json", errtext)
        self.assertEqual(engine.scans, 0)


class OrderTests(RepoCase):
    def test_a_store_failure_leaves_no_drop_record(self):
        jobs = [job(1, "Bengaluru, IN"), job(2, "Mumbai, India")]
        original = scan_pipeline.save_state
        scan_pipeline.save_state = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        self.addCleanup(setattr, scan_pipeline, "save_state", original)
        with self.assertRaises(OSError):
            self.run_scan(FakeEngine(jobs))
        self.assertFalse(self.dropped_path().exists())


class CliOutputTests(RepoCase):
    def test_output_is_funnel_then_sections_then_json(self):
        jobs = [job(1, "Bengaluru, IN"), job(2, "London, UK", company="Globex")]
        engine = FakeEngine(jobs, {jobs[1].url: "We cannot sponsor."}, found=500)
        code, out, _ = self.main(engine)
        lines = out.strip().splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(
            lines[0], "500 checked → 2 in your markets → 1 past skills match → ranking 1")
        self.assertIn(f"Dropped for sponsorship: Globex | {jobs[1].title} | {jobs[1].url}", lines)
        payload = json.loads(lines[-1])
        self.assertEqual(payload["funnel"]["stored"], 1)
        self.assertEqual(len(payload["sponsorship_drops"]), 1)


class TitleWatchTests(RepoCase):
    """Survivors that match no title family are counted; every third scan lists them."""

    def setUp(self):
        super().setUp()
        self.configure(0.1)

    def configure(self, threshold):
        path = self.root / "search.yml"
        text = path.read_text(encoding="utf-8")
        for key, value in (("skills_core", ["SQL"]), ("skills_threshold", threshold)):
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {json.dumps(value)}", text, flags=re.MULTILINE)
            self.assertEqual(n, 1, key)
        path.write_text(text, encoding="utf-8")

    def watch(self):
        path = self.root / "job_scraper" / "title_watch.json"  # absent until a title is noted
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def engine(self, titles, start, description="We use SQL daily."):
        jobs = [job(start + i, "Bengaluru, Karnataka, IN", company=f"Co{start + i}", title=t)
                for i, t in enumerate(titles)]
        return FakeEngine(jobs, {j.url: description for j in jobs} if description else {})

    def scan(self, *titles, start=1):
        return self.run_scan(self.engine(titles, start))

    def test_job_without_a_score_is_not_counted(self):
        self.scan("Chief Of Staff", start=1)  # scored
        self.run_scan(self.engine(["No Text Lead"], 5, description=None))  # no description
        self.configure(None)
        self.run_scan(self.engine(["No Threshold Lead"], 9))  # gate off
        self.assertEqual(sorted(k for k in self.watch() if k != "_meta"), ["chief of staff"])

    def test_survivors_outside_the_families_are_counted(self):
        result = self.scan("Analytics Lead", "Senior Analyst", "Analytics Lead")
        self.assertEqual(self.watch()["analytics lead"]["count"], 2)
        self.assertNotIn("senior analyst", self.watch())  # "Analyst" is a family
        self.assertNotIn("title_report", result)

    def test_dropped_jobs_are_not_counted(self):
        j = job(1, "London, UK", title="Analytics Lead")
        self.run_scan(FakeEngine([j], {j.url: "We are unable to sponsor visas. SQL."}))
        self.assertNotIn("analytics lead", self.watch())

    def test_scan_notes_titles_but_leaves_the_run_counter_to_filter(self):
        for start in (1, 10, 20):
            self.scan("Analytics Lead", start=start)
        self.assertEqual(self.watch()["analytics lead"]["count"], 3)
        self.assertNotIn("_meta", self.watch())

    def test_unknown_title_is_not_counted(self):
        j = job(1, "Bengaluru, Karnataka, IN", title=engine_run.TITLE_UNKNOWN)
        self.run_scan(FakeEngine([j], {j.url: "We use SQL daily."}))
        self.assertEqual([k for k in self.watch() if k != "_meta"], [])

    def test_corrupt_record_warns_and_keeps_the_scan(self):
        (self.root / "job_scraper" / "title_watch.json").write_text("{nope", encoding="utf-8")
        result = self.scan("Analytics Lead")
        self.assertEqual(len(result["stored_keys"]), 1)
        self.assertTrue(any("title watch was skipped" in w for w in result["warnings"]))

    def test_cli_no_longer_prints_a_title_report(self):
        for start in (1, 10):
            self.scan("Analytics Lead", start=start)
        code, out, _ = self.main(self.engine(["Analytics Lead"], 30))
        self.assertEqual(code, 0)
        self.assertNotIn("New titles that passed", out)
        self.assertNotIn("\u2014", out)


class BatchEngine(FakeEngine):
    """Each run_scan call is one batch: it records the sources written for it and plays the next step."""

    def __init__(self, steps, descriptions=None, clock=None):
        super().__init__([], descriptions)
        self.steps, self.clock, self.batches = list(steps), clock, []

    def run_scan(self, engine_dir, **kwargs):
        self.scan_kwargs.append(kwargs)
        import yaml
        portals = yaml.safe_load((Path(engine_dir) / "portals.yml").read_text(encoding="utf-8"))
        self.batches.append([c["name"] for c in portals["tracked_companies"]])
        step = self.steps.pop(0) if self.steps else {}
        if self.clock is not None:
            self.clock[0] += step.get("seconds", 1)
        if step.get("error"):
            raise step["error"]
        jobs = step.get("jobs", [])
        receipt = {"version": RECEIPT_VERSION, "found": step.get("found", len(jobs)),
                   "added_urls": [j.url for j in jobs]}
        return ScanResult(receipt=receipt, jobs=list(jobs), failed_boards=step.get("failed_boards", []),
                          errors=[], exit_code=step.get("exit_code", 0))


class BatchCase(RepoCase):
    def set_batching(self, size, minutes=10):
        path = self.root / "search.yml"
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"(?m)^scan_batch_size:.*$", f"scan_batch_size: {size}", text)
        text = re.sub(r"(?m)^scan_soft_minutes:.*$", f"scan_soft_minutes: {minutes}", text)
        path.write_text(text, encoding="utf-8")

    def total_sources(self):
        return len(engine_config.enabled_sources(load_settings(self.root / "search.yml"), self.root))

    def pointer(self):
        path = self.root / "job_scraper" / "scan_rotation.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def sorted_names(self):
        sources = engine_config.enabled_sources(load_settings(self.root / "search.yml"), self.root)
        return sorted((c["name"] for c in sources), key=scan_rotation.order_key)

    def timed(self, engine_clock=None):
        """Run with a fake clock so a batch can take as long as the test says."""
        clock = engine_clock if engine_clock is not None else [1000.0]
        return clock, unittest.mock.patch("scan_pipeline.time.monotonic", lambda: clock[0])


class NoInScanCheckTests(RepoCase):
    def test_every_stored_job_is_marked_for_rank_to_check(self):
        self.run_scan(FakeEngine([job(1, "London, UK"), job(2, "Bengaluru, IN")]))
        flags = [e["liveness_checked"] for e in self.seen().values()]
        self.assertEqual(flags, [False, False])

    def test_the_cli_says_who_checks_open_postings(self):
        code, out, _ = self.main(FakeEngine([]))
        self.assertEqual(code, 0)
        self.assertIn("Open-posting check: /rank checks each job just before it scores it.", out.splitlines())

    def test_the_default_batch_size_reads_every_source_in_one_batch_here(self):
        result = self.run_scan(FakeEngine([]))
        c = result["coverage"]
        self.assertEqual(c["read"], c["total"])
        self.assertTrue(scan_pipeline.format_coverage({**c, "seconds": 90}).startswith(
            f"Read all {c['total']} sources in 2 min"))


class BatchTests(BatchCase):
    def test_a_finished_batch_is_stored_even_when_a_later_one_is_stopped(self):
        total = self.total_sources()
        self.set_batching(total // 3 + 1)
        a, b = job(1, "London, UK"), job(2, "Bengaluru, IN")
        stopped = EngineError("the scan took longer than 2 minutes and was stopped while reading job boards (3 of 20 done)")
        clock, patch = self.timed()
        engine = BatchEngine([{"jobs": [a]}, {"error": stopped}, {"jobs": [b]}], clock=clock)
        with patch:
            result = self.run_scan(engine)
        self.assertEqual(len(result["stored_keys"]), 2)
        self.assertEqual(len(self.seen()), 2)
        self.assertTrue(any("were not read" in w and "while reading job boards" in w
                            for w in result["warnings"]))
        self.assertLess(result["coverage"]["read"], result["coverage"]["total"])
        self.assertEqual(result["funnel"]["checked"], 2)

    def test_each_batch_gets_only_its_own_sources_and_never_verify(self):
        total = self.total_sources()
        self.set_batching(total // 2 + 1)
        engine = BatchEngine([{}, {}])
        self.run_scan(engine)
        self.assertEqual(len(engine.batches), 2)
        self.assertEqual(sum(len(b) for b in engine.batches), total)
        self.assertFalse(set(engine.batches[0]) & set(engine.batches[1]))
        for kwargs in engine.scan_kwargs:
            self.assertNotIn("verify_seconds", kwargs)

    def test_the_soft_limit_stops_new_batches_keeps_results_and_exits_zero(self):
        total = self.total_sources()
        self.set_batching(total // 4 + 1)
        clock, patch = self.timed()
        jobs = [job(n, "London, UK") for n in range(4)]
        engine = BatchEngine([{"jobs": [j], "seconds": 250} for j in jobs], clock=clock)
        with patch:
            code, out, _ = self.main(engine)
        self.assertEqual(code, 0)
        self.assertEqual(len(engine.batches), 2)  # 500 s used, a third would need about 250 s of the 100 left
        self.assertEqual(len(self.seen()), 2)
        read = sum(len(b) for b in engine.batches)
        self.assertIn(f"Read {read} of {total} sources in 8 min. The next scan starts with the other {total - read}.",
                      out.splitlines())

    def test_the_next_scan_resumes_where_the_last_stopped_and_wraps(self):
        total = self.total_sources()
        size = total // 4 + 1
        self.set_batching(size)
        names = self.sorted_names()
        clock, patch = self.timed()
        first = BatchEngine([{"seconds": 250}] * 4, clock=clock)
        with patch:
            self.run_scan(first)
        self.assertEqual(self.pointer()["next_source"], names[2 * size])
        second = BatchEngine([{}] * 4)
        self.run_scan(second)
        by_order = [sorted(b, key=scan_rotation.order_key) for b in second.batches]
        self.assertEqual(by_order[0][0], names[2 * size])
        wrapped = [n for b in by_order for n in b]
        self.assertEqual(sorted(wrapped), sorted(names))
        self.assertEqual(wrapped[-1], names[2 * size - 1])

    def test_a_hung_batch_is_skipped_with_all_its_sources_named_and_the_scan_moves_on(self):
        total = self.total_sources()
        self.set_batching(total // 3 + 1)
        hang = EngineError("the scan took longer than 3 minutes and was stopped while reading job boards (4 of 20 done)")
        engine = BatchEngine([{}, {"error": hang}, {}])
        result = self.run_scan(engine)
        stopped = sorted(engine.batches[1], key=scan_rotation.order_key)
        warning = next(w for w in result["warnings"] if "were not read" in w)
        for name in stopped:
            self.assertIn(name, warning)
        self.assertIn(f"{stopped[0]} and {len(stopped) - 1} more:", warning)
        self.assertEqual(len(engine.batches), 3)  # the batch after the stopped one was still read
        groups = scan_rotation.load_state(self.root)["suspects"]
        self.assertEqual([g["names"] for g in groups], [stopped])

    def test_an_engine_that_cannot_start_fails_the_scan_with_the_reason(self):
        total = self.total_sources()
        self.set_batching(total // 2 + 1)
        why = EngineError("the scan engine folder was not found: /x", startup=True)
        code, out, err = self.main(BatchEngine([{"error": why}, {"error": why}]))
        self.assertEqual(code, 1)
        self.assertIn("Scan failed: the scan engine folder was not found", err)

    def test_batches_that_all_stop_still_show_the_funnel_and_coverage_and_exit_zero(self):
        total = self.total_sources()
        self.set_batching(total // 2 + 1)
        stopped = EngineError("the scan took longer than 5 minutes and was stopped while reading job boards")
        code, out, err = self.main(BatchEngine([{"error": stopped}, {"error": stopped}]))
        self.assertEqual(code, 0)
        self.assertIn("0 checked", out)
        self.assertIn(f"Read 0 of {total} sources", out)
        self.assertTrue(any(l.startswith("Warning: these sources were not read") for l in out.splitlines()))
        self.assertNotIn("Scan failed", err)
        self.assertIsNotNone(self.pointer())  # the place is kept

    def test_when_every_batch_hangs_the_scan_stops_near_the_soft_limit_and_says_why(self):
        total = self.total_sources()
        self.set_batching(total // 6 + 1)
        clock, patch = self.timed()
        start = clock[0]
        caps = []

        class Hang(BatchEngine):
            def run_scan(self, engine_dir, **kwargs):
                caps.append(kwargs["timeout"])
                clock[0] += kwargs["timeout"]
                raise EngineError("the scan took longer than 9 minutes and was stopped")
        with patch:
            code, out, err = self.main(Hang([], clock=clock))
        self.assertEqual(code, 0)
        self.assertIn("were not read", out)
        self.assertLessEqual(clock[0] - start, 600 + scan_pipeline.MIN_BATCH_START)
        self.assertLess(len(caps), 6)

    def test_every_source_outside_a_hung_batch_is_read_within_a_few_scans(self):
        total = self.total_sources()
        size = total // 6 + 1
        self.set_batching(size)
        names = self.sorted_names()
        hang = names[size]  # the first source of the second batch hangs for ever
        clock, patch = self.timed()
        read = set()

        class Play(BatchEngine):
            def run_scan(self, engine_dir, **kwargs):
                import yaml
                batch = [c["name"] for c in yaml.safe_load(
                    (Path(engine_dir) / "portals.yml").read_text(encoding="utf-8"))["tracked_companies"]]
                if hang in batch:
                    clock[0] += kwargs["timeout"]
                    raise EngineError("stopped")
                clock[0] += 200
                read.update(batch)
                return ScanResult(receipt={"version": RECEIPT_VERSION, "found": 1, "added_urls": []},
                                  jobs=[], failed_boards=[], errors=[], exit_code=0)
        hung_batch = set(names[size:2 * size])
        for _ in range(12):
            with patch:
                self.run_scan(Play([], clock=clock))
        never = set(names) - read
        self.assertIn(hang, never)
        self.assertTrue(never <= hung_batch, sorted(never - hung_batch))

    def play_scans(self, scans, good_seconds, size):
        """Scan repeatedly; the second batch's first source hangs for ever. Returns (read, hung tries per scan)."""
        self.set_batching(size)
        names = self.sorted_names()
        hang = names[size]
        clock, patch = self.timed()
        read, tries = set(), []

        class Play(BatchEngine):
            def run_scan(inner, engine_dir, **kwargs):
                import yaml
                batch = [c["name"] for c in yaml.safe_load(
                    (Path(engine_dir) / "portals.yml").read_text(encoding="utf-8"))["tracked_companies"]]
                if hang in batch:
                    tries[-1] += 1
                    clock[0] += kwargs["timeout"]
                    raise EngineError("stopped")
                clock[0] += good_seconds
                read.update(batch)
                return ScanResult(receipt={"version": RECEIPT_VERSION, "found": 1, "added_urls": []},
                                  jobs=[], failed_boards=[], errors=[], exit_code=0)
        seen_after = []
        for _ in range(scans):
            tries.append(0)
            with patch:
                self.run_scan(Play([], clock=clock))
            seen_after.append(set(read))
        return names, hang, seen_after, tries

    def test_healthy_sources_next_to_a_hung_one_are_all_read_when_scans_are_fast(self):
        names, hang, read_after, tries = self.play_scans(12, 20, 25)
        self.assertEqual(set(names) - read_after[-1], {hang})
        self.assertLessEqual(max(tries), 1)  # the hung source costs one short try per scan at most
        self.assertGreaterEqual(sum(tries), 3)  # and it is tried again, not forgotten
        self.assertEqual(set(names) - read_after[8] - {hang}, set())  # all healthy ones read early

    def test_healthy_sources_next_to_a_hung_one_are_all_read_when_scans_are_slow(self):
        names, hang, read_after, tries = self.play_scans(20, 200, 25)
        self.assertEqual(set(names) - read_after[-1], {hang})
        self.assertLessEqual(max(tries), 1)
        self.assertGreaterEqual(sum(tries), 2)
        self.assertLessEqual(sum(tries[10:]), 5)  # once isolated, not retried on every scan

    def run_with(self, scans, behave, size, minutes=10):
        """Scan `scans` times; behave(batch_names, cap) -> ("read", seconds) or ("stop",)."""
        self.set_batching(size, minutes)
        clock, patch = self.timed()
        log = []

        class Play(BatchEngine):
            def run_scan(inner, engine_dir, **kwargs):
                import yaml
                batch = [c["name"] for c in yaml.safe_load(
                    (Path(engine_dir) / "portals.yml").read_text(encoding="utf-8"))["tracked_companies"]]
                step = behave(batch, kwargs["timeout"])
                if step[0] == "stop":
                    clock[0] += kwargs["timeout"]
                    log.append(("stop", batch, kwargs["timeout"], len(per_scan) - 1))
                    raise EngineError("stopped")
                clock[0] += step[1]
                log.append(("read", batch, step[1], len(per_scan) - 1))
                return ScanResult(receipt={"version": RECEIPT_VERSION, "found": 1, "added_urls": []},
                                  jobs=[], failed_boards=[], errors=[], exit_code=0)
        per_scan = []
        for _ in range(scans):
            per_scan.append(None)
            with patch:
                self.run_scan(Play([], clock=clock))
        return log

    def test_a_slow_healthy_source_that_once_stopped_is_still_read(self):
        size = 25
        names = self.sorted_names()
        slow = names[3]  # needs 240 s on its own, like a big Workday board

        def behave(batch, cap):
            need = 30 + (240 if slow in batch else 0)
            if slow in batch and len(batch) == size and not hasattr(behave, "failed"):
                behave.failed = True
                return ("stop",)  # a one-off stop puts its batch under suspicion
            return ("read", need) if need <= cap else ("stop",)
        log = self.run_with(6, behave, size)
        read = {n for kind, b, _, _ in log if kind == "read" for n in b}
        self.assertIn(slow, read)

    def test_a_dead_source_is_tried_with_growing_gaps_but_at_least_every_eight_scans(self):
        size = 25
        names = self.sorted_names()
        dead = names[3]
        log = self.run_with(40, lambda b, cap: ("stop",) if dead in b else ("read", 5), size)
        solo = [scan for kind, b, _, scan in log if b == [dead]]
        gaps = [b - a for a, b in zip(solo, solo[1:])]
        self.assertGreaterEqual(len(solo), 4)
        self.assertEqual(gaps, sorted(gaps))  # the wait never shrinks
        self.assertLessEqual(max(gaps), 8)
        self.assertEqual(gaps[-1], 8)
        self.assertGreaterEqual(gaps[1], 2)

    def test_the_healthy_companion_of_two_hung_sources_is_read_soon(self):
        size = 25
        names = self.sorted_names()
        hung = {names[2], names[22]}
        healthy_pal = names[12]
        log = self.run_with(12, lambda b, cap: ("stop",) if hung & set(b) else ("read", 20), size)
        first = next((scan for kind, b, _, scan in log if kind == "read" and healthy_pal in b), None)
        self.assertIsNotNone(first)
        self.assertLessEqual(first, 8)

    def test_a_stop_with_little_time_left_is_not_held_against_the_batch(self):
        total = self.total_sources()
        self.set_batching(total // 3 + 1, minutes=10)
        names = self.sorted_names()
        clock, patch = self.timed()
        # the first batch uses 250 s, so the next one is given 290 s: less than 300
        engine = BatchEngine([{"seconds": 250}, {"error": EngineError("stopped"), "seconds": 150}], clock=clock)
        with patch:
            self.run_scan(engine)
        self.assertEqual(len(engine.batches), 2)  # the second batch did start, and stopped
        self.assertLess(engine.scan_kwargs[1]["timeout"], scan_pipeline.SLOW_SOURCE_CAP)
        state = scan_rotation.load_state(self.root)
        self.assertEqual(state["suspects"], [])
        self.assertTrue(state["held"])
        self.assertEqual(self.pointer()["next_source"], names[total // 3 + 1])  # first in line next time

    def test_a_damaged_pointer_file_does_not_stop_the_scan(self):
        (self.root / "job_scraper" / "scan_rotation.json").write_text('{"suspects": 5}', encoding="utf-8")
        result = self.run_scan(FakeEngine([]))
        self.assertTrue(any("scan_rotation.json could not be read" in w for w in result["warnings"]))
        self.assertEqual(result["coverage"]["read"], result["coverage"]["total"])
        self.assertEqual(scan_rotation.load_state(self.root)["damaged"], False)  # rewritten

    def test_a_hung_batch_does_not_make_the_pointer_stay_on_it(self):
        total = self.total_sources()
        size = total // 6 + 1
        self.set_batching(size)
        names = self.sorted_names()
        self.set_batching(size, minutes=20)
        clock, patch = self.timed()
        hang = EngineError("stopped")
        engine = BatchEngine([{"seconds": 400}, {"error": hang, "seconds": 100}, {"seconds": 400}], clock=clock)
        with patch:
            self.run_scan(engine)
        self.assertEqual(self.pointer()["next_source"], names[3 * size])

    def test_the_place_is_saved_after_every_batch(self):
        total = self.total_sources()
        self.set_batching(total // 3 + 1)
        seen_pointers = []

        class Watch(BatchEngine):
            def run_scan(inner, engine_dir, **kwargs):
                seen_pointers.append(self.pointer())
                return super().run_scan(engine_dir, **kwargs)
        self.run_scan(Watch([{}, {}, {}]))
        self.assertIsNone(seen_pointers[0])
        self.assertIsNotNone(seen_pointers[1])
        self.assertNotEqual(seen_pointers[1]["next_source"], seen_pointers[2]["next_source"])

    def test_a_batch_where_every_board_failed_is_not_counted_as_read(self):
        total = self.total_sources()
        self.set_batching(total // 2 + 1)
        board = {"company": "Acme", "reason": "HTTP 404"}
        engine = BatchEngine([{"found": 0, "failed_boards": [board]}, {}])
        result = self.run_scan(engine)
        self.assertLess(result["coverage"]["read"], total)
        groups = scan_rotation.load_state(self.root)["suspects"]
        self.assertEqual([sorted(g["names"]) for g in groups], [sorted(engine.batches[0])])

    def test_a_scan_where_every_board_failed_leaves_the_rotation_as_it_was(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        names = self.sorted_names()
        saved = {"next_source": names[size], "suspects": [{"names": [names[4]], "fails": 1, "tried": 7, "scan": 5}],
                 "progress": 40, "scans": 6, "held": False}
        path = self.root / "job_scraper" / "scan_rotation.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(saved), encoding="utf-8")
        before = scan_rotation.load_state(self.root)
        board = {"company": "Acme", "reason": "network down"}
        engine = BatchEngine([{"found": 0, "failed_boards": [board], "exit_code": 2}] * 6)
        result = self.run_scan(engine)
        self.assertEqual(scan_rotation.load_state(self.root), before)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["suspects"], saved["suspects"])
        self.assertTrue(any("No source could be read this scan (every board failed, check the network). "
                            "The rotation is unchanged, so the next scan retries the same sources." in w
                            for w in result["warnings"]))
        self.assertEqual(result["coverage"]["read"], 0)

    def test_a_scan_where_every_board_failed_on_a_fresh_install_saves_no_suspects(self):
        self.set_batching(self.total_sources() // 3 + 1)
        board = {"company": "Acme", "reason": "network down"}
        self.run_scan(BatchEngine([{"found": 0, "failed_boards": [board]}] * 6))
        state = scan_rotation.load_state(self.root)
        self.assertEqual(state["suspects"], [])
        self.assertEqual(state["scans"], 0)

    def test_the_description_step_gets_only_the_time_left(self):
        total = self.total_sources()
        self.set_batching(total)
        clock, patch = self.timed()
        engine = BatchEngine([{"jobs": [job(1, "London, UK")], "seconds": 590}], clock=clock)
        with patch:
            self.run_scan(engine)
        self.assertLessEqual(engine.fetch_kwargs[0]["timeout"], 30)

    def test_the_recheck_stays_inside_the_soft_limit(self):
        self.set_batching(1000, minutes=2)
        engine = FakeEngine([])
        self.run_scan(engine)
        self.assertLessEqual(scan_pipeline.RECHECK_BUDGET, 90)
        self.assertGreaterEqual(engine.scan_kwargs[0]["timeout"], scan_pipeline.MIN_BATCH_CAP)


class HeldAndCrashTests(BatchCase):
    """A held batch goes first; a scanner that dies on every batch fails the scan; time is bounded."""

    def write_state(self, **state):
        path = self.root / "job_scraper" / "scan_rotation.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")

    def scripted(self, behave, clock=None):
        """An engine whose every batch is decided by behave(batch_names, cap) -> ("read", s) | ("stop", s) | ("crash", s)."""
        calls = []
        start = clock[0] if clock else 0

        class Play(BatchEngine):
            def run_scan(inner, engine_dir, **kwargs):
                import yaml
                batch = [c["name"] for c in yaml.safe_load(
                    (Path(engine_dir) / "portals.yml").read_text(encoding="utf-8"))["tracked_companies"]]
                kind, seconds = behave(batch, kwargs["timeout"])
                calls.append({"batch": batch, "cap": kwargs["timeout"], "at": clock[0] - start})
                clock[0] += seconds
                if kind == "stop":
                    raise EngineError("the scan took longer than 5 minutes and was stopped")
                if kind == "crash":
                    raise EngineError("the scanner finished without a result line", exit_code=1,
                                      stderr_tail="Error: Cannot find module 'yaml'", crashed=True)
                return ScanResult(receipt={"version": RECEIPT_VERSION, "found": 1, "added_urls": []},
                                  jobs=[], failed_boards=[], errors=[], exit_code=0)
        return Play([], clock=clock), calls

    def test_a_held_batch_goes_first_with_a_full_cap_ahead_of_every_suspect(self):
        size = 25
        self.set_batching(size)
        names = self.sorted_names()
        self.write_state(next_source=names[size], held=True, progress=0, scans=4,
                         suspects=[{"names": [names[3]], "fails": 1, "tried": 0, "scan": 3}])
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("read", 20), clock)
        with patch:
            self.run_scan(engine)
        self.assertEqual(sorted(calls[0]["batch"]), sorted(names[size:2 * size]))  # the held batch, before the suspect
        self.assertEqual(calls[0]["cap"], scan_pipeline.SLOW_SOURCE_CAP)
        self.assertEqual(calls[1]["batch"], [names[3]])
        self.assertFalse(self.pointer()["held"])

    def test_a_batch_stopped_for_want_of_time_is_held_once_and_then_judged_with_a_full_cap(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        names = self.sorted_names()
        second = names[size:2 * size]
        clock, patch = self.timed()

        def first_scan(batch, cap):  # the first batch uses 250 s, so the second gets 290 s (under 300) and stops
            return ("read", 250) if names[0] in batch else ("stop", 150)
        engine, calls = self.scripted(first_scan, clock)
        with patch:
            result = self.run_scan(engine)
        self.assertEqual(sorted(calls[1]["batch"]), sorted(second))
        self.assertLess(calls[1]["cap"], scan_pipeline.SLOW_SOURCE_CAP)
        state = scan_rotation.load_state(self.root)
        self.assertTrue(state["held"])
        self.assertEqual(state["suspects"], [])
        self.assertEqual(self.pointer()["next_source"], second[0])
        warning = next(w for w in result["warnings"] if "were not read" in w)
        self.assertIn("tried first on the next scan", warning)
        self.assertNotIn("smaller groups", warning)

        engine, calls = self.scripted(lambda b, cap: ("stop", cap) if second[0] in b else ("read", 20), clock)
        with patch:
            result = self.run_scan(engine)
        self.assertEqual(sorted(calls[0]["batch"]), sorted(second))  # first, with room to prove something
        self.assertGreaterEqual(calls[0]["cap"], scan_pipeline.SLOW_SOURCE_CAP)
        state = scan_rotation.load_state(self.root)
        self.assertFalse(state["held"])  # held once, never twice: this stop counts
        self.assertEqual([sorted(g["names"]) for g in state["suspects"]], [sorted(second)])
        self.assertTrue(any("smaller groups" in w for w in result["warnings"]))
        self.assertGreater(len(calls), 1)  # and the scan went on to read other sources

    def test_a_small_soft_limit_counts_a_first_batch_stop_at_once(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size, minutes=5)
        names = self.sorted_names()
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("stop", cap) if names[1] in b else ("read", 20), clock)
        with patch:
            self.run_scan(engine)
        self.assertLess(calls[0]["cap"], scan_pipeline.SLOW_SOURCE_CAP)  # the most a 5 minute scan can give
        state = scan_rotation.load_state(self.root)
        self.assertFalse(state["held"])
        self.assertEqual([sorted(g["names"]) for g in state["suspects"]], [sorted(names[:size])])

    def play(self, scans, behave, size, minutes=10, before_first_batch=0):
        """Scan `scans` times; each scan spends `before_first_batch` seconds (a recheck, say) before its first batch."""
        self.set_batching(size, minutes)
        clock, patch = self.timed()
        load = scan_rotation.load_state

        def slow_load(root):
            clock[0] += before_first_batch
            return load(root)
        per_scan = []
        for _ in range(scans):
            engine, calls = self.scripted(behave, clock)
            with patch, unittest.mock.patch("scan_pipeline.scan_rotation.load_state", slow_load):
                self.run_scan(engine)
            per_scan.append(calls)
        return per_scan

    def test_a_retry_that_stops_does_not_keep_the_normal_batches_from_starting(self):
        size = 20
        names = self.sorted_names()
        for dead in ({names[1]}, {names[1], names[60]}):
            with self.subTest(dead=len(dead)):
                per_scan = self.play(40, lambda b, cap: ("stop", cap) if dead & set(b) else ("read", 60),
                                     size, before_first_batch=10)
                empty = [k for k, calls in enumerate(per_scan)
                         if not any(len(c["batch"]) == size and not dead & set(c["batch"]) for c in calls)]
                self.assertEqual([k for k in empty if k > 2], [])  # every scan after the first few reads normal batches
                retries = [k for k, calls in enumerate(per_scan)
                           if any(len(c["batch"]) == 1 and dead & set(c["batch"]) for c in calls)]
                self.assertGreaterEqual(len(retries), 4)  # and the dead source was still being retried

    def test_a_normal_batch_starts_after_a_suspect_stop_when_it_fits(self):
        size = 25
        self.set_batching(size)
        names = self.sorted_names()
        self.write_state(next_source=names[10], progress=10, scans=9, held=False,
                         suspects=[{"names": [names[0]], "fails": 2, "tried": 0, "scan": 1}])
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("stop", cap) if names[0] in b else ("read", 60), clock)
        load = scan_rotation.load_state
        with patch, unittest.mock.patch("scan_pipeline.scan_rotation.load_state",
                                        lambda root: (clock.__setitem__(0, clock[0] + 10), load(root))[1]):
            self.run_scan(engine)  # 10 s go before the first batch, so the retry leaves under 300 s
        self.assertEqual(calls[0]["batch"], [names[0]])  # the retry stops after 300 s
        self.assertGreaterEqual(len([c for c in calls if len(c["batch"]) == size]), 2)  # and normal batches still run

    def test_with_a_five_minute_limit_a_hung_first_batch_does_not_pin_the_rotation(self):
        size = self.total_sources() // 3 + 1
        names = self.sorted_names()
        hung = names[1]
        per_scan = self.play(26, lambda b, cap: ("stop", cap) if hung in b else ("read", 20), size, minutes=5)
        read_by = {}
        for k, calls in enumerate(per_scan):
            for call in calls:
                if hung not in call["batch"]:
                    for n in call["batch"]:
                        read_by.setdefault(n, k)
        self.assertEqual(set(names[size:]) - set(read_by), set())
        self.assertLessEqual(max(read_by[n] for n in names[size:]), 3)  # not pinned behind the hung batch
        self.assertEqual(set(names) - set(read_by) - {hung}, set())  # its healthy sources follow, as it is split
        self.assertNotIn(hung, read_by)

    def test_two_hung_batches_at_the_default_limit_leave_the_rest_of_the_rotation_reading(self):
        size = self.total_sources() // 4 + 1
        names = self.sorted_names()
        hung = {names[0], names[size + 1]}
        per_scan = self.play(12, lambda b, cap: ("stop", cap) if hung & set(b) else ("read", 60), size)
        healthy = lambda call: not hung & set(call["batch"])
        quiet = [k for k, calls in enumerate(per_scan) if not any(healthy(c) for c in calls)]
        self.assertLessEqual(max(quiet), 1)  # only the first two scans, which meet the hung batches, read nothing
        rest = set(names[2 * size:])
        read = {n for calls in per_scan[:5] for c in calls if healthy(c) for n in c["batch"]}
        self.assertTrue(rest <= read, sorted(rest - read))

    def test_a_scanner_that_dies_on_every_batch_fails_the_scan_and_leaves_the_place_alone(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        names = self.sorted_names()
        saved = {"next_source": names[size], "suspects": [{"names": [names[4]], "fails": 2, "tried": 7, "scan": 5}],
                 "progress": 40, "scans": 6, "held": False}
        self.write_state(**saved)
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("crash", 2), clock)
        with patch:
            code, out, err = self.main(engine)
        self.assertEqual(code, 1)
        self.assertIn("Scan failed: the scanner stopped with an error: the scanner finished without a result line", err)
        self.assertIn("Cannot find module 'yaml'", err)  # the scanner's own words
        self.assertNotIn("Read ", out)
        self.assertEqual(self.pointer(), saved)  # no suspects added, nothing moved, scans not counted
        full = yaml_names(self.root / "engine" / "portals.yml")
        self.assertTrue(set(names) <= set(full))  # the engine config holds the whole list again, not the last batch

    def test_a_lone_crashed_batch_is_a_suspect_with_the_scanners_last_line_not_a_failure(self):
        total = self.total_sources()
        for size in (total, total // 3 + 1):  # a single batch, then several
            with self.subTest(size=size):
                (self.root / "job_scraper" / "scan_rotation.json").unlink(missing_ok=True)
                self.set_batching(size)
                names = self.sorted_names()
                clock, patch = self.timed()
                engine, _ = self.scripted(lambda b, cap: ("crash", 400) if names[5] in b else ("read", 20), clock)
                with patch:
                    code, out, err = self.main(engine)
                self.assertEqual(code, 0)
                self.assertNotIn("Scan failed", err)
                warning = next(l for l in out.splitlines() if "were not read" in l)
                self.assertIn("The scanner said: Error: Cannot find module 'yaml'", warning)
                self.assertTrue(any(names[5] in g["names"] for g in scan_rotation.load_state(self.root)["suspects"]))

    def test_two_crashed_batches_with_none_finished_still_fail_the_scan(self):
        total = self.total_sources()
        self.set_batching(total // 2 + 1)
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("crash", 2), clock)
        with patch:
            code, _, err = self.main(engine)
        self.assertEqual((code, len(calls)), (1, 2))
        self.assertIn("Scan failed: the scanner stopped with an error", err)

    def test_a_scanner_that_dies_on_every_batch_of_a_first_scan_records_no_suspects(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("crash", 2), clock)
        with patch:
            code, _, _ = self.main(engine)
        self.assertEqual(code, 1)
        state = scan_rotation.load_state(self.root)
        self.assertEqual((state["suspects"], state["progress"], state["scans"]), ([], 0, 0))
        self.assertEqual(self.pointer()["next_source"], self.sorted_names()[0])

    def test_a_crash_next_to_a_stop_or_a_finished_batch_keeps_the_partial_path(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        names = self.sorted_names()
        for other in ("stop", "read"):
            with self.subTest(other=other):
                (self.root / "job_scraper" / "scan_rotation.json").unlink(missing_ok=True)
                clock, patch = self.timed()
                engine, calls = self.scripted(
                    lambda b, cap: ("crash", 2) if names[0] in b else (other, 30), clock)
                with patch:
                    code, out, err = self.main(engine)
                self.assertEqual(code, 0)
                self.assertNotIn("Scan failed", err)
                self.assertIn("were not read", out)
                groups = [sorted(g["names"]) for g in scan_rotation.load_state(self.root)["suspects"]]
                self.assertIn(sorted(names[:size]), groups)  # the crashing batch is isolated like any other

    def test_a_batch_that_stops_while_others_read_still_becomes_a_suspect_not_a_failure(self):
        size = self.total_sources() // 3 + 1
        self.set_batching(size)
        names = self.sorted_names()
        clock, patch = self.timed()
        engine, _ = self.scripted(lambda b, cap: ("crash", 2) if names[size] in b else ("read", 30), clock)
        with patch:
            code, out, _ = self.main(engine)
        self.assertEqual(code, 0)
        self.assertIn(f"Read {self.total_sources() - size} of {self.total_sources()}", out)

    def test_a_suspect_batch_starts_only_if_a_full_cap_fits_so_a_scan_stays_near_the_limit(self):
        size = 25
        self.set_batching(size)
        names = self.sorted_names()
        suspects = [{"names": [names[i]], "fails": 1, "tried": i, "scan": 1 + i} for i in range(4)]
        self.write_state(next_source=names[10], suspects=suspects, progress=10, scans=9, held=False)
        clock, patch = self.timed()
        hung = {names[2], names[3]}

        def behave(batch, cap):
            if hung & set(batch):
                return ("stop", cap)  # runs for its whole cap
            return ("read", 200 if len(batch) == 1 else 100)
        engine, calls = self.scripted(behave, clock)
        with patch:
            self.run_scan(engine)
        self.assertEqual([len(c["batch"]) for c in calls[:2]], [1, 1])  # two suspects, 200 s each
        suspect_starts = [c for c in calls if len(c["batch"]) == 1]
        self.assertEqual(len(suspect_starts), 2)  # a third would start with 200 s left: no room for 300
        for call in suspect_starts[1:]:
            self.assertGreaterEqual(600 - call["at"], scan_pipeline.SLOW_SOURCE_CAP)
        self.assertLessEqual(clock[0] - 1000.0, 600 + scan_pipeline.MIN_BATCH_CAP)  # the soft limit and one minimum cap

    def test_the_first_batch_of_a_scan_is_a_suspect_even_when_a_full_cap_does_not_fit(self):
        size = 25
        self.set_batching(size, minutes=4)  # 240 s: less than SLOW_SOURCE_CAP
        names = self.sorted_names()
        self.write_state(next_source=names[10], progress=10, scans=9, held=False,
                         suspects=[{"names": [names[0]], "fails": 1, "tried": 0, "scan": 1}])
        clock, patch = self.timed()
        engine, calls = self.scripted(lambda b, cap: ("read", 30), clock)
        with patch:
            self.run_scan(engine)
        self.assertEqual(calls[0]["batch"], [names[0]])
        self.assertEqual(calls[0]["cap"], scan_pipeline.SLOW_SOURCE_CAP)


def yaml_names(path):
    import yaml
    return [c["name"] for c in yaml.safe_load(path.read_text(encoding="utf-8"))["tracked_companies"]]


class RecheckBudgetTests(RepoCase):
    def seed_drops(self, n):
        path = self.dropped_path()
        records = [{**scan_pipeline._record({**vars(job(i, "London, UK"))}), "reason": "skills",
                    "key": scan_pipeline._drop_key({**vars(job(i, "London, UK"))})} for i in range(n)]
        dropped_jobs.record_drops(path, records, "old-version")

    def drops_left(self):
        path = self.dropped_path()
        return len(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else 0

    def test_300_due_drops_are_taken_in_batches_that_fit_the_budget(self):
        self.seed_drops(300)

        class Slow(FakeEngine):
            def fetch_descriptions(self, d, urls, **kw):
                self.fetch_kwargs.append(kw)
                if len(urls) * engine_run.DESCRIPTION_SECONDS_PER_LINK > kw["timeout"]:
                    raise EngineError("timed out")
                return {u: "python sql" for u in urls}

        engine = Slow([])
        result = self.run_scan(engine)
        room = int(scan_pipeline.RECHECK_BUDGET / engine_run.DESCRIPTION_SECONDS_PER_LINK)
        self.assertEqual(result["funnel"]["rechecked"], room)
        self.assertEqual(self.drops_left(), 300 - result["rechecked_stored"])
        self.assertGreater(self.drops_left(), 0)
        self.assertTrue(any("still waiting for a re-check" in w for w in result["warnings"]))

    def test_the_oldest_drops_go_first(self):
        self.seed_drops(300)
        engine = FakeEngine([])
        self.run_scan(engine)
        taken = engine.fetches[0]
        self.assertEqual(taken[0], job(0, "London, UK").url)
        self.assertNotIn(job(299, "London, UK").url, taken)

    def test_a_recheck_that_cannot_read_descriptions_passes_and_clears_nothing(self):
        self.seed_drops(5)
        result = self.run_scan(FakeEngine([], fetch_error=EngineError("it took longer than 2 minutes")))
        self.assertEqual((result["rechecked_stored"], result["funnel"]["rechecked"]), (0, 0))
        self.assertEqual(self.drops_left(), 5)
        self.assertEqual(self.seen(), {})
        due = dropped_jobs.due_for_recheck(self.dropped_path(), self.version)
        self.assertEqual(len(due), 5)


class PartialDescriptionTests(RepoCase):
    def test_descriptions_read_before_the_time_ran_out_are_used(self):
        jobs = [job(n, "London, UK") for n in (1, 2)]

        class Half(FakeEngine):
            def fetch_descriptions(self, d, urls, **kw):
                raise engine_run.PartialDescriptions(
                    "it took longer than 2 minutes and was stopped while reading 2 job descriptions",
                    {urls[0]: "We offer visa sponsorship."})

        result = self.run_scan(Half(jobs))
        self.assertEqual(result["funnel"]["described"], 1)
        self.assertEqual(len(result["stored_keys"]), 2)  # the unread job is kept, unscored
        self.assertTrue(any("1 of 2 were read" in w and "while reading 2 job descriptions" in w
                            for w in result["warnings"]))


class TimeoutTests(unittest.TestCase):
    def test_scan_timeout_becomes_an_engine_error(self):
        def runner(args, **kwargs):
            self.assertEqual(kwargs["timeout"], 30 * 60)
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(EngineError) as ctx:
                engine_run.run_scan(Path(tmp), runner=runner)
        self.assertEqual(str(ctx.exception), "the scan took longer than 30 minutes and was stopped")


if __name__ == "__main__":
    unittest.main()
