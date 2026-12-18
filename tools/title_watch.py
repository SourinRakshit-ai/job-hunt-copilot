#!/usr/bin/env python3
"""New title watch: job titles that passed the skills match but fit no title family.

Skills decide, titles do not. A job that clears the skills gate under a title
the owner never listed is still kept; this file counts such titles so /scan can
offer the most frequent ones every third scan. The owner accepts one (it joins
`title_families` in search.yml) or ignores it (it is never shown again).

    python3 tools/title_watch.py --accept-number 1 3 --ignore-number 2

The record is personal data (job_scraper/title_watch.json, gitignored) and is
written atomically, like dropped_jobs.json. Titles are stored lowercased with
whitespace collapsed. A reserved "_meta" key holds the scan counter; a job
titled exactly "_meta" is skipped rather than allowed to overwrite it.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import unicodedata
from datetime import date
from pathlib import Path
from typing import Literal

import yaml

from rank_state import save_state

ROOT = Path(__file__).resolve().parent.parent
META = "_meta"
STATUSES = ("pending", "accepted", "ignored")


# --- the engine's title-family rule, mirrored ---------------------------------
# scan-engine/title-keywords.mjs decides whether a job title matches a
# `title_filter.positive` entry; engine_config.py writes title_families into that
# list. Keep this section in step with compileKeyword / compilePositiveKeyword /
# foldTitle there, so a title the engine lets through via a family is never
# counted as new.

# Script ranges the engine's \p{Script=Han|Hiragana|Katakana|Hangul} excludes from
# "inside a word" (title-keywords.mjs WORD_CHAR). Characters of script Common, such
# as U+30FC and U+FF70, stay word characters there, so they are not listed.
_EDGE_RANGES = (
    (0x2E80, 0x2E99), (0x2E9B, 0x2EF3), (0x2F00, 0x2FD5), (0x3005, 0x3005), (0x3007, 0x3007),
    (0x3021, 0x3029), (0x3038, 0x303B), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFA6D),
    (0xFA70, 0xFAD9), (0x16FE2, 0x16FE3), (0x16FF0, 0x16FF1), (0x20000, 0x2A6DF),
    (0x2A700, 0x2EE5D), (0x2F800, 0x2FA1D), (0x30000, 0x323AF),  # Han
    (0x3041, 0x3096), (0x309D, 0x309F), (0x1B001, 0x1B11F), (0x1B132, 0x1B132),
    (0x1B150, 0x1B152), (0x1F200, 0x1F200),  # Hiragana
    (0x30A1, 0x30FA), (0x30FD, 0x30FF), (0x31F0, 0x31FF), (0x32D0, 0x32FE), (0x3300, 0x3357),
    (0xFF66, 0xFF6F), (0xFF71, 0xFF9D), (0x1AFF0, 0x1AFFE), (0x1B000, 0x1B000),
    (0x1B120, 0x1B122), (0x1B155, 0x1B155), (0x1B164, 0x1B167),  # Katakana
    (0x1100, 0x11FF), (0x302E, 0x302F), (0x3131, 0x318E), (0x3200, 0x321E), (0x3260, 0x327E),
    (0xA960, 0xA97C), (0xAC00, 0xD7A3), (0xD7B0, 0xD7FB), (0xFFA0, 0xFFDC),  # Hangul
)


def _fold(text) -> str:
    """foldTitle: lowercase, strip U+0300-U+036F after NFD, collapse whitespace runs."""
    decomposed = unicodedata.normalize("NFD", str(text or "").lower())
    stripped = re.sub("[\u0300-\u036f]", "", decomposed)
    return re.sub(r"\s+", " ", stripped)


def _is_word_char(ch: str) -> bool:
    """A letter, mark, digit or underscore. Han, kana and Hangul characters are word edges."""
    code = ord(ch)
    if any(lo <= code <= hi for lo, hi in _EDGE_RANGES):
        return False
    return ch == "_" or ch.isalnum() or unicodedata.category(ch).startswith("M")


def _occurs(text: str, needle: str, *, left: bool, right: bool) -> bool:
    """`needle` in `text`, optionally with a word edge required on either side."""
    start = text.find(needle)
    while start != -1:
        end = start + len(needle)
        ok_left = not left or start == 0 or not _is_word_char(text[start - 1])
        ok_right = not right or end == len(text) or not _is_word_char(text[end])
        if ok_left and ok_right:
            return True
        start = text.find(needle, start + 1)
    return False


def _term_matches(term: str, title: str) -> bool:
    if term.startswith("word:"):
        bare = term[5:].strip()
        return bool(bare) and _occurs(title, bare, left=True, right=True)
    if term.startswith("stem:"):
        bare = term[5:].strip()
        return bool(bare) and _occurs(title, bare, left=True, right=False)
    if re.fullmatch(r"[a-z]{2,3}", term):  # short acronyms match whole words only
        return _occurs(title, term, left=True, right=True)
    return term in title


def matches_family(title: str, families) -> bool:
    """True when the engine's title filter would keep `title` through one of `families`."""
    folded = _fold(title)
    for family in families:
        keyword = _fold(family).strip()
        if not keyword:
            continue
        terms = [t.strip() for t in re.split(r"\s+\+\s+", keyword) if t.strip()] or [keyword]
        if all(_term_matches(term, folded) for term in terms):
            return True
    return False


