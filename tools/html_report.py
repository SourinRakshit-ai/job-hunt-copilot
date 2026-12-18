#!/usr/bin/env python3
"""Render the /html-report dashboard: one self-contained, offline HTML file.

Data comes from tools/report_data.py (unchanged figures); this module only
draws them. Charts are inline SVG or CSS, fonts are the system UI and
monospace stacks, and the page makes no network requests.

Usage: python3 tools/html_report.py [--out reports/application-dashboard.html] [--root .]
"""
import argparse
import contextlib
import datetime
import os
import sys
import tempfile
from html import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from report_data import STAGES, STATUS_ORDER, load, when  # noqa: E402

BLANK = "<span class='muted' aria-label='empty'>—</span>"
KEY = {"Drafted": "drafted", "Active": "active", "Interview": "interview", "Offer": "offer",
       "Hired": "hired", "Rejected/Closed": "rejected"}


def E(v):
    return escape(str(v), quote=True)


def iso_date(r):
    """Chronological sort key: 2026-9-30 sorts before 2026-10-01."""
    w = when(r["date"])
    return w[0].isoformat() if w else ""


def undated(sent):
    n = sum(1 for r in sent if not when(r["date"]))
    return f" · {n} without a usable date, left out" if n else ""


def unknown_list(d):
    return ", ".join(sorted(s or "(empty)" for s in d["unknown"]))


def hidden_table(caption, pairs):
    body = "".join(f"<tr><th scope='row'>{E(k)}</th><td>{E(v)}</td></tr>" for k, v in pairs)
    return f"<table class='sr-only'><caption>{E(caption)}</caption>{body}</table>"


def hbars(pairs, total=None, var="--accent"):
    """Horizontal bar chart drawn with CSS; pairs are (label, value)."""
    mx = max([v for _, v in pairs] or [1]) or 1
    label = ", ".join(f"{k} {v}" for k, v in pairs)
    rows = []
    for k, v in pairs:
        pct = f" · {v / total * 100:.0f}%" if total else ""
        width = v / mx * 100
        rows.append(f"<div class='hb-row'><span class='lbl'>{E(k)}</span>"
                    f"<span class='hb-track'><span class='hb-fill' style='width:{width:.1f}%;background:var({var})'></span></span>"
                    f"<span class='val'>{v}{pct}</span></div>")
    return f"<div class='hbars' role='img' aria-label='{E(label)}'>{''.join(rows)}</div>"


