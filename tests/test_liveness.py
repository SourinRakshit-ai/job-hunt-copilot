"""tools/liveness.py checks stored postings are open before /rank scores them."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import liveness  # noqa: E402

OUTPUT = (
    "Checking 4 URL(s)... (no-record)\n\n"
    "✅ active       (api) https://a.io/live\n"
    "❌ expired      (api) https://a.io/gone\n"
    "           the posting page says it is no longer available\n"
    "⚠️ uncertain         https://a.io/unsure\n"
    "           timed out\n"
    "✅ active             https://a.io/browser\n"
    "\nResults: 2 active  1 expired  1 uncertain  (2 via API, no browser)\n")


class FakeRun(subprocess.CompletedProcess):
    timed_out = False


class Runner:
    def __init__(self, stdout=OUTPUT, returncode=1, timed_out=False, error=None):
        self.stdout, self.returncode, self.timed_out, self.error = stdout, returncode, timed_out, error
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error:
            raise self.error
        run = FakeRun(args, self.returncode, self.stdout, "")
        run.timed_out = self.timed_out
        return run


def entry(url, **extra):
    return {"url": url, "title": "T " + url[-4:], "company": "Acme", "status": "new", **extra}


class LivenessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "seen_jobs.json"
        self.seen = {
            "live": entry("https://a.io/live", liveness_checked=False),
            "gone": entry("https://a.io/gone", liveness_checked=False),
            "unsure": entry("https://a.io/unsure", liveness_checked=False),
            "browser": entry("https://a.io/browser", liveness_checked=False),
            "done": entry("https://a.io/done", liveness_checked=True),
            "old": entry("https://a.io/old"),
        }
        self.state.write_text(json.dumps({"seen": self.seen}), encoding="utf-8")
        self.engine = Path(tmp.name)

    def stored(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["seen"]

    def run_check(self, runner, keys=("live", "gone", "unsure", "browser", "done", "old", "missing")):
        return liveness.check(self.state, self.engine, list(keys), runner=runner)

    def test_parse_reads_verdicts_and_reasons(self):
        got = liveness.parse_verdicts(OUTPUT)
        self.assertEqual(got["https://a.io/live"], ("active", ""))
        self.assertEqual(got["https://a.io/gone"], ("expired", "the posting page says it is no longer available"))
        self.assertEqual(got["https://a.io/unsure"][0], "uncertain")
        self.assertEqual(got["https://a.io/browser"], ("active", ""))

    def test_only_unchecked_jobs_are_sent_to_the_engine_without_recording(self):
        runner = Runner()
        self.run_check(runner)
        args, kwargs = runner.calls[0]
        self.assertEqual(args[:4], ["node", "check-liveness.mjs", "--no-record", "--no-fallback"])
        self.assertEqual(sorted(args[4:]), sorted(["https://a.io/live", "https://a.io/gone",
                                                    "https://a.io/unsure", "https://a.io/browser"]))
        self.assertEqual(Path(kwargs["cwd"]), self.engine)
        self.assertLessEqual(kwargs["timeout"], liveness.TIMEOUT_CEILING)

    def test_closed_jobs_are_expired_and_never_candidates_again(self):
        result = self.run_check(Runner())
        stored = self.stored()
        self.assertEqual(stored["gone"]["status"], "expired")
        self.assertEqual(stored["gone"]["expired_reason"], "liveness")
        self.assertIs(stored["gone"]["liveness_checked"], True)
        self.assertEqual([c["key"] for c in result["closed"]], ["gone"])
        self.assertEqual((result["live"], result["unchecked"], result["to_check"]), (2, 1, 4))

    def test_live_jobs_are_marked_checked_and_undecided_ones_stay_unchecked(self):
        self.run_check(Runner())
        stored = self.stored()
        self.assertIs(stored["live"]["liveness_checked"], True)
        self.assertEqual(stored["live"]["status"], "new")
        self.assertIs(stored["unsure"]["liveness_checked"], False)
        self.assertEqual(stored["unsure"]["status"], "new")

    def test_rows_without_the_flag_and_checked_rows_are_untouched(self):
        self.run_check(Runner())
        stored = self.stored()
        self.assertNotIn("liveness_checked", stored["old"])
        self.assertEqual(stored["done"], self.seen["done"])

    def test_nothing_to_check_does_not_start_the_engine(self):
        runner = Runner(error=AssertionError("must not run"))
        result = self.run_check(runner, keys=("done", "old"))
        self.assertEqual(result["to_check"], 0)
        self.assertEqual(runner.calls, [])

    def test_a_timeout_keeps_partial_verdicts_and_warns(self):
        partial = "❌ expired      (api) https://a.io/gone\n           closed\n"
        result = self.run_check(Runner(stdout=partial, timed_out=True))
        stored = self.stored()
        self.assertEqual(stored["gone"]["status"], "expired")
        self.assertIs(stored["live"]["liveness_checked"], False)
        self.assertIn("was stopped; 1 of 4 were checked", result["warning"])
        self.assertEqual(result["unchecked"], 3)

    def test_an_engine_that_gives_no_result_leaves_everything_unchecked(self):
        result = self.run_check(Runner(stdout="Error: boom\n", returncode=1))
        self.assertIn("gave no result", result["warning"])
        self.assertEqual(result["unchecked"], 4)
        self.assertEqual(self.stored(), self.seen)

    def test_missing_node_warns_instead_of_raising(self):
        result = self.run_check(Runner(error=FileNotFoundError("node")))
        self.assertIn("Node.js was not found", result["warning"])
        self.assertEqual(self.stored(), self.seen)

    def test_summary_line_counts_closed_jobs(self):
        result = self.run_check(Runner())
        self.assertEqual(liveness.summary_line(result),
                         "Checked 4 postings: 1 closed and skipped, 2 open, 1 could not be checked.")

    def test_the_time_cap_fits_inside_the_bash_call_rank_makes(self):
        self.assertLessEqual(liveness.TIMEOUT_CEILING, 8 * 60)
        runner = Runner()
        self.run_check(runner)
        self.assertLessEqual(runner.calls[0][1]["timeout"], liveness.TIMEOUT_CEILING)

    def test_a_missing_engine_folder_is_reported_as_that(self):
        result = liveness.check(self.state, self.engine / "nope", ["live"], runner=Runner())
        self.assertIn("scan engine folder was not found", result["warning"])
        self.assertNotIn("Node", result["warning"])
        self.assertEqual(self.stored(), self.seen)

    def test_verdicts_are_saved_into_the_current_file_not_a_stale_copy(self):
        def runner(args, **kwargs):
            other = json.loads(self.state.read_text(encoding="utf-8"))
            other["seen"]["old"]["status"] = "ranked"  # /rank wrote while the check ran
            self.state.write_text(json.dumps(other), encoding="utf-8")
            kwargs["on_line"]("\u2705 active       (api) https://a.io/live\n")
            return FakeRun(args, 0, "\u2705 active       (api) https://a.io/live\n", "")
        liveness.check(self.state, self.engine, ["live", "old"], runner=runner)
        stored = self.stored()
        self.assertEqual(stored["old"]["status"], "ranked")
        self.assertIs(stored["live"]["liveness_checked"], True)

    def test_a_save_failure_is_reported_as_one_and_leaves_the_job_unchecked(self):
        def runner(args, **kwargs):
            self.state.write_text("{not json", encoding="utf-8")
            kwargs["on_line"]("\u2705 active       (api) https://a.io/live\n")
            raise AssertionError("the run must have been stopped")
        result = liveness.check(self.state, self.engine, ["live"], runner=runner)
        self.assertIn("could not be saved", result["warning"])
        self.assertNotIn("could not be started", result["warning"])
        self.assertEqual((result["live"], result["unchecked"]), (0, 1))

    def test_a_stderr_line_between_a_verdict_and_its_reason_does_not_lose_the_reason(self):
        (self.engine / "check-liveness.mjs").write_text("")
        bin_dir = self.engine / "bin"
        bin_dir.mkdir()
        node = bin_dir / "node"
        node.write_text("#!%s\nimport sys\nsys.stdout.write('\\u274c expired      (api) https://a.io/gone\\n')\n"
                        "sys.stdout.flush()\nsys.stderr.write('a warning\\n')\nsys.stderr.flush()\n"
                        "import time; time.sleep(0.5)\n"
                        "sys.stdout.write('           closed for good\\n')\n"
                        "sys.stdout.write('\\u2705 active       (api) https://a.io/live\\n')\n"
                        "sys.stdout.flush()\ntime.sleep(0.5)\n" % sys.executable)
        node.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = str(bin_dir) + os.pathsep + old_path
        self.addCleanup(os.environ.__setitem__, "PATH", old_path)
        liveness.check(self.state, self.engine, ["gone", "live"])
        self.assertEqual(self.stored()["gone"]["liveness_reason"], "closed for good")


class CheckLiveTests(unittest.TestCase):
    """check_live: the apply-time re-check of a few URLs, with no state file."""

    URLS = ["https://a.io/live", "https://a.io/gone", "https://a.io/unsure", "https://a.io/browser"]

    def test_parses_active_expired_uncertain_lines(self):
        got = liveness.check_live(Path("."), self.URLS, runner=Runner())
        self.assertEqual(got, {"https://a.io/live": "active", "https://a.io/gone": "expired",
                               "https://a.io/unsure": "uncertain", "https://a.io/browser": "active"})

    def test_missing_url_is_uncertain(self):
        got = liveness.check_live(Path("."), [*self.URLS, "https://a.io/never-printed"], runner=Runner())
        self.assertEqual(got["https://a.io/never-printed"], "uncertain")
        self.assertEqual(len(got), 5)

    def test_runner_called_with_no_record(self):
        runner = Runner()
        engine = Path("/some/engine")
        liveness.check_live(engine, self.URLS, runner=runner)
        args, kwargs = runner.calls[0]
        self.assertEqual(args[:3], ["node", "check-liveness.mjs", "--no-record"])
        self.assertNotIn("--no-fallback", args)  # a few URLs: the browser fallback is allowed
        self.assertEqual(args[3:], self.URLS)
        self.assertEqual(Path(kwargs["cwd"]), engine)
        self.assertLessEqual(kwargs["timeout"], liveness.TIMEOUT_CEILING)

    def test_no_urls_does_not_start_the_engine(self):
        runner = Runner(error=AssertionError("must not run"))
        self.assertEqual(liveness.check_live(Path("."), [], runner=runner), {})
        self.assertEqual(runner.calls, [])

    def test_only_web_links_reach_the_engine(self):
        runner = Runner()
        got = liveness.check_live(Path("."), ["--file", "https://a.io/live"], runner=runner)
        self.assertEqual(runner.calls[0][0][3:], ["https://a.io/live"])
        self.assertEqual(got["--file"], "uncertain")
        runner = Runner(error=AssertionError("must not run"))
        self.assertEqual(liveness.check_live(Path("."), ["--file"], runner=runner), {"--file": "uncertain"})

    def test_duplicate_urls_are_sent_once(self):
        runner = Runner()
        liveness.check_live(Path("."), ["https://a.io/live", "https://a.io/live"], runner=runner)
        self.assertEqual(runner.calls[0][0][3:], ["https://a.io/live"])

    def test_engine_failures_leave_every_url_uncertain(self):
        for runner in (Runner(error=FileNotFoundError("node")),
                       Runner(error=subprocess.TimeoutExpired(["node"], 1)),
                       Runner(stdout="Error: boom\n", returncode=1)):
            got = liveness.check_live(Path("."), self.URLS, runner=runner)
            self.assertEqual(set(got.values()), {"uncertain"})
            self.assertEqual(set(got), set(self.URLS))

    def test_a_timeout_keeps_the_verdicts_printed_before_it(self):
        partial = "\u274c expired      (api) https://a.io/gone\n           closed\n"
        err = subprocess.TimeoutExpired(["node"], 1, output=partial.encode("utf-8"))
        got = liveness.check_live(Path("."), self.URLS, runner=Runner(error=err))
        self.assertEqual(got["https://a.io/gone"], "expired")
        self.assertEqual(got["https://a.io/live"], "uncertain")

    def test_urls_command_prints_json_for_the_given_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "engine").mkdir()
            example = (ROOT / "search.example.yml").read_text(encoding="utf-8")
            (tmp / "search.yml").write_text(example.replace("engine_dir: ../scan-engine", "engine_dir: engine"),
                                            encoding="utf-8")
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            node = bin_dir / "node"
            node.write_text("#!%s\nimport sys\nsys.stdout.write('\\u274c expired      (api) '"
                            " + sys.argv[-1] + '\\n           gone\\n')\n" % sys.executable)
            node.chmod(0o755)
            env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "liveness.py"), "urls",
                                   "--root", str(tmp), "https://a.io/gone"],
                                  capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"https://a.io/gone": "expired"})

    def test_output_is_decoded_as_utf8_whatever_the_locale(self):
        runner = Runner()
        liveness.check_live(Path("."), self.URLS, runner=runner)
        kwargs = runner.calls[0][1]
        self.assertEqual((kwargs["encoding"], kwargs["errors"]), ("utf-8", "replace"))

    def _fake_engine(self, tmp):
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        node = bin_dir / "node"
        node.write_text("#!%s\nimport sys\nsys.stdout.buffer.write("
                        "'\\u2705 active       (api) '.encode('utf-8') + sys.argv[-1].encode() + b'\\n')\n"
                        % sys.executable)
        node.chmod(0o755)
        (Path(tmp) / "engine").mkdir()
        example = (ROOT / "search.example.yml").read_text(encoding="utf-8")
        (Path(tmp) / "search.yml").write_text(
            example.replace("engine_dir: ../scan-engine", "engine_dir: engine"), encoding="utf-8")
        return {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "LC_ALL": "C", "LANG": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}

    def test_emoji_output_survives_an_ascii_locale(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fake_engine(tmp)
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "liveness.py"), "urls",
                                   "--root", tmp, "https://a.io/x"],
                                  capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"https://a.io/x": "active"})

    def test_urls_can_come_from_a_file_of_urls_or_resolve_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fake_engine(tmp)
            listed = Path(tmp) / "list.json"
            listed.write_text(json.dumps(["https://a.io/$(touch pwned)"]), encoding="utf-8")
            resolved = Path(tmp) / "resolve.json"
            resolved.write_text(json.dumps({"shortlist": "s.md", "jobs": [
                {"number": 1, "apply_url": "https://a.io/one"}], "missing": []}), encoding="utf-8")
            for src, url in ((listed, "https://a.io/$(touch pwned)"), (resolved, "https://a.io/one")):
                proc = subprocess.run([sys.executable, str(ROOT / "tools" / "liveness.py"), "urls",
                                       "--root", tmp, "--from", str(src)],
                                      capture_output=True, text=True, env=env, timeout=60, cwd=tmp)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(set(json.loads(proc.stdout)), {url})
            self.assertFalse((Path(tmp) / "pwned").exists())

    def test_urls_command_with_nothing_to_check_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._fake_engine(tmp)
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "liveness.py"), "urls", "--root", tmp],
                                  capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("no URLs", proc.stderr)


FAKE_CHECK = """#!%(python)s
import os, sys, time
open(os.path.join(os.path.dirname(__file__), 'pid'), 'w').write(str(os.getpid()))
for n in ("live", "browser", "done"):
    sys.stdout.write("\\u2705 active       (api) https://a.io/%%s\\n" %% n); sys.stdout.flush()
