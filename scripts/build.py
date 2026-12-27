"""Draw every image in the profile README, in a light and a dark version,
each at three widths (860, -mid 540 and -narrow 360; see SIZES and CARD_SIZES).

  header-*.svg          name, roles, and my contributions, a square a day, with a snake through them
  section-work-*.svg    title over the project cards
  section-links-*.svg   title over the link tiles
  link-<name>-*.svg     one tile per link: portfolio, LinkedIn, Hugging Face, Kaggle, email
  project-<repo>-*.svg  one card per project, each with its own drawing: two
                        across the full width, the rest in pairs
  streaks-*.svg         active days by month, longest and current streak (while they
                        are the same one, one ring and my week day by day), and
                        commits, merged pull requests and repositories year by year
  stack-*.svg           the tools I work with
  stats-*.svg           releases, active repositories, languages as 100 squares

Text is set in Archivo (assets/fonts, SIL OFL) and drawn as glyph outlines,
shaped with HarfBuzz. GitHub serves README images with a CSP that blocks web
fonts, so outlines are the only way the type looks the same everywhere.

Data comes from the GitHub API, and the release count from PyPI. Set GITHUB_TOKEN to avoid the 60
requests/hour unauthenticated limit (the workflow does). PROFILE_TOKEN, a
personal access token with read access to my repositories, takes its place
when set: then commits, merged pull requests and the contribution calendar
include private work too (repositories are always counted public ones only,
everywhere); if GitHub refuses it
(expired, revoked) the build warns and goes on with public data. For local
work, `--data FILE` reads the API data from FILE, or fetches and saves it there.
Images only change when the data does, so daily runs make no noise commits.

Built to run unattended. Requests are retried through network errors, server
errors and rate limits. Each part of the data (account, languages, yearly
counts, calendar) is checked for sense, and one that fails or looks wrong is
taken from the last good build, kept in assets/data.json, with a warning on
the run's page. Every image is made and checked (well-formed, no NaN, every
one the README uses) before any is written; if anything is wrong the build
stops and yesterday's images stay up.

Needs: uv (https://docs.astral.sh/uv), then: uv run scripts/build.py
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from xml.etree import ElementTree

import uharfbuzz as hb
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

USER = "ak-rahul"
ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
FONTS = ASSETS / "fonts"
PACKAGE = "banana-bench"  # mine on PyPI
CACHE = ASSETS / "data.json"  # the last good build's data, for when GitHub has a bad day

# Markup and glue say little about what someone writes, so they are left out
# of the language breakdown. Notebooks count, but only the code in their code
# cells: GitHub's own figure is the whole file, saved plots and all.
IGNORED_LANGUAGES = {"HTML", "CSS", "SCSS", "Batchfile", "Procfile"}
NOTEBOOK = "Jupyter Notebook"
SHORT_NAMES = {NOTEBOOK: "Jupyter"}  # the stats image has a narrow label column

# Colours from Sanzo Wada's A Dictionary of Color Combinations (1933),
# combination No. 155: Jasper Red, Benzol Green and Deep Indigo. Jasper Red is
# the one signal colour (the snake, the current streak, the top language),
# Benzol Green the second, and Deep Indigo the ink of the light theme; the
# greys lean towards it. Both accents read on GitHub's light and dark pages
# (3:1 or more) and stay apart under colour blindness. Backgrounds stay
# transparent so the images sit directly on GitHub's own page colour; `page`
# is that colour, used only for halos behind text and for card fills.
THEMES = {
    "light": {
        "page": "#ffffff", "ink": "#051230", "quiet": "#525a6c", "mark": "#8a90a0",
        "rule": "#d6d9e1", "red": "#eb5324", "teal": "#00978d", "empty": "#eceef3",
    },
    "dark": {
        "page": "#0d1117", "ink": "#eef0f6", "quiet": "#a2a7b4", "mark": "#6b7182",
        "rule": "#2e3442", "red": "#eb5324", "teal": "#0fa397", "empty": "#1a1f2b",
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


def fitted(s: str, face: Face, size: float, room: float) -> float:
    """`size`, or smaller if `s` would not fit in `room` at it: figures and
    names come from data, and data can outgrow a layout."""
    return min(size, size * room / max(face.width(s, size), 0.01))


def clipped(s: str, face: Face, size: float, room: float) -> str:
    """`s`, cut short with an ellipsis if it would not fit in `room`."""
    if face.width(s, size) <= room:
        return s
    while len(s) > 1 and face.width(s + "…", size) > room:
        s = s[:-1].rstrip()
    return s + "…"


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


SECTION_TOP = 12  # air above each section's rule, so images stack with an even rhythm

# Every image comes in three widths and is shown at the README column's full
# width, so nothing depends on two images fitting side by side. The README
# picks the width nearest the column (GitHub's column is 278-846px, depending
# on the window), which keeps every image within about 0.75-1.3x its size.
#
# Viewers who set GitHub to dark by hand get one image at every width. GitHub's
# script swaps the whole media rule of every dark <source> for one that always
# matches, so the first one wins; and GitHub strips `sizes` and all but the
# first image of a srcset, so that one cannot offer a choice. In the README it
# is the full-width image, under a rule that never matches otherwise
# (min-width: 9999px): right on a computer, but small text on a phone. The
# cards in pairs read well on both (see CARD_SIZES).
WIDE, MID, NARROW = 860, 540, 360
SIZES = ((WIDE, ""), (MID, "-mid"), (NARROW, "-narrow"))


def heavy_rule(t: dict, y: float, width: float, height: float) -> str:
    """The heavy rule over a section: a short lead in the signal red, then ink."""
    lead, gap = (40 if width < MID else 56), 3
    return (f'<rect y="{y}" width="{lead}" height="{height}" fill="{t["red"]}"/>'
            f'<rect x="{lead + gap}" y="{y}" width="{width - lead - gap}" height="{height}" fill="{t["ink"]}"/>')


def section(t: dict, title: str, note: str = "", width: int = WIDE) -> list[str]:
    """Heavy rule, title, and an optional note on the right: the top of every section."""
    y = SECTION_TOP
    size = 26 if width < MID else 30
    out = [heavy_rule(t, y, width, 5),
           text(-2, y + 46, title, DISPLAY, size, t["ink"])]
    if note and width >= MID:
        out.append(text(width, y + 46, note, TEXT, 14, t["quiet"], anchor="end"))
    return out


# --------------------------------------------------------------------- data


# Tokens, best first. A personal token GitHub refuses (expired or revoked) is
# dropped for the rest of the run, so the build goes on with the workflow's
# own token, public data only, rather than failing every day from then on.
REFUSED: set[str] = set()


def token() -> str | None:
    """My personal token if there is one (it reaches private repositories),
    else the workflow's own, which sees public data only."""
    for name in ("PROFILE_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(name)
        if value and value not in REFUSED:
            return value
    return None


def private() -> bool:
    value = os.environ.get("PROFILE_TOKEN")
    return bool(value) and value not in REFUSED


WARNINGS: list[str] = []


def warn(message: str) -> None:
    WARNINGS.append(message)
    print(f"warning: {message}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS"):  # shown on the run's summary page too
        print(f"::warning::{message}")


def get(url: str, body: dict | None = None, api: bool = True, read=json.load):
    """Fetch a URL (POST `body` as JSON if given). Network errors, timeouts,
    server errors and rate limits are waited out: five tries in all."""
    for attempt in range(5):
        key = token() if api else None
        headers = {"User-Agent": "profile-readme-build"}
        if api:
            headers["Accept"] = "application/vnd.github+json"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=30) as response:
                return read(response)
        except urllib.error.HTTPError as error:
            if error.code == 401 and key and key == os.environ.get("PROFILE_TOKEN"):
                warn("GitHub refused PROFILE_TOKEN (expired or revoked?): going on with public data only")
                REFUSED.add(key)
                continue
            reason = error.read().decode("utf-8", "replace").lower()
            limited = error.code == 429 or (error.code == 403 and (
                "rate limit" in reason or error.headers.get("X-RateLimit-Remaining") == "0"))
            if attempt == 4 or not (limited or error.code >= 500):
                raise
            reset = error.headers.get("X-RateLimit-Reset")
            wait = (int(error.headers.get("Retry-After") or 0)
                    or (int(reset) - time.time() + 1 if limited and reset else 0) or 5 * 2 ** attempt)
            if wait > 90:  # the hourly allowance, not the per-minute one: no use waiting
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 4:
                raise
            wait = 5 * 2 ** attempt
        wait = min(max(wait, 1), 90)
        print(f"  waiting {wait:.0f}s to retry {url.split('?')[0]}", file=sys.stderr)
        time.sleep(wait)


def api(path: str):
    return get(f"https://api.github.com{path}")


def pages(path: str) -> list:
    found, page = [], 1
    while True:
        batch = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        found += batch
        if len(batch) < 100:
            return found
        page += 1


