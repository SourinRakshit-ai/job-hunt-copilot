#!/usr/bin/env python3
"""Run the scan engine, read what it added, and fetch job descriptions.

The engine is a separate Node install. This module only starts its processes
and reads its output; it never edits the engine's files.
"""

import dataclasses
import collections
import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import unquote_plus, urlsplit
from pathlib import Path

RECEIPT_VERSION = "careerops.scan.receipt@1"
SCAN_TIMEOUT = 30 * 60  # seconds; a scan that runs longer is stopped
JD_SCRIPT = Path(__file__).resolve().parent / "engine_jd.mjs"
NODE_MISSING = "Node.js was not found; install Node 22.13 or newer"
LABELS = ("posted", "trust", "yrs", "note")
_LABEL_RE = re.compile(r"^(%s):\s*(.*)$" % "|".join(LABELS), re.IGNORECASE)
_ROW_RE = re.compile(r"^\s*-\s*\[[ xX]\]\s*(.*)$")
TITLE_UNKNOWN = "(title unknown)"
_UNESCAPE_RE = re.compile(r"\\([\\\[\]])")

# Ported from scan-engine/url-key.mjs (TRACKING_PARAMS, CHANNEL_PARAM_*) and
# scan.mjs sanitizePipelineUrl. The engine writes a row's URL in this form while
# the receipt lists the raw URL, so both sides are put through the same rules.
# If a later engine update changes those rules, unmatched URLs are still kept
# and listed in ScanResult.unmatched_urls instead of being lost.
_TRACKING_PARAMS = [re.compile(p, re.IGNORECASE) for p in (
    r"^utm_", r"^gh_src$", r"^fbclid$", r"^gclid$", r"^mc_cid$", r"^mc_eid$",
    r"^igshid$", r"^_hsenc$", r"^_hsmi$", r"^trk$", r"^trackingid$", r"^msclkid$",
    r"^gbraid$", r"^wbraid$", r"^yclid$", r"^ttclid$", r"^twclid$", r"^li_fat_id$",
    r"^mkt_tok$")]
_CHANNEL_NAME = re.compile(r"^(?:source|src|ref)$", re.IGNORECASE)
_CHANNEL_VALUE = re.compile(
    r"^(?:job\s*boards?\s*:\s*)?(?:linkedin\d*|linkedinjp|indeed|glassdoor|ziprecruiter"
    r"|wellfound|dice|trueup)$", re.IGNORECASE)


@dataclass
class EngineJob:
    url: str
    company: str | None
    title: str
    location: str | None
    salary_text: str | None
    posted: str | None
    years_label: str | None


@dataclass
class ScanResult:
    receipt: dict
    jobs: list[EngineJob]
    failed_boards: list[dict]
    errors: list[dict]
    exit_code: int
    # Added URLs with no pipeline row. Each is still in `jobs` with an unknown title.
    unmatched_urls: list[str] = field(default_factory=list)


class EngineError(Exception):
    """A short, owner-readable message; `partial` holds whatever was read."""

    def __init__(self, message: str, partial: ScanResult | None = None, *,
                 exit_code: int | None = None, stderr_tail: str = "", startup: bool = False,
                 crashed: bool = False):
        super().__init__(message)
        self.startup = startup  # the engine could not be started at all, as opposed to a run that failed
        self.crashed = crashed  # it started and died without a result: a fault of the engine, not of a slow source
        self.partial = partial
        self.exit_code = exit_code
        self.stderr_tail = stderr_tail


def _unescape(value: str) -> str:
    return _UNESCAPE_RE.sub(r"\1", value)