def over_time(timeline):
    unit, pairs = timeline
    if not pairs:
        return "<p class='empty'>No dated applications yet.</p>", []
    fmt = {"week": "%d %b", "month": "%b %Y", "year": "%Y"}[unit]
    name = (lambda p: f"Week of {p:%d %b %Y}") if unit == "week" else (lambda p: f"{p:{fmt}}")
    mx = max(c for _, c in pairs) or 1
    width, h, base, left = 520, 180, 150, 28
    col = (width - left) / len(pairs)
    bw = min(col * 0.62, 34)
    step = -(-len(pairs) // 7)  # at most ~7 axis labels
    parts = [f"<svg class='chart' viewBox='0 0 {width} {h}' role='img' aria-label='Applications per {unit}: "
             + E(", ".join(f"{name(p)} {c}" for p, c in pairs)) + "'>"]
    for g in (0, 0.5, 1):
        y = base - (base - 12) * g
        parts.append(f"<line x1='{left}' x2='{width}' y1='{y:.1f}' y2='{y:.1f}' class='grid'/>"
                     f"<text x='{left - 6}' y='{y + 4:.1f}' class='tick' text-anchor='end'>{round(mx * g)}</text>")
    for i, (p, c) in enumerate(pairs):
        x = left + i * col + (col - bw) / 2
        bh = (base - 12) * c / mx
        parts.append(f"<rect x='{x:.1f}' y='{base - bh:.1f}' width='{bw:.1f}' height='{bh:.1f}' rx='3' "
                     f"style='fill:var(--st-active)'><title>{E(name(p))}: {c}</title></rect>")
        if c:
            parts.append(f"<text x='{x + bw / 2:.1f}' y='{base - bh - 5:.1f}' class='val' text-anchor='middle'>{c}</text>")
        if i % step == 0:
            parts.append(f"<text x='{x + bw / 2:.1f}' y='{base + 18}' class='tick' text-anchor='middle'>{p:{fmt}}</text>")
    parts.append("</svg>")
    return "".join(parts), [(name(p), c) for p, c in pairs]


def status_mix(counts):
    total = sum(counts.values()) or 1
    segs, legend = [], []
    for s in STATUS_ORDER:
        v = counts.get(s, 0)
        if not v:
            continue
        pct = v / total * 100
        segs.append(f"<span class='seg' style='width:{pct:.2f}%;background:var(--st-{KEY[s]})' title='{E(s)}: {v}'></span>")
        legend.append(f"<li><span class='sw' style='background:var(--st-{KEY[s]})'></span>{E(s)}"
                      f"<span class='num'>{v}</span><span class='muted num'>{pct:.0f}%</span></li>")
    label = "Status mix: " + ", ".join(f"{counts.get(s, 0)} {s}" for s in STATUS_ORDER if counts.get(s))
    return (f"<div class='stack' role='img' aria-label='{E(label)}'>{''.join(segs)}</div>"
            f"<ul class='legend'>{''.join(legend)}</ul>")

FLOW_ROWS = [("found", "Found", "--st-drafted"), ("scored", "Scored", "--accent"),
             ("drafted", "Drafted", "--st-interview"), ("sent", "Sent", "--st-hired")]


def n(v):
    return f"{v:,}"


def day_label(d):
    return f"{d.day} {d:%b}"


def source_words(name):
    return name if name == "LinkedIn" else name.lower()


def sweeps_in(h):
    """First sweeps that fall in a week the chart shows, with their weeks."""
    shown = {w["start"] for w in h["weeks"]}
    return [s for s in h.get("first_sweeps", []) if s["week"] in shown]


def hunt_strip(h):
    cur, prev = h["this_week"], h["last_week"]
    swept = sweeps_in(h)
    sweep = sum(s["count"] for s in swept if s["week"] == cur["start"])
    prev_sweep = sum(s["count"] for s in swept if prev and s["week"] == prev["start"])
    names_in = lambda w: ", ".join(source_words(s["source"]) for s in swept if s["week"] == w)
    cells = []
    for key, label, var in FLOW_ROWS:
        v = cur[key]
        if prev is None:
            mark, words = "", "no earlier week to compare"
        else:
            p = prev[key]
            if v > p:
                mark, words = "&#9650;", f"up {n(v - p)} from {n(p)}"
            elif v < p:
                mark, words = "&#9660;", f"down {n(p - v)} from {n(p)}"
            else:
                mark, words = "&#9644;", f"level with last week ({n(p)})"
        note = ""
        if key == "found" and sweep:
            note = (f"<span class='hcell-note'>Includes the first sweep of {E(names_in(cur['start']))} ({n(sweep)} jobs), "
                    f"so this is not a change in pace.</span>")
        elif key == "found" and prev_sweep:
            note = (f"<span class='hcell-note'>Last week included the first sweep of {E(names_in(prev['start']))} "
                    f"({n(prev_sweep)} jobs), so this is not a change in pace.</span>")
        cells.append(
            f"<div class='hcell'><span class='kpi-label'><span class='sw' style='background:var({var})'></span>{E(label)}</span>"
            f"<span class='kpi-value num'>{n(v)}</span>"
            f"<span class='hcell-delta'><span class='mark' aria-hidden='true'>{mark}</span>{E(words)}</span>{note}</div>")
    return (f"<div class='panel'><div class='panel-head'><h3 class='h3'>This week so far</h3>"
            f"<p>Since Monday {day_label(cur['start'])}. Last week is the full week.</p></div>"
            f"<div class='hstrip'>{''.join(cells)}</div></div>")


def hunt_flow(h):
    weeks = h["weeks"]
    cnt = len(weeks)
    W, pad, row_h, top = 760, 8, 92, 4
    col = (W - 2 * pad) / cnt
    bw = min(col * 0.58, 30)
    sweep_by_week = {}
    for s in sweeps_in(h):
        sweep_by_week[s["week"]] = sweep_by_week.get(s["week"], 0) + s["count"]
    H = top + row_h * len(FLOW_ROWS) + 22
    parts = [f"<svg class='chart flow' viewBox='0 0 {W} {H}' role='group' aria-label='Weekly flow, {cnt} weeks'>",
             f"<rect class='now' x='{pad + (cnt - 1) * col:.1f}' y='0' width='{col:.1f}' height='{H - 20}' rx='4'/>"]
    for r, (key, label, var) in enumerate(FLOW_ROWS):
        y0 = top + r * row_h
        base = y0 + 80
        vals = [w[key] for w in weeks]
        mx = max(vals) or 1
        said = ", ".join(f"week of {day_label(w['start'])} {n(w[key])}" for w in weeks)
        parts.append(f"<g role='img' aria-label='{E(label)} per week, scale 0 to {n(mx)}: {E(said)}'>")
        parts.append(f"<rect x='{pad}' y='{y0 + 3}' width='8' height='8' rx='2' style='fill:var({var})'/>"
                     f"<text x='{pad + 14}' y='{y0 + 11}' class='lbl'>{E(label)}<tspan class='tick' dx='10'>scale 0 to {n(mx)}</tspan></text>"
                     f"<line x1='{pad}' x2='{W - pad}' y1='{base}' y2='{base}' class='grid'/>")
        for i, w in enumerate(weeks):
            v = w[key]
            x = pad + i * col + (col - bw) / 2
            cx = x + bw / 2
            bh = 44 * v / mx
            sw = min(sweep_by_week.get(w["start"], 0), v) if key == "found" else 0
            tip = f"Week of {day_label(w['start'])}: {n(v)} {label.lower()}"
            if v:
                solid = bh * (v - sw) / v
                if v - sw:
                    parts.append(f"<rect x='{x:.1f}' y='{base - solid:.1f}' width='{bw:.1f}' height='{solid:.1f}' rx='2' "
                                 f"style='fill:var({var})'><title>{E(tip)}</title></rect>")
                if sw:
                    parts.append(f"<rect class='sweep' x='{x:.1f}' y='{base - bh:.1f}' width='{bw:.1f}' height='{bh - solid:.1f}' rx='2' "
                                 f"style='fill:var({var});stroke:var({var})'><title>{E(tip)}, "
                                 f"{n(sw)} from a first sweep</title></rect>")
            parts.append(f"<text x='{cx:.1f}' y='{base - bh - 5:.1f}' class='val{'' if v else ' zero'}' text-anchor='middle'>{n(v)}</text>")
        parts.append("</g>")
    axis_y = top + row_h * len(FLOW_ROWS) + 12
    step = 1 if cnt <= 8 else 2
    for i, w in enumerate(weeks):
        if (cnt - 1 - i) % step == 0:
            parts.append(f"<text x='{pad + i * col + col / 2:.1f}' y='{axis_y}' class='tick' text-anchor='middle'>"
                         f"{E(day_label(w['start']))}</text>")
    parts.append("</svg>")
    key_html = "".join(f"<span><span class='sw' style='background:var({v})'></span>{E(l.lower())}</span>" for _, l, v in FLOW_ROWS)
    notes = "".join(
        f"<p class='small flow-note'>Week of {E(day_label(s['week']))} includes the first sweep of "
        f"{E(source_words(s['source']))} ({n(s['count'])} jobs), shown as the paler part of the bar.</p>"
        for s in sweeps_in(h))
    return (f"<div class='panel'><div class='panel-head'><h3 class='h3'>Weekly flow</h3>"
            f"<p>Weeks start on Monday. The shaded column is this week so far.</p></div>"
            f"<div class='flow-key'>Rows, top to bottom:{key_html}</div>"
            f"<div class='flow-wrap' tabindex='0' role='region' aria-label='Weekly flow chart, scrolls sideways on narrow screens'>{''.join(parts)}</div>"
            f"{notes}"
            f"<p class='small muted cap'>Found counts jobs by the day first seen, scored by the day scored. Drafted counts every tracker row by its date, "
            f"and sent counts rows no longer marked drafted. Each row has its own scale.</p></div>")


def hunt_sources(h):
    srcs = h["sources"]
    mx = {k: max([s[k] for s in srcs] or [1]) or 1 for k in ("found", "shortlisted", "sent")}

    def cell(s, k, var):
        w = s[k] / mx[k] * 100
        return (f"<td><span class='mini'><span class='num'>{n(s[k])}</span><span class='mini-track' aria-hidden='true'>"
                f"<span class='mini-fill' style='width:{w:.1f}%;background:var({var})'></span></span></span></td>")

    body = []
    for s in srcs:
        if s["rate"] is None:
            rate = ("<span class='muted' title='Fewer than 5 scored jobs'><span aria-hidden='true'>-</span>"
                    f"<span class='sr-only'>not enough scored jobs</span></span> <span class='muted small of'>{n(s['scored'])} scored</span>")
        else:
            rate = f"<span class='num'>{s['rate'] * 100:.0f}%</span> <span class='muted small of'>of {n(s['scored'])} scored</span>"
        body.append(f"<tr><th scope='row'>{E(s['name'])}</th>{cell(s, 'found', '--st-drafted')}"
                    f"{cell(s, 'shortlisted', '--accent')}{cell(s, 'sent', '--st-hired')}<td class='right'>{rate}</td></tr>")
    return ("<div class='panel'><div class='panel-head'><h3 class='h3'>Where good jobs come from, all time</h3>"
            "<p>Counts since the job store began; the weekly chart shows the last 12 weeks.</p></div>"
            "<div class='table-wrap' style='max-height:none'><table class='data src'><thead><tr><th scope='col'>Source</th>"
            "<th scope='col'>Found</th><th scope='col'>Shortlisted</th><th scope='col'>Sent</th>"
            "<th scope='col' class='right'>Shortlist rate</th></tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table></div>"
            "<p class='small muted cap'>Shortlisted means a score at or above your shortlist score. The rate is shortlisted divided by scored, "
            "and shows a dash under 5 scored jobs. Sent includes applications made outside the job store, so a row can show more sent than found.</p></div>")


def hunt_drafts(h):
    drafts = h["stale_drafts"]
    groups = [("Over 2 weeks", "old", [d for d in drafts if d["age_days"] > 14]),
              ("1 to 2 weeks", "mid", [d for d in drafts if 7 <= d["age_days"] <= 14]),
              ("Under 1 week", "new", [d for d in drafts if d["age_days"] < 7])]

    def item(d):
        age = f"{d['age_days']} day{'' if d['age_days'] == 1 else 's'}"
        return (f"<li title='Drafted {E(d['date'].strftime('%d %b %Y'))}'><span class='d-main'><span class='d-co'>{E(d['company'])}</span>"
                f"<span class='d-role muted'>{E(d['role'])}</span></span><span class='num d-age'>{age}</span></li>")

    cols = []
    for name, tone, items in groups:
        shown, rest = items[:6], items[6:]
        more = (f"<details><summary>Show {len(rest)} more</summary><ul class='drafts'>{''.join(item(d) for d in rest)}</ul></details>"
                if rest else "")
        lst = f"<ul class='drafts'>{''.join(item(d) for d in shown)}</ul>" if shown else "<p class='empty small'>None.</p>"
        cols.append(f"<div class='dgroup {tone}'><h4>{name}<span class='num muted'>{len(items)}</span></h4>{lst}{more}</div>")
    body = f"<div class='dgrid'>{''.join(cols)}</div>" if drafts else "<p class='empty'>No drafts are waiting.</p>"
    return (f"<div class='panel'><div class='panel-head'><h3 class='h3'>Drafts never sent</h3>"
            f"<p>{n(len(drafts))} tracker rows still marked drafted</p></div>{body}"
            "<p class='small muted cap'>Age is the days from the row's date to today. Oldest first.</p></div>")


def hunt_section(h):
    if not h:
        return "", ""
    return ("<section id='hunt' aria-labelledby='h-hunt'><h2 id='h-hunt'>The hunt</h2>"
            f"{hunt_strip(h)}{hunt_flow(h)}{hunt_sources(h)}{hunt_drafts(h)}</section>",
            "<a href=\"#hunt\">The hunt</a>")


def render(d):
    rows, sent, counts = d["rows"], d["sent"], d["counts"]
    today = datetime.date.fromisoformat(d["today"])
    fun = d["funnel"]

    # KPI strip
    kpis = [("Sent", len(sent), ""), ("Active", counts.get("Active", 0), "active"),
            ("Interview", counts.get("Interview", 0), "interview"), ("Offer", counts.get("Offer", 0), "offer"),
            ("Hired", counts.get("Hired", 0), "hired"), ("Closed", counts.get("Rejected/Closed", 0), "rejected"),
            ("Drafted", counts.get("Drafted", 0), "drafted"),
            ("Past CV screen", d["progress_rate"], ""), ("Rejection rate", d["rejection_rate"], "")]
    kpi_html = "".join(
        f"<div class='kpi'><span class='kpi-label'>"
        + (f"<span class='sw' style='background:var(--st-{k})'></span>" if k else "")
        + f"{E(label)}</span><span class='kpi-value num'>{E(v)}</span></div>"
        for label, v, k in kpis)

    funnel = hbars(fun, total=fun[0][1] or None, var="--st-active")
    week_svg, week_pairs = over_time(d["timeline"])
    closed = [r for r in rows if r["_b"] == "Rejected/Closed"]
    stop_counts = [(s, sum(1 for r in closed if r["_stage"] == i)) for i, s in enumerate(STAGES[:-1])]
    stop_svg = hbars(stop_counts, total=len(closed) or None, var="--st-rejected")
    top = d["sector"].most_common()
    sector_pairs = top[:8] + ([(f"Other ({len(top) - 8} sectors)", sum(v for _, v in top[8:]))] if len(top) > 8 else [])
    channel_pairs = d["channel"].most_common()

    # a partial date (year or month only) is kept, shown as "since <date>" rather than a day count
    waiting = sorted(((r, when(r["date"])) for r in rows if r["_b"] == "Active" and when(r["date"])),
                     key=lambda x: x[1][0])[:8]
    waiting = [(r, max((today - dt).days, 0) if p == "day" else f"since {r['date'].strip()}") for r, (dt, p) in waiting]
    wait_rows = "".join(
        f"<tr><td>{E(r['company'])}</td><td>{E(r['role'])}</td>"
        f"<td class='num right'>{E(days)}</td></tr>" for r, days in waiting)
    no_date = sum(1 for r in rows if r["_b"] == "Active" and not when(r["date"]))
    if no_date:  # e.g. Excel re-saved the dates as 01-10-2026; they are still waiting
        wait_rows += (f"<tr><td colspan='3' class='empty'>{no_date} active application"
                      f"{'s have' if no_date > 1 else ' has'} no usable date, so the wait cannot be counted.</td></tr>")
    wait_rows = wait_rows or "<tr><td colspan='3' class='empty'>Nothing is waiting on a reply.</td></tr>"

    # Applications table
    rows_sorted = sorted(rows, key=lambda r: (r["company"] or "").lower())
    rows_sorted.sort(key=iso_date, reverse=True)
    show_deadline = any((r.get("deadline") or "").strip() for r in rows)
    trs = []
    for r in rows_sorted:
        notes = (r.get("notes") or "").strip()
        short = notes[:90] + ("…" if len(notes) > 90 else "")
        src = (r.get("source") or "").strip()
        src_cell = (f"<a href='{E(src)}' rel='noopener noreferrer' target='_blank'>Open</a>"
                    if src.lower().startswith(("http://", "https://")) else (E(src[:24]) or BLANK))
        fit = (r.get("fit_rating") or "").strip()
        dl = (r.get("deadline") or "").strip()
        sector, channel = (r["sector"] or "").strip(), (r.get("channel") or "").strip()
        cells = [
            f"<td class='num' data-v='{E(iso_date(r))}'>{E(r['date']) or BLANK}</td>",
            f"<td class='num' data-v='{E(dl)}'>{E(dl) or BLANK}</td>" if show_deadline else "",
            f"<td data-v='{E(r['company'].lower())}'><strong>{E(r['company'])}</strong></td>",
            f"<td data-v='{E(r['role'].lower())}'>{E(r['role'])}</td>",
            f"<td data-v='{E(sector.lower())}'>{E(sector) or BLANK}</td>",
            f"<td data-v='{E(channel.lower())}'>{E(channel) or BLANK}</td>",
            f"<td data-v='{E(r['_b'])}'><span class='badge b-{KEY[r['_b']]}'>{E(r['_b'])}</span></td>",
            f"<td class='num right' data-v='{E(fit.zfill(3) if fit.isdigit() else '')}'>{E(fit) or BLANK}</td>",
            f"<td class='notes' title='{E(notes)}'>{E(short) or BLANK}</td>",
            f"<td>{src_cell}</td>",
        ]
        trs.append(
            f"<tr data-status='{E(r['_b'])}' data-sector='{E(sector)}' "
            f"data-text='{E((r['company'] + ' ' + r['role'] + ' ' + sector).lower())}'>"
            + "".join(cells) + "</tr>")
    cols = [("Date", True, ""), ("Deadline", True, "") if show_deadline else None, ("Company", True, ""),
            ("Role", True, ""), ("Sector", True, ""), ("Channel", True, ""), ("Status", True, ""),
            ("Fit", True, "right"), ("Notes", False, ""), ("Source", False, "")]
    cols = [c for c in cols if c]
    thead = "".join(
        f"<th scope='col'{' class=' + repr(cls) if cls else ''}{' aria-sort=' + repr('descending') if i == 0 else ''}>"
        + (f"<button class='sort' data-col='{i}'>{name}</button>" if sortable else name) + "</th>"
        for i, (name, sortable, cls) in enumerate(cols))
    sectors = sorted({(r["sector"] or "").strip() for r in rows if (r["sector"] or "").strip()})
    sector_opts = "".join(f"<option>{E(s)}</option>" for s in sectors)
    status_opts = "".join(f"<option>{E(s)}</option>" for s in STATUS_ORDER)
    # The rate reads unknown statuses as unresolved: they sit under Closed but outside its
    # denominator, so say so on the page rather than leave the two figures to disagree.
    unknown = ("<p class='muted small'>Rejection rate: rejected and no_response ÷ rows with a final outcome "
               "(rejected, no_response, offer_declined, withdrawn, hired)."
               + (f" Unrecognised status values ({E(unknown_list(d))}) are counted under Closed but left out "
                  "of the rate." if d["unknown"] else "") + "</p>")

    hunt_html, hunt_nav = hunt_section(d.get("hunt"))
    return TEMPLATE.format(
        hunt=hunt_html, hunt_nav=hunt_nav, today=E(today.strftime("%d %b %Y")), iso=E(d["today"]), kpis=kpi_html,
        funnel=funnel, funnel_table=hidden_table("Application funnel", fun),
        mix=status_mix(counts), week=week_svg, week_table=hidden_table("Applications over time", week_pairs), unit=d["timeline"][0] + undated(sent),
        stopped=stop_svg, stopped_table=hidden_table("Where closed applications stopped", stop_counts),
        closed=len(closed), wait_rows=wait_rows, rows="".join(trs), total=len(rows),
        sector_opts=sector_opts, status_opts=status_opts, unknown=unknown,
        sent=len(sent), interviews=fun[1][1], thead=thead,
        sector=hbars(sector_pairs, total=len(sent) or None), sector_table=hidden_table("Sent by sector", sector_pairs),
        channel=hbars(channel_pairs, total=len(sent) or None), channel_table=hidden_table("Sent by channel", channel_pairs))


TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job search dashboard</title>
<link rel="icon" href="data:,">
<style>
:root {{
  --font-sans: system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
  --font-mono: ui-monospace, 'SF Mono', SFMono-Regular, 'Cascadia Mono', 'Segoe UI Mono', Menlo, Consolas, 'Roboto Mono', monospace;
  --fs-xs: 12px; --fs-sm: 14px; --fs-md: 16px; --fs-lg: 20px; --fs-xl: 28px; --fs-2xl: 36px;
  --sp-1: 4px; --sp-2: 8px; --sp-3: 12px; --sp-4: 16px; --sp-5: 24px; --sp-6: 32px; --sp-7: 48px;
  --r-sm: 6px; --r-md: 10px;
  --bg: #F6F7F9; --surface: #FFFFFF; --surface-2: #F1F3F6; --border: #E2E6EC;
  --text: #16202E; --text-muted: #5B6676; --accent: #3E63DD;
  --st-drafted: #7C8594; --st-active: #3E63DD; --st-interview: #C97A1E; --st-offer: #8E4EC6;
  --st-hired: #2A9461; --st-rejected: #DC3E42;
  --tx-drafted: #60646C; --tx-active: #3A5BC7; --tx-interview: #9A5600; --tx-offer: #8145B5;
  --tx-hired: #1E7A4E; --tx-rejected: #C22D32;
  --shadow: 0 1px 2px rgba(22, 32, 46, .06);
  color-scheme: light;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg: #0F1217; --surface: #161A21; --surface-2: #1C212A; --border: #2A313C;
    --text: #E6E9EE; --text-muted: #98A2B3; --accent: #7B93FF;
    --st-drafted: #8B95A5; --st-active: #7B93FF; --st-interview: #F0A04B; --st-offer: #B184E8;
    --st-hired: #3DD68C; --st-rejected: #FF6369;
    --tx-drafted: #B0B4BA; --tx-active: #9EB1FF; --tx-interview: #FFCA16; --tx-offer: #D19DFF;
    --tx-hired: #3DD68C; --tx-rejected: #FF9592;
    --shadow: 0 1px 2px rgba(0, 0, 0, .4);
    color-scheme: dark;
  }}
}}
:root[data-theme="dark"] {{
  --bg: #0F1217; --surface: #161A21; --surface-2: #1C212A; --border: #2A313C;
  --text: #E6E9EE; --text-muted: #98A2B3; --accent: #7B93FF;
  --st-drafted: #8B95A5; --st-active: #7B93FF; --st-interview: #F0A04B; --st-offer: #B184E8;
  --st-hired: #3DD68C; --st-rejected: #FF6369;
  --tx-drafted: #B0B4BA; --tx-active: #9EB1FF; --tx-interview: #FFCA16; --tx-offer: #D19DFF;
  --tx-hired: #3DD68C; --tx-rejected: #FF9592;
  --shadow: 0 1px 2px rgba(0, 0, 0, .4);
  color-scheme: dark;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; scroll-padding-top: 72px; }}
