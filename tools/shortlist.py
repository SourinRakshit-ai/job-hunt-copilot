#!/usr/bin/env python3
"""Build the owner's shortlist from /rank results: sort, cap, one apply link each.

Pure formatting and sorting, no AI. Reads the JSON that `rank_state.py apply`
prints, keeps every ranked job at or above the "good" band up to the cap, best
first, and writes shortlists/<date>.md next to printing it.

    python3 tools/shortlist.py --input apply.json --date 2026-12-17
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parent.parent
NEXT_LINE = "Next: tell me the numbers you want to apply to."
HEADER = "| # | Score | Verdict | Title | Company | Location | Pay | Sponsorship | Apply |"
NOT_STATED = "not stated"
WARN = "⚠"
_SPONSOR_RANK = {"stated": 0, "not_stated": 1}


def _sponsor_rank(row: dict) -> int:
    return _SPONSOR_RANK.get(row.get("sponsorship"), 2)


def order_rows(rows: list[dict]) -> list[dict]:
    """Best score first; at equal score, sponsorship stated, then not stated, then absent.

    Returns copies. A row that the tie-break lifted above an equal-score row
    carries `tie_break: True` so its Why line can say so.
    """
    ordered = sorted((dict(r) for r in rows), key=lambda r: (-(r.get("score") or 0), _sponsor_rank(r)))
    for r in ordered:
        if _sponsor_rank(r) == 0 and any(
            o.get("score") == r.get("score") and o.get("market") == "abroad" and _sponsor_rank(o) > 0
            for o in ordered
        ):
            r["tie_break"] = True
    return ordered


def select_rows(rows: list[dict], min_score: int, max_items: int) -> list[dict]:
    kept = [r for r in rows if (r.get("score") or 0) >= min_score]
    return order_rows(kept)[:max_items]


def apply_link(row: dict) -> str:
    return row.get("employer_url") or row.get("url") or ""


def _text(value) -> str:
    """One line of plain text with markdown syntax defused: no link, tag or code span can form."""
    flat = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    return re.sub(r"([\\\[\]<>`*_])", r"\\\1", flat)


def _cell(value) -> str:
    return _text(value).replace("|", "\\|")


def _link(url: str) -> str:
    if not re.match(r"https?://", url or "", re.I):
        return _cell(url)
    return f"[Apply]({quote(url.strip(), safe=':/?#&=%+,;@!*~-._')})"


def _flagged(row: dict) -> bool:
    guard = row.get("guard")
    return bool(
        (isinstance(guard, str) and guard.strip() and not guard.strip().lower().startswith("clean"))
        or row.get("language_gate") == "FLAG"
        or row.get("core_function_gate") == "FLAG"
        or row.get("prior_outcome")
    )


def _sponsorship_cell(row: dict) -> str:
    if row.get("market") != "abroad":
        return ""
    return "stated" if row.get("sponsorship") == "stated" else f"{NOT_STATED} {WARN}"


def _prior_text(prior) -> str:
    if not isinstance(prior, dict):
        return f"{WARN} earlier application at this company"
    role = f" - {prior['role']}" if prior.get("role") else ""
    return (f"{WARN} earlier application at {prior.get('company') or 'this company'}{role}, "
            f"{prior.get('status') or 'status unknown'}, {prior.get('date') or 'date unknown'}")


def _notes(row: dict) -> list[str]:
    notes = []
    if row.get("prior_outcome"):
        notes.append(_prior_text(row["prior_outcome"]) + ".")
    if row.get("language_gate") == "FLAG":
        notes.append(f"{WARN} language: {row.get('language_note') or 'check the posting'}.")
    if row.get("core_function_gate") == "FLAG":
        notes.append(f"{WARN} core function: {row.get('core_function_note') or 'check the posting'}.")
    guard = row.get("guard")
    if isinstance(guard, str) and guard.strip() and not guard.strip().lower().startswith("clean"):
        notes.append(f"{guard.strip()}.")
    if row.get("employer_check"):
        notes.append(f"Employer check: {row['employer_check']}.")
    return notes


def _why(n: int, row: dict) -> str:
    title, company = _text(row.get("title") or "Untitled"), _text(row.get("company") or "unknown company")
    parts = [str(b) for b in row.get("strengths") or []]
    gaps = [str(b) for b in row.get("gaps") or []]
    text = ("; ".join(parts) + "." if parts else "No findings recorded.")
    if gaps:
        text += f" Gap: {'; '.join(gaps)}."
    text = " ".join([text, *_notes(row)])
    if row.get("tie_break"):
        text += " Ranked above other jobs with the same score because sponsorship is stated."
    kind = f" \u00b7 {row['employment_type']}" if row.get("employment_type") else ""
    return re.sub(r"\s+", " ", f"**{n}. {title} at {company} ({row.get('score', '?')}){kind}** - ") + _text(text)


def render(rows: list[dict], date: str, min_score: int = 60) -> str:
    out = [f"# Shortlist - {date}", ""]
    if not rows:
        out += [f"No ranked job reached {min_score} or higher this run.", ""]
        return "\n".join(out)
    out += [HEADER, "|---|---|---|---|---|---|---|---|---|"]
    for n, r in enumerate(rows, 1):
        title = _cell(r.get("title") or "Untitled") + (f" {WARN}" if _flagged(r) else "")
        cells = [
            str(n), _cell(r.get("score")), _cell(r.get("verdict")), title, _cell(r.get("company")),
            _cell(r.get("location")), _cell(r.get("salary_text")) or NOT_STATED,
            _sponsorship_cell(r), _link(apply_link(r)),
        ]
        out.append("| " + " | ".join(cells) + " |")
    out += ["", "## Why these ranked highest", ""]
    out += [_why(n, r) + "\n" for n, r in enumerate(rows, 1)]
    out += [NEXT_LINE, ""]
    return "\n".join(out)


def _load_rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("ranked") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("input must be rank_state apply output (an object with a 'ranked' list) or a list of rows")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", type=Path, required=True, help="rank_state.py apply output JSON")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD, names the saved file")
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    ap.add_argument("--min-score", type=int, help="default: shortlist_min_score from search.yml")
    ap.add_argument("--max-items", type=int, help="default: shortlist_max_items from search.yml")
    args = ap.parse_args()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        print("shortlist: --date must be YYYY-MM-DD", file=sys.stderr)
        return 1
    try:
        rows = _load_rows(args.input)
        min_score, max_items = args.min_score, args.max_items
        if min_score is None or max_items is None:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from search_settings import load_settings
            s = load_settings(args.root / "search.yml")
            min_score = s.shortlist_min_score if min_score is None else min_score
            max_items = s.shortlist_max_items if max_items is None else max_items
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(f"shortlist: {' '.join(str(exc).split())}", file=sys.stderr)
        return 1
    if max_items < 1:
        print("shortlist: the shortlist size must be at least 1 (check --max-items and shortlist_max_items)",
              file=sys.stderr)
        return 1
    text = render(select_rows(rows, min_score, max_items), args.date, min_score)
    folder = args.root / "shortlists"
    folder.mkdir(parents=True, exist_ok=True)
    target, n = folder / f"{args.date}.md", 1
    while True:  # a same-day re-run keeps the earlier file: <date>-2.md, <date>-3.md, ...
        try:
            with open(target, "x", encoding="utf-8") as fh:
                fh.write(text)
            break
        except FileExistsError:
            n += 1
            target = folder / f"{args.date}-{n}.md"
    sys.stdout.write(text)
    print(f"\nSaved to {target.relative_to(args.root)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
