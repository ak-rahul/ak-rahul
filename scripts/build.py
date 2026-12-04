"""Draw every image in the profile README, in a light and a dark version,
each at three widths (860, -mid 540 and -narrow 360; see SIZES).

  header-*.svg          name, roles, and my contributions, a square a day, with a snake through them
  section-work-*.svg    title over the project cards
  project-<repo>-*.svg  one card per featured project, each with its own drawing
  activity-*.svg        the weeks I committed to recent repositories, over twelve months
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
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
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
# Markup and glue say little about what someone writes, so they are left out
# of the language breakdown. Notebooks count, but only the code in their code
# cells: GitHub's own figure is the whole file, saved plots and all.
IGNORED_LANGUAGES = {"HTML", "CSS", "SCSS", "Batchfile", "Procfile"}
NOTEBOOK = "Jupyter Notebook"
SHORT_NAMES = {NOTEBOOK: "Jupyter"}  # the stats image has a narrow label column

# Swiss-timetable palette: black, white, one signal red. Backgrounds stay
# transparent so the images sit directly on GitHub's own page colour; `page`
# is that colour, used only for halos behind text and for card fills.
THEMES = {
    "light": {
        "page": "#ffffff", "ink": "#0e0e0e", "quiet": "#5c5c59",
        "mark": "#8a8a87", "rule": "#d6d6d2", "red": "#e4002b", "empty": "#ededea",
    },
    "dark": {
        "page": "#0d1117", "ink": "#f0f0ee", "quiet": "#a3a3a0",
        "mark": "#6e6e6b", "rule": "#30333a", "red": "#ff4057", "empty": "#1b2028",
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


# Motion is only ever added on top: every image is complete at rest, and
# nothing is hidden waiting for an animation, so there is no blank frame on
# load and a renderer without animation (link previews, apps) loses nothing.
# Moving extras carry class "moving" and disappear for reduced-motion readers.
STILL = "@media (prefers-reduced-motion:reduce){*{animation:none!important}.moving{display:none}}"


def svg(width: int, height: int, label: str, body: str, css: str = "", shown: float = 0) -> str:
    """`shown`: the width to show the image at, if not its own (README images
    shrink to fit the column but never grow, so this lets one fill a column
    up to that wide)."""
    if css or "animat" in body:
        css += STILL
    used = sorted(set(re.findall(r'href="#([dt])(\d+)"', body)), key=lambda kv: (kv[0], int(kv[1])))
    defs = "".join(f'<path id="{key}{gid}" d="{FACES[key].outline(int(gid))}"/>' for key, gid in used)
    style = f"<style>{css}</style>" if css else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{shown or width:.0f}" '
        f'height="{(shown or width) / width * height:.0f}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">'
        f"{style}<defs>{defs}</defs>{body}</svg>\n"
    )


SECTION_TOP = 24  # air above each section's rule, so images stack with an even rhythm

# Every image comes in three widths and is shown at the README column's full
# width, so nothing depends on two images fitting side by side. The README
# picks the width nearest the column (GitHub's column is 278-846px, depending
# on the window), which keeps every image within about 0.75-1.3x its size.
WIDE, MID, NARROW = 860, 540, 360
SIZES = ((WIDE, ""), (MID, "-mid"), (NARROW, "-narrow"))


def section(t: dict, title: str, note: str = "", width: int = WIDE) -> list[str]:
    """Heavy rule, title, and an optional note on the right: the top of every section."""
    y = SECTION_TOP
    size = 26 if width < MID else 30
    out = [f'<rect y="{y}" width="{width}" height="5" fill="{t["ink"]}"/>',
           text(-2, y + 46, title, DISPLAY, size, t["ink"])]
    if note and width >= MID:
        out.append(text(width, y + 46, note, TEXT, 14, t["quiet"], anchor="end"))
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
            if name == NOTEBOOK:
                size = notebook_code(repo)
            if name not in IGNORED_LANGUAGES and size:
                languages[name] = languages.get(name, 0) + size

    keep = ("name", "html_url", "description", "language", "created_at", "pushed_at", "stargazers_count")
    since = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%dT00:00:00Z")
    return {
        "user": {"followers": user["followers"], "created_at": user["created_at"]},
        "repos": [{key: r[key] for key in keep} for r in own],
        "languages": languages,
        "commits": {r["name"]: commit_days(r["name"], since) for r in recent(own)},
        "calendar": calendar(),
    }


def notebook_code(repo: dict) -> int:
    """Bytes of code in a repository's notebooks: code cells only, without the
    outputs (plots, tables, logs) and JSON that make up most of each file."""
    branch = repo["default_branch"]
    tree = api(f"/repos/{USER}/{repo['name']}/git/trees/{urllib.parse.quote(branch)}?recursive=1")
    size = 0
    for item in tree.get("tree", []):
        if item["type"] != "blob" or not item["path"].endswith(".ipynb"):
            continue
        url = (f"https://raw.githubusercontent.com/{USER}/{repo['name']}/"
               f"{urllib.parse.quote(branch)}/{urllib.parse.quote(item['path'])}")
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                notebook = json.load(response)
        except (urllib.error.URLError, ValueError):
            continue  # unreadable or not valid JSON: count nothing rather than guess
        for cell in notebook.get("cells", []):
            if cell.get("cell_type") == "code":
                source = cell.get("source", "")
                size += len(("".join(source) if isinstance(source, list) else source).encode())
    return size


def calendar() -> dict[str, int]:
    """Contributions per day for the last year, as the profile's own calendar
    shows them: from GraphQL with a token, else from the public calendar page."""
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        return scraped_calendar()
    query = ('query($login:String!){user(login:$login){contributionsCollection{contributionCalendar'
             '{weeks{contributionDays{date contributionCount}}}}}}')
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": {"login": USER}}).encode(),
        headers={"Authorization": f"Bearer {token}", "User-Agent": "profile-readme-build"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        weeks = json.load(response)["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    return {d["date"]: d["contributionCount"] for w in weeks for d in w["contributionDays"]}


def scraped_calendar() -> dict[str, int]:
    request = urllib.request.Request(f"https://github.com/users/{USER}/contributions",
                                     headers={"User-Agent": "profile-readme-build"})
    with urllib.request.urlopen(request, timeout=30) as response:
        page = response.read().decode("utf-8")
    dates = dict(re.findall(r'data-date="(\d{4}-\d\d-\d\d)" id="([\w-]+)"', page))
    dates = {cell: day for day, cell in dates.items()}
    counts = {}
    for cell, label in re.findall(r'<tool-tip[^>]* for="([\w-]+)"[^>]*>([^<]*)</tool-tip>', page):
        if cell in dates:
            found = re.match(r"([\d,]+) contribution", label)
            counts[dates[cell]] = int(found.group(1).replace(",", "")) if found else 0
    return dict(sorted(counts.items()))


def recent(repos: list[dict]) -> list[dict]:
    """The repositories on the activity timeline: most recently pushed first."""
    shown = (r for r in repos if r["name"].lower() != USER.lower() and r["name"] not in HIDDEN)
    return sorted(shown, key=lambda r: r["pushed_at"], reverse=True)[:ACTIVITY_COUNT]


def commit_days(repo: str, since: str) -> dict[str, int]:
    """Commits per day (UTC, by author date) since `since`, leaving out bots."""
    days: dict[str, int] = {}
    for page in range(1, 11):
        try:
            batch = api(f"/repos/{USER}/{repo}/commits?since={since}&per_page=100&page={page}")
        except urllib.error.HTTPError as error:
            if error.code == 409:  # empty repository
                break
            raise
        for c in batch:
            if (c.get("author") or {}).get("type") == "Bot":
                continue
            day = c["commit"]["author"]["date"][:10]
            days[day] = days.get(day, 0) + 1
        if len(batch) < 100:
            break
    return dict(sorted(days.items()))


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

def year_of_days(data: dict) -> dict[date, int]:
    """Contributions per day: the calendar if we have it, else commits to recent repos."""
    days: dict[date, int] = {}
    if data.get("calendar"):
        source = [data["calendar"]]
    else:
        source = data.get("commits", {}).values()
    for counts in source:
        for d, n in counts.items():
            key = date.fromisoformat(d)
            days[key] = days.get(key, 0) + n
    return days


def kinetic(x, y, s, face, size, fill, delay, stagger, clip):
    """Text whose letters rise one by one out of a slot along the baseline."""
    glyphs, _ = face.shape(s)
    scale = size / face.upm
    uses = "".join(
        f'<use class="rise" style="animation-delay:{delay + k * stagger:.2f}s" href="#{face.key}{gid}" x="{gx:.0f}"/>'
        for k, (gid, gx) in enumerate(g for g in glyphs if face.outline(g[0]))
    )
    return (f'<g clip-path="url(#{clip})"><g transform="translate({x:.1f} {y:.1f}) '
            f'scale({scale:.5f} {-scale:.5f})" fill="{fill}">{uses}</g></g>')


HEADINGS = ((1, 0), (0, 1), (0, -1), (-1, 0))  # right first, so ties sweep forward


def snake_route(targets: set, weeks: int, length: int):
    """Grid points from the left edge, past every target, off the right edge.
    Left to right: on to the nearest day left, looking no more than two weeks
    past the oldest one, so none is left behind. It never turns straight
    back on itself (that would fold the body), so every turn can be rounded."""
    targets = set(targets)
    pos, heading, points, eaten = (-1, 3), (1, 0), [(-1, 3)], {}

    def go(goal):
        nonlocal pos, heading
        while pos != goal:
            gx, gy = goal[0] - pos[0], goal[1] - pos[1]
            back = (-heading[0], -heading[1])
            ways = [h for h in HEADINGS if (h[0] * gx > 0 or h[1] * gy > 0) and h != back]
            if ways:
                heading = heading if heading in ways else ways[0]
            else:  # the goal is straight behind: step aside first
                sides = ((0, 1), (0, -1)) if heading[1] == 0 else ((1, 0), (-1, 0))
                heading = next(h for h in sides if 0 <= pos[1] + h[1] <= 6)
            pos = (pos[0] + heading[0], pos[1] + heading[1])
            points.append(pos)
            if pos in targets:
                targets.discard(pos)
                eaten[pos] = len(points) - 1

    while targets:
        frontier = min(c for c, _ in targets) + 2
        go(min((q for q in targets if q[0] <= frontier),
               key=lambda q: (abs(q[0] - pos[0]) + abs(q[1] - pos[1]), q[0], q[1])))
    go((weeks + length + 1, pos[1]))
    return points, eaten


def snake_grid(t, days, x0, y0, width, weeks, begin, speed, length):
    """One square per day, shaded by contributions, and a snake that eats every
    active day in turn; then the days grow back and it comes round again.
    At rest (no animation) the grid is whole and the snake is away."""
    last = max(days) if days else date.today()  # the calendar runs to today, empty days included
    end = last + timedelta(days=(5 - last.weekday()) % 7)  # that week's Saturday
    first = end - timedelta(days=weeks * 7 - 1)
    counts = [days.get(first + timedelta(days=k), 0) for k in range(weeks * 7)]
    busy = sorted(n for n in counts if n)
    cuts = [busy[int(len(busy) * q)] for q in (0.25, 0.5, 0.75)] if busy else [1, 1, 1]
    step = width / weeks
    cell = round(step * 0.78, 1)
    cx = lambda c: x0 + c * step + step / 2
    cy = lambda r: y0 + r * step + step / 2
    square = lambda c, r, extra: (f'<rect x="{cx(c) - cell / 2:.1f}" y="{cy(r) - cell / 2:.1f}" '
                                  f'width="{cell}" height="{cell}" rx="{cell * 0.2:.1f}" {extra}/>')
    out, days_on = [], {}
    for k, n in enumerate(counts):
        c, r = divmod(k, 7)
        out.append(square(c, r, f'fill="{t["empty"]}"'))  # under every day, so an eaten one leaves an empty square
        if n:
            days_on[(c, r)] = (0.3, 0.5, 0.72, 1)[sum(n > cut for cut in cuts)]

    points, eaten = snake_route(set(days_on), weeks, length)

    # The route as a path with every corner rounded (radius half a step), and
    # how far along it each grid point sits.
    radius, corner = step / 2, step * (1 - math.pi / 4) / 2  # half what a rounded corner saves over a square one
    d, along, run_to = [f"M{cx(points[0][0]):.2f},{cy(points[0][1]):.2f}"], [0.0], 0.0
    for k in range(1, len(points)):
        (c0, r0), (c1, r1) = points[k - 1], points[k]
        h1 = (c1 - c0, r1 - r0)
        turn = k + 1 < len(points) and (points[k + 1][0] - c1, points[k + 1][1] - r1) != h1
        run_to += step
        if turn:
            h2 = (points[k + 1][0] - c1, points[k + 1][1] - r1)
            sweep = 1 if h1[0] * h2[1] - h1[1] * h2[0] > 0 else 0
            d.append(f"L{cx(c1) - h1[0] * radius:.2f},{cy(r1) - h1[1] * radius:.2f}"
                     f"A{radius:.2f},{radius:.2f} 0 0 {sweep} {cx(c1) + h2[0] * radius:.2f},{cy(r1) + h2[1] * radius:.2f}")
            run_to -= corner
            along.append(run_to)
            run_to -= corner
        else:
            along.append(run_to)
            if k + 1 == len(points):
                d.append(f"L{cx(c1):.2f},{cy(r1):.2f}")
    travel = run_to
    run = travel / speed
    regrow = lambda c: run + 0.3 + c / weeks * 1.4  # the days come back in a sweep, left to right
    cycle = round(regrow(weeks) + 1.8, 2)

    # Eaten days shrink away under the snake and grow back with a little
    # overshoot. CSS, so reduced-motion readers keep a whole grid. A day
    # starts to go as the snake's mouth touches it and is gone by the time
    # the middle of the head is over it, so it vanishes into the mouth.
    pct = lambda sec: f"{max(sec, 0) / cycle * 100:.3f}%"
    css = [".e{transform-box:fill-box;transform-origin:center}"]
    reach = cell / speed  # head centre to the day's near edge: half a head plus half a day
    for k, ((c, r), shade) in enumerate(sorted(days_on.items())):
        name = f"e{k}"
        out.append(square(c, r, f'class="e {name}" fill="{t["ink"]}" fill-opacity="{shade}"'))
        if (c, r) in eaten:
            at = along[eaten[(c, r)]] / speed
            back = regrow(c)
            css.append(
                f".{name}{{animation:{name} {cycle}s cubic-bezier(.3,0,.2,1) {begin}s infinite}}"
                f"@keyframes {name}{{0%,{pct(at - reach)}{{transform:none}}{pct(at)},{pct(back)}{{transform:scale(0)}}"
                f"{pct(back + 0.28)}{{transform:scale(1.15)}}{pct(back + 0.5)},100%{{transform:none}}}}"
            )

    # The snake: the route drawn as a dash that slides along it. Nine dashes,
    # each a little shorter, wider and stronger than the last, taper the body
    # smoothly to the tail. At rest each dash sits before the route's start.
    out.append(f'<path id="route" d="{"".join(d)}" fill="none"/>')
    timing = f'begin="{begin}s" dur="{cycle}s" repeatCount="indefinite"'
    keys = f'keyTimes="0;{run / cycle:.4f};1" {timing}'
    full, body, layers = length * step, cell * 0.66, 9
    for i in range(layers):
        f = i / (layers - 1)
        dash = full * (1 - 0.5 * f)
        out.append(
            f'<use class="moving" href="#route" fill="none" stroke="{t["red"]}" stroke-opacity="{0.45 + 0.55 * f:.2f}" '
            f'stroke-width="{body * (0.25 + 0.75 * f):.2f}" stroke-linecap="round" stroke-linejoin="round" '
            f'stroke-dasharray="{dash:.1f} {travel + full:.0f}" stroke-dashoffset="{dash:.1f}">'
            f'<animate attributeName="stroke-dashoffset" values="{dash:.1f};{dash - travel:.1f};{dash - travel:.1f}" {keys}/></use>'
        )
    # The head: an oval turned along the route, eyes forward.
    out.append(
        f'<g class="moving" opacity="0"><ellipse rx="{cell * 0.5:.2f}" ry="{cell * 0.42:.2f}" fill="{t["red"]}"/>'
        + "".join(f'<circle cx="{cell * 0.2:.2f}" cy="{side * cell * 0.2:.2f}" r="{max(cell * 0.09, 0.8):.2f}" fill="{t["page"]}"/>'
                  for side in (-1, 1))
        + f'<animate attributeName="opacity" values="1;1" {timing}/>'
        f'<animateMotion rotate="auto" calcMode="linear" keyPoints="0;1;1" {keys}><mpath href="#route"/></animateMotion></g>'
    )
    months = []
    for c in range(weeks):
        day1 = next((first + timedelta(days=c * 7 + k) for k in range(7) if (first + timedelta(days=c * 7 + k)).day == 1), None)
        if day1:
            months.append((x0 + c * step + (step - cell) / 2, day1))
    return out, months, sum(counts), "".join(css)


def header_svg(t: dict, data: dict, width: int = WIDE) -> str:
    """Name, roles, and my year as a grid of days with a snake running through it.
    On load the name rises letter by letter; then the snake starts its rounds."""
    up = lambda d, inner: f'<g class="up" style="animation-delay:{d:.2f}s">{inner}</g>'
    roles = (("AI developer, agentic systems", t["ink"]),
             ("M.Tech Data Science & AI, CUSAT", t["quiet"]),
             ("Bangalore, India", t["quiet"]))
    days = year_of_days(data)
    narrow = width < WIDE
    if narrow:  # name, then roles beneath; fewer weeks, so the squares stay a readable size
        weeks = 26 if width < MID else 39
        size = 68 if width < MID else 84
        name_y = 24 + size
        body = [f'<rect width="{width}" height="6" fill="{t["ink"]}"/>',
                f'<clipPath id="slot"><rect x="0" y="16" width="{width}" height="{size + 12}"/></clipPath>',
                kinetic(-size / 23, name_y, "AK Rahul", DISPLAY, size, t["ink"], 0.1, 0.05, "slot")]
        for i, (line, colour) in enumerate(roles):
            body.append(up(0.35 + i * 0.08, text(0, name_y + 34 + i * 21, line, TEXT, 15, colour)))
        rule = name_y + 92
        grid_top = rule + 48
        caption = f"My last {'six' if weeks == 26 else 'nine'} months, one square per day"
    else:
        weeks, grid_top = 53, 206
        body = [f'<rect width="{width}" height="8" fill="{t["ink"]}"/>',
                f'<clipPath id="slot"><rect x="0" y="20" width="{width}" height="106"/></clipPath>',
                kinetic(-5, 122, "AK Rahul", DISPLAY, 96, t["ink"], 0.1, 0.05, "slot")]
        for i, (line, colour) in enumerate(roles):
            body.append(up(0.35 + i * 0.08, text(width, 80 + i * 21, line, TEXT, 15, colour, anchor="end")))
        rule, caption = 152, "My last twelve months on GitHub, one square per day"
    body.append(f'<rect class="wipe" y="{rule}" width="{width}" height="1.5" fill="{t["ink"]}"/>')

    # About nine squares a second on a wide screen, a little slower on a phone.
    grid, months, total, grid_css = snake_grid(t, days, 0, grid_top, width, weeks, begin=1.4,
                                               speed=width / weeks / (0.13 if narrow else 0.11),
                                               length=5 if narrow else 7)
    body.append(up(0.6, text(0, rule + 34, caption, TEXT, 14, t["quiet"])))
    body.append(up(0.7, text(width, rule + 34, f"{total:,} contributions", TEXT, 14, t["ink"], anchor="end", tabular=True)))
    body += grid
    base = grid_top + 7 * width / weeks + 22
    shown = -99.0
    for x, day1 in months:
        label = f"{day1:%b}" + (f" {day1.year}" if day1.month == 1 and not narrow else "")
        if x - shown > 44 and x + TEXT.width(label, 13) <= width:
            body.append(up(0.7, text(x, base, label, TEXT, 13, t["quiet"])))
            shown = x

    ease = "cubic-bezier(.2,.8,.2,1)"
    css = (
        f".rise{{animation:rise .9s {ease} backwards}}@keyframes rise{{from{{transform:translateY(-1150px)}}}}"
        f".up{{animation:up .8s {ease} backwards}}@keyframes up{{from{{opacity:0;transform:translateY(8px)}}}}"
        f".wipe{{transform-box:fill-box;transform-origin:0 0;animation:wipe 1s {ease} .3s backwards}}"
        "@keyframes wipe{from{transform:scaleX(0)}}"
    ) + grid_css
    span = {26: "six", 39: "nine"}.get(weeks, "twelve")
    label = (f"AK Rahul, AI developer building multi-agent systems; M.Tech student at CUSAT; Bangalore. "
             f"Below, my contributions over the last {span} months, one square per day: {total} in all.")
    return svg(width, round(base + 14), label, "".join(body), css)


# --------------------------------------------------------------------- stats


def percent(share: float) -> str:
    return "<1%" if share < 0.005 else f"{share * 100:.0f}%"


def stats_svg(t: dict, data: dict, width: int = WIDE) -> str:
    repos, user = data["repos"], data["user"]
    joined = datetime.strptime(user["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    figures = [
        (str(len(repos)), "public repos"),
        (str(sum(r["stargazers_count"] for r in repos)), "stars"),
        (str(user["followers"]), "followers"),
        (f"{(datetime.now(timezone.utc) - joined).days // 365}+", "years on GitHub"),
    ]
    narrow = width < WIDE
    per_row = 2 if width < MID else 4  # narrow: the figures in a row, languages below
    body = section(t, "On GitHub", width=width)
    for i, (value, label) in enumerate(figures):
        if narrow:
            x, y, size = (i % per_row) * width / per_row, 146 + (i // per_row) * 92, 52
        else:
            x, y, size = (i % 2) * 190, 160 + (i // 2) * 108, 64
        body.append(text(x - 2, y, value, DISPLAY, size, t["ink"], tabular=True))
        body.append(text(x, y + 26, label, TEXT, 14, t["quiet"]))

    total = sum(data["languages"].values()) or 1
    ranked = sorted(((SHORT_NAMES.get(name, name), size) for name, size in data["languages"].items()),
                    key=lambda kv: kv[1], reverse=True)
    rows = ranked[:5]
    if ranked[5:]:
        rows.append(("Other", sum(size for _, size in ranked[5:])))

    x0, top = (0, 224 + (len(figures) // per_row - 1) * 92) if narrow else (452, 116)
    heading = f"Mostly {rows[0][0]}, then {rows[1][0]}" if len(rows) > 1 else f"Mostly {rows[0][0]}"
    body.append(text(x0, top, heading, DISPLAY, 18 if narrow else 20, t["ink"]))
    body.append(text(x0, top + 24, "Share of code across my repositories, by bytes", TEXT, 13, t["quiet"]))
    bar_x = x0 + (100 if narrow else 112)
    bar_w = width - 52 - bar_x
    largest = rows[0][1]
    for i, (name, size) in enumerate(rows):
        y = top + 60 + i * 30
        body.append(text(x0, y, name, TEXT, 14, t["ink"]))
        w = max(bar_w * size / largest, 4)
        body.append(f'<rect x="{bar_x}" y="{y - 10}" width="{w:.1f}" height="10" rx="3" fill="{t["red"] if i == 0 else t["mark"]}"/>')
        body.append(text(width, y, percent(size / total), TEXT, 14, t["ink"], anchor="end", tabular=True))

    last = top + 60 + (len(rows) - 1) * 30
    height = (last if narrow else max(last, 294)) + 24
    return svg(width, height, f"{len(repos)} public repositories; {heading}", "".join(body))


# --------------------------------------------------------------------- activity


def activity_svg(t: dict, data: dict, width: int = WIDE) -> str:
    """For each recent repository, the weeks I committed to it, and the latest commit."""
    def day(stamp: str) -> date:
        return datetime.strptime(stamp[:10], "%Y-%m-%d").date()

    repos = recent(data["repos"])
    commits = data.get("commits", {})

    # The axis covers whole months, so the image only changes with the data
    # or at a month boundary, never just because a day passed.
    latest = day(repos[0]["pushed_at"]) if repos else date.today()
    end = date(latest.year + latest.month // 12, latest.month % 12 + 1, 1)
    start = date(end.year - 1, end.month, 1)
    narrow = width < WIDE
    x0, x1 = (0, width) if narrow else (220, 790)
    unit = (x1 - x0) / (end - start).days
    sx = lambda d: x0 + (d - start).days * unit

    body = section(t, "Recent work", "Weeks with commits, and the latest one", width)
    # Narrow: each repository's name sits on its own line, above its track.
    top, row, lift = (130, 52, 18) if narrow else (118, 30, 0)
    bottom = top + row * (len(repos) - 1) + 8

    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        x = sx(date(y, m, 1))
        body.append(f'<line x1="{x:.1f}" y1="{top - 20 - lift}" x2="{x:.1f}" y2="{bottom}" stroke="{t["rule"]}"/>')
        if date(y, m, 1) < end and (width >= MID or m % 2 == 1):
            nxt = date(y + m // 12, m % 12 + 1, 1)
            label = f"{date(y, m, 1):%b}" + (f" {y}" if m == 1 and not narrow else "")
            body.append(text((x + sx(nxt)) / 2, bottom + 22, label, TEXT, 13, t["quiet"], anchor="middle"))
        y, m = y + m // 12, m % 12 + 1

    total = 0
    for i, repo in enumerate(repos):
        cy = top + i * row
        name_y = cy - lift - 4 if narrow else cy
        body.append(text(0, name_y, repo["name"], TEXT, 14, t["ink"], halo=t["page"] if narrow else None))
        active = sorted(day(d) for d in commits.get(repo["name"], {}) if start <= day(d) < end)
        total += len(active)
        # Weeks with commits; neighbouring weeks join into one run.
        weeks = sorted({(d - start).days // 7 for d in active})
        runs = []
        for w in weeks:
            if runs and w == runs[-1][1] + 1:
                runs[-1][1] = w
            else:
                runs.append([w, w])
        for a, b in runs:
            xa = sx(start + timedelta(days=a * 7)) + 1
            xb = min(sx(start + timedelta(days=b * 7 + 7)) - 1, x1)
            body.append(f'<rect x="{xa:.1f}" y="{cy - 10}" width="{xb - xa:.1f}" height="10" rx="3" fill="{t["mark"]}"/>')
        if active:
            colour = t["red"] if i == 0 else t["ink"]
            body.append(f'<circle cx="{sx(active[-1]) + unit / 2:.1f}" cy="{cy - 5}" r="4.5" fill="{colour}" stroke="{t["page"]}" stroke-width="2"/>')
            body.append(text(width, name_y, f"{active[-1].day} {active[-1]:%b}", TEXT, 13, t["quiet"], anchor="end", tabular=True, halo=t["page"] if narrow else None))
    names = ", ".join(r["name"] for r in repos[:3])
    label = f"Weeks with commits over the last twelve months for {names} and more; {total} days with commits in all."
    return svg(width, bottom + 48, label, "".join(body))


# --------------------------------------------------------------------- stack

STACK = [
    ("Agents and LLMs", "LangChain, LangGraph, RAG, vector databases, OpenAI, Gemini, Groq"),
    ("Machine learning", "PyTorch, Hugging Face Transformers, scikit-learn, XGBoost, LightGBM"),
    ("Web", "Next.js, React, TypeScript, FastAPI, Streamlit, Gradio"),
    ("Infrastructure", "Docker, GitHub Actions, Supabase, MongoDB, Firebase"),
    ("Languages", "Python, TypeScript, Java, C, C++, SQL"),
]


def stack_svg(t: dict, width: int = WIDE) -> str:
    body = section(t, "What I work with", width=width)
    if width < WIDE:  # the group, then its tools wrapped beneath
        y = 104
        for i, (group, tools) in enumerate(STACK):
            body.append(text(0, y, group, DISPLAY, 15, t["ink"]))
            lines = wrap(tools, TEXT, 15, width)
            for j, line in enumerate(lines):
                body.append(text(0, y + 24 + j * 21, line, TEXT, 15, t["ink"]))
            y += 24 + (len(lines) - 1) * 21
            if i < len(STACK) - 1:
                body.append(f'<rect y="{y + 14}" width="{width}" height="1" fill="{t["rule"]}"/>')
                y += 44
        height = y + 30
    else:
        top, row = 112, 38
        for i, (group, tools) in enumerate(STACK):
            y = top + i * row
            body.append(text(0, y, group, DISPLAY, 15, t["ink"]))
            body.append(text(220, y, tools, TEXT, 15, t["ink"]))
            if i < len(STACK) - 1:
                body.append(f'<rect y="{y + 14}" width="{width}" height="1" fill="{t["rule"]}"/>')
        height = top + row * (len(STACK) - 1) + 30
    return svg(width, height, "Tools: " + "; ".join(f"{g}: {s}" for g, s in STACK), "".join(body))


def work_title_svg(t: dict, width: int = WIDE) -> str:
    body = section(t, "Things I've built", "Each card links to the project", width)
    return svg(width, SECTION_TOP + 66, "Things I've built", "".join(body))


# --------------------------------------------------------------------- projects
# Each drawing is set in the box (x, y, w, h) the card gives it.


# Every card plays its short scene at the same moment, soon after the page
# loads, and again every CYCLE seconds; in between, the whole page rests.
# Together, so a visitor sees them move without waiting for a card's turn;
# all at once, then still, so the page never turns into a slot machine.
# At rest every card is complete.
CYCLE, LEAD = 6.5, 0.8  # LEAD: seconds after load before the first scene
ACT = 2.8 / CYCLE  # share of the cycle a scene lasts


def turn_css(name, turn, frames, ease="cubic-bezier(.45,0,.2,1)"):
    """A CSS animation that plays `frames` in the cards' shared scene."""
    return (f".{name}{{animation:{name} {CYCLE}s {ease} {LEAD}s infinite}}"
            f"@keyframes {name}{{{frames}}}")


