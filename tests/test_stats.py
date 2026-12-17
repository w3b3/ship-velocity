import datetime as dt
import sys
import unittest
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import shipvelocity as sv  # noqa: E402

TZ = ZoneInfo("America/New_York")


def pr(repo, n, ts, title="Ship it"):
    return {"repo": repo, "number": n, "title": title, "merged_at": ts, "created_at": ts}


class StatsTest(unittest.TestCase):
    def test_days_use_local_time(self):
        # 02:00 UTC on Jan 2 is still Jan 1 in New York
        prs = [pr("a/x", 1, "2026-01-02T02:00:00Z"), pr("a/x", 2, "2026-01-02T15:00:00Z")]
        s = sv.compute(prs, [], TZ, dt.date(2026, 1, 2), 30, None)
        self.assertEqual(s["all_time"]["start"], "2026-01-01")
        self.assertEqual(s["all_time"]["active_days"], 2)
        self.assertEqual(s["best_day"]["prs"], 1)

    def test_rates_and_streak(self):
        prs = [pr("a/x", i, f"2026-03-0{d}T15:00:00Z") for i, d in enumerate([1, 1, 1, 2, 4, 4])]
        s = sv.compute(prs, [{"date": "2026-03-01T15:00:00Z", "ai": True},
                             {"date": "2026-03-02T15:00:00Z", "ai": False}],
                       TZ, dt.date(2026, 3, 4), 30, None)
        a = s["all_time"]
        self.assertEqual((a["prs"], a["calendar_days"], a["active_days"]), (6, 4, 3))
        self.assertEqual(a["per_active_day"], 2.0)
        self.assertEqual(a["per_calendar_day"], 1.5)
        self.assertEqual(s["longest_streak"]["days"], 2)
        self.assertEqual(s["commits"]["ai_share"], 0.5)
        self.assertEqual(s["top_days"][0]["date"], "2026-03-01")

    def test_ai_trailer(self):
        self.assertTrue(sv.AI_COAUTHOR.search("fix\n\nCo-Authored-By: Claude <noreply@anthropic.com>"))
        self.assertFalse(sv.AI_COAUTHOR.search("fix\n\nCo-authored-by: Jane <jane@example.com>"))

    def test_demo_renders(self):
        prs, commits = sv.demo_data(dt.date(2026, 12, 16))
        s = sv.compute(prs, commits, TZ, dt.date(2026, 12, 16), 90, Counter(code=900, tests=100))
        page = sv.carousel_html(s, sv.argparse.Namespace(
            name="Ada", handle="ada", role="", how_title="I build with AI agents.",
            cta="Comment SCRIPT", cta_sub="and I'll send it.", pitch=""))
        self.assertEqual(page.count('class="frame"'), 8)
        self.assertIn("10% of all new lines", page)


if __name__ == "__main__":
    unittest.main()
