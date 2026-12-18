#!/usr/bin/env python3
"""The /scan pipeline: engine run, filters, job store. No AI tokens are spent.

    python3 tools/scan_pipeline.py

Re-checks the dropped jobs that are due, runs the scan engine over the sources in batches
(stopping before the soft time limit and keeping each finished batch), then keeps each
new job that sits in the owner's markets, is not refused for sponsorship
(abroad only) and, once skills_threshold is set, matches the owner's skills.
A job with no readable description is kept and marked. Survivors go to
job_scraper/seen_jobs.json for /rank; drops go to job_scraper/dropped_jobs.json.
Prints the funnel line, any failed boards and warnings, the jobs dropped for
sponsorship, and one JSON line. New titles are noted for the title watch
(title_watch.py); `scrape_state.py filter` counts the runs and prints the report.
"""

import argparse
import copy
import json
import sys
import time
from pathlib import Path

import dropped_jobs
import engine_config
import engine_run
import scan_rotation
import title_watch
from job_filters import check_job
from job_key import make_key
from rank_state import _force_utf8_output, load_state, save_state, tracker_pairs
from scrape_state import select
from search_settings import load_settings, settings_version

ROOT = Path(__file__).resolve().parent.parent
EXIT_BOARD_ERRORS = 2  # the engine's receipt code for "ran, with errors"
# Time kept back at the end of a batch for reading its job descriptions.
DESCRIPTION_RESERVE = 60
# A batch is never given less than this to run, so one slow source (the engine allows one
# board 4 minutes) does not make every later batch fail at once.
MIN_BATCH_CAP = 150
# No batch is started with less than this left, unless none has been tried yet.
MIN_BATCH_START = 60
# Small batches of suspect sources read at the start of a scan, at most.
SUSPECT_BATCHES_PER_SCAN = 4
# A source can legitimately need this long (the engine gives one board 240 s), so a stop is
# held against a batch only if the batch was given this long (or the most this scan could give).
# Suspect batches are given exactly this, and start only if it fits in the time left.
SLOW_SOURCE_CAP = 300
RECHECK_BUDGET = 90  # seconds of descriptions for the recheck, inside the soft limit


class ScanSetupError(Exception):
    """A problem with the owner's files, worded for the owner."""


def format_funnel(f: dict) -> str:
    return (f"{f['checked']:,} checked → {f['in_markets_and_open']:,} in your markets"
            f" → {f['past_skills']:,} past skills match → ranking {f['stored']:,}")


OPEN_CHECK_LINE = "Open-posting check: /rank checks each job just before it scores it."


def format_coverage(c: dict) -> str:
    minutes = max(1, round(c["seconds"] / 60))
    if c["read"] >= c["total"]:
        return f"Read all {c['total']} sources in {minutes} min."
    return (f"Read {c['read']} of {c['total']} sources in {minutes} min. "
            f"The next scan starts with the other {c['total'] - c['read']}.")


def _load_store(path: Path) -> tuple[dict, dict]:
    if not path.exists():
        doc = {"seen": {}}
        return doc, doc["seen"]
    try:
        return load_state(path)
    except SystemExit as err:
        raise ScanSetupError(f"{path.name} cannot be read ({err.code}); fix or restore it first") from None


def _record(job: engine_run.EngineJob | dict) -> dict:
    get = job.get if isinstance(job, dict) else lambda k: getattr(job, k, None)
    return {"url": get("url"), "title": get("title"), "company": get("company"),
            "location": get("location")}


def _drop_key(job: dict) -> str:
    return job.get("key") or _key(job.get("company"), job["title"], job["url"])


def _check(job: dict, description: str | None, s, drops: list, counts: dict, funnel: dict):
    """job_filters.check_job, with the TITLE_UNKNOWN-adjusted key so stored keys stay the same."""
    return check_job({**job, "key": _drop_key(job)}, description, s, drops, counts, funnel)


def _title_for_key(title: str, url: str) -> str:
    """A placeholder title would make every unknown-title job one job, so the URL stands in."""
    return f"{engine_run.TITLE_UNKNOWN} {url}" if title == engine_run.TITLE_UNKNOWN else title


def _key(company, title: str, url: str) -> str:
    """The one place a job's store key is made; select() and _store() both agree with it."""
    return make_key(company, _title_for_key(title, url), url)


