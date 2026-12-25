"""Hackathon search. The replies are shortened copies of what Unstop and Devpost really send."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import testing_env  # noqa: F401

from rams.db import init_db
from rams.services import hackathon_feeds as feeds
from rams.services import opportunities
from rams.services.ranking import rank_student_opportunities
from rams.timeutil import today_local


def day(n):
    return today_local() + timedelta(days=n)


def unstop(number, title, closes, **extra):
    return {"id": number, "title": title, "seo_url": f"https://unstop.com/hackathons/x-{number}", "status": "LIVE", "regn_open": 1,
            "region": "online", "organisation": {"name": "Org"}, "details": "<p>Build &amp; ship</p>",
            "filters": [{"type": "eligible", "name": "Undergraduate"}, {"type": "category", "name": "Coding"}],
            "required_skills": [{"skill_name": "Python"}],
            "regnRequirements": {"end_regn_dt": f"{closes}T23:59:00+05:30", "min_team_size": 1, "max_team_size": 4, "reg_status": "STARTED"}, **extra}


def devpost(name, start, end, **extra):
    return {"title": name, "url": f"https://{name.lower()}.devpost.com/", "open_state": "open", "themes": [{"name": "Machine Learning/AI"}],
            "displayed_location": {"location": "Online"}, "organization_name": "Org",
            "submission_period_dates": f"{start:%b %d, %Y} - {end:%b %d, %Y}", **extra}


class FeedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "t.db"
        init_db(db_path=self.db)
        self.unstop, self.devpost, self.detail, self.asked = [], [], {}, []
        fake = patch.object(feeds, "_get", side_effect=self.reply)
        fake.start()
        self.addCleanup(fake.stop)
        quiet = patch.object(feeds.time, "sleep")
        quiet.start()
        self.addCleanup(quiet.stop)

    def reply(self, url, params=None):
        self.asked.append((url, params))
        if "/competition/" in url:
            return {"data": {"competition": self.detail[url.rsplit("/", 1)[-1]]}}
        rows = self.unstop if "unstop" in url else self.devpost
        if isinstance(rows, Exception):
            raise rows
        return {"data": {"data": rows}} if "unstop" in url else {"hackathons": rows}

    def find(self, query="AI hackathons"):
        return opportunities.discover_opportunities(query, "hackathon", db_path=self.db)

    def test_only_open_hackathons_are_saved(self):
        self.unstop = [unstop(1, "Open AI", day(5)), unstop(2, "Old AI", day(-1)), unstop(3, "Finished AI", day(9), status="FINISHED")]
        self.devpost = [devpost("Soon", day(-5), day(3)), devpost("Over", day(-9), day(-2))]
        result = self.find()
        self.assertEqual({s["title"] for s in result["saved"]}, {"Open AI", "Soon"})
        self.assertEqual(len(result["skipped"]), 3)

    def test_details_are_read(self):
        self.unstop, self.devpost = [unstop(1, "Open AI", day(5))], [devpost("Soon", day(-5), day(3))]
        first, second = self.find()["saved"]
        self.assertEqual((first["registration_deadline"], first["team_size_rules"], first["required_skills"], first["description"]),
                         (day(5).isoformat(), "1 to 4", "Python", "Build & ship"))
        self.assertEqual(first["eligible_education_levels"], "Undergraduate")
        self.assertEqual(second["submission_deadline"], day(3).isoformat())

    def test_a_midnight_deadline_is_the_day_before(self):
        with patch.dict("os.environ", {"RAMS_TIMEZONE": "Asia/Kolkata"}):
            self.assertEqual(feeds._day("2026-12-27T00:00:00+05:30", closing=True), "2026-12-26")
            self.assertEqual(feeds._day("2026-12-27T23:59:00+05:30", closing=True), "2026-12-27")

    def test_devpost_period_forms(self):
        self.assertEqual(feeds._devpost_period("Dec 20 - 27, 2026"), ["2026-12-20", "2026-12-27"])
        self.assertEqual(feeds._devpost_period("Dec 01, 2026 - Jan 25, 2027"), ["2026-12-01", "2027-01-25"])
        self.assertEqual(feeds._devpost_period("Nov 01 - Dec 26, 2026"), ["2026-11-01", "2026-12-26"])
        self.assertEqual(feeds._devpost_period("Feb 06, 2027"), ["2027-02-06", "2027-02-06"])
        self.assertEqual(feeds._devpost_period(""), [None, None])

    def test_search_words(self):
        self.assertEqual(feeds.keywords("online AI hackathons for students"), ["ai"])
        self.find("hackathons")
        self.assertNotIn("searchTerm", dict(self.asked[0][1]))  # Unstop fails on an empty one

    def test_one_site_down_still_gives_the_other(self):
        self.unstop, self.devpost = OSError("down"), [devpost("Soon", day(-5), day(3))]
        result = self.find()
        self.assertEqual((len(result["saved"]), result["unreachable"]), (1, ["Unstop"]))

    def test_both_down_is_reported(self):
        self.unstop = self.devpost = OSError("down")
        with patch.dict("os.environ", {"BRAVE_SEARCH_API_KEY": ""}):
            self.assertFalse(self.find()["success"])

    def test_refresh_closes_finished_and_follows_moved_deadlines(self):
        self.unstop = [unstop(1, "Will close", day(5)), unstop(2, "Will extend", day(5))]
        self.find()
        self.detail = {"1": unstop(1, "Will close", day(5), status="FINISHED"), "2": unstop(2, "Will extend", day(12))}
        self.assertEqual(opportunities.refresh_saved(self.db), {"checked": 2, "closed": 1, "failed": 0})
        ranked = rank_student_opportunities(active_only=True, db_path=self.db)["ranked_opportunities"]
        self.assertEqual(len(ranked), 1)
        self.assertEqual(opportunities.get_opportunity(ranked[0]["opportunity_id"], self.db)["registration_deadline"], day(12).isoformat())

    def test_old_web_results_are_not_ranked(self):
        opportunities.save_opportunity({"title": "10 best hackathons", "opportunity_type": "hackathon", "source_url": "https://blog.example.com/best",
                                        "registration_deadline": day(30).isoformat()}, self.db)
        opportunities.add_own({"title": "My college hack", "opportunity_type": "hackathon", "source_url": "https://college.example.com/hack",
                               "registration_deadline": day(30).isoformat()}, self.db)
        ranked = rank_student_opportunities(active_only=True, db_path=self.db)["ranked_opportunities"]
        self.assertEqual(len(ranked), 1)


if __name__ == "__main__":
    unittest.main()
