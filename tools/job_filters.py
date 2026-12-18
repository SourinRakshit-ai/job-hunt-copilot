#!/usr/bin/env python3
"""Market, sponsorship and skills rules for scanned jobs. Pure: no I/O, no AI.

classify_market says which of the owner's markets a location string belongs
to. sponsorship_verdict reads a job description for visa wording. skills_score
counts how many of the owner's skills a description names. The caller decides
what to drop; an India job is never judged on sponsorship wording. check_job runs
one job through all three gates and is shared by /scrape for job boards and
career pages.
"""

import html
import re
import unicodedata
from dataclasses import dataclass

from job_key import make_key

REFUSAL_PHRASES = (
    "no visa sponsorship", "not able to sponsor", "unable to sponsor",
    "cannot sponsor", "can't sponsor", "will not sponsor", "won't sponsor",
    "does not sponsor", "do not sponsor", "don't sponsor", "doesn't sponsor", "without sponsorship",
    "sponsorship is not available", "sponsorship not available",
    "must have the right to work", "must already have the right to work",
    "must be authorized to work", "must be authorised to work",
    "no relocation",
)
STATED_PHRASES = (
    "visa sponsorship", "will sponsor", "sponsorship available",
    "sponsorship provided", "relocation support", "relocation assistance",
    "relocation package", "employment pass", "eu blue card",
    "skilled worker visa", "work permit support",
)
_REMOTE_MARKERS = ("remote", "work from home", "wfh", "anywhere")
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "′": "'", "`": "'"})


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"\s+", " ", text).strip()


# Between words of a market term only whitespace is allowed; sponsorship
# phrases also tolerate "right-to-work" and "sponsorship: not available".
_SEP_PLAIN = r"\s+"
_SEP_PHRASE = r"(?:\s+|-|:\s*)+"


def _term_pattern(term: str, sep: str = _SEP_PLAIN) -> str:
    return r"(?<!\w)" + sep.join(re.escape(w) for w in term.split()) + r"(?!\w)"


def _has_term(text: str, term: str) -> bool:
    """Whole-word match for ASCII terms; plain substring for other scripts."""
    term = _norm(term)
    if not term:
        return False
    if not term.isascii():
        return term in text
    return re.search(_term_pattern(term), text) is not None


def _apply_aliases(text: str, aliases: dict) -> str:
    """Replace every alias in one pass, so one alias never feeds another."""
    table = {_norm(k): f" {_norm(v)} " for k, v in aliases.items() if _norm(k)}
    if not table:
        return text
    parts = [_term_pattern(k) if k.isascii() else re.escape(k)
             for k in sorted(table, key=len, reverse=True)]
    text = re.sub("|".join(parts), lambda m: table[m.group(0)], text)
    return re.sub(r"\s+", " ", text).strip()


def _is_remote_in(raw: str) -> bool:
    """True for "Remote, IN" style strings: a bare uppercase IN with a remote
    marker and nothing else. "Chicago, IN" (Indiana) is not India."""
    if not re.search(r"(?<!\w)IN(?!\w)", raw):
        return False
    rest = _norm(re.sub(r"(?<!\w)IN(?!\w)", " ", raw, count=1))
    found = False
    for m in _REMOTE_MARKERS:
        rest, n = re.subn(_term_pattern(m), " ", rest)
        found = found or n > 0
    return found and not re.sub(r"[\W_]+", "", rest)


_INDIA_STATES = (
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh", "goa", "gujarat",
    "haryana", "himachal pradesh", "jharkhand", "karnataka", "kerala", "madhya pradesh",
    "maharashtra", "manipur", "meghalaya", "mizoram", "nagaland", "odisha", "punjab", "rajasthan",
    "sikkim", "tamil nadu", "telangana", "tripura", "uttar pradesh", "uttarakhand", "west bengal",
    "jammu and kashmir", "ladakh",
)


def _is_india_without_city(text: str) -> bool:
    """"Pan India", "Karnataka, India": India named, no city and no remote label."""
    rest = re.sub(r"[\W_]+", " ", text)
    if not _has_term(rest, "india"):
        return False
    rest = re.sub(_term_pattern("india"), " ", rest)
    rest = re.sub(r"(?<!\w)pan(?!\w)", " ", rest)
    for state in _INDIA_STATES:
        rest = re.sub(_term_pattern(state), " ", rest)
    return not rest.strip()


_SPLIT_LOCATIONS = re.compile(r"[;|\n]|\s/\s")
_MARKET_RANK = {"india": 0, "abroad": 1, "unknown": 2, "other": 3}
# Not the UK: keep them from hitting the England and Wales aliases.
_NOT_UK = re.compile(r"(?<!\w)(new england|new south wales|prince of wales)(?!\w)")