def _strip_tracking(raw: str) -> str:
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if parts.scheme not in ("http", "https"):
        return raw
    q = raw.find("?")
    h = raw.find("#")
    if q < 0 or (0 <= h < q):
        return raw
    query = raw[q + 1:] if h < 0 else raw[q + 1:h]
    if "?" in query:
        return raw
    kept = []
    for pair in query.split("&"):
        if not pair:
            continue
        key, eq, value = pair.partition("=")
        key = unquote_plus(key)
        value = unquote_plus(value).strip() if eq else ""
        if any(p.search(key) for p in _TRACKING_PARAMS):
            continue
        if _CHANNEL_NAME.match(key) and _CHANNEL_VALUE.match(value):
            continue
        kept.append(pair)
    rebuilt = "&".join(kept)
    if rebuilt == query:
        return raw
    return raw[:q] + (f"?{rebuilt}" if rebuilt else "") + ("" if h < 0 else raw[h:])


def pipeline_url(raw: str) -> str:
    """The URL as the engine writes it into a pipeline row."""
    tokens = str(raw or "").split()
    if not tokens:
        return ""
    url = _strip_tracking(tokens[0])
    for char, repl in (("\\", "\\\\"), ("[", "\\["), ("]", "\\]"), ("`", "%60"),
                       ("<", "%3C"), (">", "%3E"), ("|", "%7C")):
        url = url.replace(char, repl)
    return url


def parse_pipeline_row(line: str) -> EngineJob | None:
    """Parse one `data/pipeline.md` row, or return None if it is not a job row."""
    match = _ROW_RE.match(line)
    if not match:
        return None
    labeled: dict[str, str] = {}
    positional: list[str] = []
    for cell in (c.strip() for c in match.group(1).split("|")):
        label = _LABEL_RE.match(cell)
        if label:
            labeled.setdefault(label.group(1).lower(), label.group(2).strip())
        else:
            positional.append(cell)
    if len(positional) < 3 or not re.match(r"https?://\S+$", positional[0]):
        return None
    url, company, title, *rest = positional
    location = _unescape(rest[0]) if rest else ""
    return EngineJob(
        url=url,
        company=_unescape(company) or None,
        title=_unescape(title) or TITLE_UNKNOWN,
        location=location or None,
        salary_text=(rest[1] if len(rest) > 1 else "") or None,
        posted=labeled.get("posted") or None,
        years_label=labeled.get("yrs") or None,
    )


def _find_receipt(stdout: str) -> dict | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("version") == RECEIPT_VERSION:
            return data
    return None


def _tail(text: str | None, lines: int = 20) -> str:
    return "\n".join((text or "").splitlines()[-lines:])


_SOURCES_RE = re.compile(r"scan:\s*(\d+)/(\d+) sources done")
_JDS_RE = re.compile(r"scan:\s*(\d+)/(\d+) JDs read")


class _Progress:
    """What the scanner says it is doing, read from its output lines."""

    def __init__(self):
        self.phase = ""
        self.last_line = ""

    def feed(self, line: str) -> None:
        line = line.rstrip()
        if not line.strip():
            return
        self.last_line = line.strip()
        if match := _SOURCES_RE.search(line):
            self.phase = f"reading job boards ({match.group(1)} of {match.group(2)} done)"
        elif match := _JDS_RE.search(line):
            self.phase = f"reading job descriptions ({match.group(1)} of {match.group(2)} done)"


class _WatchedRun(subprocess.CompletedProcess):
    """A finished (or stopped) engine process plus where it had got to."""

    phase = ""
    last_line = ""
    timed_out = False


def _stop(proc: subprocess.Popen) -> None:
    """End the engine and the processes in its group.

    Playwright starts Chromium in its own process group, so this does not reach the
    browser; the engine closes it itself on a normal exit.
    """
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGTERM)
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
        proc.wait()
    except ProcessLookupError:
        pass