@media (prefers-reduced-motion: reduce) {{ html {{ scroll-behavior: auto; }} }}
body {{ margin: 0; background: var(--bg); color: var(--text); font-family: var(--font-sans);
  font-size: var(--fs-sm); line-height: 1.5; -webkit-font-smoothing: antialiased; }}
.num, .kpi-value, table td.num, .val, .tick, .lbl {{ font-family: var(--font-mono); font-variant-numeric: tabular-nums; }}
a {{ color: var(--accent); text-underline-offset: 2px; }}
:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--r-sm); }}
.muted {{ color: var(--text-muted); }}
.small {{ font-size: var(--fs-xs); }}
.sr-only {{ position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }}

header {{ position: sticky; top: 0; z-index: 10; background: var(--surface); border-bottom: 1px solid var(--border); box-shadow: var(--shadow); }}
.bar {{ max-width: 1240px; margin: 0 auto; padding: var(--sp-3) var(--sp-5); display: flex; align-items: center; gap: var(--sp-5); flex-wrap: wrap; }}
.brand {{ display: flex; flex-direction: column; margin-right: auto; }}
.brand h1 {{ margin: 0; font-size: var(--fs-lg); font-weight: 600; line-height: 1.2; }}
.brand span {{ font-size: var(--fs-xs); color: var(--text-muted); font-family: var(--font-mono); }}
nav {{ display: flex; flex-wrap: wrap; gap: var(--sp-1); }}
nav a {{ font: inherit; font-size: var(--fs-sm); color: var(--text-muted); text-decoration: none; padding: var(--sp-1) var(--sp-3); border-radius: var(--r-sm); border: 1px solid transparent; }}
nav a {{ white-space: nowrap; }}
nav a:hover {{ color: var(--text); background: var(--surface-2); }}
.theme {{ position: relative; display: inline-flex; align-items: center; justify-content: space-between; width: 60px; height: 30px; padding: 0 7px; border: 1px solid var(--border); border-radius: 999px; background: var(--surface-2); color: var(--text-muted); cursor: pointer; }}
.theme svg {{ position: relative; z-index: 1; width: 16px; height: 16px; transition: color .2s; }}
.theme::before {{ content: ""; position: absolute; top: 2px; left: 2px; width: 24px; height: 24px; border-radius: 50%; background: var(--surface); box-shadow: 0 1px 2px rgba(0,0,0,.2); transition: transform .2s; }}
.theme .sun {{ color: var(--st-interview); }}
.theme[aria-checked="true"]::before {{ transform: translateX(30px); }}
.theme[aria-checked="true"] .sun {{ color: var(--text-muted); }}
.theme[aria-checked="true"] .moon {{ color: var(--accent); }}
@media (prefers-reduced-motion: reduce) {{ .theme::before, .theme svg {{ transition: none; }} }}