def art_banana(t, x, y, w, h, turn):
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
    points = " ".join(f"{sx(a):.1f},{sy(b):.1f}" for a, b in walk)
    out.append(f'<polyline points="{points}" fill="none" stroke="{t["red"]}" stroke-width="1.6"/>')
    out += [f'<circle cx="{sx(a):.1f}" cy="{sy(b):.1f}" r="2.6" fill="{t["red"]}"/>' for a, b in walk[:-1]]
    out.append(f'<circle cx="{sx(1):.1f}" cy="{sy(1):.1f}" r="5" fill="{t["red"]}" stroke="{t["page"]}" stroke-width="2"/>')
    out.append(text(sx(1) + 12, sy(1) + 18, "f(1, 1) = 0", TEXT, 13, t["ink"], halo=t["page"]))
    # Scene: the optimiser walks the valley again, and the minimum rings.
    a = ACT * 0.8
    out.append(
        f'<circle class="moving" r="5" fill="{t["page"]}" stroke="{t["red"]}" stroke-width="2" opacity="0">'
        f'<animateMotion path="M{points.replace(" ", " L")}" dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite" '
        f'keyPoints="0;1;1" keyTimes="0;{a:.3f};1" calcMode="spline" keySplines=".45 0 .2 1;0 0 1 1"/>'
        f'<animate attributeName="opacity" values="0;1;1;0;0" keyTimes="0;.01;{a:.3f};{a + .01:.3f};1" '
        f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/></circle>'
        f'<circle class="moving" cx="{sx(1):.1f}" cy="{sy(1):.1f}" r="5" fill="none" stroke="{t["red"]}" stroke-width="1.5" opacity="0">'
        f'<animate attributeName="r" values="5;5;16;16" keyTimes="0;{a:.3f};{ACT:.3f};1" dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/>'
        f'<animate attributeName="opacity" values="0;1;0;0" keyTimes="0;{a:.3f};{ACT:.3f};1" dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/></circle>'
    )
    return "".join(out)