def _run_watched(args, *, cwd, timeout, on_line=None, **_ignored) -> _WatchedRun:
    """Run the engine, reading its output as it arrives.

    Stops it, and its process group, when `timeout` seconds pass. Output is drained
    continuously, so the engine never blocks on a full pipe.
    `on_line` gets every stdout line as it arrives.
    """
    proc = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace",
                            start_new_session=hasattr(os, "killpg"))
    lines: queue.Queue = queue.Queue()
    stdout: list[str] = []
    stderr: collections.deque = collections.deque(maxlen=200)

    def pump(stream, is_stdout):
        for line in stream:
            lines.put((is_stdout, line))
        lines.put(None)

    threads = [threading.Thread(target=pump, args=(proc.stdout, True), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, False), daemon=True)]
    for t in threads:
        t.start()
    progress = _Progress()
    start = time.monotonic()
    deadline = start + timeout
    open_streams = 2
    timed_out = False

    def over_limits() -> bool:
        nonlocal timed_out
        if time.monotonic() >= deadline:
            timed_out = True
        return timed_out

    try:
        while open_streams:
            try:
                item = lines.get(timeout=0.5)
            except queue.Empty:
                if over_limits():
                    break
                continue
            if item is None:
                open_streams -= 1
                continue
            is_stdout, line = item
            (stdout if is_stdout else stderr).append(line)
            progress.feed(line)
            if on_line and is_stdout:
                on_line(line)
            if over_limits():
                break
    except BaseException:
        _stop(proc)  # an error in on_line must not leave the engine or its browser running
        proc.stdout.close()
        proc.stderr.close()
        raise
    if timed_out:
        _stop(proc)
    else:
        proc.wait()
    for t in threads:
        t.join(timeout=2)
    proc.stdout.close()
    proc.stderr.close()
    run = _WatchedRun(args, proc.returncode, "".join(stdout), "".join(stderr))
    run.phase, run.last_line = progress.phase, progress.last_line
    run.timed_out = timed_out
    return run


def _start(runner, args, engine_dir: Path, what: str, **kwargs):
    """Run a Node process, turning start-up failures into EngineError."""
    if not engine_dir.is_dir():
        raise EngineError(f"the scan engine folder was not found: {engine_dir}", startup=True)
    try:
        return runner(args, **kwargs)
    except FileNotFoundError:
        raise EngineError(NODE_MISSING, startup=True) from None
    except OSError as err:
        raise EngineError(f"{what} could not be started: {err.strerror or err}", startup=True) from None


def _stopped_message(minutes: float, proc) -> str:
    message = f"the scan took longer than {max(1, round(minutes))} minutes and was stopped"
    phase = getattr(proc, "phase", "")
    if phase:
        message += f" while {phase}"
    return message


def run_scan(engine_dir: Path, *, runner=None, timeout: int = SCAN_TIMEOUT,
             limit_minutes: "int | None" = None) -> ScanResult:
    """Run one engine scan and return the jobs it added (empty list if none).

    The scan never asks the engine to check that postings are still open: that slows a
    first scan past any limit, and /rank checks each job just before it scores it.
    `runner` replaces the process launcher in tests; it is called like subprocess.run.
    """
    engine_dir = Path(engine_dir)
    runner = _run_watched if runner is None else runner
    extra = {} if runner is _run_watched else {"capture_output": True, "text": True}
    command = ["node", "scan.mjs", "--json", "--quiet"]
    try:
        proc = _start(runner, command, engine_dir, "the scanner", cwd=engine_dir,
                      timeout=timeout, **extra)
    except subprocess.TimeoutExpired:
        raise EngineError(_stopped_message(limit_minutes or timeout / 60, None)) from None
    if getattr(proc, "timed_out", False):
        raise EngineError(_stopped_message(limit_minutes or timeout / 60, proc),
                          exit_code=proc.returncode, stderr_tail=_tail(proc.stderr))
    receipt = _find_receipt(proc.stdout or "")
    if receipt is None:
        raise EngineError("the scanner finished without a result line",
                          exit_code=proc.returncode, stderr_tail=_tail(proc.stderr), crashed=True)
    result = ScanResult(
        receipt=receipt, jobs=[],
        failed_boards=list(receipt.get("failed_boards") or []),
        errors=list(receipt.get("errors") or []),
        exit_code=proc.returncode)
    added = list(dict.fromkeys(receipt.get("added_urls") or []))
    if not added:
        return result
    try:
        text = (engine_dir / "data" / "pipeline.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise EngineError("the scanner's pipeline file could not be read", result,
                          exit_code=proc.returncode) from None
    by_url = {}
    for row in text.splitlines():
        job = parse_pipeline_row(row)
        if job:
            by_url[job.url] = job  # a later row for the same URL wins
    for raw in added:
        row = by_url.get(raw) or by_url.get(pipeline_url(raw))
        if row is None:
            result.unmatched_urls.append(raw)
            row = EngineJob(url=raw, company=None, title=TITLE_UNKNOWN, location=None,
                            salary_text=None, posted=None, years_label=None)
        else:
            row = dataclasses.replace(row, url=raw)
        result.jobs.append(row)
    return result