main {{ max-width: 1240px; margin: 0 auto; padding: var(--sp-5); display: grid; gap: var(--sp-5); }}
section {{ display: grid; gap: var(--sp-4); min-width: 0; }}
main {{ grid-template-columns: minmax(0, 1fr); }}
h2 {{ margin: 0; font-size: var(--fs-md); font-weight: 600; }}
.panel {{ background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-md); padding: var(--sp-5); min-width: 0; }}
.panel header, .panel-head {{ position: static; box-shadow: none; border: 0; background: none; display: flex; justify-content: space-between; align-items: baseline; gap: var(--sp-3); margin-bottom: var(--sp-4); }}
.panel-head p {{ margin: 0; color: var(--text-muted); font-size: var(--fs-xs); }}
.grid-2 {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--sp-4); }}

.kpis {{ display: grid; grid-template-columns: repeat(9, minmax(0, 1fr)); background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-md); }}
.kpi {{ padding: var(--sp-4) var(--sp-5); display: flex; flex-direction: column; gap: var(--sp-2); border-left: 1px solid var(--border); }}
.kpi:first-child {{ border-left: 0; }}
.kpi-label {{ font-size: var(--fs-xs); color: var(--text-muted); display: flex; align-items: center; gap: var(--sp-2); }}
.kpi-value {{ font-size: var(--fs-xl); font-weight: 600; line-height: 1.1; }}
.sw {{ width: 8px; height: 8px; border-radius: 2px; display: inline-block; flex: none; }}