def _select(jobs: list[dict], seen: dict, tracker) -> tuple[list[dict], dict]:
    """scrape_state.select on URL-distinct titles; returns the original jobs, display titles intact."""
    copies = [{**j, "title": _title_for_key(j["title"], j["url"]), "_orig": j} for j in jobs]
    fresh, counts = select(copies, seen, tracker)
    return [c["_orig"] for c in fresh], counts


def _entry(job: dict, verdict: dict, today: str) -> dict:
    """liveness_checked is false: /rank checks that the posting is still open before scoring it."""
    return {
        "url": job["url"], "title": job["title"], "company": job.get("company"),
        "location": job.get("location"), "salary_text": job.get("salary_text"),
        "source": "engine", "portal": "career-ops", "fit": "medium", "status": "new",
        "first_seen": today, "posted_date": job.get("posted"), "deadline": None,
        "liveness_checked": False,
        **verdict,
    }


def _store(path: Path, doc: dict, seen: dict, entries: list[dict]) -> list[str]:
    keys = []
    for entry in entries:
        key = _key(entry.get("company"), entry["title"], entry["url"])
        seen[key] = entry
        keys.append(key)
    if keys:
        path.parent.mkdir(parents=True, exist_ok=True)
        save_state(path, doc)
    return keys


def _descriptions(engine, engine_dir: Path, urls: list[str], warnings: list[str],
                  limit: float) -> tuple[dict, set]:
    """(texts, urls never read). A fetch failure keeps every job: the engine has already marked them seen.

    `limit` is the most seconds this step may take. A fetch that ran out of time keeps
    the descriptions it had read.
    """
    if not urls:
        return {}, set()
    timeout = int(max(30, min(engine_run.description_timeout(len(urls)), limit)))
    try:
        return engine.fetch_descriptions(engine_dir, urls, timeout=timeout), set()
    except engine_run.PartialDescriptions as err:
        texts = err.read
        lost = f", {err.failed} failed" if err.failed else ""
        warnings.append(f"Job descriptions: {len(texts)} of {len(urls)} were read{lost} ({err}); "
                        "the rest were kept without the sponsorship and skills checks.")
        return texts, {u for u in urls if u not in texts}
    except engine_run.EngineError as err:
        warnings.append(f"Job descriptions could not be fetched ({err}); "
                        "jobs were kept without the sponsorship and skills checks.")
        return {}, set(urls)


def _recheck(repo_root: Path, engine, s, version: str, today: str, doc, seen, tracker,
             warnings, stored_keys, sponsorship_drops, limit: float = RECHECK_BUDGET) -> tuple[int, int]:
    """Re-check due drops. Returns (rechecked, stored). Kept out of the funnel.

    Only as many drops as the description budget can read are taken, oldest first; the rest
    stay due for the next scans. A drop whose description was not read stays due too: it is
    never passed, cleared or stamped on a guess.
    """
    funnel = dict.fromkeys(("in_markets_and_open", "described", "past_sponsorship", "past_skills"), 0)
    counts = {"location": 0, "sponsorship": 0, "skills": 0}
    path = repo_root / "job_scraper" / "dropped_jobs.json"
    try:
        due = [e for e in dropped_jobs.due_for_recheck(path, version) if not dropped_jobs.is_board_drop(e)]
    except ValueError as err:
        raise ScanSetupError(str(err)) from None
    if not due:
        return 0, 0
    room = max(1, int(limit / engine_run.DESCRIPTION_SECONDS_PER_LINK))
    batch = due[:room]
    jobs = {entry["key"]: {**entry, "posted": None, "salary_text": None} for entry in batch}
    fresh, _ = _select(list(jobs.values()), seen, tracker)
    fresh_urls = {j["url"] for j in fresh}
    texts, unread = _descriptions(engine, s.engine_dir, [j["url"] for j in fresh], warnings, limit)
    entries, drops, passed, waiting = [], [], [], []
    for key, job in jobs.items():
        if job["url"] not in fresh_urls:
            passed.append(key)  # already in the store or tracker under another link: nothing to re-check
            continue
        if job["url"] in unread:
            waiting.append(key)  # no description: leave it due, decide nothing
            continue
        verdict = _check(job, texts.get(job["url"]), s, drops, counts, funnel)
        if verdict:
            entries.append(_entry(job, verdict, today))
            passed.append(key)
    new_keys = _store(repo_root / "job_scraper" / "seen_jobs.json", doc, seen, entries)
    stored_keys.extend(new_keys)
    dropped_jobs.clear(path, passed)
    sponsorship_drops.extend(_record(d) for d in drops if d["reason"] == "sponsorship")
    dropped_jobs.record_drops(path, drops, version)  # a drop that still fails takes the new version, reason and matched_core
    failed = [k for k in jobs if k not in passed and k not in waiting]
    dropped_jobs.mark_rechecked(path, failed, version)
    left = len(due) - len(batch) + len(waiting)
    if left:
        warnings.append(f"Note: {left} earlier drops are still waiting for a re-check; "
                        "the next scans take them.")
    return len(batch) - len(waiting), len(new_keys)


