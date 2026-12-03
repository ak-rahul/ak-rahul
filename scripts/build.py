"""Draw every image in the profile README, in a light and a dark version.

  header-*.svg          name, roles, and a trace of one DrRepo audit
  section-work-*.svg    title over the project cards
  project-<repo>-*.svg  one card per featured project, each with its own drawing
  activity-*.svg        recent repositories on a twelve-month timeline
  stack-*.svg           the tools I work with
  stats-*.svg           repo, star and follower counts, top languages

Text is set in Archivo (assets/fonts, SIL OFL) and drawn as glyph outlines,
shaped with HarfBuzz. GitHub serves README images with a CSP that blocks web
fonts, so outlines are the only way the type looks the same everywhere.

Data comes from the public GitHub REST API. Set GITHUB_TOKEN to avoid the
60 requests/hour unauthenticated limit (the workflow does). For local work,
`--data FILE` reads the API data from FILE, or fetches and saves it there.
Images only change when the data does, so daily runs make no noise commits.

Needs: pip install fonttools uharfbuzz
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import sys
import urllib.request
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path

import uharfbuzz as hb
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

USER = "ak-rahul"
ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
FONTS = ASSETS / "fonts"

ACTIVITY_COUNT = 8
# Repos left out of the activity timeline.
HIDDEN = {"lecture-gpt"}
# Notebook outputs and markup inflate byte counts without saying much about
# what someone writes, so they are left out of the language breakdown.
IGNORED_LANGUAGES = {"Jupyter Notebook", "HTML", "CSS", "SCSS", "Batchfile", "Procfile"}

# Swiss-timetable palette: black, white, one signal red. Backgrounds stay
# transparent so the images sit directly on GitHub's own page colour; `page`
# is that colour, used only for halos behind text and for card fills.
THEMES = {
    "light": {
        "page": "#ffffff", "ink": "#0e0e0e", "quiet": "#5c5c59",
        "mark": "#8a8a87", "rule": "#d6d6d2", "red": "#e4002b",
    },
    "dark": {
        "page": "#0d1117", "ink": "#f0f0ee", "quiet": "#a3a3a0",
        "mark": "#6e6e6b", "rule": "#30333a", "red": "#ff4057",
    },
}


# --------------------------------------------------------------------- type


class Face:
    """One static Archivo instance: shapes text with HarfBuzz and supplies glyph outlines."""

    def __init__(self, file: str, key: str, tracking: float = 0.0):
        path = FONTS / file
        self.font = TTFont(path)
        self.glyph_set = self.font.getGlyphSet()
        self.upm = self.font["head"].unitsPerEm
        self.hb_font = hb.Font(hb.Face(hb.Blob.from_file_path(str(path))))
        self.key, self.tracking = key, tracking
        self.outlines: dict[int, str] = {}

    def shape(self, s: str, tabular: bool = False) -> tuple[list[tuple[int, float]], float]:
        """Glyph ids with x positions, and the advance width, all in font units."""
        buffer = hb.Buffer()
        buffer.add_str(s)
        buffer.guess_segment_properties()
        hb.shape(self.hb_font, buffer, {"kern": True, "liga": True, "tnum": tabular})
        track = self.tracking * self.upm
        glyphs, x = [], 0.0
        for info, pos in zip(buffer.glyph_infos, buffer.glyph_positions):
            glyphs.append((info.codepoint, x + pos.x_offset))
            x += pos.x_advance + track
        return glyphs, x - track if glyphs else 0.0

    def width(self, s: str, size: float) -> float:
        return self.shape(s)[1] * size / self.upm

    def outline(self, gid: int) -> str:
        if gid not in self.outlines:
            pen = SVGPathPen(self.glyph_set, ntos=lambda v: f"{v:.0f}")
            self.glyph_set[self.font.getGlyphName(gid)].draw(pen)
            self.outlines[gid] = pen.getCommands()
        return self.outlines[gid]


DISPLAY = Face("archivo-display.ttf", "d", tracking=-0.02)
TEXT = Face("archivo-text.ttf", "t")
FACES = {face.key: face for face in (DISPLAY, TEXT)}


def text(x, y, s, face, size, fill, anchor="start", halo=None, tabular=False):
    """Set a line of text as outlines. (x, y) is the baseline start, middle or end."""
    glyphs, advance = face.shape(s, tabular)
    scale = size / face.upm
    x -= {"start": 0, "middle": advance * scale / 2, "end": advance * scale}[anchor]
    uses = "".join(
        f'<use href="#{face.key}{gid}" x="{gx:.0f}"/>' for gid, gx in glyphs if face.outline(gid)
    )
    place = f'transform="translate({x:.1f} {y:.1f}) scale({scale:.5f} {-scale:.5f})"'
    # A halo is a separate stroked copy underneath: paint-order does not
    # reach through <use> in every browser.
    under = (
        f'<g {place} fill="{halo}" stroke="{halo}" stroke-width="{5 / scale:.0f}" stroke-linejoin="round">{uses}</g>'
        if halo else ""
    )
    return f'{under}<g {place} fill="{fill}">{uses}</g>'


def wrap(s: str, face: Face, size: float, width: float) -> list[str]:
    lines, line = [], ""
    for word in s.split():
        attempt = f"{line} {word}".strip()
        if line and face.width(attempt, size) > width:
            lines.append(line)
            line = word
        else:
            line = attempt
    return lines + [line]


def svg(width: int, height: int, label: str, body: str, css: str = "") -> str:
    used = sorted(set(re.findall(r'href="#([dt])(\d+)"', body)), key=lambda kv: (kv[0], int(kv[1])))
    defs = "".join(f'<path id="{key}{gid}" d="{FACES[key].outline(int(gid))}"/>' for key, gid in used)
    style = f"<style>{css}</style>" if css else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">'
        f"{style}<defs>{defs}</defs>{body}</svg>\n"
    )


SECTION_TOP = 24  # air above each section's rule, so images stack with an even rhythm


def section(t: dict, title: str, note: str = "") -> list[str]:
    """Heavy rule, title, and an optional note on the right: the top of every section."""
    y = SECTION_TOP
    out = [f'<rect y="{y}" width="860" height="5" fill="{t["ink"]}"/>',
           text(-2, y + 46, title, DISPLAY, 30, t["ink"])]
    if note:
        out.append(text(860, y + 46, note, TEXT, 14, t["quiet"], anchor="end"))
    return out


# --------------------------------------------------------------------- data


def api(path: str):
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "profile-readme-build"},
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch() -> dict:
    user = api(f"/users/{USER}")
    repos, page = [], 1
    while True:
        batch = api(f"/users/{USER}/repos?per_page=100&type=owner&page={page}")
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    own = [r for r in repos if not r["fork"] and not r["archived"]]

    languages: dict[str, int] = {}
    for repo in own:
        for name, size in api(f"/repos/{USER}/{repo['name']}/languages").items():
            if name not in IGNORED_LANGUAGES:
                languages[name] = languages.get(name, 0) + size

    keep = ("name", "html_url", "description", "language", "created_at", "pushed_at", "stargazers_count")
    return {
        "user": {"followers": user["followers"], "created_at": user["created_at"]},
        "repos": [{key: r[key] for key in keep} for r in own],
        "languages": languages,
    }


def load_data(argv: list[str]) -> dict:
    if "--data" in argv:
        path = Path(argv[argv.index("--data") + 1])
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        data = fetch()
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        return data
    return fetch()


# --------------------------------------------------------------------- header

# One audit by DrRepo (github.com/ak-rahul/DrRepo), as a tracing tool would
# draw it: scanners, the lead investigator's plan, five analysts in parallel,
# the critic, the report. Durations are illustrative; the shape is the point.
TRACE = [
    ("drrepo audit", 0.00, 1.00, "ink"),
    ("clone repository", 0.00, 0.06, "mark"),
    ("ruff, bandit, semgrep", 0.06, 0.30, "mark"),
    ("OSV.dev, deps.dev", 0.06, 0.22, "mark"),
    ("lead investigator", 0.30, 0.38, "red"),
    ("security analyst", 0.38, 0.74, "mark"),
    ("dependencies analyst", 0.38, 0.62, "mark"),
    ("code quality analyst", 0.38, 0.56, "mark"),
    ("maintainability analyst", 0.38, 0.53, "mark"),
    ("documentation analyst", 0.38, 0.50, "mark"),
    ("critic", 0.74, 0.84, "mark"),
    ("scored report", 0.84, 1.00, "ink"),
]


def header_svg(t: dict) -> str:
    left, right = 0, 860
    body = [f'<rect width="860" height="8" fill="{t["ink"]}"/>']

    body.append(text(left - 5, 122, "AK Rahul", DISPLAY, 88, t["ink"]))
    roles = [
        ("AI developer, agentic systems", t["ink"]),
        ("M.Tech Data Science & AI, CUSAT", t["quiet"]),
        ("Bangalore, India", t["quiet"]),
    ]
    for i, (line, colour) in enumerate(roles):
        body.append(text(right, 80 + i * 21, line, TEXT, 15, colour, anchor="end"))

    body.append(f'<rect x="{left}" y="150" width="{right - left}" height="1.5" fill="{t["ink"]}"/>')
    body.append(text(left, 182, "One audit by DrRepo, my multi-agent repository checker, drawn as a trace.", TEXT, 14, t["quiet"]))
    body.append(text(right, 182, "Timings are illustrative", TEXT, 14, t["quiet"], anchor="end"))

    top, row = 214, 21
    x0 = left + 232
    span = right - x0
    bottom = top + row * (len(TRACE) - 1) + 6
    for q in (0, 0.25, 0.5, 0.75, 1):
        x = x0 + span * q
        body.append(f'<line x1="{x:.1f}" y1="{top - 16}" x2="{x:.1f}" y2="{bottom + 8}" stroke="{t["rule"]}"/>')

    # Tree lines tying the child spans to the root span.
    body.append(
        f'<path d="M{left + 5} {top + 5} V{bottom - 6}" stroke="{t["mark"]}" fill="none"/>'
        + "".join(
            f'<path d="M{left + 5} {top + i * row - 5} h7" stroke="{t["mark"]}" fill="none"/>'
            for i in range(1, len(TRACE))
        )
    )

    for i, (label, start, end, colour) in enumerate(TRACE):
        y = top + i * row
        face = DISPLAY if i == 0 else TEXT
        body.append(text(left + (0 if i == 0 else 17), y, label, face, 14, t["ink"]))
        bx, bw = x0 + span * start, max(span * (end - start), 6)
        body.append(f'<rect x="{bx:.1f}" y="{y - 10}" width="{bw:.1f}" height="10" rx="3" fill="{t[colour]}"/>')
        if colour == "red":
            body.append(text(bx + bw + 8, y, "plans which categories get a deep look", TEXT, 13, t["ink"], halo=t["page"]))

    # A playhead sweeps the trace once when the image loads. It is hidden at
    # rest, so a still snapshot (mobile app, link preview) shows the full trace.
    body.append(f'<rect class="playhead" x="{x0 - 1}" y="{top - 16}" width="2" height="{bottom - top + 24}" fill="{t["red"]}"/>')
    css = (
        ".playhead{opacity:0;animation:sweep 2.6s cubic-bezier(.4,0,.2,1) .5s 1}"
        f"@keyframes sweep{{0%{{opacity:1;transform:translateX(0)}}90%{{opacity:1}}"
        f"100%{{opacity:0;transform:translateX({span}px)}}}}"
        "@media (prefers-reduced-motion:reduce){.playhead{animation:none}}"
    )
    label = "AK Rahul, AI developer and M.Tech student at CUSAT, with a trace of one DrRepo audit."
    return svg(860, bottom + 18, label, "".join(body), css)


# --------------------------------------------------------------------- stats


def percent(share: float) -> str:
    return "<1%" if share < 0.005 else f"{share * 100:.0f}%"


def stats_svg(t: dict, data: dict) -> str:
    repos, user = data["repos"], data["user"]
    joined = datetime.strptime(user["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    figures = [
        (str(len(repos)), "public repos"),
        (str(sum(r["stargazers_count"] for r in repos)), "stars"),
        (str(user["followers"]), "followers"),
        (f"{(datetime.now(timezone.utc) - joined).days // 365}+", "years on GitHub"),
    ]

    body = section(t, "On GitHub")
    for i, (value, label) in enumerate(figures):
        x, y = (i % 2) * 190, 160 + (i // 2) * 108
        body.append(text(x - 2, y, value, DISPLAY, 64, t["ink"], tabular=True))
        body.append(text(x, y + 26, label, TEXT, 14, t["quiet"]))

    total = sum(data["languages"].values()) or 1
    ranked = sorted(data["languages"].items(), key=lambda kv: kv[1], reverse=True)
    rows = ranked[:5]
    if ranked[5:]:
        rows.append(("Other", sum(size for _, size in ranked[5:])))

    x0, right = 452, 860
    heading = f"Mostly {rows[0][0]}, then {rows[1][0]}" if len(rows) > 1 else f"Mostly {rows[0][0]}"
    body.append(text(x0, 116, heading, DISPLAY, 20, t["ink"]))
    body.append(text(x0, 140, "Share of code across my repositories, by bytes", TEXT, 13, t["quiet"]))
    bar_x = x0 + 112
    bar_w = right - 52 - bar_x
    largest = rows[0][1]
    for i, (name, size) in enumerate(rows):
        y = 176 + i * 30
        body.append(text(x0, y, name, TEXT, 14, t["ink"]))
        width = max(bar_w * size / largest, 4)
        body.append(f'<rect x="{bar_x}" y="{y - 10}" width="{width:.1f}" height="10" rx="3" fill="{t["red"] if i == 0 else t["mark"]}"/>')
        body.append(text(right, y, percent(size / total), TEXT, 14, t["ink"], anchor="end", tabular=True))

    height = max(176 + (len(rows) - 1) * 30, 294) + 24
    return svg(860, height, f"{len(repos)} public repositories; {heading}", "".join(body))


# --------------------------------------------------------------------- activity


def activity_svg(t: dict, data: dict) -> str:
    """Recent repositories as bars from creation to latest push, over twelve months."""
    def day(stamp: str) -> date:
        return datetime.strptime(stamp[:10], "%Y-%m-%d").date()

    repos = sorted(
        (r for r in data["repos"] if r["name"].lower() != USER.lower() and r["name"] not in HIDDEN),
        key=lambda r: r["pushed_at"],
        reverse=True,
    )[:ACTIVITY_COUNT]

    # The axis covers whole months, so the image only changes with the data
    # or at a month boundary, never just because a day passed.
    latest = day(repos[0]["pushed_at"]) if repos else date.today()
    end = date(latest.year + latest.month // 12, latest.month % 12 + 1, 1)
    start = date(end.year - 1, end.month, 1)
    x0, x1 = 220, 790
    span = (end - start).days
    sx = lambda d: x0 + (min(max(d, start), end) - start).days / span * (x1 - x0)

    body = section(t, "Recent work", "Each bar runs from a repository's first commit to its latest push")
    top, row = 116, 28
    bottom = top + row * (len(repos) - 1) + 8

    # Month grid and labels.
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        x = sx(date(y, m, 1))
        body.append(f'<line x1="{x:.1f}" y1="{top - 18}" x2="{x:.1f}" y2="{bottom}" stroke="{t["rule"]}"/>')
        if date(y, m, 1) < end:
            nxt = date(y + m // 12, m % 12 + 1, 1)
            label = f"{date(y, m, 1):%b}" + (f" {y}" if m == 1 or (y, m) == (start.year, start.month) else "")
            mid = (x + sx(nxt)) / 2
            body.append(text(mid, bottom + 22, label, TEXT, 13, t["quiet"], anchor="middle"))
        y, m = y + m // 12, m % 12 + 1

    for i, repo in enumerate(repos):
        cy = top + i * row
        created, pushed = day(repo["created_at"]), day(repo["pushed_at"])
        colour = t["red"] if i == 0 else t["mark"]
        body.append(text(0, cy, repo["name"], TEXT, 14, t["ink"]))
        a, b = sx(created), sx(pushed)
        if created < start:  # started before the window: a fading tail at the left edge
            body.append(f'<rect x="{x0}" y="{cy - 9}" width="{max(b - x0, 4):.1f}" height="8" rx="3" fill="{colour}" fill-opacity=".9"/>')
            body.append(f'<rect x="{x0 - 14}" y="{cy - 9}" width="14" height="8" fill="url(#tail{0 if i == 0 else 1})"/>')
        else:
            body.append(f'<rect x="{a:.1f}" y="{cy - 9}" width="{max(b - a, 4):.1f}" height="8" rx="3" fill="{colour}"/>')
        body.append(f'<circle cx="{b:.1f}" cy="{cy - 5}" r="4.5" fill="{colour}" stroke="{t["page"]}" stroke-width="2"/>')
        body.append(text(860, cy, f"{pushed.day} {pushed:%b}", TEXT, 13, t["quiet"], anchor="end", tabular=True))

    gradients = "".join(
        f'<linearGradient id="tail{k}"><stop offset="0" stop-color="{c}" stop-opacity="0"/>'
        f'<stop offset="1" stop-color="{c}" stop-opacity=".9"/></linearGradient>'
        for k, c in ((0, t["red"]), (1, t["mark"]))
    )
    names = ", ".join(r["name"] for r in repos[:3])
    return svg(860, bottom + 48, f"Recently pushed repositories: {names} and more", gradients + "".join(body))


# --------------------------------------------------------------------- stack

STACK = [
    ("Agents and LLMs", "LangChain, LangGraph, RAG, vector databases, OpenAI, Gemini, Groq"),
    ("Machine learning", "PyTorch, Hugging Face Transformers, scikit-learn, XGBoost, LightGBM"),
    ("Web", "Next.js, React, TypeScript, FastAPI, Streamlit, Gradio"),
    ("Infrastructure", "Docker, GitHub Actions, Supabase, MongoDB, Firebase"),
    ("Languages", "Python, TypeScript, Java, C, C++, SQL"),
]


def stack_svg(t: dict) -> str:
    body = section(t, "What I work with")
    top, row = 112, 38
    for i, (group, tools) in enumerate(STACK):
        y = top + i * row
        body.append(text(0, y, group, DISPLAY, 15, t["ink"]))
        body.append(text(220, y, tools, TEXT, 15, t["ink"]))
        if i < len(STACK) - 1:
            body.append(f'<rect y="{y + 14}" width="860" height="1" fill="{t["rule"]}"/>')
    height = top + row * (len(STACK) - 1) + 30
    return svg(860, height, "Tools: " + "; ".join(f"{g}: {s}" for g, s in STACK), "".join(body))


def work_title_svg(t: dict) -> str:
    body = section(t, "Things I've built", "Each card links to the project")
    return svg(860, SECTION_TOP + 66, "Things I've built", "".join(body))


# --------------------------------------------------------------------- projects
# Each drawing is set in the box (x, y, w, h) at the top of a 420px card.


def art_banana(t, x, y, w, h):
    """Contours of Rosenbrock's banana function and an optimiser walking its valley."""
    xmin, xmax, ymin, ymax = -1.7, 2.0, -0.6, 3.6
    sx = lambda v: x + (v - xmin) / (xmax - xmin) * w
    sy = lambda v: y + h - (v - ymin) / (ymax - ymin) * h
    out = [f'<clipPath id="bx"><rect x="{x}" y="{y}" width="{w}" height="{h}"/></clipPath><g clip-path="url(#bx)">']
    for i, level in enumerate((0.25, 1.4, 5, 14, 36, 80, 170)):
        r, n = math.sqrt(level), 240
        xs = [1 - r + 2 * r * k / n for k in range(n + 1)]
        half = lambda v: math.sqrt(max(0.0, (level - (1 - v) ** 2) / 100))
        points = [(v, v * v + half(v)) for v in xs] + [(v, v * v - half(v)) for v in reversed(xs)]
        d = "M" + "L".join(f"{sx(px):.1f},{sy(py):.1f}" for px, py in points) + "Z"
        out.append(f'<path d="{d}" fill="none" stroke="{t["ink"] if i == 0 else t["mark"]}" stroke-width="1.1"/>')
    out.append("</g>")
    walk = [(-1.45, 2.3), (-1.0, 0.95), (-0.55, 0.22), (0.05, -0.02), (0.5, 0.2), (0.8, 0.6), (0.95, 0.88), (1, 1)]
    out.append(f'<polyline points="{" ".join(f"{sx(a):.1f},{sy(b):.1f}" for a, b in walk)}" fill="none" stroke="{t["red"]}" stroke-width="1.6"/>')
    out += [f'<circle cx="{sx(a):.1f}" cy="{sy(b):.1f}" r="2.6" fill="{t["red"]}"/>' for a, b in walk[:-1]]
    out.append(f'<circle cx="{sx(1):.1f}" cy="{sy(1):.1f}" r="5" fill="{t["red"]}" stroke="{t["page"]}" stroke-width="2"/>')
    out.append(text(sx(1) + 12, sy(1) + 18, "f(1, 1) = 0", TEXT, 13, t["ink"], halo=t["page"]))
    return "".join(out)


