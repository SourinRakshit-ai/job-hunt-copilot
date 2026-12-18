"""The engine runner reads the scanner's receipt and pipeline rows and fetches descriptions."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import engine_run  # noqa: E402

RECEIPT_VERSION = "careerops.scan.receipt@1"


def receipt(**changes):
    base = {"version": RECEIPT_VERSION, "added_urls": [], "errors": [], "failed_boards": []}
    base.update(changes)
    return base


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRunner:
    """Records calls and returns a canned result, or raises."""

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error:
            raise self.error
        return self.result


class ParseRowTests(unittest.TestCase):
    def test_parses_full_row_with_comp_and_posted(self):
        job = engine_run.parse_pipeline_row(
            "- [ ] https://x.io/jobs/1 | Acme | Data Engineer | Bengaluru, IN | "
            "$100k-$120k | posted: 2026-12-01 | yrs: 3-5")
        self.assertEqual(job, engine_run.EngineJob(
            url="https://x.io/jobs/1", company="Acme", title="Data Engineer",
            location="Bengaluru, IN", salary_text="$100k-$120k",
            posted="2026-12-01", years_label="3-5"))

    def test_parses_three_column_row(self):
        job = engine_run.parse_pipeline_row("- [ ] https://x.io/jobs/2 | Acme | Analyst")
        self.assertEqual(job.url, "https://x.io/jobs/2")
        self.assertEqual((job.company, job.title), ("Acme", "Analyst"))
        for field in (job.location, job.salary_text, job.posted, job.years_label):
            self.assertIsNone(field)

    def test_labeled_segments_any_order(self):
        job = engine_run.parse_pipeline_row(
            "- [ ] https://x.io/3 | Acme | Analyst | yrs: 5+ | trust: 80 stale | "
            "posted: 2026-11-30 | Pune | note: curated")
        self.assertEqual(job.years_label, "5+")
        self.assertEqual(job.posted, "2026-11-30")
        self.assertEqual(job.location, "Pune")
        self.assertIsNone(job.salary_text)

    def test_empty_location_cell_keeps_comp_in_fifth_column(self):
        job = engine_run.parse_pipeline_row("- [ ] https://x.io/4 | Acme | Analyst |  | $90k")
        self.assertIsNone(job.location)
        self.assertEqual(job.salary_text, "$90k")

    def test_non_job_lines_return_none(self):
        for line in ("", "# Pipeline", "- [ ] not-a-url | Acme | Analyst",
                     "- [ ] https://x.io/5 | Acme", "some prose"):
            self.assertIsNone(engine_run.parse_pipeline_row(line), line)


class RunScanTests(unittest.TestCase):
    def engine_dir(self, pipeline_text=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        if pipeline_text is not None:
            (d / "data").mkdir()
            (d / "data" / "pipeline.md").write_text(pipeline_text, encoding="utf-8")
        return d

    PIPELINE = (
        "# Pipeline\n"
        "- [ ] https://old.io/1 | Old | Old Role\n"
        "- [ ] https://new.io/1 | NewCo | Data Engineer | Dubai - UAE | posted: 2026-12-10\n"
        "- [ ] https://new.io/2 | NewCo | Analyst\n")

    def test_only_added_urls_are_returned(self):
        d = self.engine_dir(self.PIPELINE)
        out = json.dumps(receipt(added_urls=["https://new.io/1", "https://new.io/2"]))
        runner = FakeRunner(completed("log line\n" + out + "\n"))
        result = engine_run.run_scan(d, runner=runner)
        self.assertEqual([j.url for j in result.jobs], ["https://new.io/1", "https://new.io/2"])
        self.assertEqual(result.jobs[0].location, "Dubai - UAE")
        self.assertEqual(result.exit_code, 0)
        args, kwargs = runner.calls[0]
        self.assertEqual(args, ["node", "scan.mjs", "--json", "--quiet"])
        self.assertNotIn("--verify", args)
        self.assertEqual(Path(kwargs["cwd"]), d)

    def test_exit_code_2_keeps_partial_results_and_errors(self):
        d = self.engine_dir(self.PIPELINE)
        rec = receipt(added_urls=["https://new.io/2"],
                      errors=[{"company": "Bad", "error": "timeout"}],
                      failed_boards=[{"company": "Bad", "reason": "timeout", "kind": "network"}])
        result = engine_run.run_scan(d, runner=FakeRunner(completed(json.dumps(rec), returncode=2)))
        self.assertEqual(result.exit_code, 2)
        self.assertEqual(result.errors, rec["errors"])
        self.assertEqual(result.failed_boards, rec["failed_boards"])
        self.assertEqual([j.url for j in result.jobs], ["https://new.io/2"])

    def test_zero_added_does_not_need_pipeline_file(self):
        d = self.engine_dir()
        result = engine_run.run_scan(d, runner=FakeRunner(completed(json.dumps(receipt()))))
        self.assertEqual(result.jobs, [])

    def test_missing_node_raises_engine_error(self):
        d = self.engine_dir()
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=FakeRunner(error=FileNotFoundError("node")))
        self.assertIn("Node.js was not found", str(cm.exception))
        self.assertIsNone(cm.exception.partial)

    def test_no_receipt_line_raises_engine_error(self):
        d = self.engine_dir()
        runner = FakeRunner(completed("just logs\n{\"other\": 1}\n", returncode=1))
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=runner)
        self.assertIn("without a result line", str(cm.exception))
        self.assertTrue(cm.exception.crashed)  # the scanner died; /scan tells that from a stop by the clock
        self.assertFalse(cm.exception.startup)

    def test_a_timeout_is_not_a_crash(self):
        d = self.engine_dir()

        def runner(args, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=runner, timeout=30)
        self.assertFalse(cm.exception.crashed)

    def test_unreadable_pipeline_raises_with_partial(self):
        d = self.engine_dir()  # no data/pipeline.md
        rec = receipt(added_urls=["https://new.io/1"],
                      errors=[{"company": "Bad", "error": "x"}])
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=FakeRunner(completed(json.dumps(rec), returncode=2)))
        self.assertIn("pipeline", str(cm.exception))
        self.assertEqual(cm.exception.partial.jobs, [])
        self.assertEqual(cm.exception.partial.errors, rec["errors"])
        self.assertEqual(cm.exception.partial.exit_code, 2)


class FixRoundTests(unittest.TestCase):
    def engine_dir(self, pipeline_text=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        if pipeline_text is not None:
            (d / "data").mkdir()
            (d / "data" / "pipeline.md").write_text(pipeline_text, encoding="utf-8")
        return d

    def scan(self, added, pipeline):
        d = self.engine_dir(pipeline)
        return engine_run.run_scan(d, runner=FakeRunner(
            completed(json.dumps(receipt(added_urls=added)))))

    def test_tracking_param_url_matches_sanitised_row(self):
        raw = "https://x.io/job/9?utm_source=feed&id=9"
        result = self.scan([raw], "- [ ] https://x.io/job/9?id=9 | Acme | Analyst\n")
        self.assertEqual(result.unmatched_urls, [])
        self.assertEqual(result.jobs[0].company, "Acme")
        self.assertEqual(result.jobs[0].url, raw)

    def test_bracket_and_pipe_urls_match_encoded_rows(self):
        raw = "https://x.io/j[1]?a=b|c&gh_src=zz&source=LinkedIn"
        row = "- [ ] https://x.io/j\\[1\\]?a=b%7Cc | Acme | Analyst\n"
        result = self.scan([raw], row)
        self.assertEqual(result.unmatched_urls, [])
        self.assertEqual(result.jobs[0].title, "Analyst")

    def test_added_url_without_row_is_kept_and_listed(self):
        result = self.scan(["https://x.io/a", "https://x.io/b"],
                           "- [ ] https://x.io/a | Acme | Analyst\n")
        self.assertEqual(result.unmatched_urls, ["https://x.io/b"])
        self.assertEqual([j.url for j in result.jobs], ["https://x.io/a", "https://x.io/b"])
        lost = result.jobs[1]
        self.assertIsNone(lost.company)
        self.assertEqual(lost.title, "(title unknown)")

    def test_died_before_receipt_keeps_exit_code_and_stderr(self):
        d = self.engine_dir()
        err = "\n".join(f"line {i}" for i in range(30))
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=FakeRunner(completed("", returncode=1, stderr=err)))
        self.assertEqual(cm.exception.exit_code, 1)
        self.assertEqual(cm.exception.stderr_tail.splitlines()[-1], "line 29")
        self.assertEqual(len(cm.exception.stderr_tail.splitlines()), 20)
        self.assertNotIn("line 0\n", cm.exception.stderr_tail)

    def test_missing_engine_dir_is_not_reported_as_missing_node(self):
        runner = FakeRunner(error=AssertionError("must not run"))
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(Path("/no/such/engine"), runner=runner)
        self.assertIn("scan engine folder was not found", str(cm.exception))
        self.assertNotIn("Node", str(cm.exception))

    def test_other_os_errors_become_engine_error(self):
        d = self.engine_dir()
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.run_scan(d, runner=FakeRunner(error=PermissionError(13, "Permission denied")))
        self.assertIn("could not be started", str(cm.exception))

    def test_markdown_escapes_are_removed(self):
        job = engine_run.parse_pipeline_row(
            "- [ ] https://x.io/1 | Acme \\[EU\\] | Engineer \\[Remote\\] | Berlin \\[DE\\]")
        self.assertEqual(job.company, "Acme [EU]")
        self.assertEqual(job.title, "Engineer [Remote]")
        self.assertEqual(job.location, "Berlin [DE]")

    def test_empty_title_row_is_kept(self):
        job = engine_run.parse_pipeline_row("- [ ] https://x.io/2 | Acme |  | Pune")
        self.assertEqual(job.title, "(title unknown)")
        self.assertEqual(job.location, "Pune")


class FetchDescriptionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = Path(tmp.name)

    def test_fetch_descriptions_null_for_failed_url(self):
        out = json.dumps({"https://a.io/1": "Full text", "https://b.io/2": None})
        runner = FakeRunner(completed(out))
        got = engine_run.fetch_descriptions(
            self.engine, ["https://a.io/1", "https://b.io/2", "https://c.io/3"], runner=runner)
        self.assertEqual(got, {"https://a.io/1": "Full text", "https://b.io/2": None,
                               "https://c.io/3": None})
        args, kwargs = runner.calls[0]
        self.assertEqual(args[0], "node")
        self.assertTrue(args[1].endswith("engine_jd.mjs"))
        self.assertEqual(args[2], str(self.engine))
        self.assertEqual(json.loads(kwargs["input"]),
                         ["https://a.io/1", "https://b.io/2", "https://c.io/3"])

    def test_a_timeout_becomes_an_engine_error_naming_the_phase(self):
        def runner(args, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        with self.assertRaises(engine_run.EngineError) as cm:
            engine_run.fetch_descriptions(self.engine, ["https://a.io/1", "https://b.io/2"],
                                          runner=runner, timeout=180)
        self.assertEqual(str(cm.exception),
                         "it took longer than 3 minutes and was stopped while reading 2 job descriptions")

    def test_a_timeout_midway_keeps_the_chunks_already_read(self):
        urls = [f"https://a.io/{n}" for n in range(5)]
        calls = []

        def runner(args, **kwargs):
            calls.append(json.loads(kwargs["input"]))
            if len(calls) == 3:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return completed(json.dumps({u: "text " + u for u in calls[-1]}))
        with self.assertRaises(engine_run.PartialDescriptions) as cm:
            engine_run.fetch_descriptions(self.engine, urls, runner=runner, timeout=100, chunk=2)
        self.assertEqual(sorted(cm.exception.read), sorted(urls[:4]))
        self.assertIn("while reading 5 job descriptions", str(cm.exception))

    def test_a_failed_chunk_does_not_stop_the_later_chunks(self):
        urls = [f"https://a.io/{n}" for n in range(10)]
        calls = []

        def runner(args, **kwargs):
            calls.append(json.loads(kwargs["input"]))
            if len(calls) == 2:
                return completed("not json", returncode=1)
            return completed(json.dumps({u: "text" for u in calls[-1]}))
        with self.assertRaises(engine_run.PartialDescriptions) as cm:
            engine_run.fetch_descriptions(self.engine, urls, runner=runner, timeout=100, chunk=2)
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(cm.exception.read), 8)
        self.assertEqual(cm.exception.failed, 2)

    def test_the_timeout_grows_with_the_link_count_up_to_a_ceiling(self):
        runner = FakeRunner(completed("{}"))
        engine_run.fetch_descriptions(self.engine, ["https://a.io/1"], runner=runner)
        small = runner.calls[0][1]["timeout"]
        runner = FakeRunner(completed("{}"))
        engine_run.fetch_descriptions(self.engine, [f"https://a.io/{n}" for n in range(500)],
                                      runner=runner)
        self.assertGreater(runner.calls[0][1]["timeout"], small)
        self.assertEqual(engine_run.description_timeout(100_000), engine_run.DESCRIPTION_TIMEOUT_CEILING)

    def test_empty_list_skips_the_process(self):
        runner = FakeRunner(error=AssertionError("must not run"))
        self.assertEqual(engine_run.fetch_descriptions(Path("/engine"), [], runner=runner), {})

    def test_bad_output_raises_engine_error(self):
        with self.assertRaises(engine_run.EngineError):
            engine_run.fetch_descriptions(self.engine, ["https://a.io/1"],
                                          runner=FakeRunner(completed("not json", returncode=1)))


FAKE_NODE = r"""#!%(python)s
import json, sys, time
argv = sys.argv[1:]
mode = open(%(mode)r).read().strip()
receipt = json.dumps({"version": "careerops.scan.receipt@1", "found": 7,
                      "added_urls": [], "errors": [], "failed_boards": []})