PIPELINE = [1, 2, 1, 5, 1, 1]  # repository, scanners, lead, analysts, critic, report


def art_agents(t, x, y, w, h, turn):
    """DrRepo's agents. Scene: one audit runs through them, stage by stage."""
    cols, mid = len(PIPELINE), y + h / 2 - 8
    nodes = []
    for c, count in enumerate(PIPELINE):
        cx = x + 24 + c * (w - 48) / (cols - 1)
        nodes.append([(cx, mid + (r - (count - 1) / 2) * 21) for r in range(count)])
    edges = [(c, f"M{a[0]:.1f} {a[1]:.1f}C{(a[0] + b[0]) / 2:.1f} {a[1]:.1f} {(a[0] + b[0]) / 2:.1f} {b[1]:.1f} {b[0]:.1f} {b[1]:.1f}")
             for c in range(cols - 1) for a in nodes[c] for b in nodes[c + 1]]
    out = [f'<path d="{d}" fill="none" stroke="{t["rule"]}" stroke-width="1.2"/>' for _, d in edges]
    stage = ACT / (cols - 1)
    timing = f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"'
    for c, column in enumerate(nodes):
        for cx, cy in column:
            fill, ring = {2: (t["red"], t["red"]), 5: (t["ink"], t["ink"])}.get(c, (t["page"], t["ink"]))
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{fill}" stroke="{ring}" stroke-width="1.5"/>')
            if c:  # each node fills red as work reaches it
                hit = c * stage
                out.append(
                    f'<circle class="moving" cx="{cx:.1f}" cy="{cy:.1f}" r="6" fill="{t["red"]}" opacity="0">'
                    f'<animate attributeName="opacity" values="0;0;1;0;0" keyTimes="0;{hit - .01:.3f};{hit + .004:.3f};{hit + .07:.3f};1" '
                    f'calcMode="spline" keySplines="0 0 1 1;.2 .8 .3 1;.4 0 .2 1;0 0 1 1" {timing}/></circle>'
                )
    for c, label in enumerate(("repo", "scanners", "lead", "analysts", "critic", "report")):
        out.append(text(nodes[c][0][0], y + h - 2, label, TEXT, 12.5, t["ink"] if c == 2 else t["quiet"], anchor="middle"))
    pulses = []
    for c, d in edges:
        a, b = c * stage, (c + 0.9) * stage
        pulses.append(
            f'<circle r="2.8" fill="{t["red"]}" opacity="0">'
            f'<animateMotion path="{d}" {timing} calcMode="spline" keyPoints="0;0;1;1" keyTimes="0;{a:.3f};{b:.3f};1" '
            f'keySplines="0 0 1 1;.45 0 .55 1;0 0 1 1"/>'
            f'<animate attributeName="opacity" {timing} values="0;0;1;1;0;0" '
            f'keyTimes="0;{a:.3f};{a + 0.006:.3f};{b - 0.006:.3f};{b:.3f};1"/></circle>'
        )
    out.append(f'<g class="moving">{"".join(pulses)}</g>')
    return "".join(out)


