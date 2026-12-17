#!/usr/bin/env python3
"""ship-velocity: turn your merged pull requests into an 8-slide LinkedIn carousel.

Counts the pull requests YOU opened that were merged, day by day in your time zone,
across one or more GitHub repositories. Then writes:

  out/stats.json      every number, for your own charts
  out/summary.md      the headline numbers and your top days, with PR titles
  out/carousel.html   8 slides at 1080x1350, ready to print to PDF for LinkedIn
  out/carousel.pdf    only with --pdf (needs WeasyPrint or Chrome/Chromium)

Standard library only. Auth: GITHUB_TOKEN / GH_TOKEN, or the GitHub CLI (`gh auth token`).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    sys.exit("Python 3.9+ is required (zoneinfo).")

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")

# Co-author trailers that name an AI coding agent. Extend with --ai-pattern.
AI_COAUTHOR = re.compile(
    r"^co-authored-by:.*\b(claude|anthropic|copilot|codex|openai|chatgpt|gemini|jules|cursor|"
    r"devin|aider|windsurf|codeium|amp|sweep|tabnine|qodo|cline|roo|kiro|q developer)\b",
    re.I | re.M,
)
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|specs|e2e|cypress|playwright)(/|$)|"
                       r"(_test\.|\.test\.|\.spec\.|_spec\.|test_[^/]*\.py$)", re.I)
DOC_PATH = re.compile(r"(^|/)docs?/|\.(md|mdx|rst|txt)$", re.I)
SKIP_PATH = re.compile(r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Cargo\.lock|"
                       r"go\.sum|Gemfile\.lock|composer\.lock|\.min\.(js|css)$|\.map$|\.snap$|"
                       r"(^|/)(dist|build|vendor|node_modules|coverage)/|\.(png|jpe?g|gif|svg|pdf|ico|"
                       r"woff2?|ttf)$|\.pbxproj$|\.xcstrings$)", re.I)


# ---------------------------------------------------------------- GitHub API

def get_token() -> str | None:
    for k in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(k):
            return os.environ[k]
    if shutil.which("gh"):
        r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


class GitHub:
    def __init__(self, token: str | None):
        self.token = token

    def get(self, path: str, params: dict | None = None):
        url = f"{API}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ship-velocity",
            **({"Authorization": f"Bearer {self.token}"} if self.token else {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            raise SystemExit(f"GitHub API {e.code} on {path}: {body}") from None

    def pages(self, path: str, params: dict | None = None, limit: int = 200):
        params = dict(params or {}, per_page=100)
        for page in range(1, limit + 1):
            batch = self.get(path, {**params, "page": page})
            if not batch:
                return
            yield from batch
            if len(batch) < 100:
                return


def fetch_prs(gh: GitHub, repo: str, author: str, log) -> list[dict]:
    out = []
    for pr in gh.pages(f"repos/{repo}/pulls", {"state": "closed", "sort": "created", "direction": "desc"}):
        if pr.get("merged_at") and (pr.get("user") or {}).get("login", "").lower() == author.lower():
            out.append({"repo": repo, "number": pr["number"], "title": pr["title"],
                        "merged_at": pr["merged_at"], "created_at": pr["created_at"]})
    log(f"  {repo}: {len(out)} merged PRs by {author}")
    return out


def fetch_commits(gh: GitHub, repo: str, author: str, since: str | None) -> list[dict]:
    params = {"author": author}
    if since:
        params["since"] = since
    out = []
    for c in gh.pages(f"repos/{repo}/commits", params):
        if len(c.get("parents") or []) > 1:  # skip merge commits
            continue
        msg = c["commit"]["message"]
        out.append({"sha": c["sha"], "date": c["commit"]["author"]["date"],
                    "ai": bool(AI_COAUTHOR.search(msg))})
    return out


def count_lines(repo: str, token: str | None, author_email_re: str | None, since: str, log) -> Counter:
    """Optional: clone the repo and count added lines (code / tests / docs) since a date."""
    lines: Counter = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        url = f"https://github.com/{repo}.git"
        cmd = ["git"]
        if token:
            import base64
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            cmd += ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]
        r = subprocess.run(cmd + ["clone", "--quiet", "--bare", f"--shallow-since={since}", url, tmp + "/r"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            log(f"  {repo}: clone failed, skipping line counts ({r.stderr.strip()[:120]})")
            return lines
        args = ["git", "-C", tmp + "/r", "log", "--no-merges", f"--since={since}", "--numstat", "--format=@%ae"]
        if author_email_re:
            args += ["--perl-regexp", f"--author={author_email_re}"]
        txt = subprocess.run(args, capture_output=True, text=True).stdout
        for ln in txt.splitlines():
            parts = ln.split("\t")
            if len(parts) != 3 or parts[0] == "-":
                continue
            added, path = int(parts[0]), parts[2]
            if SKIP_PATH.search(path):
                continue
            kind = "tests" if TEST_PATH.search(path) else "docs" if DOC_PATH.search(path) else "code"
            lines[kind] += added
    log(f"  {repo}: lines added since {since}: {dict(lines)}")
    return lines


# ---------------------------------------------------------------- stats

def local_day(ts: str, tz: ZoneInfo) -> dt.date:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz).date()


def longest_streak(days: set[dt.date]) -> tuple[int, dt.date | None, dt.date | None]:
    best, start, end = 0, None, None
    for d in days:
        if d - dt.timedelta(days=1) in days:
            continue
        n, e = 1, d
        while e + dt.timedelta(days=1) in days:
            e += dt.timedelta(days=1)
            n += 1
        if n > best:
            best, start, end = n, d, e
    return best, start, end


def window(per_day: Counter, start: dt.date, end: dt.date) -> dict:
    n_days = (end - start).days + 1
    vals = [per_day[d] for d in per_day if start <= d <= end and per_day[d] > 0]
    total = sum(vals)
    return {
        "start": start.isoformat(), "end": end.isoformat(), "calendar_days": n_days,
        "active_days": len(vals), "prs": total,
        "per_calendar_day": round(total / n_days, 2) if n_days else 0,
        "per_active_day": round(total / len(vals), 2) if vals else 0,
        "median_active_day": statistics.median(vals) if vals else 0,
        "days_with_10_plus": sum(1 for v in vals if v >= 10),
    }


def compute(prs: list[dict], commits: list[dict], tz: ZoneInfo, end: dt.date, focus_days: int,
            lines: Counter | None) -> dict:
    per_day: Counter = Counter()
    by_day_titles: dict[dt.date, list] = defaultdict(list)
    per_repo: dict[str, Counter] = defaultdict(Counter)
    for p in prs:
        d = local_day(p["merged_at"], tz)
        if d > end:
            continue
        per_day[d] += 1
        per_repo[p["repo"]][d] += 1
        by_day_titles[d].append(p)
    if not per_day:
        raise SystemExit("No merged pull requests found for that author in those repositories.")
    first = min(per_day)
    focus_start = max(first, end - dt.timedelta(days=focus_days - 1))
    all_time = window(per_day, first, end)
    focus = window(per_day, focus_start, end)

    # best 7-day calendar week (Mon-Sun)
    weeks: Counter = Counter()
    for d, n in per_day.items():
        weeks[d - dt.timedelta(days=d.weekday())] += n
    best_week_start, best_week_n = weeks.most_common(1)[0]
    bd0 = max(per_day.items(), key=lambda kv: (kv[1], -kv[0].toordinal()))[0]
    best_day_week = weeks[bd0 - dt.timedelta(days=bd0.weekday())]
    top_days = sorted(per_day.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    streak, s_start, s_end = longest_streak(set(per_day))

    ai = [c for c in commits if local_day(c["date"], tz) <= end]
    repos = []
    for repo, c in sorted(per_repo.items(), key=lambda kv: -sum(kv[1].values())):
        rd = sorted(c)
        repos.append({"repo": repo, "prs": sum(c.values()), "active_days": len(rd),
                      "first": rd[0].isoformat(), "span_days": (end - rd[0]).days + 1})

    heat_start = end - dt.timedelta(days=364)
    heat_start -= dt.timedelta(days=(heat_start.weekday() + 1) % 7)  # back to Sunday
    heat = [per_day.get(heat_start + dt.timedelta(days=i), 0) for i in range((end - heat_start).days + 1)]

    return {
        "generated_for_end_date": end.isoformat(), "time_zone": str(tz),
        "all_time": all_time, "focus": focus,
        "active_vs_calendar": round(all_time["per_active_day"] / all_time["per_calendar_day"], 1)
        if all_time["per_calendar_day"] else None,
        "best_day": {"date": top_days[0][0].isoformat(), "prs": top_days[0][1], "week_prs": best_day_week,
                     "by_repo": dict(Counter(p["repo"] for p in by_day_titles[top_days[0][0]]))},
        "top_days": [{"date": d.isoformat(), "prs": n,
                      "by_repo": dict(Counter(p["repo"] for p in by_day_titles[d])),
                      "titles": [f'{p["repo"].split("/")[-1]}#{p["number"]} {p["title"]}' for p in
                                 sorted(by_day_titles[d], key=lambda p: p["merged_at"])]}
                     for d, n in top_days],
        "best_week": {"start": best_week_start.isoformat(), "prs": best_week_n},
        "longest_streak": {"days": streak, "start": s_start.isoformat() if s_start else None,
                           "end": s_end.isoformat() if s_end else None},
        "repos": repos,
        "commits": {"total": len(ai), "ai_coauthored": sum(c["ai"] for c in ai),
                    "ai_share": round(sum(c["ai"] for c in ai) / len(ai), 3) if ai else None},
        "lines_added_in_focus": dict(lines) if lines else None,
        "heatmap": {"start": heat_start.isoformat(), "counts": heat},
    }


# ---------------------------------------------------------------- output

def fmt(n) -> str:
    if isinstance(n, float):
        return f"{n:,.1f}"
    return f"{n:,}"


def human_date(iso: str, year: bool = False) -> str:
    d = dt.date.fromisoformat(iso)
    return d.strftime("%b %-d, %Y" if year else "%b %-d")


def short(n: int) -> str:
    return f"{n/1000:.0f}k" if n >= 10000 else fmt(n)


def summary_md(s: dict, who: str) -> str:
    a, f = s["all_time"], s["focus"]
    out = [f"# Shipping velocity: {who}", "",
           f"Merged pull requests opened by you, counted on the day they merged ({s['time_zone']}).", "",
           "| Window | Days | Active days | PRs merged | Per calendar day | Per active day | Median active day |",
           "|---|---:|---:|---:|---:|---:|---:|"]
    for label, w in (("All time", a), (f"Last {f['calendar_days']} days", f)):
        out.append(f"| {label} ({w['start']} to {w['end']}) | {w['calendar_days']} | {w['active_days']} | "
                   f"{w['prs']} | {w['per_calendar_day']} | {w['per_active_day']} | {w['median_active_day']} |")
    out += ["", f"- Best day: **{s['best_day']['prs']} PRs** on {s['best_day']['date']}",
            f"- Best week: **{s['best_week']['prs']} PRs**, week of {s['best_week']['start']}",
            f"- Longest streak: **{s['longest_streak']['days']} active days** in a row"]
    c = s["commits"]
    if c["total"]:
        out.append(f"- Commits naming an AI agent as co-author: **{c['ai_coauthored']} of {c['total']}** "
                   f"({c['ai_share']*100:.0f}%)")
    if s["lines_added_in_focus"]:
        out.append(f"- Lines added in the last {f['calendar_days']} days: " +
                   ", ".join(f"{k} {v:,}" for k, v in s["lines_added_in_focus"].items()))
    out += ["", "## Repositories", ""]
    out += [f"- `{r['repo']}`: {r['prs']} PRs on {r['active_days']} active days (first merge {r['first']})"
            for r in s["repos"]]
    out += ["", "## Top 5 days", ""]
    for t in s["top_days"]:
        out.append(f"### {t['date']}: {t['prs']} PRs")
        out += [f"- {x}" for x in t["titles"]]
        out.append("")
    return "\n".join(out)


RAMP = ["#221b18", "#5a2414", "#8f2e15", "#c93c17", "#ff4a1c", "#ffa27f"]


def ramp(n: int) -> str:
    return RAMP[0 if n == 0 else 1 if n <= 2 else 2 if n <= 5 else 3 if n <= 10 else 4 if n <= 20 else 5]


def clean_title(t: str) -> str:
    t = re.sub(r"^(feat|fix|chore|docs|refactor|perf|test|ci|build|style)(\([^)]*\))?!?:\s*", "", t, flags=re.I)
    t = t.strip()
    t = t[:1].upper() + t[1:]
    return t if len(t) <= 62 else t[:60].rstrip() + "…"


def carousel_html(s: dict, o: argparse.Namespace) -> str:
    e = html.escape
    a, f = s["all_time"], s["focus"]
    who, handle = e(o.name), e(o.handle)
    n_repos = len(s["repos"])
    heat = s["heatmap"]["counts"]
    cells = "".join(f'<i style="background:{ramp(n)}"></i>' for n in heat)
    hs = dt.date.fromisoformat(s["heatmap"]["start"])
    months = []
    for i in range(0, 13, 2):
        y, m = divmod(hs.month - 1 + i, 12)
        months.append(dt.date(hs.year + y, m + 1, 1).strftime("%b"))
    mx = max(f["per_active_day"], a["per_active_day"], a["per_calendar_day"]) or 1
    bars = [("Average calendar day, all time", a["per_calendar_day"], False),
            ("Average active day, all time", a["per_active_day"], False),
            (f"Average active day, last {f['calendar_days']} days", f["per_active_day"], True)]
    bars_html = "".join(
        f'<div class="bar{" hi" if hi else ""}"><div class="lab"><span>{e(l)}</span><b>{v:.1f}</b></div>'
        f'<div class="tr"><div class="f" style="width:{max(3, v / mx * 100):.1f}%"></div></div></div>'
        for l, v, hi in bars)
    prods = "".join(
        f'<div class="prod"><h3>{e(r["repo"].split("/")[-1])}</h3><div class="n">{fmt(r["prs"])}'
        f'<small>PRs on {r["active_days"]} active days</small></div><p>First merge {human_date(r["first"], True)}</p></div>'
        for r in s["repos"][:4])
    bd = s["top_days"][0]
    seen = []
    for t in bd["titles"]:
        ct = clean_title(t.split(" ", 1)[1])
        if ct.lower() not in (x.lower() for x in seen):
            seen.append(ct)
    ship = "".join(f"<li>{e(t)}</li>" for t in seen[:4])
    c = s["commits"]
    steps = [("Review", f"Every change goes through a pull request: {fmt(a['prs'])} merged so far.")]
    if c["total"] and c["ai_coauthored"]:
        steps.append(("Pair", f"{c['ai_share']*100:.0f}% of my commits name an AI agent as co-author."))
    else:
        steps.append(("Pair", "AI agents draft, I decide what ships."))
    la = s["lines_added_in_focus"]
    if la and la.get("tests"):
        tot = sum(la.values())
        steps.append(("Prove", f"{short(la['tests'])} lines of tests added in the last {f['calendar_days']} days, "
                               f"{la['tests']/tot*100:.0f}% of all new lines."))
    else:
        steps.append(("Prove", f"{f['days_with_10_plus']} days with 10+ PRs merged in the last {f['calendar_days']} days."))
    steps.append(("Ship", "Merged to main, many times a day."))
    steps_html = "".join(f"<div><b>{e(k)}</b><span>{e(v)}</span></div>" for k, v in steps)
    mult = s["active_vs_calendar"] or 1
    css = (Path(__file__).with_name("carousel.css")).read_text()
    foot_repos = " · ".join(e(r["repo"].split("/")[-1]) for r in s["repos"][:4])

    def frame(body: str) -> str:
        return f'<section class="frame"><div class="s">{body}</div></section>'

    slides = [
        f'''<div class="k">Shipping velocity, measured</div><div class="sp"></div>
<div class="big">{fmt(f["prs"])}</div>
<h2 style="margin-top:26px">pull requests merged<br>in {f["calendar_days"]} days.</h2>
<p class="lead" style="margin-top:40px">One engineer. {n_repos} {"repo" if n_repos == 1 else "repos"}. Real git history, not vibes.</p>
<div class="sp"></div><div class="foot"><span><b>{who}</b>{" · " + e(o.role) if o.role else ""}</span><span class="swipe">Swipe →</span></div>''',
        f'''<div class="k">The hypothesis</div>
<h2 style="margin-top:40px">On the days I build,<br>I ship a <span class="a">lot</span>.</h2>
<p class="lead" style="margin-top:44px">Not every day is a building day. So I pulled every merged pull request I opened, back to the first one, and checked.</p>
<div class="sp"></div><div class="row">
<div class="stat"><div class="n">{fmt(a["prs"])}</div><div class="l">pull requests merged</div></div>
<div class="stat"><div class="n">{fmt(a["active_days"])}</div><div class="l">days with a merge</div></div>
<div class="stat"><div class="n">{fmt(a["calendar_days"])}</div><div class="l">days since the first one</div></div></div>
<div class="foot" style="margin-top:60px"><span>{foot_repos}</span><span>2 / 8</span></div>''',
        f'''<div class="k">The last 12 months</div>
<h2 style="margin-top:40px">Shipped on <span class="a">{f["active_days"]}</span><br>of the last {f["calendar_days"]} days.</h2>
<div class="heat">{cells}</div>
<div class="months">{"".join(f"<span>{m}</span>" for m in months)}</div>
<div class="legend" style="margin-top:28px">Fewer {"".join(f'<i style="background:{c}"></i>' for c in RAMP)} More PRs merged per day</div>
<div class="sp"></div><div class="row">
<div class="stat"><div class="n">{f["active_days"]}</div><div class="l">active days, last {f["calendar_days"]}</div></div>
<div class="stat"><div class="n">{f["days_with_10_plus"]}</div><div class="l">days with 10+ PRs merged</div></div>
<div class="stat"><div class="n">{bd["prs"]}</div><div class="l">PRs on the busiest day</div></div></div>
<div class="foot" style="margin-top:44px"><span>One square = one day</span><span>3 / 8</span></div>''',
        f'''<div class="k">The answer</div>
<h2 style="margin-top:40px">An active day ships<br><span class="a">{mult:.1f}×</span> an average day.</h2>
<div class="bars">{bars_html}</div><div class="sp"></div>
<p class="lead" style="font-size:34px">PRs merged per day. All time = since {human_date(a["start"], True)}: {fmt(a["calendar_days"])} days, {a["active_days"]} active. In the last {f["calendar_days"]} days my average calendar day is <b>{f["per_calendar_day"]:.1f}</b>.</p>
<div class="foot" style="margin-top:44px"><span>Active day = at least one PR merged</span><span>4 / 8</span></div>''',
        f'''<div class="k">Where it shipped</div><div style="margin-top:30px">{prods}</div>
<div class="sp"></div><div class="foot"><span>Merged PRs per repository, all time</span><span>5 / 8</span></div>''',
        f'''<div class="k">Best day: {human_date(bd["date"], True)}</div>
<div class="big" style="margin-top:40px">{bd["prs"]}</div>
<h2 style="margin-top:20px;font-size:84px">PRs merged in one day.<br>{fmt(s["best_day"]["week_prs"])} that week.</h2>
<p class="lead" style="margin-top:36px;font-size:32px">Some of what shipped:</p>
<ul class="ship">{ship}</ul><div class="sp"></div>
<div class="foot"><span>Longest streak: {s["longest_streak"]["days"]} active days in a row</span><span>6 / 8</span></div>''',
        f'''<div class="k">How I work</div>
<h2 style="margin-top:40px">{e(o.how_title)}</h2>
<div class="steps">{steps_html}</div><div class="sp"></div>
<div class="foot"><span>The speed is the system, not the typing.</span><span>7 / 8</span></div>''',
        f'''<div class="k">Your turn</div>
<h2 style="margin-top:40px">Want this carousel<br>for your own repos?</h2>
<p class="lead" style="margin-top:36px">Same charts, same numbers, generated from your GitHub history.</p>
<div class="sp"></div>
<div class="cta"><div style="flex:1"><h2>{e(o.cta)}</h2><p>{e(o.cta_sub)}</p></div></div>
{f'<p class="lead" style="margin-top:50px;font-size:34px">{e(o.pitch)}</p>' if o.pitch else ""}
<div class="foot" style="margin-top:44px"><span><b>{who}</b> · github.com/{handle}</span><span>8 / 8</span></div>''',
    ]
    return f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shipping velocity: {who}</title>
<link href="https://fonts.googleapis.com/css2?family=Sofia+Sans+Condensed:wght@600;800;900&family=Instrument+Sans:wght@400;500;600&display=swap" rel="stylesheet">
<style>{css}</style></head><body><main class="deck">
{"".join(frame(x) for x in slides)}
</main></body></html>'''


def to_pdf(html_path: Path, pdf_path: Path, log) -> bool:
    try:
        import weasyprint  # type: ignore
        weasyprint.HTML(filename=str(html_path)).write_pdf(str(pdf_path))
        return True
    except ImportError:
        pass
    for b in ("google-chrome", "chromium", "chromium-browser", "chrome",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        exe = shutil.which(b) or (b if os.path.exists(b) else None)
        if exe:
            r = subprocess.run([exe, "--headless", "--disable-gpu", "--no-pdf-header-footer",
                                f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()],
                               capture_output=True, text=True)
            return r.returncode == 0 and pdf_path.exists()
    log("No PDF engine found. `pip install weasyprint`, or open carousel.html in Chrome and Print > Save as PDF.")
    return False


# ---------------------------------------------------------------- demo data

def demo_data(end: dt.date) -> tuple[list[dict], list[dict]]:
    """Synthetic, reproducible history for trying the tool without a token."""
    import random
    rnd = random.Random(7)
    repos = ["acme/web", "acme/api", "acme/mobile"]
    words = ["Add onboarding checklist", "Fix timezone bug in reports", "Dark mode for settings",
             "Faster search index", "Retry failed webhooks", "Export invoices to CSV",
             "Accessibility pass on forms", "Push notifications for reminders", "Cache dashboard queries",
             "Audit log for admin actions", "Single sign-on with Google", "Offline mode for the app"]
    prs, commits, num = [], [], 100
    for i in range(420):
        d = end - dt.timedelta(days=419 - i)
        ramp_up = i > 300
        if rnd.random() > (0.85 if ramp_up else 0.25):
            continue
        n = max(1, int(rnd.gauss(14 if ramp_up else 3, 6 if ramp_up else 2)))
        if i == 380:
            n = 61
        for _ in range(n):
            num += 1
            ts = dt.datetime.combine(d, dt.time(rnd.randint(13, 23), rnd.randint(0, 59)), dt.timezone.utc)
            repo = rnd.choices(repos, [5, 3, 2])[0]
            prs.append({"repo": repo, "number": num, "title": rnd.choice(words),
                        "merged_at": ts.isoformat(), "created_at": ts.isoformat()})
            commits.append({"sha": str(num), "date": ts.isoformat(), "ai": rnd.random() < (0.5 if ramp_up else 0.1)})
    return prs, commits


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", action="append", default=[], help="owner/name, repeat for several repos")
    p.add_argument("--author", help="GitHub login whose PRs count (default: the token's user)")
    p.add_argument("--tz", default=None, help="IANA time zone for day boundaries, e.g. America/New_York")
    p.add_argument("--days", type=int, default=90, help="size of the recent window (default 90)")
    p.add_argument("--end", help="last day to count, YYYY-MM-DD (default: yesterday)")
    p.add_argument("--name", help="your name on the slides (default: your GitHub name)")
    p.add_argument("--role", default="", help="short line after your name on slide 1")
    p.add_argument("--handle", help="GitHub handle shown on the last slide (default: --author)")
    p.add_argument("--how-title", default="I build with AI agents.", help="headline of slide 7")
    p.add_argument("--cta", default="Comment “SCRIPT”", help="big call to action on slide 8")
    p.add_argument("--cta-sub", default="and I'll send it to you.")
    p.add_argument("--pitch", default="", help="optional closing line on slide 8")
    p.add_argument("--lines", action="store_true", help="clone repos to count code/test/doc lines (slower)")
    p.add_argument("--email", help="regex of your commit emails, for --lines (default: all authors)")
    p.add_argument("--pdf", action="store_true", help="also write carousel.pdf")
    p.add_argument("--demo", action="store_true", help="use synthetic data, no token needed")
    p.add_argument("--out", default="out", help="output folder (default ./out)")
    p.add_argument("-q", "--quiet", action="store_true")
    o = p.parse_args(argv)
    log = (lambda *_: None) if o.quiet else (lambda m: print(m, file=sys.stderr))

    tz = ZoneInfo(o.tz) if o.tz else dt.datetime.now().astimezone().tzinfo
    if not isinstance(tz, ZoneInfo):
        tz = ZoneInfo(os.environ.get("TZ", "UTC")) if os.environ.get("TZ") else ZoneInfo("UTC")
    end = dt.date.fromisoformat(o.end) if o.end else dt.datetime.now(tz).date() - dt.timedelta(days=1)
    lines = None

    if o.demo:
        prs, commits = demo_data(end)
        o.name = o.name or "Ada Example"
        o.handle = o.handle or "ada-example"
        o.author = o.author or "ada-example"
    else:
        if not o.repo:
            p.error("give at least one --repo owner/name (or try --demo)")
        token = get_token()
        if not token:
            log("No token found: only public repos will work. Set GITHUB_TOKEN or run `gh auth login`.")
        gh = GitHub(token)
        me = gh.get("user") if token and (not o.author or not o.name) else {}
        o.author = o.author or me.get("login") or p.error("--author is required without a token")
        o.name = o.name or me.get("name") or o.author
        o.handle = o.handle or o.author
        log(f"Counting merged PRs by {o.author}, days in {tz}, up to {end}")
        prs, commits = [], []
        for repo in o.repo:
            prs += fetch_prs(gh, repo, o.author, log)
            commits += fetch_commits(gh, repo, o.author, None)
        if o.lines:
            since = (end - dt.timedelta(days=o.days - 1)).isoformat()
            lines = Counter()
            for repo in o.repo:
                lines += count_lines(repo, token, o.email, since, log)

    s = compute(prs, commits, tz, end, o.days, lines)
    s["author"] = o.author
    out = Path(o.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "stats.json").write_text(json.dumps(s, indent=2))
    (out / "summary.md").write_text(summary_md(s, o.name))
    (out / "carousel.html").write_text(carousel_html(s, o))
    log(f"Wrote {out}/stats.json, summary.md, carousel.html")
    if o.pdf and to_pdf(out / "carousel.html", out / "carousel.pdf", log):
        log(f"Wrote {out}/carousel.pdf")
    a, f = s["all_time"], s["focus"]
    print(f"{a['prs']} PRs merged since {a['start']}: {a['per_active_day']} per active day vs "
          f"{a['per_calendar_day']} per calendar day. Last {f['calendar_days']} days: {f['prs']} PRs. "
          f"Best day: {s['best_day']['prs']} on {s['best_day']['date']}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