def art_checkup(t, x, y, w, h):
    """A repository health check: what is there, what is missing."""
    checks = [("README.md", True), ("LICENSE", False), ("description", True),
              ("CONTRIBUTING.md", False), ("topics", True), ("CI workflow", True)]
    out = []
    for i, (name, ok) in enumerate(checks):
        cx, cy = x + (i % 2) * (w / 2), y + 28 + (i // 2) * 38
        if ok:
            out.append(f'<path d="M{cx + 1} {cy - 6} l4.5 4.5 l8.5 -10" fill="none" stroke="{t["ink"]}" stroke-width="2"/>')
        else:
            out.append(f'<path d="M{cx + 2} {cy - 11} l10 10 M{cx + 12} {cy - 11} l-10 10" stroke="{t["red"]}" stroke-width="2"/>')
        out.append(text(cx + 24, cy, name, TEXT, 15, t["ink"]))
        out.append(f'<rect x="{cx}" y="{cy + 13}" width="{w / 2 - 18:.1f}" height="1" fill="{t["rule"]}"/>')
    out.append(text(x, y + h - 2, "6 checks", TEXT, 13, t["quiet"]))
    out.append(f'<rect x="{x + w - 70}" y="{y + h - 11}" width="9" height="9" rx="2" fill="{t["red"]}"/>')
    out.append(text(x + w, y + h - 2, "2 to fix", TEXT, 13, t["ink"], anchor="end"))
    return "".join(out)


def art_sarcasm(t, x, y, w, h):
    """One sentence, and how the model reads it."""
    out = [text(x - 2, y + 40, "“Oh great, another Monday.”", DISPLAY, 27, t["ink"])]
    for i, (label, p, colour) in enumerate((("sarcastic", 0.94, "red"), ("literal", 0.06, "mark"))):
        cy = y + 86 + i * 30
        out.append(text(x, cy, label, TEXT, 14, t["ink"]))
        out.append(f'<rect x="{x + 92}" y="{cy - 10}" width="{max((w - 150) * p, 4):.1f}" height="10" rx="3" fill="{t[colour]}"/>')
        out.append(text(x + w, cy, f"{p:.2f}", TEXT, 14, t["ink"], anchor="end"))
    return "".join(out)


def art_kanban(t, x, y, w, h):
    """A board in use: one card is being dragged from Doing to Done."""
    columns = (("To do", 3), ("Doing", 2), ("Done", 2))
    col_w, gap = 124, (w - 124 * 3) / 2
    out = []
    for i, (title, count) in enumerate(columns):
        cx = x + i * (col_w + gap)
        out.append(text(cx, y + 12, title, DISPLAY, 14, t["ink"]))
        out.append(text(cx + col_w, y + 12, str(count + (1 if i == 2 else 0)), TEXT, 13, t["quiet"], anchor="end"))
        out.append(f'<rect x="{cx}" y="{y + 20}" width="{col_w}" height="1.5" fill="{t["ink"]}"/>')
        for k in range(count):
            cy = y + 30 + k * 34
            out.append(f'<rect x="{cx}" y="{cy}" width="{col_w}" height="28" rx="3" fill="{t["page"]}" stroke="{t["mark"]}"/>')
            out.append(f'<rect x="{cx + 9}" y="{cy + 9}" width="{col_w * (0.62 - 0.12 * ((i + k) % 3)):.1f}" height="4" rx="2" fill="{t["mark"]}"/>')
            out.append(f'<rect x="{cx + 9}" y="{cy + 17}" width="{col_w * 0.3:.1f}" height="3" rx="1.5" fill="{t["rule"]}"/>')
    # The dragged card, lifted between the last two columns, and its drop slot.
    slot_x = x + 2 * (col_w + gap)
    out.append(f'<rect x="{slot_x}" y="{y + 98}" width="{col_w}" height="28" rx="3" fill="none" stroke="{t["red"]}" stroke-dasharray="4 3"/>')
    drag_x = slot_x - gap / 2 - col_w / 2 - 6
    out.append(
        f'<g transform="rotate(-5 {drag_x + col_w / 2:.1f} {y + 90})">'
        f'<rect x="{drag_x:.1f}" y="{y + 76}" width="{col_w}" height="28" rx="3" fill="{t["page"]}" stroke="{t["red"]}" stroke-width="1.6"/>'
        f'<rect x="{drag_x + 9:.1f}" y="{y + 85}" width="{col_w * 0.55:.1f}" height="4" rx="2" fill="{t["red"]}"/>'
        f'<rect x="{drag_x + 9:.1f}" y="{y + 93}" width="{col_w * 0.3:.1f}" height="3" rx="1.5" fill="{t["rule"]}"/></g>'
    )
    return "".join(out)


def art_prices(t, x, y, w, h):
    """A commodity price series and the model's forecast past today."""
    rng = random.Random(11)
    n, split = 64, 46
    level, values = 0.0, []
    for i in range(n):
        level += rng.gauss(0, 0.9)
        values.append(level + 6 * math.sin(i / 7))
    lo, hi = min(values) - 3, max(values) + 3
    sx = lambda i: x + i / (n - 1) * w
    sy = lambda v: y + 18 + (1 - (v - lo) / (hi - lo)) * (h - 22)
    band = [(i, values[i] + (i - split) * 0.45) for i in range(split, n)]
    band += [(i, values[i] - (i - split) * 0.45) for i in reversed(range(split, n))]
    tx = sx(split)
    return "".join([
        f'<polygon points="{" ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in band)}" fill="{t["red"]}" fill-opacity=".14"/>',
        f'<line x1="{tx:.1f}" y1="{y + 10}" x2="{tx:.1f}" y2="{y + h}" stroke="{t["mark"]}" stroke-dasharray="3 3"/>',
        f'<polyline points="{" ".join(f"{sx(i):.1f},{sy(values[i]):.1f}" for i in range(split + 1))}" fill="none" stroke="{t["ink"]}" stroke-width="1.8"/>',
        f'<polyline points="{" ".join(f"{sx(i):.1f},{sy(values[i]):.1f}" for i in range(split, n))}" fill="none" stroke="{t["red"]}" stroke-width="1.8" stroke-dasharray="5 3"/>',
        text(tx - 6, y + 10, "today", TEXT, 13, t["quiet"], anchor="end"),
        text(x + w, y + 10, "forecast", TEXT, 13, t["ink"], anchor="end"),
    ])


def art_pixels(t, x, y, w, h):
    """Image pixels; the marked ones carry a hidden bit in their least significant bit."""
    rng = random.Random(5)
    cell, step = 14, 16
    cols, rows = int((w + 2) // step), int((h + 2) // step)
    ox = x + (w - (cols * step - 2)) / 2
    out = []
    for r in range(rows):
        for c in range(cols):
            px, py = ox + c * step, y + r * step
            shade = 0.12 + 0.5 * (0.5 + 0.5 * math.sin(c / 4 + r / 3)) * rng.uniform(0.6, 1)
            out.append(f'<rect x="{px:.1f}" y="{py}" width="{cell}" height="{cell}" rx="1.5" fill="{t["mark"]}" fill-opacity="{shade:.2f}"/>')
            if rng.random() < 0.07:
                out.append(f'<circle cx="{px + cell / 2:.1f}" cy="{py + cell / 2}" r="3" fill="{t["red"]}"/>')
    return "".join(out)


PROJECTS = [
    ("banana-bench", "70+ benchmark functions for testing optimization algorithms. Published on PyPI.", art_banana),
    ("DrRepo", "Multi-agent platform that runs a health check on any GitHub repository and suggests fixes.", art_checkup),
    ("totally-not-sarcastic", "Context-aware sarcasm detection with RoBERTa, trained on Reddit and live on Hugging Face.", art_sarcasm),
    ("kanban-task-manager", "Real-time Kanban boards with authentication, built on Next.js and Supabase.", art_kanban),
    ("KrishiSight", "Forecasts Indian mandi prices with an ensemble of Random Forest, XGBoost and LightGBM.", art_prices),
    ("Steganography-Project", "Hides messages in image pixels (LSB, PVD) with AES-256 and built-in steganalysis.", art_pixels),
]


def project_svg(t: dict, name: str, about: str, art, column: int) -> str:
    """A 420px card; the 12px gutter sits on the side facing the other column."""
    width, inner = 420, 408
    x = 0 if column == 0 else width - inner
    body = [f'<g transform="translate({x} 0)">',
            f'<rect width="{inner}" height="1.5" fill="{t["ink"]}"/>', art(t, 0, 26, inner, 134)]
    body.append(text(-1, 200, name, DISPLAY, 24, t["ink"]))
    for i, line in enumerate(wrap(about, TEXT, 14, inner)[:2]):
        body.append(text(0, 226 + i * 20, line, TEXT, 14, t["quiet"]))
    body.append("</g>")
    return svg(width, 254, f"{name}: {about}", "".join(body))


# --------------------------------------------------------------------- output


def write(path: Path, content: str) -> None:
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"updated {path.relative_to(ROOT)}")


def main() -> None:
    data = load_data(sys.argv[1:])
    for name, theme in THEMES.items():
        write(ASSETS / f"header-{name}.svg", header_svg(theme))
        write(ASSETS / f"section-work-{name}.svg", work_title_svg(theme))
        for i, (repo, about, art) in enumerate(PROJECTS):
            write(ASSETS / f"project-{repo.lower()}-{name}.svg", project_svg(theme, repo, about, art, i % 2))
        write(ASSETS / f"activity-{name}.svg", activity_svg(theme, data))
        write(ASSETS / f"stack-{name}.svg", stack_svg(theme))
        write(ASSETS / f"stats-{name}.svg", stats_svg(theme, data))


if __name__ == "__main__":
    main()
