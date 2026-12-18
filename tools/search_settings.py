#!/usr/bin/env python3
"""Owner settings file: load search.yml, version its matching fields, seed it.

search.yml is the one file the owner edits. Later tools (engine config,
filters, skills match, shortlist) read it through `load_settings`.

    python3 tools/search_settings.py --init   # create search.yml from the example
"""

import argparse
import dataclasses
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Fields that do not change which jobs match, so they stay out of the version.
_VERSION_EXCLUDED = {"engine_dir", "shortlist_min_score", "shortlist_max_items", "scan_batch_size",
                     "scan_soft_minutes"}


@dataclass(frozen=True)
class SearchSettings:
    engine_dir: Path
    india_cities: tuple
    india_remote_labels: tuple
    abroad_countries: tuple
    abroad_cities: tuple
    country_aliases: dict
    title_block: tuple
    title_families: tuple
    skills_core: tuple
    skills_secondary: tuple
    skills_threshold: "float | None"
    regional_boards: tuple
    extra_companies: tuple
    shortlist_min_score: int
    shortlist_max_items: int
    scan_batch_size: int = 20  # sources read per engine run; results are kept batch by batch
    scan_soft_minutes: int = 10  # /scan starts no batch that would end past this


_STRING_LISTS = (
    "india_cities", "india_remote_labels", "abroad_countries", "abroad_cities",
    "title_block", "title_families",
)
_SKILL_LISTS = ("skills_core", "skills_secondary")
_DICT_LISTS = ("regional_boards", "extra_companies")


def _bad(key, why):
    return ValueError(f"search settings: {key} {why}")


def _skill_terms(key, v) -> tuple:
    """Each item is a skill (text) or an alias group (list of text) that counts once.
    Every spelling needs 2 or more characters: a single letter such as "R" would match inside "R&D"."""
    if not isinstance(v, list):
        raise _bad(key, "must be a list of skills; an item may be a list of spellings")
    items = []
    for item in v:
        spellings = [item] if isinstance(item, str) else item
        if (not isinstance(spellings, list) or not spellings
                or not all(isinstance(s, str) for s in spellings)):
            raise _bad(key, "items must be text or a non-empty list of text spellings")
        for s in spellings:
            if len(s.strip()) < 2:
                raise _bad(key, f"has the term {s!r}, which is too short (2 characters at least)")
        items.append(item if isinstance(item, str) else tuple(item))
    return tuple(items)


def load_settings(path: Path) -> SearchSettings:
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"search settings: {path} is not a mapping")
    fields = [f.name for f in dataclasses.fields(SearchSettings)]
    optional = {f.name for f in dataclasses.fields(SearchSettings) if f.default is not dataclasses.MISSING}
    for key in fields:
        if key not in raw and key not in optional:
            raise _bad(key, "is missing")

    values = {}
    for key in _STRING_LISTS:
        v = raw[key]
        if not isinstance(v, list) or not all(isinstance(i, str) for i in v):
            raise _bad(key, "must be a list of text values")
        values[key] = tuple(v)
    for key in _SKILL_LISTS:
        values[key] = _skill_terms(key, raw[key])
    for key in _DICT_LISTS:
        v = raw[key]
        if not isinstance(v, list) or not all(isinstance(i, dict) for i in v):
            raise _bad(key, "must be a list of mappings")
        values[key] = tuple(v)

    aliases = raw["country_aliases"]
    if not isinstance(aliases, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in aliases.items()
    ):
        raise _bad("country_aliases", "must map text to text")
    values["country_aliases"] = dict(aliases)

    threshold = raw["skills_threshold"]
    if threshold is not None and (isinstance(threshold, bool) or not isinstance(threshold, (int, float))):
        raise _bad("skills_threshold", "must be a number or null")
    values["skills_threshold"] = None if threshold is None else float(threshold)

    if values["skills_threshold"] is not None and not values["skills_core"]:
        raise _bad("skills_threshold", "is set but skills_core is empty; add core skills or set it to null")

    for key in ("shortlist_min_score", "shortlist_max_items"):
        v = raw[key]
        if isinstance(v, bool) or not isinstance(v, int):
            raise _bad(key, "must be a whole number")
        values[key] = v

    for key, default in (("scan_batch_size", 20), ("scan_soft_minutes", 10)):
        v = raw.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise _bad(key, "must be a whole number, 1 or more")
        values[key] = v

    engine = raw["engine_dir"]
    if not isinstance(engine, str) or not engine:
        raise _bad("engine_dir", "must be a path")
    values["engine_dir"] = (path.parent / engine).resolve()

    return SearchSettings(**values)


def settings_version(s: SearchSettings) -> str:
    """Hash of the fields that decide matching; edits to them re-check old drops."""
    data = {
        f.name: getattr(s, f.name)
        for f in dataclasses.fields(s)
        if f.name not in _VERSION_EXCLUDED
    }
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _replace_list(text: str, key: str, items: list) -> str:
    """Swap the block list under `key:` for `items`, keeping the rest of the text."""
    block = re.compile(rf"^{re.escape(key)}:[ \t]*\n(?:[ \t]+-.*\n)*", re.MULTILINE)
    if not block.search(text):
        raise ValueError(f"search settings: no '{key}' list in the example file")
    body = yaml.safe_dump(items, allow_unicode=True, default_flow_style=False, width=10**6)
    new = f"{key}:\n" + "".join(f"  {line}\n" for line in body.splitlines())
    return block.sub(lambda _m: new, text, count=1)


def seed_from_title_seed(example: Path, seed: Path, out: Path) -> None:
    """Write `out` from `example`, filling the title lists from the seed file."""
    out = Path(out)
    if out.exists():
        raise FileExistsError(f"{out} already exists; not overwriting it")
    seed_data = yaml.safe_load(Path(seed).read_text(encoding="utf-8"))
    if not isinstance(seed_data, dict):
        raise ValueError(f"title seed: {seed} is not a mapping")
    for key in ("positive", "negative"):
        v = seed_data.get(key)
        if not isinstance(v, list) or not all(isinstance(i, str) for i in v):
            raise ValueError(f"title seed: '{key}' must be a list of text values")
    text = Path(example).read_text(encoding="utf-8")
    text = _replace_list(text, "title_block", seed_data["negative"])
    text = _replace_list(text, "title_families", seed_data["positive"])
    out.write_text(text, encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--init", action="store_true",
                    help="create search.yml from search.example.yml and config/title_seed.yml")
    ap.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if not args.init:
        ap.print_help()
        return 0
    out = args.root / "search.yml"
    try:
        seed_from_title_seed(args.root / "search.example.yml",
                             args.root / "config" / "title_seed.yml", out)
    except (FileExistsError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"created {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