.chart {{ width: 100%; height: auto; display: block; overflow: visible; }}
.chart .lbl {{ font-size: 13px; fill: var(--text); }}
.chart .val {{ font-size: 12px; fill: var(--text-muted); }}
.chart .tick {{ font-size: 11px; fill: var(--text-muted); }}
.chart .track {{ fill: var(--surface-2); }}
.chart .grid {{ stroke: var(--border); stroke-width: 1; }}

.hbars {{ display: grid; grid-template-columns: max-content minmax(0, 1fr) max-content; gap: var(--sp-3) var(--sp-4); align-items: center; }}
.hb-row {{ display: contents; }}
.hbars .lbl {{ font-size: 13px; color: var(--text); }}
.hbars .val {{ font-size: 12px; color: var(--text-muted); text-align: right; min-width: 72px; }}
.hb-track {{ display: block; height: 16px; border-radius: 4px; background: var(--surface-2); overflow: hidden; }}
.hb-fill {{ display: block; height: 100%; border-radius: 4px; min-width: 0; }}
.stack {{ display: flex; height: 16px; border-radius: 4px; overflow: hidden; gap: 2px; background: var(--surface-2); }}
.seg {{ display: block; height: 100%; min-width: 3px; }}
.legend {{ list-style: none; padding: 0; margin: var(--sp-4) 0 0; display: grid; gap: var(--sp-2); }}
.legend li {{ display: grid; grid-template-columns: 8px 1fr auto 48px; align-items: center; gap: var(--sp-3); padding: var(--sp-1) 0; border-bottom: 1px solid var(--border); }}
.legend li:last-child {{ border-bottom: 0; }}
.legend .num {{ text-align: right; }}