def _restore_full_config(s, repo_root: Path) -> None:
    """Leave the full source list in place for anything that runs the engine by hand."""
    if s.engine_dir.is_dir():
        try:
            engine_config.write_engine_config(s, repo_root)
        except (OSError, ValueError, KeyError):
            pass


def run(repo_root: Path, *, engine=engine_run, today: str) -> dict:
    repo_root = Path(repo_root)
    started = time.monotonic()
    settings_path = repo_root / "search.yml"
    try:
        s = load_settings(settings_path)
    except FileNotFoundError:
        raise ScanSetupError("search.yml was not found. Run python3 tools/search_settings.py --init "
                             "to create it.") from None
    except (ValueError, OSError) as err:
        raise ScanSetupError(" ".join(str(err).split())) from None
    version = settings_version(s)
    soft_deadline = started + s.scan_soft_minutes * 60
    try:
        sources = engine_config.enabled_sources(s, repo_root)
    except FileNotFoundError:
        raise ScanSetupError(f"{engine_config.COMPANIES_FILE} was not found.") from None
    except KeyError:
        raise ScanSetupError(f"{engine_config.COMPANIES_FILE} has no tracked_companies list.") from None
    except ValueError as err:
        raise ScanSetupError(" ".join(str(err).split())) from None
    if not sources:
        raise ScanSetupError("no sources are enabled; check config/scan_companies.yml and search.yml.")
    store_path = repo_root / "job_scraper" / "seen_jobs.json"
    dropped_path = repo_root / "job_scraper" / "dropped_jobs.json"
    doc, seen = _load_store(store_path)
    tracker = tracker_pairs(repo_root / "job_search_tracker.csv")

    funnel = dict.fromkeys(("checked", "in_markets_and_open", "described", "past_sponsorship",
                            "past_skills", "stored", "rechecked"), 0)
    counts = {"location": 0, "sponsorship": 0, "skills": 0, "already_seen": 0, "already_applied": 0}
    warnings: list[str] = []
    stored_keys: list[str] = []
    sponsorship_drops: list[dict] = []

    rechecked, rechecked_stored = _recheck(repo_root, engine, s, version, today, doc, seen,
                                           tracker, warnings, stored_keys, sponsorship_drops,
                                           limit=min(RECHECK_BUDGET, s.scan_soft_minutes * 60 / 4))
    funnel["rechecked"] = rechecked

    # Sources are read in name order from the saved one, wrapping round. A batch that was
    # stopped becomes a suspect group (see scan_rotation) and is read apart from the rest.
    saved = scan_rotation.load_state(repo_root)
    known = {c["name"] for c in sources}
    suspects: list[dict] = []
    for g in saved["suspects"]:  # a source taken out of the settings drops out of its group
        g["names"] = [n for n in g["names"] if n in known]
        if g["names"]:
            suspects.append(g)
    progress = saved["progress"]
    scans = saved["scans"] + 1
    hold = saved["held"]  # the first normal batch was stopped for want of time: it goes first now
    before = copy.deepcopy(suspects)  # the place this scan found, kept in case the engine itself is broken
    progress_before = progress
    if saved["damaged"]:
        warnings.append("Warning: job_scraper/scan_rotation.json could not be read, so this scan "
                        "started its place in the source list again.")
    in_suspects = {n for g in suspects for n in g["names"]}
    ordered = sorted(sources, key=lambda c: scan_rotation.order_key(c["name"]))
    total = len(ordered)
    normal = [c for c in ordered if c["name"] not in in_suspects]
    names = [c["name"] for c in normal]
    at = scan_rotation.start_index(repo_root, names) if names else 0
    rotated = normal[at:] + normal[:at]
    size = s.scan_batch_size
    batches = [rotated[i:i + size] for i in range(0, len(rotated), size)]
    resume_before = names[at] if names else ""
    tried: set[int] = set()
    done_sources = 0
    attempts = 0
    crashes = 0
    blank = 0  # batches where every board failed and nothing was read
    # How long normal batches took, for the guess whether another fits. Suspect and held batches
    # are left out: they run to a fixed cap, and a retry that stops would block every normal batch.
    normal_done: list[float] = []
    normal_stopped: list[float] = []
    entries_all: list[dict] = []
    failed_boards: list[dict] = []
    errors: list[dict] = []
    last_crash: engine_run.EngineError | None = None
    unknown = {"unmatched": 0, "no_title": 0}

    def remember() -> None:
        """Save the place after every batch, so a killed run keeps it.

        The next scan starts at the first normal batch not yet tried. Stopped batches
        are out of the rotation (they are suspects), so the pointer only moves forward.
        """
        untried = [i for i in range(len(batches)) if i not in tried]
        resume = batches[untried[0]][0]["name"] if untried else (names[at] if names else "")
        scan_rotation.save(repo_root, resume, suspects, progress, scans, hold)

    def attempt(batch: list, cap: int, short: bool = False) -> str:
        """Read one batch and store its jobs.

        Returns "read", "stopped" (the sources are under suspicion) or, when `short` says the
        cap was too small to prove anything about them and the batch ran out of time, "held".
        """
        nonlocal last_crash, crashes, blank, done_sources, attempts
        listing = ", ".join(c["name"] for c in batch)
        label = f"{batch[0]['name']} and {len(batch) - 1} more: {listing}" if len(batch) > 1 else listing
        began = time.monotonic()
        attempts += 1
        try:
            if s.engine_dir.is_dir():
                engine_config.write_engine_config(s, repo_root, [c["name"] for c in batch])
            result = engine.run_scan(s.engine_dir, timeout=cap,
                                     limit_minutes=max(1, round(cap / 60)))
        except engine_run.EngineError as err:
            if err.startup:  # the engine cannot be started at all: nothing to keep, so the scan fails
                err.rechecked = (rechecked, rechecked_stored)
                raise
            if err.crashed:
                last_crash, crashes = err, crashes + 1
            held = short and not err.crashed
            again = ("They are tried first on the next scan." if held
                     else "They are tried again in smaller groups on the next scans.")
            lines = err.stderr_tail.strip().splitlines() if err.crashed else []
            said = f" The scanner said: {lines[-1].strip()}" if lines else ""
            warnings.append(f"Warning: these sources were not read ({err}): {label}. {again}{said}")
            lost = (err.partial.receipt.get("added_urls") if err.partial else None) or []
            if lost:
                warnings.append(f"Warning: the scanner found {len(lost)} jobs in them but they could not "
                                "be read (the pipeline file was unreadable).")
            return "held" if held else "stopped"
        funnel["checked"] += int(result.receipt.get("found") or 0)
        if result.exit_code not in (0, EXIT_BOARD_ERRORS):
            warnings.append(f"Warning: the scanner stopped with exit code {result.exit_code}, "
                            "so its results may be incomplete.")
        nothing_read = int(result.receipt.get("found") or 0) == 0 and (result.failed_boards or result.errors)
        if nothing_read:
            warnings.append(f"Warning: the scanner checked no postings for these sources. "
                            f"Nothing was read, so no jobs were found: {label}.")
        failed_boards.extend(result.failed_boards)
        errors.extend(result.errors)

        jobs = [{**vars(j)} for j in result.jobs]
        fresh, skipped = _select(jobs, seen, tracker)
        counts["already_seen"] += skipped["already_seen"] + skipped["repeated_in_batch"]
        counts["already_applied"] += skipped["already_applied"]
        texts, _ = _descriptions(engine, s.engine_dir, [j["url"] for j in fresh], warnings,
                                 max(30, soft_deadline - time.monotonic()))
        entries, drops = [], []
        for job in fresh:
            verdict = _check(job, texts.get(job["url"]), s, drops, counts, funnel)
            if verdict:
                entries.append(_entry(job, verdict, today))
        sponsorship_drops.extend(_record(d) for d in drops if d["reason"] == "sponsorship")
        engine_keys = _store(store_path, doc, seen, entries)  # before the drop record: a store failure loses no survivors
        stored_keys.extend(engine_keys)
        funnel["stored"] += len(engine_keys)
        unmatched = set(result.unmatched_urls)
        unknown["unmatched"] += sum(e["url"] in unmatched for e in entries)
        unknown["no_title"] += sum(e["title"] == engine_run.TITLE_UNKNOWN and e["url"] not in unmatched
                                   for e in entries)
        entries_all.extend(entries)
        try:
            dropped_jobs.record_drops(dropped_path, drops, version)
        except ValueError as err:
            raise ScanSetupError(str(err)) from None
        if nothing_read:  # every board failed: treated like a stopped batch
            blank += 1
            return "stopped"
        done_sources += len(batch)
        return "read"

    def may_start(room: int = 0) -> bool:
        """`room` is the time a batch needs to fit in; the first batch of a scan is always allowed."""
        left = soft_deadline - time.monotonic()
        if left <= 0 or (attempts and (left < MIN_BATCH_START or left < room)):
            return False
        known = normal_done or normal_stopped
        return not (attempts and known and sum(known) / len(known) > left)

    def batch_cap(left: float) -> int:
        return max(MIN_BATCH_CAP, int(left - DESCRIPTION_RESERVE))

    # The most any batch of this scan can be given, up to SLOW_SOURCE_CAP. The first batch of a
    # scan gets it, so its stop always counts; a later batch given less only ran out of time.
    proof_cap = min(SLOW_SOURCE_CAP, batch_cap(soft_deadline - time.monotonic()))

    def read_normal(idx: int, held_first: bool = False) -> bool:
        """Read normal batch `idx`. False when it was held: the scan stops and it goes first next time."""
        nonlocal progress, hold
        batch = batches[idx]
        left = soft_deadline - time.monotonic()
        cap = batch_cap(left)
        if held_first:  # owed a full try, no more: SLOW_SOURCE_CAP, or all the time there is
            cap = min(SLOW_SOURCE_CAP, int(left))
        tried.add(idx)
        progress += len(batch)
        began = time.monotonic()
        outcome = attempt(batch, cap, short=bool(attempts) and cap < proof_cap)
        if not held_first:
            (normal_done if outcome == "read" else normal_stopped).append(time.monotonic() - began)
        if outcome == "held":
            tried.discard(idx)
            progress -= len(batch)
            hold = True
            remember()
            return False
        if outcome == "stopped":
            suspects.append({"names": [c["name"] for c in batch], "fails": 1, "tried": progress,
                             "scan": scans})
        remember()
        return True

    # 1. A held batch goes first, before any suspect can use the time, with a full-length cap.
    #    As the first batch of the scan its stop always counts, so a batch is held once, never twice.
    first_normal = 0
    if hold and batches:
        hold, first_normal = False, 1
        read_normal(0, held_first=True)
    else:
        hold = False

    # 2. Suspects: a few small batches at most, only if a full SLOW_SOURCE_CAP fits in the time
    #    left (the first batch of a scan excepted) and never more than one that stops. A group is
    #    split in halves, the first half is read, and a single source that keeps stopping is
    #    parked and tried again after 2, 4, then at most 8 scans.
    for _ in range(SUSPECT_BATCHES_PER_SCAN):
        due = [g for g in suspects
               if g["scan"] != scans  # not one that stopped earlier in this scan
               and not (len(g["names"]) == 1 and g["fails"] >= scan_rotation.PARK_AFTER
                        and scans - g["scan"] < scan_rotation.retry_gap(g["fails"]))]
        # Least recently stopped first, so no group starves the others. The scan number is the
        # clock: `tried` does not move in a scan that reads nothing but suspects.
        due.sort(key=lambda g: (g["scan"], g["tried"]))
        if not due or not may_start(SLOW_SOURCE_CAP):
            break
        group = due[0]
        if len(group["names"]) > 1:
            half = (len(group["names"]) + 1) // 2
            first = {**group, "names": group["names"][:half], "fails": 0}
            second = {**group, "names": group["names"][half:], "fails": 0}
            suspects[suspects.index(group):suspects.index(group) + 1] = [first, second]
            group = first
        by_name = {c["name"]: c for c in ordered}
        batch = [by_name[n] for n in group["names"]]
        if attempt(batch, SLOW_SOURCE_CAP) == "read":
            suspects.remove(group)
            progress += len(batch)
            remember()
        else:
            group["fails"] += 1
            group["tried"] = progress
            group["scan"] = scans
            remember()
            break

    # 3. The normal rotation, in name order from the saved source.
    for idx in range(first_normal, len(batches)):
        if not may_start() or not read_normal(idx):
            break

    if crashes >= 2 and crashes == attempts:
        # Two or more batches died without a result and none timed out or finished: the engine is
        # broken, and nothing here says anything about the sources. Leave the place as this scan
        # found it. One lone crash proves less (a slow crash, a single batch): it is a suspect.
        scan_rotation.save(repo_root, resume_before, before, progress_before, saved["scans"], saved["held"])
        _restore_full_config(s, repo_root)
        failure = engine_run.EngineError(f"the scanner stopped with an error: {last_crash}",
                                         exit_code=last_crash.exit_code, stderr_tail=last_crash.stderr_tail)
        failure.rechecked = (rechecked, rechecked_stored)
        raise failure

    if attempts and blank == attempts:
        # Every batch had every board fail: the network was down, which says nothing about the
        # sources. Like a broken engine, leave the place as this scan found it.
        scan_rotation.save(repo_root, resume_before, before, progress_before, saved["scans"], saved["held"])
        warnings.append("No source could be read this scan (every board failed, check the network). "
                        "The rotation is unchanged, so the next scan retries the same sources.")

    for what, n in (("the scanner listed the link but not its row", unknown["unmatched"]),
                    ("the row had no title", unknown["no_title"])):
        if n:
            warnings.append(f"{n} job{'s' if n != 1 else ''} kept with an unknown title ({what}).")

    watch_path = repo_root / "job_scraper" / "title_watch.json"
    try:  # a side feature: a bad record must not hide a scan that already stored its jobs
        # The run counter and the report belong to `scrape_state.py filter`.
        title_watch.note_titles(watch_path, [e["title"] for e in entries_all if e["skills_score"] is not None
                                 and e["title"] != engine_run.TITLE_UNKNOWN],
                                s.title_families, today=today)
    except (ValueError, OSError) as err:
        warnings.append(f"Warning: the new title watch was skipped ({' '.join(str(err).split())}).")

    coverage = {"read": min(done_sources, len(sources)), "total": len(sources), "seconds": time.monotonic() - started}
    _restore_full_config(s, repo_root)

    return {
        "coverage": coverage,
        "funnel": funnel,
        "rechecked_stored": rechecked_stored,
        "stored_total": len(stored_keys),
        "stored_keys": stored_keys,
        "dropped": counts,
        "errors": [f"{e.get('company')}: {e.get('error')}" for e in errors],
        "failed_boards": failed_boards,
        "warnings": warnings,
        "sponsorship_drops": sponsorship_drops,
    }