def classify_market(location, s) -> str:
    """Return "india", "abroad", "unknown" (no location) or "other".

    A string listing several places ("A; B", "A | B", "A / B") is judged
    per place; the best market wins: india, then abroad, unknown, other.
    """
    if location is None or not str(location).strip():
        return "unknown"
    parts = [p for p in _SPLIT_LOCATIONS.split(str(location)) if re.search(r"\w", p)]
    if not parts:
        return "unknown"  # only separators, e.g. "; ;" or " | "
    if len(parts) == 1:
        return _classify_one(str(location), s)
    # The whole string is a candidate too: "Remote / India" must stay india.
    candidates = [str(location), *parts]
    return min((_classify_one(c, s) for c in candidates), key=_MARKET_RANK.__getitem__)


def _classify_one(location: str, s) -> str:
    raw = unicodedata.normalize("NFKC", location)
    text = _NOT_UK.sub(lambda m: m.group(0).replace(" ", "_"), _norm(raw))
    text = _apply_aliases(text, s.country_aliases)

    if re.sub(r"[\W_]+", " ", text).strip() == "india":
        return "unknown"  # country only, no city or remote label: keep and mark
    if any(_has_term(text, t) for t in (*s.india_cities, *s.india_remote_labels)):
        return "india"
    if _has_term(text, "india") and any(_has_term(text, m) for m in _REMOTE_MARKERS):
        return "india"
    if _is_remote_in(raw):
        return "india"
    if any(_has_term(text, t) for t in (*s.abroad_countries, *s.abroad_cities)):
        return "abroad"
    if _is_india_without_city(text):
        return "unknown"  # country or state only: kept and marked, like a bare "India"
    return "other"


_NEGATIONS = {"not", "no", "cannot", "can't", "don't", "doesn't", "won't", "never",
              "unable", "unavailable", "aren't", "isn't", "wasn't", "weren't",
              "didn't", "couldn't"}
_CLAUSE_BREAK = re.compile(r"[.;!?,]|\n\s*\n|(?<!\w)but(?!\w)")
_NEGATION_WINDOW = 5
# After a stated phrase: "visa sponsorship: no (EU only)", "- none", ": n/a",
# "is not available", ": unavailable". A bare "no" counts only when punctuation,
# a line end or the text end follows, so "visa sponsorship: no restrictions"
# stays stated.
_NEGATED_AFTER = re.compile(
    r"(?:\s*[:\-\u2013\u2014]\s*(?:no(?=[ \t]*(?:[^\w\s-]|-(?!\w)|\n|$))|none\b|n/a)"
    r"|\s*[:\-\u2013\u2014]?\s*(?:(?:(?:is|are)\s+)?not\s+|(?:is|are)n't\s+)(?:available|offered|provided)"
    r"|\s*[:\-\u2013\u2014]?\s*unavailable)")
# Kept apart: "no relocation" alone does not cancel an offered sponsorship.
_WEAK_REFUSAL = "no relocation"


def _negated(text: str, start: int, end: int) -> bool:
    clause = _CLAUSE_BREAK.split(text[:start])[-1]
    words = re.findall(r"[\w']+", clause)[-_NEGATION_WINDOW:]
    after = text[end:]
    for i, w in enumerate(words):
        if w in _NEGATIONS:
            nxt = words[i + 1] if i + 1 < len(words) else re.findall(r"[\w']+", after)[:1]
            if nxt == "only" or nxt == ["only"]:
                continue  # "not only offering visa sponsorship"
            return True
    return _NEGATED_AFTER.match(after) is not None


def sponsorship_verdict(description) -> str:
    """Return "refused", "stated" or "not_stated".

    Explicit refusal phrases win, except "no relocation" and negated
    relocation phrases, which only count when nothing is offered. A stated
    phrase negated nearby ("do not offer visa sponsorship", "visa
    sponsorship: no") also counts as refused. The negation window (5 words)
    ends at a comma, a sentence end, a blank line or the word "but".
    """
    if not description:
        return "not_stated"
    text = unicodedata.normalize("NFKC", str(description).translate(_APOSTROPHES)).casefold()
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    def found(p):
        return re.search(_term_pattern(_norm(p), _SEP_PHRASE), text)

    if any(found(p) for p in REFUSAL_PHRASES if p != _WEAK_REFUSAL):
        return "refused"
    stated = weak = False
    for p in STATED_PHRASES:
        for m in re.finditer(_term_pattern(_norm(p), _SEP_PHRASE), text):
            if not _negated(text, m.start(), m.end()):
                stated = True
            elif p.startswith("relocation"):
                weak = True  # like "no relocation": refuses only without an offer
            else:
                return "refused"
    if stated:
        return "stated"
    if weak:
        return "refused"
    return "refused" if found(_WEAK_REFUSAL) else "not_stated"


# --- skills match -----------------------------------------------------------