table.data {{ width: 100%; border-collapse: collapse; font-size: var(--fs-sm); }}
table.data th, table.data td {{ text-align: left; padding: var(--sp-2) var(--sp-3); border-bottom: 1px solid var(--border); vertical-align: top; }}
table.data thead th {{ position: sticky; top: 0; background: var(--surface); z-index: 1; font-size: var(--fs-xs); font-weight: 600; color: var(--text-muted); white-space: nowrap; }}
table.data tbody tr:hover {{ background: var(--surface-2); }}
table.data .right {{ text-align: right; }}
table.data td.num {{ white-space: nowrap; }}
td.notes {{ color: var(--text-muted); max-width: 360px; }}
.sort {{ font: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; display: inline-flex; gap: var(--sp-1); align-items: center; }}
.sort::after {{ content: '↕'; opacity: .4; font-size: 11px; }}
th[aria-sort="ascending"] .sort::after {{ content: '↑'; opacity: 1; }}
th[aria-sort="descending"] .sort::after {{ content: '↓'; opacity: 1; }}
.table-wrap {{ overflow: auto; max-height: 70vh; border: 1px solid var(--border); border-radius: var(--r-sm); }}
.badge {{ display: inline-block; padding: 1px var(--sp-2); border-radius: 999px; font-size: var(--fs-xs); font-weight: 600; white-space: nowrap; border: 1px solid currentColor; }}
.b-drafted {{ color: var(--tx-drafted); background: color-mix(in srgb, var(--st-drafted) 12%, transparent); }}
.b-active {{ color: var(--tx-active); background: color-mix(in srgb, var(--st-active) 12%, transparent); }}
.b-interview {{ color: var(--tx-interview); background: color-mix(in srgb, var(--st-interview) 12%, transparent); }}
.b-offer {{ color: var(--tx-offer); background: color-mix(in srgb, var(--st-offer) 12%, transparent); }}
.b-hired {{ color: var(--tx-hired); background: color-mix(in srgb, var(--st-hired) 12%, transparent); }}
.b-rejected {{ color: var(--tx-rejected); background: color-mix(in srgb, var(--st-rejected) 12%, transparent); }}

.filters {{ display: flex; gap: var(--sp-3); flex-wrap: wrap; align-items: center; margin-bottom: var(--sp-4); }}
.filters label {{ display: flex; flex-direction: column; gap: var(--sp-1); font-size: var(--fs-xs); color: var(--text-muted); }}
.filters select, .filters input {{ font: inherit; font-size: var(--fs-sm); color: var(--text); background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-sm); padding: var(--sp-2) var(--sp-3); min-width: 180px; }}
.filters input {{ min-width: 240px; }}
.count {{ margin-left: auto; font-size: var(--fs-xs); color: var(--text-muted); align-self: flex-end; }}
.empty {{ color: var(--text-muted); }}
footer {{ max-width: 1240px; margin: 0 auto; padding: 0 var(--sp-5) var(--sp-6); color: var(--text-muted); font-size: var(--fs-xs); }}