err = sys.stderr
if mode == "flood":
    err.write("e" * 3_000_000 + "\n"); err.flush()
    sys.stdout.write("o" * 3_000_000 + "\n" + receipt + "\n")
elif mode == "argv":
    sys.stdout.write(json.dumps({"version": "careerops.scan.receipt@1", "found": 1 if "--verify" in argv else 0,
                                 "args": argv, "added_urls": [], "errors": [], "failed_boards": []}) + "\n")
elif mode == "hang":
    err.write("[09:21:38] scan: 25/154 sources done\n")
    err.write("  Acme | Role one added\n  Acme | Role two added\n")
    err.flush()
    time.sleep(60)
elif mode == "out":
    sys.stdout.write("a line on stdout\n"); sys.stdout.flush()
    time.sleep(60)
"""


@unittest.skipIf(os.name == "nt", "the stand-in node is a shebang script (and pgrep is POSIX); Windows would run the real node")
class WatchedScanTests(unittest.TestCase):
    """The real subprocess path, driven by a stand-in `node` placed first on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.mode_file = self.dir / "mode"
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        node = bin_dir / "node"
        node.write_text(FAKE_NODE % {"python": sys.executable, "mode": str(self.mode_file)})
        node.chmod(0o755)
        self.engine = self.dir / "engine"
        self.engine.mkdir()
        patcher = unittest.mock.patch.dict(
            os.environ, {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]})
        patcher.start()
        self.addCleanup(patcher.stop)

    def scan(self, mode, **kwargs):
        self.mode_file.write_text(mode)
        return engine_run.run_scan(self.engine, **kwargs)

    def test_the_engine_is_never_started_with_verify(self):
        result = self.scan("argv", timeout=30)
        self.assertEqual(result.receipt["found"], 0)
        self.assertEqual(result.receipt["args"], ["scan.mjs", "--json", "--quiet"])

    def test_output_larger_than_a_pipe_buffer_does_not_block(self):
        result = self.scan("flood", timeout=30)
        self.assertEqual(result.receipt["found"], 7)

    def test_a_stopped_scan_names_the_phase_and_keeps_the_stderr_tail(self):
        with self.assertRaises(engine_run.EngineError) as cm:
            self.scan("hang", timeout=4)
        message = str(cm.exception)
        self.assertIn("longer than", message)
        self.assertIn("reading job boards (25 of 154 done)", message)
        self.assertIn("Role two", cm.exception.stderr_tail)

    def test_a_stopped_scan_leaves_no_engine_process_behind(self):
        started = time.monotonic()
        with self.assertRaises(engine_run.EngineError):
            self.scan("hang", timeout=4)
        self.assertLess(time.monotonic() - started, 20)

    def test_the_owner_facing_limit_can_be_named(self):
        with self.assertRaises(engine_run.EngineError) as cm:
            self.scan("hang", timeout=4, limit_minutes=10)
        self.assertIn("longer than 10 minutes", str(cm.exception))