# --- the record -----------------------------------------------------------------

def _normalise(title: str) -> str:
    return " ".join(str(title or "").lower().split())


def _load(path: Path) -> dict:
    """The stored record. Missing or empty reads as empty; corrupt raises."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise ValueError(f"{path}: expected an object of title entries")
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    save_state(path, data)


def note_titles(path: Path, titles: list[str], families: tuple[str, ...], *,
                today: str | None = None) -> None:
    """Count each title that matches no family. Every job counts, so count tracks volume."""
    today = today or date.today().isoformat()
    data = _load(path)
    changed = False
    for raw in titles:
        title = _normalise(raw)
        if not title or title == META or matches_family(title, families):
            continue
        entry = data.setdefault(title, {"count": 0, "last_seen": today, "status": "pending"})
        entry["count"] = int(entry.get("count", 0)) + 1
        entry["last_seen"] = today
        changed = True
    if changed:
        _save(path, data)


def due_report(path: Path, scans_since_last: int, every: int = 3,
               top: int = 10) -> list[tuple[str, int]]:
    """Pending titles by count, then title, once `every` scans have passed; else nothing."""
    if scans_since_last < every:
        return []
    rows = [(title, int(entry.get("count", 0))) for title, entry in _load(path).items()
            if title != META and entry.get("status", "pending") == "pending"]
    rows.sort(key=lambda row: (-row[1], row[0]))
    return rows[:top]


def count_scan(path: Path, every: int = 3, top: int = 10) -> list[tuple[str, int]]:
    """Add one finished scan to the counter; on the report scan, return the rows and reset it."""
    data = _load(path)
    meta = data.get(META, {})
    scans = int(meta.get("scans_since_last_report", 0)) + 1
    rows = due_report(path, scans, every, top)
    data[META] = {**meta, "scans_since_last_report": 0 if scans >= every else scans}
    if scans >= every:
        data[META]["last_report"] = [title for title, _ in rows]  # what the owner was shown
    _save(path, data)
    return rows


def decide(path: Path, title: str, status: Literal["accepted", "ignored"]) -> None:
    """Mark a title accepted or ignored; either way it leaves every later report."""
    if status not in ("accepted", "ignored"):
        raise ValueError(f"status must be 'accepted' or 'ignored': {status!r}")
    key = _normalise(title)
    data = _load(path)
    if key == META or key not in data:
        raise ValueError(f"'{key}' is not in the title watch")
    data[key]["status"] = status
    _save(path, data)


# --- search.yml -----------------------------------------------------------------

_ITEM = re.compile(r"[ \t]*-(?:\s|$)")
_SKIPPABLE = re.compile(r"\s*(?:#.*)?$")


def accept_into_settings(settings_path: Path, title: str) -> bool:
    """Append `title` to title_families in search.yml, touching nothing else.

    Returns True when the file changed, False when the title was already there.
    The file is edited as text, so comments and spacing outside the list stay
    byte for byte; the result is parsed again before it replaces the original.
    A symlinked file is written through, and its mode is kept.
    """
    new = _normalise(title)
    if not new:
        raise ValueError("title is empty")
    if re.search(r"\s\+\s", new) or new.startswith(("word:", "stem:")):
        raise ValueError(f"'{new}' has engine syntax (' + ', 'word:' or 'stem:') and would not "
                         "match as a plain title; add it to title_families by hand if you mean it")
    target = Path(os.path.realpath(settings_path))
    raw = target.read_bytes().decode("utf-8")
    existing = (yaml.safe_load(raw) or {}).get("title_families")
    if existing is None:
        existing = []
    if not isinstance(existing, list):
        raise ValueError(f"{settings_path}: title_families must be a list")
    if any(_normalise(item) == new for item in existing if isinstance(item, str)):
        return False
    lines = raw.splitlines(keepends=True)
    head = next((i for i, line in enumerate(lines) if re.match(r"title_families:", line)), None)
    if head is None:
        raise ValueError(f"{settings_path}: title_families was not found at the start of a line")
    eol = "\r\n" if lines[head].endswith("\r\n") else "\n"
    rest = re.sub(r"\r?\n$", "", lines[head][len("title_families:"):])
    inline, comment = re.match(r"\s*([^#]*?)\s*(#.*)?$", rest).groups()
    if inline == "[]":
        lines[head] = "title_families:" + (f" {comment}" if comment else "") + eol
    elif inline:
        raise ValueError(f"{settings_path}: title_families is written on one line; switch it to "
                         "one item per line (a dash each) so a title can be added safely")
    last, indent = head, "  "
    for i in range(head + 1, len(lines)):
        if _ITEM.match(lines[i]):
            last, indent = i, re.match(r"[ \t]*", lines[i]).group(0)
        elif not _SKIPPABLE.match(lines[i]):
            break
    item = yaml.safe_dump([new], allow_unicode=True, default_flow_style=False, width=10**6).strip()
    if not lines[last].endswith(("\n", "\r")):
        lines[last] += eol
    lines.insert(last + 1, f"{indent}{item}{eol}")
    result = "".join(lines)
    parsed = (yaml.safe_load(result) or {}).get("title_families")
    if parsed != [*existing, new]:
        raise ValueError(f"{settings_path}: could not add '{new}' without changing other settings")
    mode = target.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".search.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(result.encode("utf-8"))
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def _accept(root: Path, path: Path, title: str) -> str:
    """Edit search.yml first; mark the title only once the edit worked."""
    key = _normalise(title)
    if key == META or key not in _load(path):
        raise ValueError(f"'{key}' is not in the title watch")
    added = accept_into_settings(root / "search.yml", key)
    decide(path, key, "accepted")
    return (f"Added '{key}' to title_families." if added
            else f"'{key}' was already in title_families.")


def _plan(path: Path, args) -> list[tuple[str, str]]:
    """Every requested (verdict, title), checked against the record. Raises before any write."""
    data = _load(path)
    shown = data.get(META, {}).get("last_report") or []
    wanted: list[tuple[str, str]] = []
    problems = []
    for verdict, numbers in (("accepted", args.accept_number), ("ignored", args.ignore_number)):
        for n in numbers:
            if not shown:
                problems.append("there is no stored report to number from; run /scrape until one prints")
                break
            if 1 <= n <= len(shown):
                wanted.append((verdict, shown[n - 1]))
            else:
                problems.append(f"there is no title number {n} in the last report")
    wanted += [("accepted", _normalise(t)) for t in args.accept]
    wanted += [("ignored", _normalise(t)) for t in args.ignore]
    for _, title in wanted:
        entry = data.get(title) if title != META else None
        if entry is None:
            problems.append(f"'{title}' is not in the title watch")
        elif entry.get("status", "pending") != "pending":
            problems.append(f"'{title}' was already {entry['status']}")
    if len({t for v, t in wanted if v == "accepted"} & {t for v, t in wanted if v == "ignored"}):
        problems.append("a title is both accepted and ignored in one command")
    if problems:
        raise ValueError("; ".join(dict.fromkeys(problems)) + ". Nothing was changed")
    return list(dict.fromkeys(wanted))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--accept-number", type=int, nargs="+", default=[], metavar="N",
                    help="add titles of the last printed report to title_families")
    ap.add_argument("--ignore-number", type=int, nargs="+", default=[], metavar="N",
                    help="never show titles of the last printed report again")
    ap.add_argument("--accept", action="append", default=[], metavar="TITLE", help=argparse.SUPPRESS)
    ap.add_argument("--ignore", action="append", default=[], metavar="TITLE", help=argparse.SUPPRESS)
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if not (args.accept_number or args.ignore_number or args.accept or args.ignore):
        ap.error("give --accept-number or --ignore-number with the numbers from the report")
    path = args.root / "job_scraper" / "title_watch.json"
    try:
        todo = _plan(path, args)
    except (ValueError, OSError) as err:
        print(f"Title watch: {' '.join(str(err).split())}", file=sys.stderr)
        return 1
    status = 0
    for verdict, title in todo:
        try:
            if verdict == "accepted":
                print(_accept(args.root, path, title))
            else:
                decide(path, title, "ignored")
                print(f"Ignoring '{title}'. It will not be shown again.")
        except (ValueError, OSError) as err:
            print(f"Title watch: {' '.join(str(err).split())}", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