.hstrip {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); }}
.hcell {{ padding: 0 var(--sp-5); display: flex; flex-direction: column; gap: var(--sp-2); border-left: 1px solid var(--border); }}
.hcell:first-child {{ border-left: 0; padding-left: 0; }}
.hcell-delta {{ font-size: var(--fs-xs); color: var(--text-muted); display: flex; gap: var(--sp-2); align-items: baseline; }}
.hcell-delta .mark {{ font-size: 10px; color: var(--text); }}
.hcell-note {{ font-size: var(--fs-xs); color: var(--tx-interview); line-height: 1.4; }}
.flow-wrap {{ overflow-x: auto; }}
.flow-key {{ display: none; flex-wrap: wrap; gap: var(--sp-1) var(--sp-4); margin: 0 0 var(--sp-3); font-size: var(--fs-xs); color: var(--text-muted); }}
.flow-key span {{ display: inline-flex; align-items: center; gap: var(--sp-1); }}
.chart.flow {{ min-width: 700px; max-width: 980px; margin: 0 auto; }}
.chart.flow .lbl {{ font-size: 12px; font-weight: 600; font-family: var(--font-sans); }}
.chart.flow .val {{ font-size: 11px; }}
.chart.flow .tick {{ font-size: 10.5px; }}
.flow .now {{ fill: var(--surface-2); }}
.flow .zero {{ fill: var(--text-muted); opacity: .7; }}
.flow .sweep {{ fill-opacity: .3; stroke-width: 1.5; stroke-dasharray: 3 2; }}
.cap {{ margin: var(--sp-4) 0 0; max-width: 78ch; }}
.flow-note {{ margin: var(--sp-3) 0 0; color: var(--tx-interview); }}
table.src th[scope="row"] {{ font-weight: 600; white-space: nowrap; }}
.mini {{ display: flex; align-items: center; gap: var(--sp-3); }}
.mini .num {{ min-width: 48px; text-align: right; font-size: 13px; }}
.mini-track {{ flex: 1; min-width: 60px; height: 10px; border-radius: 3px; background: var(--surface-2); overflow: hidden; }}
.mini-fill {{ display: block; height: 100%; border-radius: 3px; }}
.dgrid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--sp-5); }}
.dgroup {{ min-width: 0; }}
.dgroup h4 {{ margin: 0 0 var(--sp-2); font-size: var(--fs-sm); font-weight: 600; display: flex; justify-content: space-between; gap: var(--sp-3); padding-bottom: var(--sp-2); border-bottom: 1px solid var(--border); }}
.drafts {{ list-style: none; margin: 0; padding: 0; }}
.drafts li {{ display: flex; justify-content: space-between; gap: var(--sp-3); padding: var(--sp-2) 0; border-bottom: 1px solid var(--border); }}
.d-main {{ display: flex; flex-direction: column; min-width: 0; }}
.d-co {{ font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.d-role {{ font-size: var(--fs-xs); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.d-age {{ font-size: 12px; color: var(--text-muted); white-space: nowrap; }}
.dgroup.old .d-age {{ color: var(--tx-interview); }}
.dgroup summary {{ cursor: pointer; font-size: var(--fs-xs); color: var(--accent); padding: var(--sp-2) 0; }}

@media (max-width: 1100px) {{ .kpis {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} .kpi:nth-child(3n+1) {{ border-left: 0; }} .kpi:nth-child(n+4) {{ border-top: 1px solid var(--border); }} }}
@media (max-width: 900px) {{ .grid-2 {{ grid-template-columns: 1fr; }} .dgrid {{ grid-template-columns: 1fr; }} .hstrip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); row-gap: var(--sp-5); }} .hcell:nth-child(odd) {{ border-left: 0; padding-left: 0; }} .bar {{ padding: var(--sp-3) var(--sp-4); }} main {{ padding: var(--sp-4); }} }}
@media (max-width: 560px) {{
  .kpis {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .kpi {{ border-left: 0; border-top: 1px solid var(--border); }} .kpi:nth-child(-n+2) {{ border-top: 0; }}
  .kpi:nth-child(even) {{ border-left: 1px solid var(--border); }}
  .panel {{ padding: var(--sp-4); }} nav {{ order: 3; width: 100%; }}
  .chart .val {{ font-size: 18px; }} .chart .tick {{ font-size: 18px; }}
  .hbars .lbl {{ font-size: 12px; }}
  .mini-track {{ display: none; }} .mini {{ justify-content: flex-end; }} .mini .num {{ min-width: 0; }}
  #hunt .panel-head {{ flex-direction: column; align-items: flex-start; gap: var(--sp-1); }}
  table.src th, table.src th[scope="row"] {{ white-space: normal; padding: var(--sp-2) var(--sp-1); font-size: 12px; }} table.src td {{ padding: var(--sp-2) var(--sp-1); }} .src .of {{ display: none; }}
  .mini .num {{ font-size: 12px; }} .mini {{ gap: 0; }}
  .flow-key {{ display: flex; }}
  .dgrid {{ grid-template-columns: minmax(0, 1fr); }}
  .filters select, .filters input {{ min-width: 0; width: 100%; }} .filters label {{ flex: 1 1 100%; }}
}}
</style>
</head>
<body>
<header>
  <div class="bar">
    <div class="brand"><h1>Job search</h1><span>Updated {today}</span></div>
    <nav aria-label="Sections">{hunt_nav}<a href="#overview">Overview</a><a href="#pipeline">Pipeline</a><a href="#applications">Applications</a></nav>
    <button class="theme" id="theme" type="button" role="switch" aria-checked="false" aria-label="Dark theme">
      <svg class="sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
      <svg class="moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
    </button>
  </div>
</header>
<main>
  {hunt}
  <section id="overview" aria-labelledby="h-overview">
    <h2 id="h-overview" class="sr-only">Overview</h2>
    <div class="kpis">{kpis}</div>
    {unknown}
  </section>

  <section id="pipeline" aria-labelledby="h-pipeline">
    <h2 id="h-pipeline">Pipeline</h2>
    <div class="grid-2">
      <div class="panel">
        <div class="panel-head"><h3 class="h3">Funnel</h3><p>{interviews} of {sent} sent reached an interview stage</p></div>
        {funnel}{funnel_table}
      </div>
      <div class="panel">
        <div class="panel-head"><h3 class="h3">Status mix</h3><p>All rows, including drafts</p></div>
        {mix}
      </div>
      <div class="panel">
        <div class="panel-head"><h3 class="h3">Applications over time</h3><p>Sent, per {unit}</p></div>
        {week}{week_table}
      </div>
      <div class="panel">
        <div class="panel-head"><h3 class="h3">Where closed applications stopped</h3><p>{closed} closed</p></div>
        {stopped}{stopped_table}
      </div>
      <div class="panel">
        <div class="panel-head"><h3 class="h3">By sector</h3><p>Sent, top 8</p></div>
        {sector}{sector_table}
      </div>
      <div class="panel">
        <div class="panel-head"><h3 class="h3">By channel</h3><p>Sent</p></div>
        {channel}{channel_table}
      </div>
    </div>
    <div class="panel">
      <div class="panel-head"><h3 class="h3">Waiting longest for a reply</h3><p>Follow-up candidates</p></div>
      <div class="table-wrap" style="max-height:none">
        <table class="data"><thead><tr><th scope="col">Company</th><th scope="col">Role</th><th scope="col" class="right">Days waiting</th></tr></thead>
        <tbody>{wait_rows}</tbody></table>
      </div>
    </div>
  </section>

  <section id="applications" aria-labelledby="h-apps">
    <div class="panel">
      <div class="panel-head"><h2 id="h-apps">Applications</h2><p>Newest first</p></div>
      <div class="filters">
        <label>Status<select id="f-status"><option value="">All statuses</option>{status_opts}</select></label>
        <label>Sector<select id="f-sector"><option value="">All sectors</option>{sector_opts}</select></label>
        <label>Search<input id="f-q" type="search" placeholder="Company, role or sector"></label>
        <span class="count" id="count" aria-live="polite">{total} of {total}</span>
      </div>
      <div class="table-wrap">
        <table class="data" id="apps">
          <thead><tr>{thead}          </tr></thead>
          <tbody>{rows}</tbody>
        </table>
      </div>
    </div>
  </section>
</main>
<footer>Generated by Claude Code from job_search_tracker.csv on {iso}.</footer>
<script>
(function () {{
  var root = document.documentElement, btn = document.getElementById('theme');
  function isDark() {{
    var t = root.getAttribute('data-theme');
    return t ? t === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
  }}
  try {{ var saved = localStorage.getItem('dash-theme'); if (saved) root.setAttribute('data-theme', saved); }} catch (e) {{}}
  btn.setAttribute('aria-checked', String(isDark()));
  btn.addEventListener('click', function () {{
    var next = isDark() ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    btn.setAttribute('aria-checked', String(next === 'dark'));
    try {{ localStorage.setItem('dash-theme', next); }} catch (e) {{}}
  }});

  var fw = document.querySelector('.flow-wrap'); if (fw) fw.scrollLeft = fw.scrollWidth;
  var tbody = document.querySelector('#apps tbody'), rows = Array.prototype.slice.call(tbody.rows);
  var fs = document.getElementById('f-status'), fc = document.getElementById('f-sector'), fq = document.getElementById('f-q');
  var count = document.getElementById('count');
  function filter() {{
    var q = fq.value.trim().toLowerCase(), shown = 0;
    rows.forEach(function (r) {{
      var ok = (!fs.value || r.dataset.status === fs.value) && (!fc.value || r.dataset.sector === fc.value)
        && (!q || r.dataset.text.indexOf(q) !== -1);
      r.hidden = !ok; if (ok) shown++;
    }});
    count.textContent = shown + ' of ' + rows.length;
  }}
  [fs, fc, fq].forEach(function (el) {{ el.addEventListener('input', filter); }});

  document.querySelectorAll('#apps .sort').forEach(function (b) {{
    b.addEventListener('click', function () {{
      var th = b.parentElement, col = +b.dataset.col;
      var dir = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
      document.querySelectorAll('#apps th').forEach(function (h) {{ h.removeAttribute('aria-sort'); }});
      th.setAttribute('aria-sort', dir);
      rows.sort(function (a, c) {{
        var x = a.cells[col].dataset.v || '', y = c.cells[col].dataset.v || '';
        return (x < y ? -1 : x > y ? 1 : 0) * (dir === 'ascending' ? 1 : -1);
      }});
      rows.forEach(function (r) {{ tbody.appendChild(r); }});
    }});
  }});
}})();
</script>
</body>
</html>
"""


def _force_utf8_output():
    """Print a path outside the console code page (cp1252 on Windows pipes) without failing."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")


def main():
    _force_utf8_output()
    p = argparse.ArgumentParser(description="Render the offline application dashboard.")
    p.add_argument("--root", default=".", help="repo root holding job_search_tracker.csv")
    p.add_argument("--out", default=os.path.join("reports", "application-dashboard.html"))
    a = p.parse_args()
    a.out = os.path.expanduser(a.out)  # a quoted ~/Desktop/report.html is not expanded by the shell
    # settings.json pre-approves this script, so --out must not reach arbitrary files
    # realpath: an out.html symlink must not redirect the pre-approved write to another file type
    if not (a.out.lower().endswith(".html") and os.path.realpath(a.out).lower().endswith(".html")):
        p.error("--out must end in .html (and not be a symlink to another kind of file)")
    data = load(a.root)
    html = render(data)
    out_dir = os.path.dirname(os.path.abspath(a.out))
    os.makedirs(out_dir, exist_ok=True)
    # Write a fresh file and rename it over --out: the rename replaces the name itself, so a
    # hard link (or symlink) at out.html never carries the pre-approved write into another file.
    fd, tmp = tempfile.mkstemp(suffix=".html", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(html)
        os.replace(tmp, a.out)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):  # already renamed if interrupted after os.replace
            os.unlink(tmp)
        raise
    c = data["counts"]
    print(f"wrote {a.out}: sent {len(data['sent'])}, drafted {c.get('Drafted', 0)}, active {c.get('Active', 0)}, "
          f"interview {c.get('Interview', 0)}, offer {c.get('Offer', 0)}, hired {c.get('Hired', 0)}, "
          f"closed {c.get('Rejected/Closed', 0)}, past CV screen {data['progress_rate']}, "
          f"rejection rate {data['rejection_rate']}"
          + (f"; unrecognised status values: {unknown_list(data)}" if data["unknown"] else ""))


if __name__ == "__main__":
    main()