def fetch(last: dict) -> dict:
    """Everything the images need from GitHub, in parts. A part that fails,
    or comes back implausible, is taken from the last good build instead
    (assets/data.json), with a warning: a bad day at GitHub shows yesterday's
    figures, not broken ones. With nothing to fall back on the build stops,
    and the images stay as they were."""
    data: dict = {}

    def part(keys: tuple, produce, plausible) -> None:
        try:
            value = produce()
            if plausible(value):
                data.update(value)
                return
            problem = "an implausible result"
        except Exception as error:  # any failure: the fallback is the same
            problem = f"{type(error).__name__}: {error}"
        if all(key in last for key in keys):
            warn(f"{', '.join(keys)}: {problem}; keeping the last good build's")
            data.update({key: last[key] for key in keys})
        else:
            raise SystemExit(f"{', '.join(keys)}: {problem}, and no earlier data to fall back on")

    public: list = []

    def account() -> dict:
        user = api(f"/users/{USER}")
        repos = pages(f"/users/{USER}/repos?type=owner")  # public ones only, whatever the token
        public[:] = repos
        keep = ("name", "html_url", "description", "language", "created_at", "pushed_at", "stargazers_count")
        return {
            # every public repository, forks and archived ones too: the number GitHub shows
            "user": {"followers": user["followers"], "created_at": user["created_at"],
                     "public_repos": user["public_repos"]},
            "repos": [{key: r[key] for key in keep} for r in repos if not r["fork"] and not r["archived"]],
            "_own": [r for r in repos if not r["fork"] and not r["archived"]],
        }

    part(("user", "repos"), account, lambda v: v["repos"] and v["user"]["created_at"])
    own = data.pop("_own", None)

    def languages() -> dict:
        if own is None:
            raise RuntimeError("no repository list")
        found: dict[str, int] = {}
        for repo in own:
            for name, size in api(f"/repos/{USER}/{repo['name']}/languages").items():
                if name == NOTEBOOK:
                    size = notebook_code(repo)
                if name not in IGNORED_LANGUAGES and size:
                    found[name] = found.get(name, 0) + size
        return {"languages": dict(sorted(found.items()))}

    part(("languages",), languages, lambda v: sum(v["languages"].values()) > 0)

    def counts() -> dict:
        if not public:
            raise RuntimeError("no repository list")
        return {"history": history(int(data["user"]["created_at"][:4]), public),
                "private": private()}

    def believable(value: dict) -> bool:
        """Totals can fall (a repository deleted or made private), but not
        by half overnight: that is search having a bad day, or a token that
        reaches less than it did."""
        before = last.get("history") or {}
        if last.get("private") != value["private"]:
            return True
        return all(sum(value["history"][k].values()) >= sum(before.get(k, {}).values()) / 2
                   for k in value["history"])

    part(("history", "private"), counts, believable)

    def releases() -> dict:
        found = get(f"https://pypi.org/pypi/{PACKAGE}/json", api=False)["releases"]
        return {"pypi_releases": sum(bool(files) for files in found.values())}

    part(("pypi_releases",), releases, lambda v: v["pypi_releases"] >= max(last.get("pypi_releases", 0) / 2, 1))

    def contributions() -> dict:
        try:
            found = calendar()
        except Exception as error:
            if not token():
                raise
            warn(f"contribution calendar from GraphQL: {type(error).__name__}: {error}; reading the public page")
            found = scraped_calendar()
        return {"calendar": found}

    def recent(value: dict) -> bool:
        days = sorted(value["calendar"])
        if len(days) < 360:
            return False
        end = date.fromisoformat(days[-1])
        quiet = not sum(value["calendar"].values()) and sum((last.get("calendar") or {}).values())
        return abs((date.today() - end).days) <= 2 and not quiet

    part(("calendar",), contributions, recent)

    def longest() -> dict:
        joined = date.fromisoformat(data["user"]["created_at"][:10])
        days = every_day(joined)
        days.update(data["calendar"])
        missing = (date.today() - joined).days + 1 - len(days)
        if missing > 7:
            raise RuntimeError(f"{missing} days missing since {joined}")
        n, start, end = streaks({date.fromisoformat(d): v for d, v in days.items()})["best"]
        return {"best_streak": {"days": n, "from": start and start.isoformat(),
                                "to": end and end.isoformat(), "since": joined.isoformat()}}

    def kept(value: dict) -> bool:
        """A record can only grow, short of a repository deleted: half of
        the last one is a page that came back half empty."""
        return value["best_streak"]["days"] >= (last.get("best_streak") or {}).get("days", 0) / 2

    try:
        part(("best_streak",), longest, kept)
    except SystemExit as error:  # nothing to fall back on: not worth stopping the build for
        warn(f"{error}; the longest streak shown is the last year's")
    return data