DESCRIPTION_BASE_TIMEOUT = 120  # seconds
DESCRIPTION_SECONDS_PER_LINK = 0.5
# Standalone ceiling for one description fetch. /scan keeps its whole run inside its own
# 10-minute budget (scan_pipeline.SCAN_BUDGET) and hands each step the time that is left.
DESCRIPTION_TIMEOUT_CEILING = 10 * 60


def description_timeout(count: int) -> int:
    return int(min(DESCRIPTION_TIMEOUT_CEILING,
                   DESCRIPTION_BASE_TIMEOUT + DESCRIPTION_SECONDS_PER_LINK * count))


DESCRIPTION_CHUNK = 100  # links per engine_jd.mjs process; a timeout keeps the chunks already read


class PartialDescriptions(EngineError):
    """The fetch stopped early; `read` holds the descriptions that did arrive."""

    def __init__(self, message: str, read: dict, failed: int = 0, **kwargs):
        super().__init__(message, **kwargs)
        self.read = read
        self.failed = failed  # links in chunks whose fetch failed (not counting ones left unread by the clock)


def _fetch_chunk(engine_dir, urls, runner, timeout):
    proc = _start(runner, ["node", str(JD_SCRIPT), str(engine_dir)], Path(engine_dir),
                  "the description fetcher", input=json.dumps(list(urls)),
                  capture_output=True, text=True, timeout=timeout)
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise EngineError("the description fetcher finished without a result",
                          exit_code=proc.returncode, stderr_tail=_tail(proc.stderr))
    return {u: data[u] if isinstance(data.get(u), str) else None for u in urls}


def fetch_descriptions(engine_dir: Path, urls: list[str], *, runner=subprocess.run,
                       timeout: int | None = None, chunk: int = DESCRIPTION_CHUNK) -> dict[str, str | None]:
    """Full description text per URL; None when the host has no public API or the request failed.

    Links are read in chunks within one overall `timeout`. A failed chunk is skipped and
    the rest are still read; when time runs out the rest are left unread. Either way
    PartialDescriptions carries what was read.
    """
    if not urls:
        return {}
    timeout = description_timeout(len(urls)) if timeout is None else timeout
    deadline = time.monotonic() + timeout
    out: dict[str, str | None] = {}
    problem: EngineError | None = None
    failed = 0
    for i in range(0, len(urls), chunk):
        left = deadline - time.monotonic()
        if left <= 0:
            problem = problem or EngineError(_timeout_text(timeout, len(urls)))
            break
        try:
            out.update(_fetch_chunk(engine_dir, urls[i:i + chunk], runner, left))
        except subprocess.TimeoutExpired:
            problem = EngineError(_timeout_text(timeout, len(urls)))
            break
        except EngineError as err:  # this chunk is lost; the next one may still work
            problem = problem or err
            failed += len(urls[i:i + chunk])
    if problem is None:
        return out
    if not out:
        raise problem
    raise PartialDescriptions(str(problem), out, failed, exit_code=problem.exit_code,
                              stderr_tail=problem.stderr_tail)


def _timeout_text(timeout: float, count: int) -> str:
    return (f"it took longer than {max(1, round(timeout / 60))} minutes and was "
            f"stopped while reading {count} job descriptions")