time.sleep(120)
"""


class CutOffTests(unittest.TestCase):
    def test_verdicts_printed_before_a_kill_are_in_the_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            node = bin_dir / "node"
            node.write_text(FAKE_CHECK % {"python": sys.executable})
            node.chmod(0o755)
            state = tmp / "seen_jobs.json"
            seen = {k: entry(f"https://a.io/{k}", liveness_checked=False)
                    for k in ("live", "browser", "done", "later")}
            state.write_text(json.dumps({"seen": seen}), encoding="utf-8")
            code = ("import sys; sys.path.insert(0, %r); import liveness; from pathlib import Path; "
                    "liveness.check(Path(%r), Path(%r), %r)"
                    % (str(ROOT / "tools"), str(state), str(tmp), list(seen)))
            env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
            child = subprocess.Popen([sys.executable, "-c", code], env=env, start_new_session=True,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def stop():
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.addCleanup(stop)

            def stop_fake():
                try:
                    os.kill(int((bin_dir / "pid").read_text()), signal.SIGKILL)
                except (OSError, ValueError):
                    pass
            self.addCleanup(stop_fake)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    done = [k for k, v in json.loads(state.read_text(encoding="utf-8"))["seen"].items()
                            if v.get("liveness_checked") is True]
                except ValueError:
                    done = []
                if len(done) == 3:
                    break
                time.sleep(0.1)
            stop()
            child.wait()
            stop_fake()
            stored = json.loads(state.read_text(encoding="utf-8"))["seen"]
            self.assertEqual(sorted(k for k, v in stored.items() if v["liveness_checked"] is True),
                             ["browser", "done", "live"])
            self.assertIs(stored["later"]["liveness_checked"], False)


if __name__ == "__main__":
    unittest.main()
