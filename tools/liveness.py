#!/usr/bin/env python3
"""Check that stored postings are still open before /rank scores them. No AI tokens.

    python3 tools/liveness.py check --keys "<key>,<key>,..."
    python3 tools/liveness.py urls <url> [<url> ...]

Takes the keys /rank is about to score, picks the ones a scan stored without the
open-posting check (liveness_checked is false), and asks the scan engine's
check-liveness.mjs about them (--no-record, so the engine's history is not
touched). A closed posting becomes status expired with expired_reason liveness
and is never scored; a live one is marked checked. A check that fails, times out
or cannot decide leaves the job unchecked, so a later run tries again.
Prints one JSON object with counts and the closed jobs.

`urls` is /apply's re-check of the few postings the owner picked: it takes URLs
instead of stored keys, touches no state file, lets the engine open a browser for
a page the free check cannot read, and prints one JSON object {url: verdict} where
a verdict is active, expired or uncertain.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal

import engine_run
from rank_state import STATE, _force_utf8_output, load_state, save_state
from search_settings import load_settings

ROOT = Path(__file__).resolve().parent.parent
BASE_TIMEOUT = 60  # seconds
SECONDS_PER_URL = 10
TIMEOUT_CEILING = 8 * 60  # /rank's Bash call is given 9 minutes
REASON_MAX = 200

# "✅ active       (api) <url>", "❌ expired            <url>", "⚠️ uncertain       <url>"
_VERDICT = re.compile(r"^(?:✅|❌|⚠️)\s+(active|expired|uncertain)\s+(?:\(api\)\s+)?(\S+)\s*$")


def parse_verdicts(stdout: str) -> dict[str, tuple[str, str]]:
    """{url: (verdict, reason)}; the reason is the indented line after a non-active verdict."""
    found: dict[str, tuple[str, str]] = {}
    last = None
    for line in stdout.splitlines():
        match = _VERDICT.match(line)
        if match:
            last = match.group(2)
            found[last] = (match.group(1), "")
        elif last and line.startswith("   ") and line.strip() and not found[last][1]:
            found[last] = (found[last][0], line.strip()[:REASON_MAX])
        else:
            last = None
    return found


Verdict = Literal["active", "expired", "uncertain"]
PER_URL_BROWSER_SECONDS = 30  # the browser fallback is slower than the free check


def check_live(engine_dir: Path, urls: list[str], *, runner=subprocess.run) -> dict[str, Verdict]:
    """Ask the engine whether each URL is still open. Never raises, never records.

    A URL the engine printed no verdict for, or any failure to run it, is "uncertain":
    not knowing is never treated as closed.
    """
    urls = list(dict.fromkeys(urls))
    # Only web links reach the engine: anything else could be read by it as an option.
    sendable = [u for u in urls if re.match(r"https?://", u, re.I)]
    if not sendable:
        return {url: "uncertain" for url in urls}
    timeout = min(TIMEOUT_CEILING, BASE_TIMEOUT + PER_URL_BROWSER_SECONDS * len(sendable))
    try:
        proc = runner(["node", "check-liveness.mjs", "--no-record", *sendable], cwd=engine_dir,
                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                      timeout=timeout)
        stdout = proc.stdout or ""
    except subprocess.TimeoutExpired as err:
        out = err.stdout or ""
        stdout = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
    except OSError:
        stdout = ""
    parsed = parse_verdicts(stdout)
    return {url: parsed.get(url, ("uncertain", ""))[0] for url in urls}


class SaveFailed(Exception):
    """The state file could not be read or written while a verdict was being saved."""


def _apply(entry: dict, verdict: str, reason: str) -> bool:
    """Write one verdict into an entry; True when it changed."""
    if verdict == "expired":
        entry.update({"status": "expired", "expired_reason": "liveness",
                      "liveness_checked": True, "liveness_reason": reason})
        return True
    if verdict == "active":
        entry["liveness_checked"] = True
        return True
    return False


def _save_verdicts(state_path: Path, due: dict, verdicts: dict, saved: set) -> None:
    """Reload the file, change only the keys with a new verdict, save atomically.

    The run can be cut off at any point and /rank may have written the file since it
    started, so nothing is held in memory across the run.
    """
    fresh = {k: v for k, v in due.items() if verdicts.get(v["url"], ("uncertain", ""))[0] != "uncertain"
             and k not in saved}
    if not fresh:
        return
    try:
        doc, seen = load_state(state_path)
        changed = []
        for key in fresh:
            if key in seen and _apply(seen[key], *verdicts[due[key]["url"]]):
                changed.append(key)
        save_state(state_path, doc)
    except (OSError, SystemExit) as err:  # load_state exits with a message on a bad file
        raise SaveFailed(str(err.code if isinstance(err, SystemExit) else err.strerror or err)) from None
    saved.update(changed)


def check(state_path: Path, engine_dir: Path, keys: list[str], *,
          runner=engine_run._run_watched, timeout: int | None = None) -> dict:
    doc, seen = load_state(state_path)
    due = {k: seen[k] for k in dict.fromkeys(keys)
           if k in seen and seen[k].get("liveness_checked") is False and seen[k].get("url")}
    out = {"requested": len(set(keys)), "to_check": len(due), "closed": [], "live": 0,
           "unchecked": 0, "warning": None}
    if not due:
        return out
    urls = list(dict.fromkeys(e["url"] for e in due.values()))
    timeout = timeout or min(TIMEOUT_CEILING, BASE_TIMEOUT + SECONDS_PER_URL * len(urls))
    if not Path(engine_dir).is_dir():
        out["warning"] = f"the scan engine folder was not found: {engine_dir}"
        out["unchecked"] = len(due)
        return out
    verdicts: dict = {}
    saved: set = set()
    save_failed = False
    seen_lines: list[str] = []

    def on_line(line: str) -> None:
        seen_lines.append(line)
        parsed = parse_verdicts("".join(seen_lines))
        if not parsed or not line.strip():
            return
        # A closed posting's reason is on the next line: hold that verdict until it arrives.
        last = list(parsed)[-1]
        ready = {u: v for u, v in parsed.items() if not (u == last and v[0] != "active" and not v[1])}
        verdicts.update(ready)
        _save_verdicts(state_path, due, verdicts, saved)

    try:
        proc = runner(["node", "check-liveness.mjs", "--no-record", "--no-fallback", *urls],
                      cwd=engine_dir, timeout=timeout, on_line=on_line)
        verdicts = parse_verdicts(proc.stdout or "")
        _save_verdicts(state_path, due, verdicts, saved)
        if getattr(proc, "timed_out", False):
            out["warning"] = (f"the open-posting check took longer than {max(1, timeout // 60)} "
                              f"minutes and was stopped; {len(verdicts)} of {len(urls)} were checked")
        elif not verdicts:
            out["warning"] = ("the open-posting check gave no result "
                              f"(exit code {proc.returncode}); the postings stay unchecked")
    except SaveFailed as err:
        save_failed = True
        out["warning"] = (f"the verdicts could not be saved ({err}); "
                          "the postings not yet saved stay unchecked")
    except FileNotFoundError:
        out["warning"] = engine_run.NODE_MISSING
    except OSError as err:
        out["warning"] = f"the open-posting check could not be started: {err.strerror or err}"
    for key, entry in due.items():
        verdict, reason = verdicts.get(entry["url"], ("uncertain", ""))
        if save_failed and key not in saved:
            verdict = "uncertain"
        if verdict == "expired":
            out["closed"].append({"key": key, "title": entry.get("title"),
                                  "company": entry.get("company"), "url": entry["url"]})
        elif verdict == "active":
            out["live"] += 1
        else:
            out["unchecked"] += 1
    return out


def summary_line(result: dict) -> str:
    line = (f"Checked {result['to_check']} postings: {len(result['closed'])} closed and skipped, "
            f"{result['live']} open")
    if result["unchecked"]:
        line += f", {result['unchecked']} could not be checked"
    return line + "."


def _urls_from_file(path: Path) -> list[str]:
    """URLs from a JSON list of strings, or from the `jobs` of `ready_to_apply.py resolve` output."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = [j.get("apply_url") for j in data.get("jobs", []) if isinstance(j, dict)]
    if not isinstance(data, list):
        raise ValueError("the file must hold a list of URLs or resolve output")
    return [u for u in data if isinstance(u, str) and u]