@unittest.skipIf(os.name == "nt", "the stand-in node is a shebang script (and pgrep is POSIX); Windows would run the real node")
class OnLineErrorTests(unittest.TestCase):
    setUp = WatchedScanTests.setUp

    def fake_node_pids(self):
        out = subprocess.run(["pgrep", "-f", str(self.dir / "bin" / "node")],
                             capture_output=True, text=True).stdout
        return out.split()

    def test_an_error_in_on_line_stops_the_engine_and_propagates(self):
        self.mode_file.write_text("out")

        def boom(line):
            raise OSError("disk full")
        started = time.monotonic()
        with self.assertRaises(OSError):
            engine_run._run_watched(["node", "scan.mjs"], cwd=self.engine, timeout=30, on_line=boom)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(self.fake_node_pids(), [])

    def test_only_stdout_lines_reach_on_line(self):
        self.mode_file.write_text("hang")  # writes only to stderr, then sleeps
        got = []
        run = engine_run._run_watched(["node", "scan.mjs"], cwd=self.engine, timeout=2,
                                      on_line=got.append)
        self.assertTrue(run.timed_out)
        self.assertEqual(got, [])


class ProgressTests(unittest.TestCase):
    def test_the_phase_follows_the_engine_progress_lines(self):
        progress = engine_run._Progress()
        progress.feed("[09:21:38] scan: 25/154 sources done")
        self.assertEqual(progress.phase, "reading job boards (25 of 154 done)")
        progress.feed("[09:25:00] scan: 50/900 JDs read")
        self.assertEqual(progress.phase, "reading job descriptions (50 of 900 done)")


