#!/usr/bin/env python3
"""Shortlist numbers in, ready-to-apply files out, for /apply. No AI tokens.

    python3 tools/ready_to_apply.py resolve 1 3
    python3 tools/ready_to_apply.py write --entries entries.json --date 2026-12-17

Exit codes: 0 done, 1 no shortlist or a file problem, 2 bad input (not a shortlist number).
`resolve` reads the newest shortlists/*.md (newest date, then the highest -N suffix
on that date) and prints each requested row's title, company and apply link.
`write` takes the prepared jobs and writes ready-to-apply.md at the repo root plus
an APPLY.md in each job's documents/applications/<company>_<role>/ folder, then
prints the same text. Both files are personal job data and stay git-ignored.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
_SHORTLIST_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.md$")
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_APPLY_CELL = re.compile(r"\]\((\S+)\)\s*$")
# No $ or backtick: a link can end up inside a shell command line, where either one expands.
_URL_SAFE = ":/?#&=%+,;@!*~-._"
SENT_NOTE = "Nothing has been sent. Submit each application on the employer's site, then run /outcome."


def newest_shortlist(repo_root: Path) -> Path | None:
    best, best_key = None, None
    folder = Path(repo_root) / "shortlists"
    for path in folder.glob("*.md") if folder.is_dir() else []:
        match = _SHORTLIST_NAME.match(path.name)
        if match:
            key = (match.group(1), int(match.group(2) or 1))
            if best_key is None or key > best_key:
                best, best_key = path, key
    return best


def _unescape(cell: str) -> str:
    return re.sub(r"\\(.)", r"\1", cell.strip())


def read_shortlist(path: Path) -> dict[int, dict]:
    """{number: {number, title, company, apply_url}} from a file tools/shortlist.py wrote."""
    rows: dict[int, dict] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = _CELL_SPLIT.split(line.strip().strip("|"))
        if len(cells) < 9 or not cells[0].strip().isdigit():
            continue
        link = _APPLY_CELL.search(cells[8])
        rows[int(cells[0])] = {
            "number": int(cells[0]),
            "title": re.sub(r"\s*⚠$", "", _unescape(cells[3])),
            "company": _unescape(cells[4]),
            "apply_url": link.group(1) if link else _unescape(cells[8]),
        }
    return rows


def resolve_numbers(repo_root: Path, numbers: list[int]) -> tuple[dict[int, dict], list[int]]:
    """(found by number, numbers with no row). Raises FileNotFoundError with no shortlist."""
    path = newest_shortlist(repo_root)
    if path is None:
        raise FileNotFoundError("no shortlist file in shortlists/ yet; run /rank first")
    rows = read_shortlist(path)
    numbers = list(dict.fromkeys(numbers))
    found = {n: rows[n] for n in numbers if n in rows}
    return found, [n for n in numbers if n not in rows]


def _plain(value) -> str:
    """One line of text, no em dash, no markdown that could form a link or tag."""
    flat = re.sub(r"\s+", " ", str(value if value is not None else "")).strip().replace("—", "-")
    return re.sub(r"([\\\[\]<>`*])", r"\\\1", flat)


def _web_link(label: str, url: str) -> str:
    url = (url or "").strip()
    if not re.match(r"https?://", url, re.I):
        return "no apply link recorded"
    return f"[{label}]({quote(url, safe=_URL_SAFE)})"


def _file_link(repo_root: Path, value: str) -> str:
    if not value:
        return "not produced"
    path = Path(value)
    path = (path if path.is_absolute() else Path(repo_root) / path).resolve()
    uri = path.as_uri().replace("(", "%28").replace(")", "%29")
    note = "" if path.is_file() else " (file not found)"
    return f"[{_plain(path.name)}]({uri}){note}"


def _block(repo_root: Path, entry: dict, heading_prefix: str) -> str:
    role, company = _plain(entry.get("role")), _plain(entry.get("company"))
    return "\n".join([
        f"{heading_prefix}{role} at {company}",
        "",
        f"- Apply: {_web_link('Open the posting', entry.get('apply_url'))}",
        f"- CV: {_file_link(repo_root, entry.get('cv_pdf'))}",
        f"- Cover letter: {_file_link(repo_root, entry.get('cover_pdf'))}",
        "",
    ])


def _safe_folder(repo_root: Path, value) -> Path:
    base = (Path(repo_root) / "documents" / "applications").resolve()
    folder = Path(value)
    folder = (folder if folder.is_absolute() else Path(repo_root) / folder).resolve()
    if folder == base or base not in folder.parents:
        raise ValueError(f"application folder must be inside documents/applications: {value}")
    return folder


def write_batch(repo_root: Path, entries: list[dict], date: str) -> Path | None:
    """Write ready-to-apply.md (replacing the last batch's) and one APPLY.md per job.

    An empty list writes nothing and returns None: the previous file stays.
    """
    if not entries:
        return None
    repo_root = Path(repo_root)
    folders = [_safe_folder(repo_root, e["folder"]) for e in entries]  # check all before writing any
    blocks = []
    for n, (entry, folder) in enumerate(zip(entries, folders), 1):
        blocks.append(_block(repo_root, entry, f"## {n}. "))
        folder.mkdir(parents=True, exist_ok=True)
        text = "\n".join([_block(repo_root, entry, "# "), f"Prepared {date}. {SENT_NOTE}", ""])
        (folder / "APPLY.md").write_text(text, encoding="utf-8")
    text = "\n".join([f"# Ready to apply - {date}", "", *blocks, SENT_NOTE, ""])
    target = repo_root / "ready-to-apply.md"
    target.write_text(text, encoding="utf-8")
    return target


def _shortlist_number(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a shortlist number (1 or more)")
    return int(text)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    res = sub.add_parser("resolve", help="look up shortlist numbers in the newest shortlist")
    res.add_argument("numbers", nargs="+", type=_shortlist_number)
    res.add_argument("--out", type=Path, help="also save the JSON here, for `liveness.py urls --from`")
    res.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    wr = sub.add_parser("write", help="write ready-to-apply.md and the per-job APPLY.md files")
    wr.add_argument("--entries", type=Path, required=True, help="JSON list: company, role, apply_url, cv_pdf, cover_pdf, folder")
    wr.add_argument("--date", required=True, help="YYYY-MM-DD")
    wr.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        if args.command == "resolve":
            numbers = list(dict.fromkeys(args.numbers))
            found, missing = resolve_numbers(args.root, numbers)
            path = newest_shortlist(args.root)
            text = json.dumps({"shortlist": path.relative_to(args.root).as_posix(),
                               "jobs": [found[n] for n in numbers if n in found],
                               "missing": missing}, indent=2, ensure_ascii=False)
            if args.out:
                args.out.write_text(text + "\n", encoding="utf-8")
            print(text)
            return 0
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
            print("ready_to_apply: --date must be YYYY-MM-DD", file=sys.stderr)
            return 1
        entries = json.loads(args.entries.read_text(encoding="utf-8"))
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError("entries must be a JSON list of objects")
        target = write_batch(args.root, entries, args.date)
        if target is None:
            print("No job is ready, so nothing was written; ready-to-apply.md is as it was.")
            return 0
    except (OSError, ValueError, KeyError) as err:
        print(f"ready_to_apply: {' '.join(str(err).split())}", file=sys.stderr)
        return 1
    sys.stdout.write(target.read_text(encoding="utf-8"))
    print(f"\nSaved to {target.relative_to(args.root).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