def history(joined: int, repos: list[dict]) -> dict:
    """Commits, merged pull requests and new repositories for each calendar
    year since I joined. Commits are those search finds on default branches,
    in repositories the token can read; pull requests are mine, merged anywhere."""
    def count(kind: str, q: str) -> int:
        for _ in range(3):  # search sometimes gives up part way, and says so
            found = api(f"/search/{kind}?q=author:{USER}+{q}&per_page=1")
            if not found.get("incomplete_results"):
                return found["total_count"]
            time.sleep(5)
        raise RuntimeError(f"search for {kind} kept returning incomplete results")

    years = range(joined, date.today().year + 1)
    span = lambda y: f"{y}-01-01..{y}-12-31"
    return {
        "commits": {str(y): count("commits", f"author-date:{span(y)}") for y in years},
        "merged_prs": {str(y): count("issues", f"type:pr+is:merged+merged:{span(y)}") for y in years},
        "repositories": {str(y): sum(r["created_at"][:4] == str(y) for r in repos) for y in years},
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
            notebook = get(url, api=False)
        except (urllib.error.URLError, ValueError):
            continue  # unreadable or not valid JSON: count nothing rather than guess
        for cell in notebook.get("cells", []) if isinstance(notebook, dict) else []:
            if cell.get("cell_type") == "code":
                source = cell.get("source", "")
                size += len(("".join(source) if isinstance(source, list) else source).encode())
    return size


def calendar() -> dict[str, int]:
    """Contributions per day for the last year, as the profile's own calendar
    shows them: from GraphQL with a token, else from the public calendar page."""
    if not token():
        return scraped_calendar()
    query = ('query($login:String!){user(login:$login){contributionsCollection{contributionCalendar'
             '{weeks{contributionDays{date contributionCount}}}}}}')
    answer = get("https://api.github.com/graphql", {"query": query, "variables": {"login": USER}})
    if answer.get("errors") or not (answer.get("data") or {}).get("user"):
        raise RuntimeError(str(answer.get("errors") or "no user in the answer")[:200])
    weeks = answer["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    return {d["date"]: d["contributionCount"] for w in weeks for d in w["contributionDays"]}


def every_day(joined: date) -> dict[str, int]:
    """Contributions per day since I joined GitHub, a calendar year at a time
    (the most GraphQL gives at once): for the longest streak ever, which can
    lie further back than the last year's calendar."""
    today = date.today()
    years = range(joined.year, today.year + 1)
    found: dict[str, int] = {}
    if token():
        try:
            fields = " ".join(
                f'y{y}:contributionsCollection(from:"{y}-01-01T00:00:00Z",to:"{min(date(y, 12, 31), today)}T23:59:59Z")'
                "{contributionCalendar{weeks{contributionDays{date contributionCount}}}}" for y in years)
            answer = get("https://api.github.com/graphql",
                         {"query": f'query($login:String!){{user(login:$login){{{fields}}}}}', "variables": {"login": USER}})
            if answer.get("errors") or not (answer.get("data") or {}).get("user"):
                raise RuntimeError(str(answer.get("errors") or "no user in the answer")[:200])
            for year in answer["data"]["user"].values():
                found.update({d["date"]: d["contributionCount"]
                              for w in year["contributionCalendar"]["weeks"] for d in w["contributionDays"]})
        except Exception as error:
            warn(f"all-time calendar from GraphQL: {type(error).__name__}: {error}; reading the public pages")
            found = {}
    if not found:
        for y in years:
            found.update(scraped_calendar(f"?from={y}-01-01&to={min(date(y, 12, 31), today)}"))
    return {d: n for d, n in found.items() if joined.isoformat() <= d <= today.isoformat()}


def scraped_calendar(span: str = "") -> dict[str, int]:
    page = get(f"https://github.com/users/{USER}/contributions{span}", api=False,
               read=lambda response: response.read().decode("utf-8"))
    dates = dict(re.findall(r'data-date="(\d{4}-\d\d-\d\d)" id="([\w-]+)"', page))
    dates = {cell: day for day, cell in dates.items()}
    counts = {}
    for cell, label in re.findall(r'<tool-tip[^>]* for="([\w-]+)"[^>]*>([^<]*)</tool-tip>', page):
        if cell in dates:
            found = re.match(r"([\d,]+) contribution", label)
            counts[dates[cell]] = int(found.group(1).replace(",", "")) if found else 0
    return dict(sorted(counts.items()))


def load_data(argv: list[str]) -> dict:
    last = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    if "--data" in argv:
        path = Path(argv[argv.index("--data") + 1])
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        data = fetch(last)
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        return data
    return fetch(last)


# --------------------------------------------------------------------- header

def year_of_days(data: dict) -> dict[date, int]:
    """Contributions per day, from the profile's contribution calendar."""
    return {date.fromisoformat(d): n for d, n in data.get("calendar", {}).items()}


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

    points, _ = snake_route(set(days_on), weeks, length)

    # One clock for everything, as in Platane's snk, the snake this replaces:
    # every moving part is a CSS animation with the same duration and delay,
    # so they start together and stay together however often the page reloads
    # the image (GitHub does, each time the window crosses a size).
    #
    # And few moving parts. The browser redraws the whole image on every frame
    # that anything in it moves, and each animated element adds to that, so
    # an animation per day and per body bead (170 of them) made scrolling
    # stutter on slower machines. Now there are five: the head (moving, and
    # turning), the body (one group of strokes), the trail that hides eaten
    # days and the sweep that brings them back.
    #
    # The route is one path through the middle of the squares: straight, with
    # a quarter circle of half a step at each turn. Head and body travel it
    # at one steady speed. `d` is distance along it; `s` is distance along
    # the same route with square corners, which is what the trail follows,
    # so that it covers each square whole.
    half, quarter = step / 2, math.pi / 4 * step
    centre = lambda p: (cx(p[0]), cy(p[1]))
    heading = lambda k: (points[k][0] - points[k - 1][0], points[k][1] - points[k - 1][1])
    angle = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): -90}
    (sx, sy), facing = centre(points[0]), angle[heading(1)]
    nodes = [("M", sx, sy, 0)]  # (command, x, y, arc sweep): the route, kept so it can be reversed
    move, turn, sync = [(0.0, sx, sy)], [(0.0, facing)], [(0.0, 0.0)]  # (d, x, y), (d, degrees), (d, s)
    d = s = 0.0
    for k in range(1, len(points) - 1):
        h1, h2 = heading(k), heading(k + 1)
        if h1 == h2:
            continue
        (px, py) = centre(points[k])
        d += (k - 0.5) * step - s  # the straight run up to the turn
        s = (k - 0.5) * step
        ax, ay = px - h1[0] * half, py - h1[1] * half
        if (round(ax, 1), round(ay, 1)) != (round(nodes[-1][1], 1), round(nodes[-1][2], 1)):
            nodes.append(("L", ax, ay, 0))  # none between two turns in a row
        move.append((d, ax, ay))
        turn.append((d, facing))
        sync.append((d, s))
        ox, oy = px + (h2[0] - h1[0]) * half, py + (h2[1] - h1[1]) * half  # the turn's centre
        for q in range(1, 5):
            a = q * math.pi / 8
            move.append((d + quarter * q / 4, ox + half * (-h2[0] * math.cos(a) + h1[0] * math.sin(a)),
                         oy + half * (-h2[1] * math.cos(a) + h1[1] * math.sin(a))))
        bx, by = px + h2[0] * half, py + h2[1] * half
        nodes.append(("A", bx, by, int(h1[0] * h2[1] - h1[1] * h2[0] > 0)))
        d, s = d + quarter, (k + 0.5) * step
        facing += (angle[h2] - angle[h1] + 180) % 360 - 180  # the short way round
        turn.append((d, facing))
        sync.append((d, s))
    ex, ey = centre(points[-1])
    d += (len(points) - 1) * step - s
    s = (len(points) - 1) * step
    nodes.append(("L", ex, ey, 0))
    move.append((d, ex, ey))
    turn.append((d, facing))
    sync.append((d, s))
    length_d, length_s = d, s
    arc = f"A{half:.2f} {half:.2f} 0 0 "
    # The same route drawn head end first, for the body (see below): each
    # piece goes back to the node before it, and each turn bends the other way.
    backward = f"M{ex:.1f} {ey:.1f}" + "".join(
        (f"{arc}{1 - nodes[k][3]} " if nodes[k][0] == "A" else "L") + f"{nodes[k - 1][1]:.1f} {nodes[k - 1][2]:.1f}"
        for k in range(len(nodes) - 1, 0, -1))

    run = length_d / speed
    sweep = run + 0.3  # then the eaten days come back, in a sweep left to right
    cycle = round(sweep + 1.4 + 1.8, 2)
    pct = lambda sec: f"{min(max(sec, 0) / cycle * 100, 100):.2f}%"  # a hundredth is a few ms
    at = lambda dist: pct(dist / speed)
    clock = f"{cycle}s linear {begin}s infinite backwards"
    keyframes = lambda name, frames: f"@keyframes {name}{{{''.join(f'{when}{{{rule}}}' for when, rule in frames)}}}"
    css = [f".{name}{{animation:{name} {clock}}}" for name in ("hm", "hr", "tr", "wp", "bd")]
    css.append(keyframes("hm", [(at(dist), f"transform:translate({x - sx:.1f}px,{y - sy:.1f}px)") for dist, x, y in move]
                         + [("100%", f"transform:translate({ex - sx:.1f}px,{ey - sy:.1f}px)")]))
    css.append(keyframes("hr", [(at(dist), f"transform:rotate({deg}deg)") for dist, deg in turn]
                         + [("100%", f"transform:rotate({facing}deg)")]))

    # Eaten days: a mask over the days, with the trail drawn into it in black
    # just ahead of the head, so a day goes as the mouth reaches it. After
    # the run a white band with a soft leading edge sweeps over and the days
    # come back. Without animation the trail is all gap and hides nothing.
    lead = cell * 0.45
    dash = length_s + 2 * step
    css.append(keyframes("tr", [(at(dist), f"stroke-dashoffset:{dash - sq - lead:.1f}px") for dist, sq in sync]
                         + [("100%", f"stroke-dashoffset:{dash - length_s - lead:.1f}px")]))
    soft, band = 3 * step, width + 5 * step
    css.append(keyframes("wp", [("0%", "transform:none"), (pct(sweep), "transform:none"),
                                (pct(sweep + 1.4), f"transform:translateX({band:.1f}px)"),
                                ("100%", f"transform:translateX({band:.1f}px)")]))
    square_route = "M" + "L".join(f"{cx(c):.1f} {cy(r):.1f}" for c, r in points)
    top, tall = y0 - step, 9 * step
    out.append(
        f'<linearGradient id="sweep" x1="0" x2="1"><stop offset="{1 - soft / band:.3f}" stop-color="#fff"/>'
        f'<stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>'
        f'<mask id="eaten" maskUnits="userSpaceOnUse" x="{x0 - step:.1f}" y="{top:.1f}" width="{width + 2 * step:.1f}" height="{tall:.1f}">'
        f'<rect x="{x0 - step:.1f}" y="{top:.1f}" width="{width + 2 * step:.1f}" height="{tall:.1f}" fill="#fff"/>'
        f'<path class="tr" d="{square_route}" fill="none" stroke="#000" stroke-width="{cell + 2:.1f}" '
        f'stroke-dasharray="{dash:.1f} {dash:.1f}" stroke-dashoffset="{dash:.1f}"/>'
        f'<rect class="wp" x="{x0 - band:.1f}" y="{top:.1f}" width="{band:.1f}" height="{tall:.1f}" fill="url(#sweep)"/>'
        f'</mask>'
    )
    out.append('<g mask="url(#eaten)">' + "".join(square(c, r, f'fill="{t["ink"]}" fill-opacity="{shade}"')
                                                  for (c, r), shade in sorted(days_on.items())) + "</g>")

    # The body: strokes along the route, each a dash ending under the head,
    # shorter and wider towards it, so it tapers to the tail. Many thin steps
    # rather than a few big ones, so its edge reads as one smooth line.
    #
    # They are drawn on the route reversed, head end first, so every dash
    # starts (in its own pattern) where the head is: then one dash offset
    # places them all, and it is animated once, on their group, which they
    # inherit it from. The route is written once and each stroke is a <use>
    # of it, which inherits its width and dashes too. Offset -length_d puts the dashes past the route's
    # start (the snake not yet in); offset 0 puts them past its end.
    body, full, rings = cell * 0.66, length * step, 8
    gap = length_d + 2 * full
    css.append(keyframes("bd", [("0%", f"stroke-dashoffset:{-length_d:.1f}px"),
                                (pct(run), "stroke-dashoffset:0px"), ("100%", "stroke-dashoffset:0px")]))
    snake = [f'<g class="bd" fill="none" stroke="{t["red"]}" stroke-linecap="round" stroke-linejoin="round" '
             f'stroke-dashoffset="{-length_d:.1f}"><defs><path id="spine" d="{backward}" pathLength="{length_d:.1f}"/></defs>']
    for i in range(rings):
        share = 1 - 0.8 * i / (rings - 1)  # the whole length down to a fifth
        thick = 1 - 0.6875 * (share - 0.2)  # 0.45 at the tail, 1 by the head
        snake.append(f'<use href="#spine" stroke-width="{body * thick:.2f}" '
                     f'stroke-dasharray="{full * share:.1f} {gap:.1f}"/>')
    snake.append("</g>")
    snake.append(
        f'<g fill="{t["red"]}" transform="translate({sx:.1f} {sy:.1f})"><g class="hm"><g class="hr">'
        f'<ellipse rx="{cell * 0.5:.2f}" ry="{cell * 0.42:.2f}"/>'
        + "".join(f'<circle cx="{cell * 0.2:.2f}" cy="{side * cell * 0.2:.2f}" r="{max(cell * 0.09, 0.8):.2f}" fill="{t["page"]}"/>'
                  for side in (-1, 1))
        + "</g></g></g>"
    )
    out.append(f'<g class="moving">{"".join(snake)}</g>')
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
    roles = (("Student Trainee, Bosch (BGSW)", t["ink"]),
             ("M.Tech Data Science & AI, CUSAT", t["quiet"]),
             ("Bengaluru, India", t["quiet"]))
    days = year_of_days(data)
    narrow = width < WIDE
    if narrow:  # name, then roles beneath; fewer weeks, so the squares stay a readable size
        weeks = 26 if width < MID else 39
        size = 68 if width < MID else 84
        name_y = 24 + size
        body = [heavy_rule(t, 0, width, 6),
                f'<clipPath id="slot"><rect x="0" y="16" width="{width}" height="{size + 12}"/></clipPath>',
                kinetic(-size / 23, name_y, "AK Rahul", DISPLAY, size, t["ink"], 0.1, 0.05, "slot")]
        for i, (line, colour) in enumerate(roles):
            body.append(up(0.35 + i * 0.08, text(0, name_y + 34 + i * 21, line, TEXT, 15, colour)))
        rule = name_y + 92
        grid_top = rule + 48
        caption = f"My last {'six' if weeks == 26 else 'nine'} months, one square per day"
    else:
        weeks, grid_top = 53, 206
        body = [heavy_rule(t, 0, width, 8),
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
    label = (f"AK Rahul, Student Trainee at Bosch Global Software Technologies (BGSW); M.Tech student at CUSAT; Bengaluru. "
             f"Below, my contributions over the last {span} months, one square per day: {total} in all.")
    return svg(width, round(base + 6), label, "".join(body), css)


# --------------------------------------------------------------------- stats


def percent(share: float) -> str:
    return "<1%" if share < 0.005 else f"{share * 100:.0f}%"


def stats_svg(t: dict, data: dict, width: int = WIDE) -> str:
    now = datetime.now(timezone.utc)
    moment = lambda stamp: datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    figures = [  # what the profile page around this does not already say
        (f'{data["pypi_releases"]:,}', "releases on PyPI"),
        (f'{sum(now - moment(r["pushed_at"]) <= timedelta(days=90) for r in data["repos"]):,}', "repos active in 90 days"),
        (f'{max(data["calendar"].values()):,}', "contributions, best day"),
        (f'{(now - moment(data["user"]["created_at"])).days // 365}+', "years on GitHub"),
    ]
    narrow = width < WIDE
    per_row = 2  # narrow: the figures in a row, languages below
    body = section(t, "On GitHub", width=width)
    for i, (value, label) in enumerate(figures):
        if narrow:
            x, y, size, room = (i % per_row) * width / per_row, 128 + (i // per_row) * 88, 52, width / per_row - 14
        else:
            x, y, size, room = (i % 2) * 206, 146 + (i // 2) * 104, 64, 206 - 16 if i % 2 == 0 else 240
        body.append(text(x - 2, y, value, DISPLAY, fitted(value, DISPLAY, size, room), t["ink"], tabular=True))
        body.append(text(x, y + 26, label, TEXT, 14, t["quiet"]))

    total = sum(data["languages"].values()) or 1
    ranked = sorted(((SHORT_NAMES.get(name, name), size) for name, size in data["languages"].items()),
                    key=lambda kv: kv[1], reverse=True)
    rows = ranked[:5]
    if ranked[5:]:
        rows.append(("Other", sum(size for _, size in ranked[5:])))

    x0, top = (0, 206 + (len(figures) // per_row - 1) * 88) if narrow else (452, 104)
    heading = f"Mostly {rows[0][0]}, then {rows[1][0]}" if len(rows) > 1 else f"Mostly {rows[0][0]}"
    body.append(text(x0, top, heading, DISPLAY, fitted(heading, DISPLAY, 18 if narrow else 20, width - x0), t["ink"]))
    sub = wrap("Share of code across my repositories, a square per percent", TEXT, 14, width - x0)
    for k, line in enumerate(sub):
        body.append(text(x0, top + 24 + k * 18, line, TEXT, 14, t["quiet"]))
    # A hundred squares, one per percent, like the days in the header: filled
    # down each column, then across, so each language is one band. The top
    # language is red, the second green, the rest shades of ink that fade
    # with rank. A key beneath names each, so no one has to tell shades apart.
    shades = [(t["red"], 1), (t["teal"], 1)] + [(t["ink"], o) for o in (0.6, 0.4, 0.25, 0.13)]
    columns_of, per_column = 25, 4
    gap = 3 if width < MID else 4
    step = (width - x0 + gap) / columns_of
    cell = step - gap
    grid_y = top + 44 + (len(sub) - 1) * 18
    whole = [size * 100 / total for _, size in rows]
    squares = [int(w) for w in whole]
    for i in sorted(range(len(rows)), key=lambda i: whole[i] - squares[i], reverse=True)[:100 - sum(squares)]:
        squares[i] += 1  # largest remainders take the squares left over
    k = 0
    for i, n in enumerate(squares):
        colour, opacity = shades[i]
        for _ in range(n):
            c, r = divmod(k, per_column)
            k += 1
            body.append(f'<rect class="sg" style="animation-delay:{0.2 + c * 0.03:.2f}s" x="{x0 + c * step:.1f}" '
                        f'y="{grid_y + r * step:.1f}" width="{cell:.1f}" height="{cell:.1f}" rx="{cell * 0.2:.1f}" '
                        f'fill="{colour}" fill-opacity="{opacity}"/>')
    bar_y, bar_h = grid_y, per_column * step - gap
    columns = 3 if width - x0 >= 500 else 2
    col = (width - x0) / columns
    per_col = math.ceil(len(rows) / columns)
    for i, (name, size) in enumerate(rows):
        colour, opacity = shades[i]
        kx, ky = x0 + (i // per_col) * col, bar_y + bar_h + 34 + (i % per_col) * 28
        body.append(f'<rect x="{kx:.1f}" y="{ky - 10}" width="10" height="10" rx="2" fill="{colour}" fill-opacity="{opacity}"/>')
        right = kx + col - (0 if i // per_col == columns - 1 else 20)
        share = percent(size / total)
        room = right - kx - 18 - TEXT.width(share, 14) - 8
        body.append(text(kx + 18, ky, clipped(name, TEXT, 14, room), TEXT, 14, t["ink"]))
        body.append(text(right, ky, share, TEXT, 14, t["ink"], anchor="end", tabular=True))

    last = bar_y + bar_h + 34 + (per_col - 1) * 28
    height = (last if narrow else max(last, 276)) + 16
    shares = ", ".join(f"{name} {percent(size / total)}" for name, size in rows)
    return svg(width, round(height), f"{'; '.join(f'{v} {l}' for v, l in figures)}. {heading}: {shares}", "".join(body), APPEAR)


# --------------------------------------------------------------------- streaks


def streaks(days: dict[date, int]) -> dict:
    """Totals and streaks over the calendar, which, like GitHub's, runs from
    the Sunday before a year ago to today (so a few days over a year), and
    its total is the one the profile shows. A streak still counts as current
    when today has nothing yet: the build runs early in the day."""
    if not days:
        return {"total": 0, "active": 0, "span": 0, "best": (0, None, None), "now": (0, None), "last": None}
    first, last = min(days), max(days)
    best, run, start = (0, None, None), 0, None
    d = first
    while d <= last:
        if days.get(d, 0):
            run, start = run + 1, start if run else d
            if run >= best[0]:  # on a tie, the more recent streak
                best = (run, start, d)
        else:
            run = 0
        d += timedelta(days=1)
    end = last if days.get(last, 0) else last - timedelta(days=1)
    now = 0
    while days.get(end - timedelta(days=now), 0):
        now += 1
    active = [d for d, n in days.items() if n]
    return {"total": sum(days.values()), "active": len(active), "span": (last - first).days + 1,
            "best": best, "now": (now, end - timedelta(days=now - 1) if now else None),
            "last": max(active) if active else None}


def record(data: dict, s: dict) -> tuple:
    """The longest streak since I joined: from the all-time count, unless the
    last year's calendar holds one as long (it is newer, and it is today's
    data while the all-time count may be the last good build's)."""
    ever = data.get("best_streak") or {}
    if ever.get("days", 0) > s["best"][0]:
        return ever["days"], date.fromisoformat(ever["from"]), date.fromisoformat(ever["to"])
    return s["best"]


def day_month(d: date, year: bool = False) -> str:
    return f"{d.day} {d:%b}" + (f" {d.year}" if year else "")


def date_range(a: date, b: date) -> str:
    if a == b:
        return day_month(a, True)
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}\u2013{b.day} {b:%b} {b.year}"
    return f"{day_month(a, a.year != b.year)} \u2013 {day_month(b, True)}"


def polar(cx, cy, r, a):
    """The point at radius r and angle a (radians, clockwise from twelve o'clock)."""
    return cx + r * math.sin(a), cy - r * math.cos(a)


def arc(cx, cy, r, a0, a1):
    (x0, y0), (x1, y1) = polar(cx, cy, r, a0), polar(cx, cy, r, a1)
    return f"M{x0:.2f} {y0:.2f}A{r} {r} 0 {int(a1 - a0 > math.pi)} 1 {x1:.2f} {y1:.2f}"


def sector(cx, cy, ri, ro, a0, a1):
    """A slice of a ring: between radii ri and ro, and angles a0 and a1."""
    (x0, y0), (x1, y1) = polar(cx, cy, ri, a0), polar(cx, cy, ro, a0)
    (x2, y2), (x3, y3) = polar(cx, cy, ro, a1), polar(cx, cy, ri, a1)
    big = int(a1 - a0 > math.pi)
    return (f"M{x0:.2f} {y0:.2f}L{x1:.2f} {y1:.2f}A{ro:.2f} {ro:.2f} 0 {big} 1 {x2:.2f} {y2:.2f}"
            f"L{x3:.2f} {y3:.2f}A{ri:.2f} {ri:.2f} 0 {big} 0 {x0:.2f} {y0:.2f}Z")


def appear(delay: float) -> str:
    """Class and delay for a part that fades in on load (complete at rest)."""
    return f'class="sg" style="animation-delay:{delay:.2f}s"'


APPEAR = (".sg{animation:sg .5s ease-out backwards}@keyframes sg{from{opacity:0}}"
          ".gb{animation:gb .7s cubic-bezier(.3,.7,.2,1) backwards;transform-box:fill-box;transform-origin:bottom}"
          "@keyframes gb{from{transform:scaleY(0)}}")


def centre_figure(t, cx, cy, room, value, unit):
    """A figure, with its unit beneath, sized to fit a circle `room` across."""
    size = min(room * 0.36, room * 0.78 / max(DISPLAY.width(value, 1), 0.01))
    if unit:
        return (text(cx, cy + size * 0.18, value, DISPLAY, size, t["ink"], anchor="middle", tabular=True)
                + text(cx, cy + size * 0.18 + 17, unit, TEXT, 13, t["quiet"], anchor="middle"))
    return text(cx, cy + size * 0.36, value, DISPLAY, size, t["ink"], anchor="middle", tabular=True)


def month_dial(t, cx, cy, r, sw, months, delay):
    """The last twelve months as bars radiating round a dial, oldest at twelve
    o'clock and running clockwise, each as long as that month's figure. This
    month is red. Returns the drawing and the free radius inside."""
    ri, ro = r - sw / 2 - 9, r + sw / 2
    most = max(n for _, n in months) or 1
    gap = 2.5 / ri
    out = []
    for k, (_, n) in enumerate(months):
        a0, a1 = k * math.tau / 12 + gap / 2, (k + 1) * math.tau / 12 - gap / 2
        out.append(f'<path d="{sector(cx, cy, ri, ro, a0, a1)}" fill="{t["empty"]}"/>')
        if n:
            reach = ri + (ro - ri) * max(n / most, 0.12)
            colour = t["red"] if k == len(months) - 1 else t["mark"]
            out.append(f'<path {appear(delay + k * 0.06)} d="{sector(cx, cy, ri, reach, a0, a1)}" fill="{colour}"/>')
    return "".join(out), ri


def day_ring(t, cx, cy, r, sw, total, filled, colour, delay):
    """A ring cut into one arc per day of `total`, the first `filled` of them
    in colour, appearing one after another. Past 60 days the arcs would be
    slivers, so it is one unbroken arc instead, filled in proportion."""
    track = f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="none" stroke="{t["rule"]}" stroke-width="{sw}"/>'
    if total <= 1 or total > 60:
        share = filled / total if total else 0
        if share >= 1:
            return f'<circle {appear(delay)} cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="none" stroke="{colour}" stroke-width="{sw}"/>'
        if share <= 0:
            return track
        return track + (f'<path {appear(delay)} d="{arc(cx, cy, r, 0, share * math.tau)}" fill="none" '
                        f'stroke="{colour}" stroke-width="{sw}" stroke-linecap="round"/>')
    gap = min(5 / r, math.tau / total * 0.35)
    out = []
    for k in range(total):
        a0, a1 = k * math.tau / total + gap / 2, (k + 1) * math.tau / total - gap / 2
        on = k < filled
        out.append(f'<path {appear(delay + k * min(0.08, 1.2 / total)) if on else ""} d="{arc(cx, cy, r, a0, a1)}" '
                   f'fill="none" stroke="{colour if on else t["rule"]}" stroke-width="{sw}"/>')
    return "".join(out)


def week_bars(t, cx, cy, size, totals, delay):
    """A column for each day of the week, Monday first, the tallest in red."""
    gap, foot = size * 0.045, 18
    w, most = (size - 6 * gap) / 7, max(totals) or 1
    left, base = cx - size / 2, cy + size / 2 - foot
    out = []
    for k, n in enumerate(totals):
        x, h, top = left + k * (w + gap), max((size - foot) * n / most, 2), n == most
        out.append(f'<rect class="gb" style="animation-delay:{delay + k * 0.06:.2f}s" x="{x:.1f}" y="{base - h:.1f}" '
                   f'width="{w:.1f}" height="{h:.1f}" rx="{min(3, w / 4):.1f}" fill="{t["red" if top else "mark"]}"/>')
        out.append(text(x + w / 2, cy + size / 2 - 2, "MTWTFSS"[k], TEXT, 12, t["ink" if top else "quiet"], anchor="middle"))
    return "".join(out)


def last_months(days: dict[date, int]) -> list[tuple[date, int]]:
    """`days` summed over each of the last twelve months, this one last."""
    last = max(days) if days else date.today()
    firsts, y, m = [], last.year, last.month
    for _ in range(12):
        firsts.append(date(y, m, 1))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    totals = {d: 0 for d in reversed(firsts)}
    for d, n in days.items():
        key = d.replace(day=1)
        if key in totals:
            totals[key] += n
    return list(totals.items())


def streak_svg(t: dict, data: dict, width: int = WIDE) -> str:
    """Three figures: days active over the last twelve months, by month; the
    longest streak since I joined; the current one (a mark per day). While the
    current streak is the longest they are one ring, and the third figure is
    contributions by day of the week. Then commits, merged pull requests and
    repositories, all time and year by year."""
    days = year_of_days(data)
    s, months = streaks(days), last_months({d: int(n > 0) for d, n in days.items()})
    best, best_from, best_to = record(data, s)
    now, now_from = s["now"]
    plural = lambda n: "day" if n == 1 else "days"
    busiest, most = max(months, key=lambda kv: kv[1])
    record_now = now > 0 and now >= best
    if not now:
        current = [f"last active {day_month(s['last'])}"] if s["last"] else ["none yet"]
    elif record_now:
        current = [f"since {day_month(now_from)}", "my longest yet"]
    else:
        current = [f"since {day_month(now_from)}", f"{best - now + 1} more to a new best"]
    week = [sum(n for d, n in days.items() if d.weekday() == k) for k in range(7)]
    favourite = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[week.index(max(week))]
    figures = [
        ("Active days", f"{s['active']:,}", "",
         ["in the last year"] + ([f"most in {busiest:%B}"] if most else []))]
    if record_now:
        figures += [("Current streak", str(now), plural(now), current),
                    ("By weekday", "", "", ["contributions", f"most on {favourite}s"])]
    else:
        figures += [("Longest streak", str(best), plural(best),
                     [date_range(best_from, best_to), "since I joined GitHub"] if best else ["none yet"]),
                    ("Current streak", str(now), plural(now), current)]
    deepest = max(len(lines) for *_, lines in figures)
    body = section(t, "Streaks", "The last twelve months, and my longest ever", width)
    top = 88
    if width >= WIDE:  # three across: dial, then words to its right
        r, sw, col = 54, 9, width / 3
        place = lambda i: (i * col + r + sw / 2, top + r + sw / 2, i * col + 2 * r + sw + 20, "start")
        height = top + 2 * r + sw + 22
    elif width >= MID:  # three across: dial, words centred beneath
        r, sw, col = 46, 8, width / 3
        place = lambda i: (i * col + col / 2, top + r + sw / 2, i * col + col / 2, "middle")
        height = top + 2 * r + sw + 30 + 22 + (deepest - 1) * 19 + 16
    else:  # one per row
        r, sw = 38, 7
        place = lambda i: (r + sw / 2, top - 8 + r + sw / 2 + i * 104, 2 * r + sw + 20, "start")
        height = top - 8 + 3 * 104 + 8
    for i, (title, value, unit, lines) in enumerate(figures):
        cx, cy, tx, anchor = place(i)
        delay = 0.2 + i * 0.3
        if i == 0:
            drawn, inside = month_dial(t, cx, cy, r, sw, months, delay)
            room = 2 * inside - 4
        elif title == "By weekday":
            drawn, room = week_bars(t, cx, cy, 2 * r + sw, week, delay), 0
        else:  # the current streak is cut into as many days as the longest, so they compare day for day
            longest = title == "Longest streak"
            drawn = day_ring(t, cx, cy, r, sw, best, best if longest else now, t["teal" if longest else "red"], delay)
            room = 2 * r - 2 * sw
        body.append(drawn + (centre_figure(t, cx, cy, room, value, unit) if room else ""))
        ty = cy + r + sw / 2 + 30 if anchor == "middle" else cy - 10 - (len(lines) - 1) * 9
        body.append(text(tx, ty, title, DISPLAY, 17 if width < WIDE else 16, t["ink"], anchor=anchor))
        for k, line in enumerate(lines):
            body.append(text(tx, ty + 22 + k * 19, line, TEXT, 14, t["quiet"], anchor=anchor, tabular=True))

    # Beneath: commits, merged pull requests and repositories. The figure is
    # the all-time total; under it a column per year, this year's in red.
    history, private = data.get("history") or {}, data.get("private")
    this_year = date.today().year
    metrics = [(key, label) for key, label in (
        ("commits", "commits"), ("merged_prs", "pull requests merged"),
        ("repositories", "public repositories")) if history.get(key)]
    said = []
    if metrics:
        started = [int(y) for key, _ in metrics for y, n in history[key].items() if n]
        years = list(range(min(started + [this_year]), this_year + 1))
        row_top = height + 6
        middle = MID <= width < WIDE
        body.append(f'<rect y="{row_top:.0f}" width="{width}" height="1" fill="{t["rule"]}"/>')
        note = "All time, year by year" + (", private commits and PRs included" if private else "")
        body.append(text(width / 2 if middle else 0, row_top + 30, note, TEXT, 14, t["quiet"],
                         anchor="middle" if middle else "start"))
        col = width / len(metrics)
        size = 40 if width >= WIDE else 34 if width >= MID else 28
        room = col - (40 if middle else 24 if width >= MID else 12)
        figure_y = row_top + 30 + 20 + size
        wrapped = [wrap(label, TEXT, 14, room) for _, label in metrics]
        chart_h = 46 if width >= WIDE else 40 if width >= MID else 36
        base = figure_y + 22 + (max(map(len, wrapped)) - 1) * 17 + 14 + chart_h
        n = len(years)
        gap = 6 if width >= MID else 4
        cw = min(28 if width >= WIDE else 22, (room - gap * (n - 1)) / n)
        span = n * cw + (n - 1) * gap
        for i, ((key, label), lines) in enumerate(zip(metrics, wrapped)):
            x = i * col + (col / 2 if middle else 0)
            values = [history[key].get(str(y), 0) for y in years]
            total = sum(history[key].values())
            body.append(text(x - (0 if middle else 2), figure_y, f"{total:,}", DISPLAY,
                             fitted(f"{total:,}", DISPLAY, size, room), t["ink"],
                             anchor="middle" if middle else "start", tabular=True))
            for k, line in enumerate(lines):
                body.append(text(x, figure_y + 22 + k * 17, line, TEXT, 14, t["quiet"],
                                 anchor="middle" if middle else "start"))
            left = x - span / 2 if middle else x
            peak = max(values) or 1
            heights = [(chart_h - 18) * v / peak for v in values]
            for j, (year, v, h) in enumerate(zip(years, values, heights)):
                bx, now_col = left + j * (cw + gap), year == this_year
                if v:
                    body.append(f'<rect class="gb" style="animation-delay:{0.6 + i * 0.15 + j * 0.08:.2f}s" '
                                f'x="{bx:.1f}" y="{base - max(h, 2):.1f}" width="{cw:.1f}" height="{max(h, 2):.1f}" '
                                f'rx="{min(3, cw / 4):.1f}" fill="{t["red"] if now_col else t["mark"]}"/>')
                else:
                    body.append(f'<rect x="{bx:.1f}" y="{base - 2:.1f}" width="{cw:.1f}" height="2" fill="{t["rule"]}"/>')
                if cw >= 15 or j in (0, n - 1):  # too thin for a label each: the first and last, kept within the columns
                    lx, anchor = ((bx + cw / 2, "middle") if cw >= 15 else (bx, "start") if j == 0 else (bx + cw, "end"))
                    body.append(text(lx, base + 16, f"’{year % 100:02d}", TEXT, 12.5,
                                     t["ink"] if now_col else t["quiet"], anchor=anchor))
                if now_col:  # this year's figure over its column, clear of its neighbours
                    clear = max(heights[max(j - 1, 0):j + 2])
                    lx = min(bx + cw / 2, width - TEXT.width(f"{v:,}", 13) / 2)  # never past the edge
                    body.append(text(lx, base - max(clear, 2) - 5, f"{v:,}", TEXT, 13, t["ink"],
                                     anchor="middle", tabular=True))
            said.append(f"{total:,} {label} ({values[-1]:,} {'new ' if key == 'repositories' else ''}in {this_year})")
        height = base + 16 + 12
    label = (f"Over the last twelve months: {s['total']:,} contributions, active on {s['active']} days"
             + (f", {busiest:%B} the most active month" if most else "")
             + f". Longest streak since joining GitHub: {best} {plural(best)}" + (f", {date_range(best_from, best_to)}" if best else "")
             + f". Current streak: {now} {plural(now)}" + (f", since {day_month(now_from, True)}" if now else "")
             + "." + (" All time: " + "; ".join(said) + "." if said else ""))
    return svg(width, round(height), label, "".join(body), APPEAR)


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
        y = 92
        for i, (group, tools) in enumerate(STACK):
            body.append(text(0, y, group, DISPLAY, 15, t["ink"]))
            lines = wrap(tools, TEXT, 15, width)
            for j, line in enumerate(lines):
                body.append(text(0, y + 24 + j * 21, line, TEXT, 15, t["ink"]))
            y += 24 + (len(lines) - 1) * 21
            if i < len(STACK) - 1:
                body.append(f'<rect y="{y + 14}" width="{width}" height="1" fill="{t["rule"]}"/>')
                y += 44
        height = y + 16
    else:
        top, row = 98, 38
        for i, (group, tools) in enumerate(STACK):
            y = top + i * row
            body.append(text(0, y, group, DISPLAY, 15, t["ink"]))
            body.append(text(220, y, tools, TEXT, 15, t["ink"]))
            if i < len(STACK) - 1:
                body.append(f'<rect y="{y + 14}" width="{width}" height="1" fill="{t["rule"]}"/>')
        height = top + row * (len(STACK) - 1) + 16
    return svg(width, height, "Tools: " + "; ".join(f"{g}: {s}" for g, s in STACK), "".join(body))


def work_title_svg(t: dict, width: int = WIDE) -> str:
    body = section(t, "Things I've built", width=width)
    return svg(width, SECTION_TOP + 58, "Things I've built", "".join(body))


# --------------------------------------------------------------------- links


LINKS = (  # label, the handle under it, address, drawing
    ("Portfolio", "ak-rahul.vercel.app", "https://ak-rahul.vercel.app", "globe"),
    ("LinkedIn", "in/ak-rahul", "https://www.linkedin.com/in/ak-rahul", "linkedin"),
    ("Hugging Face", "AK-Rahul", "https://huggingface.co/AK-Rahul", "huggingface"),
    ("Kaggle", "trexxxx", "https://www.kaggle.com/trexxxx", "kaggle"),
    ("Email", "akrahul@pg.cusat.ac.in", "mailto:akrahul@pg.cusat.ac.in", "mail"),
)
LOGOS = {  # the brands' marks, from Simple Icons (CC0, simpleicons.org), on a 24-unit square
    # Kaggle's "k", from Simple Icons 5.0.0: later versions have only the wordmark
    "kaggle": "M18.825 23.859c-.022.092-.117.141-.281.141h-3.139c-.187 0-.351-.082-.492-.248l-5.178-6.589-1.448 1.374v5.111c0 .235-.117.352-.351.352H5.505c-.236 0-.354-.117-.354-.352V.353c0-.233.118-.353.354-.353h2.431c.234 0 .351.12.351.353v14.343l6.203-6.272c.165-.165.33-.246.495-.246h3.239c.144 0 .236.06.285.18.046.149.034.255-.036.315l-6.555 6.344 6.836 8.507c.095.104.117.208.07.358",
    "linkedin": "M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 1.445-2.136 2.939v5.667H9.351V9h3.414v1.561h.046c.477-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 4.267 5.455v6.286zM5.337 7.433c-1.144 0-2.063-.926-2.063-2.065 0-1.138.92-2.063 2.063-2.063 1.14 0 2.064.925 2.064 2.063 0 1.139-.925 2.065-2.064 2.065zm1.782 13.019H3.555V9h3.564v11.452zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.222 0h.003z",
    "huggingface": "M1.4446 11.5059c0 1.1021.1673 2.1585.4847 3.1563-.0378-.0028-.0691-.0058-.1058-.0058-.4209 0-.8015.16-1.0704.4512-.3454.3737-.4984.8335-.4316 1.293a1.576 1.576 0 0 0 .2148.5978c-.2319.1864-.4018.4456-.4844.7578-.0646.2448-.131.7543.2149 1.2794a1.4552 1.4552 0 0 0-.0625.1055c-.208.3923-.2207.8372-.0371 1.25.2783.6258.9696 1.1175 2.3126 1.6467.8356.3292 1.5988.5411 1.6056.543 1.1046.2847 2.104.4277 2.969.4277 1.4173 0 2.4754-.3849 3.1525-1.1446 1.538.2651 2.791.1403 3.592.006.6773.7555 1.7332 1.1387 3.1467 1.1387.8649 0 1.8643-.143 2.969-.4278.0068-.0019.77-.2138 1.6056-.543 1.343-.5292 2.0343-1.0208 2.3126-1.6466.1836-.4129.171-.8577-.037-1.25a1.4685 1.4685 0 0 0-.0626-.1056c.346-.525.2795-1.0346.2149-1.2793-.0826-.3122-.2525-.5714-.4844-.7579.11-.1816.1831-.3788.2148-.5977.0669-.4595-.0862-.9193-.4316-1.293-.2688-.2913-.6495-.4513-1.0704-.4513-.0209 0-.0376.0008-.0588.0018.3162-.9966.4846-2.0518.4846-3.1523 0-5.807-4.7362-10.5144-10.5789-10.5144-5.8426 0-10.5788 4.7073-10.5788 10.5144Zm10.5788-9.4831c5.2727 0 9.5476 4.246 9.5476 9.483a9.4201 9.4201 0 0 1-.2696 2.2365c-.0039-.0047-.0079-.011-.0117-.0156-.274-.3255-.6679-.5059-1.1075-.5059-.352 0-.714.1155-1.0763.3438-.2403.1517-.5058.422-.7793.7598-.2534-.3492-.608-.5832-1.0137-.6465a1.5174 1.5174 0 0 0-.2344-.0176c-.9263 0-1.4828.7993-1.6935 1.5177-.1046.2426-.6065 1.3482-1.3614 2.0978-1.1681 1.1601-1.4458 2.3534-.8396 3.6382-.843.1029-1.5836.0927-2.365-.006.5906-1.212.3626-2.4388-.8426-3.6322-.755-.7496-1.2568-1.8552-1.3614-2.0978-.2107-.7184-.7673-1.5177-1.6935-1.5177-.078 0-.1568.0054-.2344.0176-.4057.0633-.7604.2973-1.0137.6465-.2735-.3379-.539-.6081-.7794-.7598-.3622-.2283-.7243-.3438-1.0762-.3438-.4266 0-.8094.171-1.0821.4786a9.4208 9.4208 0 0 1-.2598-2.1936c0-5.237 4.2749-9.483 9.5475-9.483zM8.6443 7.0036c-.4838.0043-.9503.2667-1.1934.7227-.3536.6633-.1006 1.4873.5645 1.84.351.1862.4883-.5261.836-.6485.3107-.1095.841.399 1.0078.086.3536-.6634.1025-1.4874-.5625-1.84a1.3659 1.3659 0 0 0-.6524-.1602Zm6.8403 0c-.2199-.002-.4426.05-.6504.1602-.665.3526-.9181 1.1766-.5645 1.84.1669.313.6971-.1955 1.0079-.086.3476.1224.4867.8347.838.6485.6649-.3527.916-1.1767.5624-1.84-.243-.456-.7096-.7184-1.1934-.7227Zm-9.7565 1.418a.8768.8768 0 0 0-.877.877c0 .4846.3925.877.877.877a.8768.8768 0 0 0 .877-.877.8768.8768 0 0 0-.877-.877zm12.6434 0c-.4845 0-.879.3925-.879.877 0 .4846.3945.877.879.877a.8768.8768 0 0 0 .877-.877.8768.8768 0 0 0-.877-.877zM8.7927 11.459c-.179-.003-.2793.1107-.2793.416 0 .8097.3874 2.125 1.4279 2.924.207-.7123 1.3453-1.2832 1.5079-1.2012.2315.1167.2191.4417.6074.7266.3884-.285.374-.6098.6056-.7266.1627-.082 1.3009.4889 1.5079 1.2012 1.0404-.799 1.4278-2.1144 1.4278-2.924 0-1.2212-1.583.6402-3.5413.6485-1.4686-.0061-2.7266-1.0558-3.2639-1.0645zM4.312 14.4768c.5792.365 1.6964 2.2751 2.1056 3.0177.1371.2488.371.3536.582.3536.4188 0 .7465-.4138.0391-.9395-1.0636-.791-.6914-2.0846-.1836-2.1642a.4302.4302 0 0 1 .0664-.004c.4616 0 .666.7892.666.7892s.5959 1.4898 1.6213 2.508c.942.9356 1.062 1.703.4961 2.6661-.0164-.004-.0159.0236-.1484.2149-.1853.2673-.4322.4688-.7188.6152-.5062.2269-1.1397.2696-1.7833.2696-1.037 0-2.1017-.1824-2.6975-.336-.0293-.0075-3.6505-.9567-3.1916-1.8224.0771-.1454.2033-.2031.3633-.2031.6463 0 1.823.9551 2.3283.9551.113 0 .196-.0865.2285-.2031.2249-.8045-3.2787-1.0522-2.9846-2.1642.0519-.1967.193-.2757.3907-.2754.854 0 2.7704 1.4923 3.172 1.4923.0307 0 .0525-.0085.0645-.0274.2012-.3227.1096-.5865-1.3087-1.4395-1.4182-.8533-2.4315-1.329-1.8653-1.9416.0651-.0707.1574-.1015.2695-.1015.8611.0002 2.8948 1.84 2.8948 1.84s.5487.5683.8809.5683c.0762 0 .1416-.0315.1855-.1054.2355-.3946-2.1858-2.2183-2.3224-2.971-.0926-.51.0641-.7676.3555-.7676-.0006.008.1701-.0285.4942.1759zm16.2257.5918c-.1366.7526-2.5579 2.5764-2.3224 2.9709.044.074.1092.1055.1855.1055.3321 0 .881-.5684.881-.5684s2.0336-1.8397 2.8947-1.84c.1121 0 .2044.0308.2695.1016.5662.6125-.447 1.0882-1.8653 1.9415-1.4183.853-1.51 1.1168-1.3087 1.4396.012.0188.0337.0273.0644.0273.4016 0 2.3181-1.4923 3.1721-1.4923.1977-.0002.3388.0787.3907.2754.294 1.112-3.2095 1.3597-2.9846 2.1642.0325.1166.1156.2032.2285.2032.5054 0 1.682-.9552 2.3283-.9552.16 0 .2862.0577.3633.2032.459.8656-3.1623 1.8149-3.1916 1.8224-.5958.1535-1.6605.336-2.6975.336-.6351 0-1.261-.0409-1.7638-.2599-.2949-.1472-.5488-.3516-.7383-.625-.0411-.0682-.1026-.1476-.1426-.205-.5726-.9679-.455-1.7371.4903-2.676 1.0254-1.0182 1.6212-2.508 1.6212-2.508s.2044-.7891.666-.7891a.4318.4318 0 0 1 .0665.0039c.5078.0796.88 1.3732-.1836 2.1642-.7074.5257-.3797.9395.039.9395.211 0 .445-.1047.5821-.3535.4092-.7426 1.5264-2.6527 2.1056-3.0178.5588-.3524.99-.1816.8497.5918z",
}
# The links sit in one row at every width: contact details are worth a glance,
# not a screenful. Each tile is its own image (so each is its own link), set
# side by side with no space between them in the README; every tile but the
# last carries the gap to the next on its right. The gap is a twelfth of a
# tile at every width, so one set of widths in the README fits all three
# designs: 13/64 of the column (20.3%) for a tile with its gap, 12/64 (18.7%)
# for the last. (suffix, tile width, gap, height, layout)
LINK_SIZES = (("", 156, 13, 62, "row"), ("-mid", 108, 9, 72, "stack"), ("-narrow", 72, 6, 50, "stack"))


def link_icon(t: dict, kind: str, x: float, cy: float, s: float) -> str:
    """The brand's own mark in ink, or for the portfolio and email a small
    line drawing with one accent, in a square of side s."""
    if kind in LOGOS:
        return (f'<path transform="translate({x:.1f} {cy - s / 2:.1f}) scale({s / 24:.4f})" '
                f'd="{LOGOS[kind]}" fill="{t["ink"]}"/>')
    pen = lambda colour: (f'fill="none" stroke="{colour}" stroke-width="{max(s * 0.07, 1.4):.1f}" '
                          'stroke-linecap="round" stroke-linejoin="round"')
    line, accent = pen(t["ink"]), pen(t["red"])
    r, mx = s / 2, x + s / 2
    if kind == "globe":
        return (f'<circle cx="{mx:.1f}" cy="{cy:.1f}" r="{r:.1f}" {line}/>'
                f'<ellipse cx="{mx:.1f}" cy="{cy:.1f}" rx="{r * 0.45:.1f}" ry="{r:.1f}" {line}/>'
                f'<path d="M{x:.1f},{cy:.1f}H{x + s:.1f}" {accent}/>')
    h = s * 0.72  # mail
    return (f'<rect x="{x:.1f}" y="{cy - h / 2:.1f}" width="{s:.1f}" height="{h:.1f}" rx="{s * 0.08:.1f}" {line}/>'
            f'<path d="M{x + s * 0.06:.1f},{cy - h / 2 + s * 0.06:.1f}L{mx:.1f},{cy + s * 0.05:.1f}L{x + s * 0.94:.1f},{cy - h / 2 + s * 0.06:.1f}" '
            f'{accent}/>')


def link_svg(t: dict, index: int, label: str, sub: str, kind: str,
             width: int, gap: int, height: int, layout: str) -> str:
    """One link: a rule, the brand's mark, the name, and an arrow that slides
    in on load. "row": the mark beside the name, the handle beneath, for the
    wide column; "stack": the mark above them, and on the narrowest no handle."""
    arrow = 9 if layout == "row" else 7
    if layout == "row":
        s, cy, lx = 20, 28, 28
        room = width - lx  # the arrow sits above the name, in the corner under the rule
        label_at, sub_at, sizes = (lx, cy + 5.5), (0, height - 6), (15, 13.5)
        arrow_y = 9
    else:
        s = 18 if width > 90 else 15
        cy, lx = 10 + s / 2, 0
        room = width
        label_at = (0, height - (22 if width > 90 else 9))
        sub_at = (0, height - 8) if width > 90 else None
        sizes = (13, 11.5) if width > 90 else (11, 0)
        arrow_y = cy - arrow / 2
    # every name in the row at one size: the longest one sets it
    size = min(fitted(name, DISPLAY, sizes[0], room) for name, *_ in LINKS)
    body = [f'<rect class="wipe" width="{width}" height="3" fill="{t["ink"]}"/>',
            link_icon(t, kind, 0, cy, s),
            text(*label_at, label, DISPLAY, size, t["ink"])]
    if sub_at:
        body.append(text(*sub_at, sub, TEXT, fitted(sub, TEXT, sizes[1], width), t["quiet"]))
    ax, ay = width - 1, arrow_y
    body.append(f'<g class="go" fill="none" stroke="{t["red"]}" stroke-width="{2.2 if layout == "row" else 1.9}" stroke-linecap="round" stroke-linejoin="round">'
                f'<path d="M{ax - arrow:.1f},{ay + arrow:.1f}L{ax:.1f},{ay:.1f}M{ax - arrow * 0.6:.1f},{ay:.1f}H{ax:.1f}V{ay + arrow * 0.6:.1f}"/></g>')
    delay = 0.25 + index * 0.1
    css = (f".wipe{{transform-box:fill-box;transform-origin:0 0;animation:wipe .9s cubic-bezier(.2,.8,.2,1) {delay:.2f}s backwards}}"
           "@keyframes wipe{from{transform:scaleX(0)}}"
           f".go{{animation:go .7s cubic-bezier(.2,.8,.2,1) {delay + 0.35:.2f}s backwards}}"
           "@keyframes go{from{opacity:0;transform:translate(-6px,6px)}}")
    return svg(width + gap, height, f"{label}: {sub}", "".join(body), css)


def links_title_svg(t: dict, width: int = WIDE) -> str:
    body = section(t, "Find me", "Each tile is a link", width)
    return svg(width, SECTION_TOP + 58, "Find me", "".join(body))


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


# DrRepo 5's stages, as in its docs/architecture.md: how many run side by side, and the name
PIPELINE = ((1, "clone"), (13, "13 collectors"), (1, "lead"), (5, "5 categories"), (1, "report"))


def art_agents(t, x, y, w, h, turn):
    """DrRepo's pipeline. Scene: one audit runs through it, stage by stage.
    Where there is room the report shows a real result: DrRepo's score for
    pallets/click, the example in its README."""
    score = 65 if w > 420 else None
    last, mid = len(PIPELINE) - 1, y + h / 2 - 8
    apart = lambda count: min(21, (h - 34) / max(count - 1, 1))
    size = lambda count: min(6, apart(count) * 0.36)
    columns = []
    for c, (count, _) in enumerate(PIPELINE):
        cx = x + 24 + c * (w - 48) / last
        columns.append([(cx, mid + (r - (count - 1) / 2) * apart(count)) for r in range(count)])
    edges = [(c, k, f"M{a[0]:.1f} {a[1]:.1f}C{(a[0] + b[0]) / 2:.1f} {a[1]:.1f} {(a[0] + b[0]) / 2:.1f} {b[1]:.1f} {b[0]:.1f} {b[1]:.1f}")
             for c in range(last) for k, (a, b) in enumerate((a, b) for a in columns[c] for b in columns[c + 1])]
    out = [f'<path d="{d}" fill="none" stroke="{t["rule"]}" stroke-width="1.2"/>' for _, _, d in edges]
    stage = ACT / last
    timing = f'dur="{CYCLE}s" begin="{LEAD}s" repeatCount="indefinite"'
    for c, column in enumerate(columns):
        radius = size(len(column))
        dots = lambda extra: "".join(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" {extra}/>' for cx, cy in column)
        if score and c == last:
            (cx, cy), = column
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="22" fill="{t["page"]}" stroke="{t["rule"]}" stroke-width="4"/>'
                       f'<path d="{arc(cx, cy, 22, 0, score / 100 * math.tau)}" fill="none" stroke="{t["teal"]}" stroke-width="4"/>'
                       + text(cx, cy + 6, str(score), DISPLAY, 17, t["ink"], anchor="middle")
                       + text(cx + 24, cy - 36, "pallets/click", TEXT, 12.5, t["quiet"], anchor="end"))
            continue
        fill, ring = {2: (t["red"], t["red"]), last: (t["ink"], t["ink"])}.get(c, (t["page"], t["ink"]))
        out.append(dots(f'fill="{fill}" stroke="{ring}" stroke-width="1.5"'))
        if c:  # a stage fills red as work reaches it
            hit = c * stage
            out.append(
                f'<g class="moving" fill="{t["red"]}" opacity="0">{dots("")}'
                f'<animate attributeName="opacity" values="0;0;1;0;0" keyTimes="0;{hit - .01:.3f};{hit + .004:.3f};{min(hit + .07, .99):.3f};1" '
                f'calcMode="spline" keySplines="0 0 1 1;.2 .8 .3 1;.4 0 .2 1;0 0 1 1" {timing}/></g>'
            )
    for c, (_, label) in enumerate(PIPELINE):
        out.append(text(columns[c][0][0], y + h - 2, "score" if score and c == last else label, TEXT, 12.5,
                        t["ink"] if c == 2 else t["quiet"], anchor="middle"))
    pulses = []
    for c, k, d in edges:
        if 13 in (PIPELINE[c][0], PIPELINE[c + 1][0]) and k % 3:
            continue  # a pulse on every third line there: enough to read, and light to draw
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


def art_orbit(t, x, y, w, h, turn):
    """The Earth among its satellites, one of them picked out. Scene: it goes once round."""
    rng = random.Random(4)
    cx, cy, r = x + w * 0.44, y + h / 2, h * 0.4
    # The globe seen from 22 degrees north, leaning a little: point for a latitude and longitude.
    north, lean = math.radians(22), math.radians(-14)

    def globe(lat, lon):
        lat, lon = math.radians(lat), math.radians(lon)
        px, py = math.cos(lat) * math.sin(lon), math.cos(north) * math.sin(lat) - math.sin(north) * math.cos(lat) * math.cos(lon)
        near = math.sin(north) * math.sin(lat) + math.cos(north) * math.cos(lat) * math.cos(lon)
        return cx + r * (px * math.cos(lean) + py * math.sin(lean)), cy - r * (py * math.cos(lean) - px * math.sin(lean)), near

    def line(points):  # the parts of a line on the near side
        d, pen = "", False
        for px, py, near in points:
            if near >= 0:
                d += f"{'L' if pen else 'M'}{px:.1f} {py:.1f}"
            pen = near >= 0
        return d

    grid = "".join(line(globe(lat, lon) for lon in range(-180, 181, 6)) for lat in (-60, -30, 0, 30, 60))
    grid += "".join(line(globe(lat, lon) for lat in range(-90, 91, 6)) for lon in range(-180, 180, 30))
    # The orbit: an ellipse round the globe, its lower half in front. Angles run clockwise from the right.
    rx, ry, tilt = w * 0.34, h * 0.27, math.radians(-13)

    def orbit(a):
        ex, ey = rx * math.cos(a), ry * math.sin(a)
        return cx + ex * math.cos(tilt) - ey * math.sin(tilt), cy + ex * math.sin(tilt) + ey * math.cos(tilt)

    half = lambda a, b: "M" + "L".join(f"{px:.1f} {py:.1f}" for px, py in (orbit(a + (b - a) * k / 40) for k in range(41)))
    rest = math.radians(18)
    sx, sy = orbit(rest)
    others = []
    while len(others) < 84:
        px, py = cx + rng.gauss(0, w * 0.25), y + 3 + rng.random() * (h - 6)
        clear = not (sx - 10 < px < sx + 48 and sy - 14 < py < sy + 14)
        if x + 2 < px < x + w - 2 and clear:
            others.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{rng.choice((1.1, 1.4, 1.7))}" '
                          f'fill="{t["teal"] if rng.random() < 0.14 else t["mark"]}"/>')
    dot = f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="5" fill="{t["red"]}" stroke="{t["page"]}" stroke-width="2"/>'
    out = [
        f'<path d="{half(math.pi, 2 * math.pi)}" fill="none" stroke="{t["red"]}" stroke-width="1.5" stroke-opacity=".5"/>',
        f'<g class="orbit">{dot}</g>',  # passes behind the globe
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{t["page"]}"/>',
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{t["empty"]}" stroke="{t["ink"]}" stroke-width="1.5"/>',
        f'<path d="{grid}" fill="none" stroke="{t["mark"]}" stroke-width=".8" stroke-opacity=".75"/>',
        *others,
        f'<path d="{half(0, math.pi)}" fill="none" stroke="{t["red"]}" stroke-width="1.8"/>',
        f'<g class="front"><g class="orbit">{dot}</g></g>',  # and in front of it
        f'<g class="name">{text(sx + 11, sy + 5, "ISS", DISPLAY, 14, t["ink"], halo=t["page"])}</g>',
    ]
    # Scene: round once, slow to start and to stop. The dot in front shows only on the near half.
    a, steps, hide, show = ACT * 100, 36, 0.0, 0.0
    frames = []
    for k in range(steps + 1):
        u = k / steps
        angle = rest + 2 * math.pi * u * u * (3 - 2 * u)
        px, py = orbit(angle)
        frames.append(f"{a * u:.1f}%{{transform:translate({px - sx:.1f}px,{py - sy:.1f}px)}}")
        hide = a * u if angle <= math.pi else hide
        show = a * u if angle <= 2 * math.pi else show
    out.append("<style>" + turn_css("orbit", turn, "".join(frames) + "100%{transform:none}", "linear")
               + turn_css("front", turn, f"0%,{hide:.1f}%{{opacity:1}}{hide + .1:.1f}%,{show:.1f}%{{opacity:0}}{show + .1:.1f}%,100%{{opacity:1}}", "linear")
               + turn_css("name", turn, f"0%{{opacity:1}}3%,{a:.1f}%{{opacity:0}}{a + 4:.1f}%,100%{{opacity:1}}", "linear") + "</style>")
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


# name, description, drawing, what the card opens (the README holds the address)
FEATURES = [  # across the full width
    ("DrRepo", "Multi-agent platform that runs a health check on any GitHub repository and suggests fixes.", art_agents, "Code"),
    ("banana-bench", "70+ benchmark functions for testing optimization algorithms. Published on PyPI.", art_banana, "PyPI"),
]
PROJECTS = [  # in pairs
    ("totally-not-sarcastic", "Context-aware sarcasm detection with RoBERTa, trained on Reddit and live on Hugging Face.", art_sarcasm, "Live demo"),
    ("ephemeris", "Follows about 17,000 satellites on a live 3D Earth and shows which ones pass over you tonight.", art_orbit, "Code"),
    ("KrishiSight", "Forecasts Indian mandi prices with an ensemble of Random Forest, XGBoost and LightGBM.", art_prices, "Code"),
    ("Steganography-Project", "Hides messages in image pixels (LSB, PVD) with AES-256 and built-in steganalysis.", art_pixels, "Code"),
]


# Sizes of the cards in pairs. In the README each is half the column wide, with
# no space or line break between the two (it would take 4px the row does not
# have), so a pair always fits and always lines up with the sections; where half
# the column is too narrow to read, one to a row. The breakpoints come from the
# column's measured width with a scrollbar: the window less 97px up to 767,
# 385px up to 1011 and 449px up to 1295, then 846px flat.
#
# With GitHub set to dark by hand there is one image and one width for every
# window (see SIZES). That is 415px, which fills a phone and makes pairs from a
# 1279px window up; between the two, cards are one to a row.
# (suffix, width, in a pair, width to show it at without the README's own)
CARD_SIZES = (("", 423, True, 0), ("-small", 320, True, 0), ("-mid", MID, False, 577), ("-narrow", NARROW, False, 449))


def card_top(t: dict, index: int, opens: str, repo: dict | None, width: float) -> str:
    """A card's first line: rule, number, facts, and what a click opens."""
    out = [f'<rect width="{width}" height="1.5" fill="{t["ink"]}"/>',
           text(0, 22, f"{index:02d}", DISPLAY, 13, t["ink"], tabular=True)]
    facts = [SHORT_NAMES.get(repo["language"], repo["language"])] if repo and repo.get("language") else []
    stars = repo.get("stargazers_count", 0) if repo else 0
    if stars:
        facts.append(f"{stars} star" + ("" if stars == 1 else "s"))
    out.append(text(28, 22, " · ".join(facts), TEXT, 13, t["quiet"]))
    out.append(text(width - 15, 22, opens, DISPLAY, 13, t["ink"], anchor="end"))
    ax, ay, a = width - 1, 12.5, 8
    out.append(f'<path d="M{ax - a} {ay + a}L{ax} {ay}M{ax - a * 0.65:.1f} {ay}H{ax}V{ay + a * 0.65:.1f}" fill="none" '
               f'stroke="{t["red"]}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>')
    return "".join(out)


def feature_svg(t: dict, index: int, name: str, about: str, art, opens: str, repo: dict | None, width: int = WIDE) -> str:
    """A card across the full width: drawing, then name and description, side by side if there is room."""
    body = [card_top(t, index, opens, repo, width)]
    if width >= WIDE:
        art_w, art_h, x = 480, 158, 524
        size, lead, name_y = 15, 22, 72
        height = 40 + art_h + 22
    else:
        art_w, art_h, x = width, 150 if width >= MID else 134, 0
        size, lead, name_y = 15, 21, 40 + art_h + 40
    lines = wrap(about, TEXT, size, width - x)
    body.append(art(t, 0, 40, art_w, art_h, index - 1))
    body.append(text(x - 1, name_y, name, DISPLAY, fitted(name, DISPLAY, 32 if width >= WIDE else 26, width - x), t["ink"]))
    for i, line in enumerate(lines):
        body.append(text(x, name_y + 30 + i * lead, line, TEXT, size, t["quiet"]))
    if width < WIDE:
        height = name_y + 30 + (len(lines) - 1) * lead + 18
    return svg(width, height, f"{name}: {about}", "".join(body))


def project_svg(t: dict, index: int, name: str, about: str, art, opens: str, repo: dict | None,
                width: int = 423, pair: bool = True, shown: int = 0) -> str:
    """A card: number, facts, drawing, name, description. In a pair the
    card keeps an 8px gutter on the side facing the other one; every card of a
    size is the same height, so a row lines up."""
    inner = width - 8 if pair else width
    x = 8 if pair and index % 2 == 0 else 0
    small = inner < 340
    art_h = 112 if small else 134
    name_y = art_h + 82
    size, lead = ((13, 19) if small else (14, 20)) if pair else (15, 21)
    fit = lambda n: min(20 if small else 24, (20 if small else 24) * inner / DISPLAY.width(n, 24 if not small else 20))
    lines_of = lambda about: wrap(about, TEXT, size, inner)[:3]
    most = max(len(lines_of(a)) for _, a, *_ in PROJECTS)
    body = [f'<g transform="translate({x} 0)">', card_top(t, index, opens, repo, inner)]
    body.append(art(t, 0, 42, inner, art_h, index - 1))
    body.append(text(-1, name_y, name, DISPLAY, fit(name), t["ink"]))
    lines = lines_of(about)
    for i, line in enumerate(lines):
        body.append(text(0, name_y + 26 + i * lead, line, TEXT, size, t["quiet"]))
    body.append("</g>")
    height = name_y + 26 + ((most if pair else len(lines)) - 1) * lead + 18
    return svg(width, height, f"{name}: {about}", "".join(body), shown=shown)


# --------------------------------------------------------------------- output


def render(data: dict) -> dict[Path, str]:
    images = {}
    by_name = {r["name"].lower(): r for r in data["repos"]}
    for name, theme in THEMES.items():
        for width, size in SIZES:
            images[f"header{size}-{name}"] = header_svg(theme, data, width)
            images[f"section-work{size}-{name}"] = work_title_svg(theme, width)
            images[f"section-links{size}-{name}"] = links_title_svg(theme, width)
            images[f"streaks{size}-{name}"] = streak_svg(theme, data, width)
            images[f"stack{size}-{name}"] = stack_svg(theme, width)
            images[f"stats{size}-{name}"] = stats_svg(theme, data, width)
        for i, (label, sub, _, kind) in enumerate(LINKS):
            for size, w, gap, h, layout in LINK_SIZES:
                gap = 0 if i == len(LINKS) - 1 else gap
                images[f"link-{label.lower().replace(' ', '-')}{size}-{name}"] = link_svg(
                    theme, i, label, sub, kind, w, gap, h, layout)
        for i, (repo, about, art, opens) in enumerate(FEATURES):
            for width, size in SIZES:
                images[f"project-{repo.lower()}{size}-{name}"] = feature_svg(
                    theme, i + 1, repo, about, art, opens, by_name.get(repo.lower()), width)
        for i, (repo, about, art, opens) in enumerate(PROJECTS, len(FEATURES)):
            for size, width, pair, shown in CARD_SIZES:
                images[f"project-{repo.lower()}{size}-{name}"] = project_svg(
                    theme, i + 1, repo, about, art, opens, by_name.get(repo.lower()), width, pair, shown)
    return {ASSETS / f"{key}.svg": content for key, content in images.items()}


def check(images: dict[Path, str]) -> None:
    """Every image well-formed, with no NaN or infinity in it (a division by
    zero somewhere), and every image the README asks for made: else stop
    before anything is written, and the images stay as they were."""
    for path, content in images.items():
        try:
            ElementTree.fromstring(content)
        except ElementTree.ParseError as error:
            raise SystemExit(f"{path.name} is not well-formed: {error}")
        if re.search(r"\b(nan|inf)\b", content, re.I):
            raise SystemExit(f"{path.name} has a NaN or infinity in it")
    made = {path.name for path in images} | {path.name for path in ASSETS.glob("*.svg")}
    wanted = set(re.findall(r"assets/([\w.-]+\.svg)", (ROOT / "README.md").read_text(encoding="utf-8")))
    if wanted - made:
        raise SystemExit(f"the README asks for images that are not made: {', '.join(sorted(wanted - made))}")


def summary(data: dict, updated: int, made: int) -> str:
    """The run's report, for its page in the Actions tab."""
    s, history = streaks(year_of_days(data)), data.get("history") or {}
    total = lambda key: f"{sum(history[key].values()):,}" if history.get(key) else "–"
    rows = [
        ("📅", "Contributions, last twelve months", f"{s['total']:,}"),
        ("🔥", "Current streak / longest ever", f"{s['now'][0]} / {record(data, s)[0]} days"),
        ("📝", "Commits, all time", total("commits")),
        ("🔀", "Pull requests merged, all time", total("merged_prs")),
        ("📦", "Public repositories, all time", total("repositories")),
        ("🔒", "Private commits and pull requests counted", "yes" if data.get("private") else "no"),
        ("🖼️", "Images redrawn", f"{updated} of {made}"),
    ]
    lines = ["## 🎨 Profile README", "", "| | | |", "|---|---|---:|"]
    lines += [f"| {icon} | {label} | {value} |" for icon, label, value in rows]
    if WARNINGS:
        lines += ["", "### ⚠️ Kept from the last good build", ""] + [f"- {w}" for w in WARNINGS]
    else:
        lines += ["", "✅ All data fresh from GitHub."]
    return "\n".join(lines) + "\n"


def write(path: Path, content: str) -> bool:
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        partial = path.with_suffix(path.suffix + ".partial")  # so a file is never left half written
        partial.write_text(content, encoding="utf-8", newline="\n")
        partial.replace(path)
        print(f"updated {path.relative_to(ROOT)}")
        return True
    return False


def main() -> None:
    data = load_data(sys.argv[1:])
    images = render(data)
    check(images)
    updated = sum(write(path, content) for path, content in images.items())
    write(CACHE, json.dumps(data, indent=1, sort_keys=True) + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as report:
            report.write(summary(data, updated, len(images)))


if __name__ == "__main__":
    main()
