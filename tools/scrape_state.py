#!/usr/bin/env python3
"""Keep /scrape's growing history out of the agent context.

Pass a JSON array of search hits to `candidates` before fetching details, then
pass the enriched entries to `store`. Both commands deduplicate against the
current history and tracker; `store` writes the history atomically.

`filter` runs job-board results through the free gate that career-page jobs
pass (job_filters.check_job), with the same drop store and title watch.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from job_key import make_key
from rank_state import ROOT, STATE, TRACKER, _force_utf8_output, load_state, norm, save_state, tracker_pairs


def read_jobs(path: Path) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("results")
    if not isinstance(data, list):
        raise ValueError("results must be a JSON array of jobs")
    return data


def identity(job: dict) -> tuple[str, tuple[str, str]]:
    for field in ("title", "url"):
        if not isinstance(job.get(field), str) or not job[field].strip():
            raise ValueError(f"job needs a non-empty {field}")
    # The portal contract (add-portal.md) says a missing value is null, never
    # omitted, and freehire, linkedin and jobindex all emit `company: null`
    # for a posting whose employer the board does not name. That is a real
    # posting, not a portal data error: identity is the URL plus the
    # (company, title) pair with an empty company half, and job_key's own
    # fallback ("unknown-company") keys it on store.
    company = job.get("company")
    if company is not None and not isinstance(company, str):
        raise ValueError("job has a non-string company")
    url = job["url"].strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"job has an invalid posting URL: {url}")
    return url.rstrip("/"), (norm(company), norm(job["title"]))


def select(jobs: list, seen: dict, tracker: set, *, strict: bool = False,
           dropped: set | None = None) -> tuple[list[dict], dict]:
    urls, pairs = set(), set()
    for entry in seen.values():
        if not isinstance(entry, dict):
            raise ValueError("job_scraper/seen_jobs.json contains a non-object entry")
        if isinstance(entry.get("url"), str):
            urls.add(entry["url"].rstrip("/"))
        pairs.add((norm(entry.get("company")), norm(entry.get("title"))))

    # The third identity is the key `store` will write under. The pair check
    # keeps accents (`norm` is NFC + casefold) while `make_key` folds them to
    # ASCII, so "Développeur Python" and "Developpeur Python" at one company
    # are two pairs but one key. Deduplicating on the key here means `store`
    # can never meet a collision it did not select around - which used to
    # raise mid-loop and lose the whole batch, the unrelated jobs included.
    dropped_keys = dropped or set()
    selected = []
    counts = {"already_seen": 0, "already_applied": 0, "repeated_in_batch": 0, "invalid": []}
    if dropped is not None:
        counts["already_dropped"] = 0
    batch_urls, batch_pairs, batch_keys = set(), set(), set()
    for index, job in enumerate(jobs):
        try:
            if not isinstance(job, dict):
                raise ValueError("job is not an object")
            url, pair = identity(job)
        except ValueError as exc:
            if strict:
                raise ValueError(f"job {index + 1}: {exc}") from exc
            counts["invalid"].append({"index": index, "error": str(exc)})
            continue
        key = make_key(job.get("company"), job["title"], job["url"])
        if url in urls or pair in pairs or key in seen:
            counts["already_seen"] += 1
        elif key in dropped_keys:
            counts["already_dropped"] += 1
        elif pair in tracker:
            counts["already_applied"] += 1
        elif url in batch_urls or pair in batch_pairs or key in batch_keys:
            counts["repeated_in_batch"] += 1
        else:
            selected.append(job)
            batch_urls.add(url)
            batch_pairs.add(pair)
            batch_keys.add(key)
    return selected, counts


def _filterable(job) -> bool:
    return (isinstance(job, dict) and isinstance(job.get("title"), str) and bool(job["title"].strip())
            and isinstance(job.get("url"), str) and bool(job["url"].strip()))


def _current_drops(root: Path | None) -> set:
    """Keys of dropped jobs judged under the settings in force now: not worth a detail fetch.

    No root, no search.yml, or a file that fails to load: nothing extra is skipped.
    """
    if root is None:
        return set()
    import yaml
    try:  # a lone copy of this file has no search settings to read: nothing extra is skipped
        import dropped_jobs
        from search_settings import load_settings, settings_version
        version = settings_version(load_settings(root / "search.yml"))
        known = dropped_jobs._load(root / "job_scraper" / "dropped_jobs.json")
    except (ImportError, OSError, ValueError, yaml.YAMLError):
        return set()
    return {key for key, entry in known.items() if entry.get("version") == version}


def run_filter(args) -> int:
    """Print one JSON line: the board jobs that pass the gate, and what it dropped."""
    # Imported here so candidates, store and history keep running from a lone copy of this file.
    import dropped_jobs
    import title_watch
    import yaml
    from job_filters import check_job, strip_html
    from search_settings import load_settings, settings_version

    jobs = read_jobs(args.results)
    out = {"kept": jobs, "dropped": {"location": 0, "sponsorship": 0, "skills": 0},
           "known_drops_skipped": 0, "rechecked": 0, "unfiltered": 0,
           "sponsorship_drops": [], "title_report": []}
    try:
        s = load_settings(args.root / "search.yml")
    except FileNotFoundError:
        print("Filter skipped: search.yml was not found. "
              "Create it with: python3 tools/search_settings.py --init", file=sys.stderr)
        print(json.dumps(out, ensure_ascii=False))
        return 0
    except (yaml.YAMLError, ValueError) as exc:
        message = f"search.yml is not valid ({' '.join(str(exc).split())})"
        print(f"Filter skipped: {message}. Fix the file and run again.", file=sys.stderr)
        print(json.dumps({**out, "filter_error": message}, ensure_ascii=False))
        return 0
    except OSError as exc:
        raise ValueError(f"cannot read search.yml: {exc}") from exc
    version = settings_version(s)
    drops_path = args.root / "job_scraper" / "dropped_jobs.json"
    watch_path = args.root / "job_scraper" / "title_watch.json"
    known = dropped_jobs._load(drops_path)
    counts = out["dropped"]
    funnel = dict.fromkeys(("in_markets_and_open", "described", "past_sponsorship", "past_skills"), 0)
    kept, drops, rechecked, passed = [], [], [], []
    for job in jobs:
        if not _filterable(job):
            kept.append(job)
            out["unfiltered"] += 1
            continue
        key = job.get("key") or make_key(job.get("company"), job["title"], job["url"])
        if key in known:
            if known[key].get("version") == version:
                out["known_drops_skipped"] += 1  # judged under these settings already
                continue
            description = job.get("description")
            if known[key].get("reason") != "location" and not (isinstance(description, str) and strip_html(description)):
                out["known_drops_skipped"] += 1  # nothing to judge by: it stays due, never cleared on a guess
                continue
            rechecked.append(key)
        description = job.get("description")
        verdict = check_job({**job, "key": key}, description if isinstance(description, str) else None,
                            s, drops, counts, funnel)
        if verdict is None:
            continue
        kept.append({**job, "market": verdict["market"], "sponsorship": verdict["sponsorship"],
                     "skills_score": verdict["skills_score"]})
        if key in rechecked:
            passed.append(key)
    out["kept"], out["rechecked"] = kept, len(rechecked)
    for drop in drops:
        drop["source"] = "board"  # the career-page re-check must not take these
    out["sponsorship_drops"] = [{"title": d["title"], "company": d["company"], "url": d["url"]}
                                for d in drops if d["reason"] == "sponsorship"]
    dropped_jobs.record_drops(drops_path, drops, version)  # a drop that still fails takes the new version
    dropped_jobs.mark_rechecked(drops_path, rechecked, version)
    dropped_jobs.clear(drops_path, passed)  # a re-checked job that passes is no longer a drop
    try:  # a side feature: a bad record must not hide a filter that already stored its drops
        # Only scored jobs count, as in /scan: a title is a suggestion once its skills matched.
        title_watch.note_titles(watch_path, [j["title"] for j in kept
                                             if _filterable(j) and j.get("skills_score") is not None],
                                s.title_families)
        out["title_report"] = title_watch.count_scan(watch_path)
    except (ValueError, OSError) as exc:
        print(f"Warning: the new title watch was skipped ({' '.join(str(exc).split())}).", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False))
    return 0


def run(args) -> int:
    if args.command == "filter":
        return run_filter(args)
    if args.state.exists():
        doc, seen = load_state(args.state)
    else:
        doc = {"seen": {}}
        seen = doc["seen"]
    if args.command == "history":
        domain = (args.domain or "").lower().strip(".")
        if not args.portal or not domain:
            raise ValueError("history needs --portal and --domain")
        count = 0
        for entry in seen.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("portal") == args.portal:
                count += 1
            elif not entry.get("portal"):
                url = entry.get("url")
                try:
                    host = (urlsplit(url if isinstance(url, str) else "").hostname or "").lower()
                except ValueError:
                    continue
                if host == domain or host.endswith("." + domain):
                    count += 1
        print(json.dumps({"portal": args.portal, "prior_entries": count}))
        return 0

    jobs = read_jobs(args.results)
    dropped = _current_drops(getattr(args, "root", None)) if args.command == "candidates" else None
    selected, counts = select(jobs, seen, tracker_pairs(args.tracker), strict=args.command == "store",
                              dropped=dropped)
    if args.command == "candidates":
        print(json.dumps({"selected": selected, **counts}, ensure_ascii=False))
        return 0

    added = []
    for job in selected:
        for field in ("first_seen", "posted_date", "deadline", "fit", "status", "portal", "source"):
            if field not in job:
                raise ValueError(f"job needs {field} before storage")
        if job["fit"] not in ("high", "medium", "low") or job["status"] not in ("new", "skipped", "expired"):
            raise ValueError("job has an invalid fit or status")
        if job["source"] not in ("cli", "websearch", "engine") or not isinstance(job["portal"], str):
            raise ValueError("job has an invalid portal or source")
        job = {k: v for k, v in job.items() if k != "description"}  # the posting body is not history
        key = make_key(job.get("company"), job["title"], job["url"])
        if key in seen:
            # select() deduplicates on the key too, so this is a job the
            # caller added after calling candidates; keep it out rather than
            # abandon the batch.
            counts["already_seen"] += 1
            continue
        seen[key] = job
        added.append(key)
    if added:
        args.state.parent.mkdir(parents=True, exist_ok=True)
        save_state(args.state, doc)
    print(json.dumps({"added": added, **counts}, ensure_ascii=False))
    return 0


def main() -> int:
    _force_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("candidates", "store", "history", "filter"))
    parser.add_argument("--results", type=Path)
    parser.add_argument("--portal")
    parser.add_argument("--domain")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.state, args.tracker = STATE, TRACKER
    try:
        if args.command != "history" and args.results is None:
            parser.error("candidates, store and filter need --results")
        return run(args)
    except ValueError as exc:
        print(f"scrape_state: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