def main(argv=None) -> int:
    _force_utf8_output()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("check", help="check the given keys")
    cmd.add_argument("--keys", required=True, help="comma-separated keys from rank_state candidates")
    cmd.add_argument("--state", type=Path, default=STATE)
    cmd.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    urls_cmd = sub.add_parser("urls", help="re-check the given posting URLs; nothing is saved")
    urls_cmd.add_argument("urls", nargs="*", metavar="url")
    urls_cmd.add_argument("--from", dest="from_file", type=Path,
                          help="JSON file: a list of URLs, or `ready_to_apply.py resolve` output")
    urls_cmd.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        engine_dir = load_settings(args.root / "search.yml").engine_dir
    except (FileNotFoundError, ValueError, OSError) as err:
        print(f"Liveness check skipped: {' '.join(str(err).split())}", file=sys.stderr)
        return 1
    if args.command == "urls":
        urls = list(args.urls)
        if args.from_file:
            try:
                urls = [*_urls_from_file(args.from_file), *urls]
            except (OSError, ValueError) as err:
                print(f"Liveness check skipped: {' '.join(str(err).split())}", file=sys.stderr)
                return 1
        if not urls:
            print("Liveness check skipped: no URLs were given", file=sys.stderr)
            return 1
        print(json.dumps(check_live(engine_dir, urls), indent=2, ensure_ascii=False))
        return 0
    keys = [k.strip() for k in args.keys.split(",") if k.strip()]
    result = check(args.state, engine_dir, keys)
    result["line"] = summary_line(result)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