def _recheck_line(rechecked: int, stored: int) -> str:
    return f"Re-checked {rechecked} earlier drops after a settings change, {stored} now stored"


def _print_failure(err: engine_run.EngineError) -> None:
    print(f"Scan failed: {err}", file=sys.stderr)
    rechecked, stored = getattr(err, "rechecked", (0, 0))
    if rechecked:
        print(_recheck_line(rechecked, stored), file=sys.stderr)
    if err.stderr_tail:
        print(err.stderr_tail, file=sys.stderr)
    added = (err.partial.receipt.get("added_urls") if err.partial else None) or []
    if added:
        n = len(added)
        print(f"The scanner found {n} job{'s' if n != 1 else ''} but they could not be read "
              "(the pipeline file was unreadable).", file=sys.stderr)


def main(argv=None, *, engine=engine_run, today: str | None = None) -> int:
    _force_utf8_output()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if today is None:
        from datetime import date
        today = date.today().isoformat()
    try:
        result = run(args.root, engine=engine, today=today)
    except ScanSetupError as err:
        print(f"Scan setup: {err}", file=sys.stderr)
        return 1
    except engine_run.EngineError as err:
        _print_failure(err)
        return 1
    print(format_funnel(result["funnel"]))
    if result["funnel"]["rechecked"]:
        print(_recheck_line(result["funnel"]["rechecked"], result["rechecked_stored"]))
    print(format_coverage(result["coverage"]))
    print(OPEN_CHECK_LINE)
    for line in result["warnings"]:
        print(line)
    for board in result["failed_boards"]:
        print(f"Failed board: {board.get('company')} | {board.get('reason')}")
    boards = {b.get("company") for b in result["failed_boards"]}
    for line in result["errors"]:
        if line.split(":", 1)[0] not in boards:
            print(f"Scanner error: {line}")
    for drop in result["sponsorship_drops"]:
        print(f"Dropped for sponsorship: {drop['company']} | {drop['title']} | {drop['url']}")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