def art_sarcasm(t, x, y, w, h, turn):
    """One sentence, and how the model reads it. Scene: it reads it again."""
    quote = "“Oh great, another Monday.”"
    out = [text(x - 2, y + 40, quote, DISPLAY, min(27.0, 27 * w / DISPLAY.width(quote, 27)), t["ink"])]
    full = w - 150
    for i, (label, p, colour) in enumerate((("sarcastic", 0.94, "red"), ("literal", 0.06, "mark"))):
        cy = y + 86 + i * 30
        width = max(full * p, 4)
        out.append(text(x, cy, label, TEXT, 14, t["ink"]))
        # Scene: both scores fall back to even, then the model makes up its mind.
        out.append(
            f'<rect x="{x + 92}" y="{cy - 10}" width="{width:.1f}" height="10" rx="3" fill="{t[colour]}">'
            f'<animate attributeName="width" values="{width:.1f};{full / 2:.1f};{width:.1f};{width:.1f}" '
            f'keyTimes="0;{ACT * .3:.3f};{ACT:.3f};1" calcMode="spline" keySplines=".45 0 .2 1;.45 0 .2 1;0 0 1 1" '
            f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/></rect>'
        )
        out.append(text(x + w, cy, f"{p:.2f}", TEXT, 14, t["ink"], anchor="end"))
    return "".join(out)