ENGINE = ROOT.parent / "scan-engine"

@unittest.skipUnless((ENGINE / "scan.mjs").is_file(),
                     f"{ENGINE / 'scan.mjs'} not found; the scan engine is not installed beside the repo")
class EngineOutputContractTests(unittest.TestCase):
    """The runner reads the engine's progress text; an engine update that rewords it breaks the phase names."""

    def test_scan_output_still_has_the_lines_the_runner_reads(self):
        source = (ENGINE / "scan.mjs").read_text(encoding="utf-8")
        for needle in ("sources done", "JDs read", "'--json'", "'--quiet'"):
            self.assertIn(needle, source, f"scan.mjs no longer contains {needle!r}")

    def test_check_liveness_output_still_has_the_lines_liveness_py_reads(self):
        source = (ENGINE / "check-liveness.mjs").read_text(encoding="utf-8")
        for needle in ("'--no-record'",
                       "{ active: '\u2705', expired: '\u274c', uncertain: '\u26a0\ufe0f' }[result]",
                       "${icon} ${result.padEnd(10)} ${api ? '(api) ' : '      '}"):
            self.assertIn(needle, source, f"check-liveness.mjs no longer contains {needle!r}")


@unittest.skipUnless(os.environ.get("JOBSEARCH_LIVE") == "1",
                     "live network test; set JOBSEARCH_LIVE=1")
class LiveSmokeTests(unittest.TestCase):
    def test_fetch_one_greenhouse_description(self):
        url = "https://job-boards.greenhouse.io/celonis/jobs/8037525003"
        got = engine_run.fetch_descriptions(ROOT.parent / "scan-engine", [url])
        self.assertEqual(list(got), [url])
        self.assertTrue(got[url] is None or isinstance(got[url], str))


if __name__ == "__main__":
    unittest.main()
