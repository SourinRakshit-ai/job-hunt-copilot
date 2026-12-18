#!/usr/bin/env python3
"""Record of jobs /scan dropped, so a settings change can re-check them once.

Every dropped job is stored under its `make_key` with the reason it went and
the settings version in force. When the settings change, only the drops that
depend on the owner's skills or title lists are worth another look; a job
dropped for its location or for sponsorship wording does not change with them.
`mark_rechecked` stamps the new version, so the same drop is never re-checked
twice for one settings state.

The file is personal data (job_scraper/dropped_jobs.json, gitignored) and is
written atomically, like seen_jobs.json.
"""

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from job_key import make_key
from rank_state import save_state

REASONS = ("location", "sponsorship", "skills", "title")
RECHECKABLE = ("skills", "title")
FIELDS = ("url", "title", "company", "location")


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
        raise ValueError(f"{path}: expected an object of dropped-job entries")
    return data


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    save_state(path, data)


def record_drops(path: Path, drops: list[dict], version: str) -> int:
    """Upsert drops by make_key; return how many keys are new.

    A known key under the same version is left alone. Under a new version its
    `version` and `reason` follow the latest decision and `first_seen` stays.
    A drop may carry `matched_core` (the skills it did match); it is kept and
    follows the latest decision too. A drop may also carry `source` ("board" for
    a job-board result); the career-page re-check leaves board drops alone, and an
    entry without it counts as a career-page drop.
    """
    for item in drops:
        if item.get("reason") not in REASONS:
            raise ValueError(f"drop reason must be one of {', '.join(REASONS)}: {item.get('reason')!r}")
    data = _load(path)
    added, changed = 0, False
    for item in drops:
        key = item.get("key") or make_key(item.get("company"), item.get("title"), item.get("url") or "")
        entry = data.get(key)
        if entry is None:
            data[key] = {
                "key": key,
                **{field: item.get(field) for field in FIELDS},
                "reason": item["reason"],
                "version": version,
                "first_seen": date.today().isoformat(),
            }
            if "matched_core" in item:
                data[key]["matched_core"] = list(item["matched_core"])
            if item.get("source"):
                data[key]["source"] = item["source"]
            added += 1
            changed = True
        elif entry.get("version") != version:
            entry["version"], entry["reason"] = version, item["reason"]
            entry["rechecked_at"] = _now()
            if "matched_core" in item:
                entry["matched_core"] = list(item["matched_core"])
            else:
                entry.pop("matched_core", None)
            if item.get("source"):
                entry["source"] = item["source"]
            else:
                entry.pop("source", None)
            changed = True
    if changed:
        _save(path, data)
    return added


def is_board_drop(entry: dict) -> bool:
    return entry.get("source") == "board"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def due_for_recheck(path: Path, version: str) -> list[dict]:
    """Skills and title drops recorded under a different settings version.

    Never-rechecked drops come first, then the ones rechecked longest ago, so a batch
    limit cannot starve the newer drops. Ties keep the recorded order.
    """
    due = [
        entry for entry in _load(path).values()
        if entry.get("version") != version and entry.get("reason") in RECHECKABLE
    ]
    return sorted(due, key=lambda entry: entry.get("rechecked_at") or "")


def mark_rechecked(path: Path, keys: list[str], version: str) -> None:
    """Stamp `version` on the given keys so they are not due again."""
    data = _load(path)
    touched = False
    for key in keys:
        if key in data and data[key].get("version") != version:
            data[key]["version"] = version
            data[key]["rechecked_at"] = _now()
            touched = True
    if touched:
        _save(path, data)


def clear(path: Path, keys: list[str]) -> int:
    """Remove the given keys (a re-checked job that now passes); return how many were there."""
    data = _load(path)
    gone = [key for key in dict.fromkeys(keys) if key in data]
    for key in gone:
        del data[key]
    if gone:
        _save(path, data)
    return len(gone)


if __name__ == "__main__":
    print("dropped_jobs is a library for /scrape; it has no command line.", file=sys.stderr)
    sys.exit(2)