def art_kanban(t, x, y, w, h, turn):
    """A board in use. Scene: a card moves from Doing to Done."""
    columns = (("To do", 3), ("Doing", 1), ("Done", 3))
    col_w = min(124, (w - 16) / 3)
    gap = (w - col_w * 3) / 2
    out = []
    for i, (title, count) in enumerate(columns):
        cx = x + i * (col_w + gap)
        out.append(text(cx, y + 12, title, DISPLAY, 14, t["ink"]))
        out.append(text(cx + col_w, y + 12, str(count), TEXT, 13, t["quiet"], anchor="end"))
        out.append(f'<rect x="{cx}" y="{y + 20}" width="{col_w}" height="1.5" fill="{t["ink"]}"/>')
        for k in range(count - (1 if i == 2 else 0)):
            cy = y + 30 + k * 34
            out.append(f'<rect x="{cx}" y="{cy}" width="{col_w}" height="28" rx="3" fill="{t["page"]}" stroke="{t["mark"]}"/>')
            out.append(f'<rect x="{cx + 9}" y="{cy + 9}" width="{col_w * (0.62 - 0.12 * ((i + k) % 3)):.1f}" height="4" rx="2" fill="{t["mark"]}"/>')
            out.append(f'<rect x="{cx + 9}" y="{cy + 17}" width="{col_w * 0.3:.1f}" height="3" rx="1.5" fill="{t["rule"]}"/>')
    # The card that just moved rests in Done; the scene replays the move from
    # its old place in Doing.
    cx, cy = x + 2 * (col_w + gap), y + 30 + 2 * 34
    dx, dy = col_w + gap, 34
    out.append(
        f'<g class="move"><rect x="{cx}" y="{cy}" width="{col_w}" height="28" rx="3" fill="{t["page"]}" stroke="{t["red"]}" stroke-width="1.5"/>'
        f'<rect x="{cx + 9}" y="{cy + 9}" width="{col_w * 0.55:.1f}" height="4" rx="2" fill="{t["red"]}"/>'
        f'<rect x="{cx + 9}" y="{cy + 17}" width="{col_w * 0.3:.1f}" height="3" rx="1.5" fill="{t["rule"]}"/></g>'
    )
    a = ACT * 100
    out.append("<style>.move{transform-box:fill-box;transform-origin:center}" + turn_css(
        "move", turn,
        # fade from Done, appear in Doing, lift, glide over, set down, settle
        f"0%,{a:.1f}%,100%{{transform:none;opacity:1}}"
        f"{a * .1:.1f}%{{transform:scale(.96);opacity:0}}"
        f"{a * .13:.1f}%{{transform:translate(-{dx:.0f}px,-{dy}px) scale(.96);opacity:0}}"
        f"{a * .25:.1f}%{{transform:translate(-{dx:.0f}px,-{dy}px);opacity:1}}"
        f"{a * .36:.1f}%{{transform:translate(-{dx - 4:.0f}px,-{dy + 5}px) rotate(-3deg) scale(1.03)}}"
        f"{a * .76:.1f}%{{transform:translate(0,-5px) rotate(1.5deg) scale(1.03)}}"
        f"{a * .88:.1f}%{{transform:translate(0,1px) scale(.995)}}",
    ) + "</style>")
    return "".join(out)


