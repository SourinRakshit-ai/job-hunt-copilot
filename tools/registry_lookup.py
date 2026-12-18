#!/usr/bin/env python3
"""Look up an employer's ATS boards in the career-ops employer registry.

The registry lives at <registry_dir>/boards/<ats>/<initial>.ndjson, one JSON
row per line. `find_boards` returns every row whose name equals the given
name, ignoring case and surrounding whitespace. Files are read line by line
and unreadable lines are skipped.
"""
import json
import sys
from pathlib import Path

_FIELDS = ("ats", "board", "careers_url", "region", "workday_host")


def find_boards(registry_dir, name):
    wanted = str(name).strip().casefold()
    found = []
    for path in sorted(Path(registry_dir).glob("boards/*/*.ndjson")):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                row_name = row.get("name")
                if not isinstance(row_name, str) or row_name.strip().casefold() != wanted:
                    continue
                found.append({k: row[k] for k in _FIELDS if k in row})
    return found


def main(argv):
    if len(argv) != 3:
        print("usage: registry_lookup.py <registry_dir> <name>", file=sys.stderr)
        return 2
    print(json.dumps(find_boards(Path(argv[1]), argv[2]), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
