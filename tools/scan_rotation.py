#!/usr/bin/env python3
"""Where the next /scan starts reading sources, and which sources are under suspicion.

/scan reads the sources in batches and stops before the soft time limit, so a scan
may not reach them all. job_scraper/scan_rotation.json remembers the next source in
name order, so the next scan starts there and wraps; every source is read over
successive scans. A batch that is stopped for running too long is taken out of the
rotation as a suspect group. On later scans it is split in halves, one half at a time,
until the source that hangs is alone; the others go back to normal batches. A single
source that keeps stopping is parked and tried again after 2, 4, then at most 8 scans,
so it cannot use the time the others need. A normal batch that stopped while it had too
little time to prove anything is `held`: the next scan reads it first, with a full-length
cap. `progress` counts sources tried and `scans` counts scans.
"""

import json
import os
import tempfile
from pathlib import Path

PARK_AFTER = 2  # a single source stopped this many times is parked
MAX_RETRY_GAP = 8  # a parked source is tried at least this often, counted in scans


def _path(repo_root: Path) -> Path:
    return Path(repo_root) / "job_scraper" / "scan_rotation.json"


def _load(repo_root: Path) -> dict:
    try:
        data = json.loads(_path(repo_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def start_index(repo_root: Path, names: list) -> int:
    """Index in `names` (sorted by `order_key`) where the next scan starts.

    The saved source when it is still there; when it was removed or renamed, the first
    source that sorts after it; 0 with no usable pointer or nothing after it.
    """
    saved = _load(repo_root).get("next_source")
    if not isinstance(saved, str):
        return 0
    if saved in names:
        return names.index(saved)
    after = [i for i, n in enumerate(names) if order_key(n) > order_key(saved)]
    return after[0] if after else 0


def order_key(name: str) -> str:
    """Sources are read in this order, which does not move when others are added or removed."""
    return str(name).lower()


def _whole(value, default=0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def load_state(repo_root: Path) -> dict:
    """The saved pointer and the sources under suspicion, with safe defaults.

    `damaged` is True when the file exists but cannot be used (bad JSON or wrong types);
    the state is then fresh, so a damaged file never stops a scan.
    """
    fresh = {"suspects": [], "progress": 0, "scans": 0, "held": False, "damaged": False}
    path = _path(repo_root)
    if not path.exists():
        return fresh
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {**fresh, "damaged": True}
    if not isinstance(data, dict):
        return {**fresh, "damaged": True}
    raw = data.get("suspects", [])
    if not isinstance(raw, list) or any(
            not (isinstance(i, dict) and isinstance(i.get("names"), list) and i["names"]
                 and all(isinstance(n, str) for n in i["names"])) for i in raw):
        return {**fresh, "damaged": True}
    suspects = [{"names": list(i["names"]), "fails": _whole(i.get("fails"), 1),
                 "tried": _whole(i.get("tried"), -1), "scan": _whole(i.get("scan"), 0)} for i in raw]
    if suspects and "scans" in data and _whole(data["scans"], -1) < 0:
        return {**fresh, "damaged": True}  # the stamps on the groups would be read against a scan count of 0
    return {"suspects": suspects, "progress": _whole(data.get("progress")),
            "scans": _whole(data.get("scans")), "held": data.get("held") is True, "damaged": False}


def retry_gap(fails: int) -> int:
    """Scans a parked source waits before it is tried again: 2, 4, then at most 8."""
    return min(MAX_RETRY_GAP, 2 ** max(fails - 1, 0))


def save(repo_root: Path, next_source: str, suspects: list, progress: int, scans: int = 0,
         held: bool = False) -> None:
    path = _path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".scan_rotation.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"next_source": next_source, "suspects": suspects, "progress": progress,
                       "scans": scans, "held": held}, fh)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