def art_prices(t, x, y, w, h, turn):
    """A commodity price series and the model's forecast past today. Scene: it forecasts again."""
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
    reach = x + w + 4 - tx
    # Scene: the forecast draws back to today, then out again, behind a clip
    # whose width moves, so the dashed line is never stretched.
    timing = f'begin="{LEAD}s" dur="{CYCLE}s" repeatCount="indefinite"'
    return "".join([
        f'<clipPath id="ahead"><rect x="{tx:.1f}" y="{y}" width="{reach:.1f}" height="{h}">'
        f'<animate attributeName="width" values="{reach:.1f};0;0;{reach:.1f};{reach:.1f}" '
        f'keyTimes="0;{ACT * .3:.3f};{ACT * .38:.3f};{ACT:.3f};1" calcMode="spline" '
        f'keySplines=".55 0 .85 .4;0 0 1 1;.2 .6 .3 1;0 0 1 1" {timing}/></rect></clipPath>',
        f'<g clip-path="url(#ahead)"><polygon points="{" ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in band)}" fill="{t["red"]}" fill-opacity=".14"/>',
        f'<polyline points="{" ".join(f"{sx(i):.1f},{sy(values[i]):.1f}" for i in range(split, n))}" fill="none" stroke="{t["red"]}" stroke-width="1.8" stroke-dasharray="5 3"/></g>',
        f'<line x1="{tx:.1f}" y1="{y + 10}" x2="{tx:.1f}" y2="{y + h}" stroke="{t["mark"]}" stroke-dasharray="3 3"/>',
        f'<polyline points="{" ".join(f"{sx(i):.1f},{sy(values[i]):.1f}" for i in range(split + 1))}" fill="none" stroke="{t["ink"]}" stroke-width="1.8"/>',
        text(tx - 6, y + 10, "today", TEXT, 13, t["quiet"], anchor="end"),
        text(x + w, y + 10, "forecast", TEXT, 13, t["ink"], anchor="end"),
    ])


