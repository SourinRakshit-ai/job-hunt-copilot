#!/usr/bin/env python3
"""Propose a skills_threshold from the jobs you already applied to. Writes nothing.

    python3 tools/calibrate_skills.py

Scores the saved posting (documents/applications/<folder>/job_posting.md) of
every tracker row with status drafted, applied, interview, offer or hired and
a fit_rating of 60 or more, against skills_core and skills_secondary in
search.yml. The proposed threshold is the 10th percentile of those scores, so
about nine in ten of your past applications would have passed the gate.

A tracker row maps to its folder by the Subfolder naming rule in
documents/README.md (the same rule /apply and /outcome use): company and role,
lowercase, spaces to underscores, every other character dropped.
"""

import argparse
import math
import sys
from pathlib import Path

from job_filters import skills_score
from rank_state import _force_utf8_output, tracker_rows
from report_data import folder_name
from search_settings import load_settings

ROOT = Path(__file__).resolve().parent.parent
STATUSES = ("drafted", "applied", "interview", "offer", "hired")
MIN_FIT = 60
MIN_POSTINGS = 5
_GUARD_FOOTER = "\n## posting_guard"


def calibrate(scores: list) -> float:
    """10th percentile (nearest rank) of the scores, rounded down to 2 decimals."""
    if not scores:
        raise ValueError("calibrate needs at least one score")
    ranked = sorted(scores)
    value = ranked[math.ceil(0.10 * len(ranked)) - 1]
    return math.floor(value * 100 + 1e-9) / 100  # the epsilon keeps 0.29 from reading 0.28


def _fit(row: dict):
    try:
        return float(str(row.get("fit_rating") or "").strip())
    except ValueError:
        return None


def _posting(root: Path, folder: str):
    path = root / "documents" / "applications" / folder / "job_posting.md"
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    return text.split(_GUARD_FOOTER, 1)[0]  # the footer holds gate counts, not posting text


def collect(root: Path) -> dict:
    """Pick the calibration rows. Counts every row that is left out, and why."""
    stats = {"rows": 0, "wrong_status": 0, "blank_fit": 0, "low_fit": 0, "no_posting": 0,
             "duplicate": 0, "usable": []}
    seen = set()
    for row in tracker_rows(root / "job_search_tracker.csv"):
        stats["rows"] += 1
        if (row.get("status") or "").strip() not in STATUSES:
            stats["wrong_status"] += 1
            continue
        fit = _fit(row)
        if fit is None:
            stats["blank_fit"] += 1
        elif fit < MIN_FIT:
            stats["low_fit"] += 1
        else:
            folder = folder_name(row.get("company") or "", row.get("role") or "")
            text = _posting(root, folder)
            if text is None:
                stats["no_posting"] += 1
            elif folder in seen:
                stats["duplicate"] += 1  # a re-application shares its folder: score it once
            else:
                seen.add(folder)
                stats["usable"].append({"folder": folder, "text": text})
    return stats


def main(argv=None) -> int:
    _force_utf8_output()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        s = load_settings(args.root / "search.yml")
    except FileNotFoundError:
        print("search.yml was not found. Run python3 tools/search_settings.py --init first.")
        return 1
    except (ValueError, OSError) as err:
        print(" ".join(str(err).split()))
        return 1
    if not s.skills_core:
        print("skills_core is empty in search.yml. Add your core skills first, then run this again.")
        return 1

    stats = collect(args.root)
    scored = []
    for item in stats["usable"]:
        result = skills_score(item["text"], s.skills_core, s.skills_secondary)
        scored.append((result.score, item["folder"], result.matched_core))
    scored.sort(key=lambda x: (x[0], x[1]))

    print(f"Tracker rows read: {stats['rows']}")
    print(f"Left out, status not drafted/applied/interview/offer/hired: {stats['wrong_status']}")
    print(f"Excluded for blank fit rating: {stats['blank_fit']}")
    print(f"Left out, fit rating under {MIN_FIT}: {stats['low_fit']}")
    print(f"Excluded, no job_posting.md found: {stats['no_posting']}")
    if stats["duplicate"]:
        print(f"Left out, same folder as an earlier row: {stats['duplicate']}")
    print(f"Usable postings: {len(scored)}")
    print()
    print(f"Scores, lowest first ({len(s.skills_core)} core, {len(s.skills_secondary)} secondary terms):")
    for score, folder, matched in scored:
        print(f"  {score:.2f}  {folder}  [{len(matched)}/{len(s.skills_core)} core]")
    print()
    if len(scored) < MIN_POSTINGS:
        print(f"Only {len(scored)} usable postings, fewer than {MIN_POSTINGS}. "
              "The threshold would not be reliable, so none is proposed.")
        return 0
    threshold = calibrate([x[0] for x in scored])
    passing = sum(x[0] >= threshold for x in scored)
    print(f"Proposed threshold: {threshold}")
    print(f"{passing} of {len(scored)} past applications would pass at {threshold}.")
    print("Nothing was written. To switch the gate on, set skills_threshold in search.yml.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