_SCRIPT_OR_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
_HTML_TAG = re.compile(r"<!--.*?-->|</?[a-zA-Z][^>]*>", re.DOTALL)
# Words of a multi-word skill may be split by spaces, line breaks or a hyphen.
_SEP_SKILL = r"(?:\s+|-)+"


def strip_html(text) -> str:
    """Plain text of a description: tags and scripts removed, entities unescaped.

    Two passes, so a description whose markup arrives escaped
    ("&lt;li&gt;SQL&lt;/li&gt;") is read as well as one sent as real tags.
    A bare "<" ("a < b") is left alone: a tag needs a letter right after it.
    """
    text = "" if text is None else str(text)
    for _ in range(2):
        text = html.unescape(text)
        text = _HTML_TAG.sub(" ", _SCRIPT_OR_STYLE.sub(" ", text))
    return re.sub(r"\s+", " ", text).strip()


def _skill_in(text: str, term: str) -> bool:
    """Whole-term match. Symbols belong to the term ("C#", "CI/CD"), and a
    word character on either side stops the match ("SQL" is not in "NoSQL").
    Spaces, line breaks and hyphens between the words of a term are
    interchangeable, both ways: "row-level security" finds "Row Level
    Security" and the reverse. A plain plural ending is accepted ("semantic
    model" finds "semantic models"). Other spellings ("modelling" for
    "modeling") go in an alias group. Terms in other scripts match as plain
    substrings, like the market terms."""
    term = _norm(term)
    if not term:
        return False
    if not term.isascii():
        return term in text
    words = [w for w in re.split(r"[\s-]+", term) if w]
    if not words:
        return False
    plural = r"s?" if words[-1][-1].isalpha() else ""
    pattern = (r"(?<!\w)" + _SEP_SKILL.join(re.escape(w) for w in words) + plural + r"(?!\w)")
    return re.search(pattern, text) is not None


def _term_found(text: str, term) -> bool:
    """A term is one spelling, or an alias group (list or tuple) where any spelling counts."""
    return any(_skill_in(text, s) for s in ([term] if isinstance(term, str) else term))


def _term_label(term) -> str:
    return term if isinstance(term, str) else term[0]


@dataclass
class SkillResult:
    score: float
    matched_core: list
    matched_secondary: list


def skills_score(description, core: tuple, secondary: tuple) -> SkillResult:
    """Score a description against the owner's skills, 0.0 to 1.0.

    score = 0.75 * share of core terms found + 0.25 * share of secondary terms
    found. Case-insensitive, HTML stripped. An item is a spelling or an alias
    group of spellings that counts once; the matched lists report the first
    spelling of each. The score is rounded to 4 decimals, the value /scan
    stores and compares to the threshold. Terms under 2 characters are refused
    when settings load: "R" would match inside "R&D".
    """
    text = _norm(strip_html(description))
    matched_core = [_term_label(t) for t in core if _term_found(text, t)]
    matched_secondary = [_term_label(t) for t in secondary if _term_found(text, t)]
    score = (0.75 * len(matched_core) / max(len(core), 1)
             + 0.25 * len(matched_secondary) / max(len(secondary), 1))
    return SkillResult(round(score, 4), matched_core, matched_secondary)


def check_job(job: dict, description, s, drops: list, counts: dict, funnel: dict):
    """Run one job through the market, sponsorship and skills gates.

    Returns the entry {market, sponsorship, description_available, skills_score}, or
    None when the job is dropped. A drop appends {url, title, company, location, reason,
    key} to drops (plus matched_core for skills) and bumps counts; funnel counts how far
    each job got. The key is job["key"] when set, else made from company, title and url.
    """
    key = job.get("key") or make_key(job.get("company"), job["title"], job["url"])
    record = {k: job.get(k) for k in ("url", "title", "company", "location")}
    market = classify_market(job.get("location"), s)
    if market == "other":
        counts["location"] += 1
        drops.append({**record, "reason": "location", "key": key})
        return None
    funnel["in_markets_and_open"] += 1
    described = bool(description and strip_html(description))  # markup alone is no description
    funnel["described"] += described
    sponsorship = None
    if market == "abroad":
        sponsorship = sponsorship_verdict(description) if described else "not_stated"
        if sponsorship == "refused":
            counts["sponsorship"] += 1
            drops.append({**record, "reason": "sponsorship", "key": key})
            return None
    funnel["past_sponsorship"] += 1
    score = None
    # No threshold yet, or nothing readable to judge: keep the job, unscored.
    if s.skills_threshold is not None and described:
        result = skills_score(description, s.skills_core, s.skills_secondary)
        if result.score < s.skills_threshold:
            counts["skills"] += 1
            drops.append({**record, "reason": "skills", "key": key,
                          "matched_core": result.matched_core})
            return None
        score = result.score
    funnel["past_skills"] += 1
    return {"market": market, "sponsorship": sponsorship, "description_available": described,
            "skills_score": score}