def art_pixels(t, x, y, w, h, turn):
    """Image pixels; the marked ones carry a hidden bit. Scene: a steganalysis pass finds them."""
    rng = random.Random(5)
    cell, step = 14, 16
    cols, rows = int((w + 2) // step), int((h + 2) // step)
    ox = x + (w - (cols * step - 2)) / 2
    span = cols * step - 2
    out, bits = [], []
    for r in range(rows):
        for c in range(cols):
            px, py = ox + c * step, y + r * step
            shade = 0.12 + 0.5 * (0.5 + 0.5 * math.sin(c / 4 + r / 3)) * rng.uniform(0.6, 1)
            out.append(f'<rect x="{px:.1f}" y="{py}" width="{cell}" height="{cell}" rx="1.5" fill="{t["mark"]}" fill-opacity="{shade:.2f}"/>')
            if rng.random() < 0.07:
                bits.append((px, py))
    sweep = CYCLE * ACT * 0.8
    for px, py in bits:  # each bit flares as the scan line crosses it
        delay = LEAD + (px - ox) / span * sweep
        out.append(f'<rect x="{px - 1:.1f}" y="{py - 1}" width="{cell + 2}" height="{cell + 2}" rx="2" fill="none" stroke="{t["red"]}" stroke-width="1.5" '
                   f'class="moving" opacity="0"><animate attributeName="opacity" values="0;1;0;0" keyTimes="0;.012;.09;1" '
                   f'calcMode="spline" keySplines=".2 .8 .3 1;.4 0 .2 1;0 0 1 1" '
                   f'dur="{CYCLE}s" begin="{delay:.2f}s" repeatCount="indefinite"/></rect>')
        out.append(f'<circle cx="{px + cell / 2:.1f}" cy="{py + cell / 2}" r="3" fill="{t["red"]}"/>')
    out.append(
        f'<rect class="moving" x="{ox - 1:.1f}" y="{y - 4}" width="2" height="{rows * step + 6}" fill="{t["red"]}" opacity="0">'
        f'<animate attributeName="x" values="{ox - 1:.1f};{ox + span:.1f};{ox + span:.1f}" keyTimes="0;{ACT * .8:.3f};1" '
        f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/>'
        f'<animate attributeName="opacity" values="0;1;1;0;0" keyTimes="0;.012;{ACT * .8 - .012:.3f};{ACT * .8:.3f};1" '
        f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"/></rect>'
    )
    return "".join(out)


PROJECTS = [
    ("banana-bench", "70+ benchmark functions for testing optimization algorithms. Published on PyPI.", art_banana),
    ("DrRepo", "Multi-agent platform that runs a health check on any GitHub repository and suggests fixes.", art_agents),
    ("totally-not-sarcastic", "Context-aware sarcasm detection with RoBERTa, trained on Reddit and live on Hugging Face.", art_sarcasm),
    ("kanban-task-manager", "Real-time Kanban boards with authentication, built on Next.js and Supabase.", art_kanban),
    ("KrishiSight", "Forecasts Indian mandi prices with an ensemble of Random Forest, XGBoost and LightGBM.", art_prices),
    ("Steganography-Project", "Hides messages in image pixels (LSB, PVD) with AES-256 and built-in steganalysis.", art_pixels),
]


# Card sizes. Cards sit two to a row wherever the README column has room,
# sized so a pair always fits it; on narrow columns one to a row, filling it.
# (suffix, width, column width it is shown at when one to a row)
CARD_SIZES = (("", 414, 0), ("-394", 394, 0), ("-368", 368, 0), ("-340", 340, 0), ("-310", 310, 0),
              ("-284", 284, 0), ("-480", 480, 577), ("-narrow", NARROW, 449))


def project_svg(t: dict, index: int, name: str, about: str, art, repo: dict | None,
                width: int = 414, shown: int = 0) -> str:
    """A card: number, facts, drawing, name, description. In a pair (no
    `shown`) the card keeps an 8px gutter on the side facing the other one;
    every card of a size is the same height, so a row lines up."""
    pair = not shown
    inner = width - 8 if pair else width
    x = 8 if pair and index % 2 == 0 else 0
    small = inner < 340
    art_h = 112 if small else 134
    name_y = art_h + 82
    size, lead = ((13, 19) if small else (14, 20)) if pair else (15, 21)
    fit = lambda n: min(20 if small else 24, (20 if small else 24) * inner / DISPLAY.width(n, 24 if not small else 20))
    lines_of = lambda about: wrap(about, TEXT, size, inner)[:3]
    most = max(len(lines_of(a)) for _, a, _ in PROJECTS)
    body = [f'<g transform="translate({x} 0)">', f'<rect width="{inner}" height="1.5" fill="{t["ink"]}"/>',
            text(0, 22, f"{index:02d}", DISPLAY, 13, t["ink"], tabular=True)]
    if repo:
        facts = [repo["language"]] if repo.get("language") else []
        stars = repo.get("stargazers_count", 0)
        if stars:
            facts.append(f"{stars} star" + ("" if stars == 1 else "s"))
        if facts:
            body.append(text(inner, 22, " · ".join(facts), TEXT, 12.5, t["quiet"], anchor="end"))
    body.append(art(t, 0, 42, inner, art_h, index - 1))
    body.append(text(-1, name_y, name, DISPLAY, fit(name), t["ink"]))
    lines = lines_of(about)
    for i, line in enumerate(lines):
        body.append(text(0, name_y + 26 + i * lead, line, TEXT, size, t["quiet"]))
    body.append("</g>")
    height = name_y + 26 + ((most if pair else len(lines)) - 1) * lead + 32
    return svg(width, height, f"{name}: {about}", "".join(body), shown=shown)


# --------------------------------------------------------------------- output


def write(path: Path, content: str) -> None:
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"updated {path.relative_to(ROOT)}")


def main() -> None:
    data = load_data(sys.argv[1:])
    by_name = {r["name"].lower(): r for r in data["repos"]}
    for name, theme in THEMES.items():
        for width, size in SIZES:
            write(ASSETS / f"header{size}-{name}.svg", header_svg(theme, data, width))
            write(ASSETS / f"section-work{size}-{name}.svg", work_title_svg(theme, width))
        for i, (repo, about, art) in enumerate(PROJECTS):
            for size, width, shown in CARD_SIZES:
                card = project_svg(theme, i + 1, repo, about, art, by_name.get(repo.lower()), width, shown)
                write(ASSETS / f"project-{repo.lower()}{size}-{name}.svg", card)
        for width, size in SIZES:
            write(ASSETS / f"activity{size}-{name}.svg", activity_svg(theme, data, width))
            write(ASSETS / f"stack{size}-{name}.svg", stack_svg(theme, width))
            write(ASSETS / f"stats{size}-{name}.svg", stats_svg(theme, data, width))


if __name__ == "__main__":
    main()
