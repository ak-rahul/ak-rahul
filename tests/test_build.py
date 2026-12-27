"""Years ahead, bad days at GitHub and odd data: the page must come out whole.

Run: uv run python -m unittest discover -s tests
"""

import copy
import json
import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build  # noqa: E402

SAVED = json.loads((ROOT / "assets/data.json").read_text(encoding="utf-8"))
SAVED.pop("stale", None)


def on(day: date):
    """Make it `day` for the build."""
    class Then(date):
        @classmethod
        def today(cls):
            return cls(day.year, day.month, day.day)
    return mock.patch.object(build, "date", Then)


def calendar(end: date, active) -> dict:
    days = [end - timedelta(days=k) for k in range(370, -1, -1)]
    return {d.isoformat(): 3 if active(d) else 0 for d in days}


def record(n: int, start: date | None, end: date | None, running: date | None = None) -> dict:
    iso = lambda d: d and d.isoformat()
    return {"days": n, "from": iso(start), "to": iso(end), "running_from": iso(running), "since": "2022-12-19"}


def drawn(data: dict) -> dict[str, str]:
    images = build.render(data)
    build.check(images)
    return {path.stem: content for path, content in images.items()}


def label(image: str) -> str:
    return re.search(r'aria-label="([^"]*)"', image)[1]


class Years(unittest.TestCase):
    def test_decades_ahead(self):
        for year in (2027, 2030, 2036, 2050):
            for day in (date(year, 1, 1), date(year, 2, 28), date(year, 12, 31)):
                with self.subTest(day=day), on(day):
                    data = copy.deepcopy(SAVED)
                    data["calendar"] = calendar(day, lambda d: d.day % 3)
                    data["history"] = {key: {str(y): 900 * k for k, y in enumerate(range(2022, year + 1))}
                                       for key in ("commits", "merged_prs", "repositories")}
                    drawn(data)

    def test_streak_longer_than_the_calendar(self):
        end, start = date(2028, 3, 1), date(2026, 11, 26)
        with on(end):
            days = (end - start).days + 1
            data = {**SAVED, "calendar": calendar(end, lambda d: True), "best_streak": record(days, start, end, start)}
            said = label(drawn(data)["streaks-light"])
        self.assertIn(f"Longest streak since joining GitHub: {days} days", said)
        self.assertIn(f"Current streak: {days} days, since 26 Nov 2026", said)


class OddData(unittest.TestCase):
    end = date(2026, 12, 27)

    def streaks(self, active, best) -> str:
        with on(self.end):
            return label(drawn({**SAVED, "calendar": calendar(self.end, active), "best_streak": best})["streaks-light"])

    def test_no_contributions(self):
        self.assertIn("Current streak: 0 days", self.streaks(lambda d: False, record(0, None, None)))

    def test_broken_streak_keeps_the_record(self):
        said = self.streaks(lambda d: d == self.end, record(41, date(2025, 11, 26), date(2026, 1, 5)))
        self.assertIn("41 days, 26 Nov \u2013 5 Jan 2026", said)
        self.assertIn("Current streak: 1 day,", said)

    def test_few_languages(self):
        for languages in ({"Python": 10}, {"Python": 10, "A language with a very long name": 9, "C": 1}):
            with self.subTest(languages=languages):
                drawn({**SAVED, "languages": languages})


class BadDays(unittest.TestCase):
    """fetch() with GitHub answering from SAVED, but for what a test breaks."""

    def fetch(self, last: dict, history=None, languages=None) -> dict:
        day = date.fromisoformat(max(SAVED["calendar"]))
        repos = [{**r, "fork": False, "archived": False, "default_branch": "main"} for r in SAVED["repos"]]
        everything = {"/users/": {**SAVED["user"]}}

        def api(path):
            if path.endswith("/languages"):
                if languages:
                    raise languages
                return {"Python": 5}
            return everything["/users/"]

        with on(day), mock.patch.multiple(
                build, api=api, pages=lambda path: repos, history=lambda *a: history or SAVED["history"],
                calendar=lambda: SAVED["calendar"], every_day=lambda joined: SAVED["calendar"],
                private=lambda: SAVED["private"], REFUSED=set(), WARNINGS=[]), mock.patch("sys.stderr"):
            # the saved calendar is a year long: let it stand for every day since joining
            everything["/users/"]["created_at"] = min(SAVED["calendar"]) + "T00:00:00Z"
            return build.fetch(last)

    def ago(self, days: int) -> str:
        return (date.fromisoformat(max(SAVED["calendar"])) - timedelta(days=days)).isoformat()

    def test_a_good_day_leaves_no_mark(self):
        self.assertNotIn("stale", self.fetch({**SAVED, "stale": {"languages": self.ago(5)}}))

    def test_a_failure_falls_back_and_is_dated(self):
        got = self.fetch(SAVED, languages=RuntimeError("down"))
        self.assertEqual(got["languages"], SAVED["languages"])
        self.assertEqual(got["stale"], {"languages": self.ago(0)})
        again = self.fetch({**SAVED, "stale": {"languages": self.ago(4)}}, languages=RuntimeError("down"))
        self.assertEqual(again["stale"], {"languages": self.ago(4)})

    def test_halved_totals_are_doubted_for_a_week_only(self):
        less = {key: {y: n // 3 for y, n in years.items()} for key, years in SAVED["history"].items()}
        self.assertEqual(self.fetch(SAVED, history=less)["history"], SAVED["history"])
        later = self.fetch({**SAVED, "stale": {"history": self.ago(7)}}, history=less)
        self.assertEqual(later["history"], less)
        self.assertNotIn("stale", later)

    def test_health_speaks_up_after_three_days(self):
        with on(date(2027, 1, 10)):
            self.assertEqual(build.health({}), [])
            self.assertEqual(build.health({"stale": {"languages": "2027-01-08"}}), [])
            self.assertIn("renew", build.health({"stale": {"PROFILE_TOKEN": "2027-01-07"}})[0])

    def test_damaged_data_file(self):
        damaged = mock.Mock(**{"exists.return_value": True, "read_text.return_value": "<<<<<<< HEAD"})
        damaged.name = "data.json"
        with mock.patch.multiple(build, CACHE=damaged, fetch=lambda last: last, WARNINGS=[]), mock.patch("sys.stderr"):
            self.assertEqual(build.load_data([]), {})


if __name__ == "__main__":
    unittest.main()
