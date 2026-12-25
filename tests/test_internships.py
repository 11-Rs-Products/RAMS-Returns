"""Internships: reading listings, search conditions, fitting one around classes, and tracking an application."""
import unittest


import testing_env  # noqa: F401
from test_feeds import FeedTests, day

from rams.services import availability, internships, opportunities, pipeline, tasks
from rams.services.profile import save_profile
from rams.services.ranking import rank_student_opportunities


def listing(number, title, closes=5, job=None, cities=(), details="", **extra):
    return {"id": number, "title": title, "seo_url": f"https://unstop.com/internships/x-{number}", "status": "LIVE", "regn_open": 1,
            "region": "online", "organisation": {"name": "Acme"}, "details": details, "end_date": f"{day(closes)}T23:59:00+05:30",
            "filters": [{"type": "eligible", "name": "Undergraduate"}], "required_skills": [], "locations": [{"city": c} for c in cities],
            "jobDetail": {"type": "wfh", "timing": "part_time", "paid_unpaid": "paid", "min_salary": 5000, "max_salary": 8000, "currency": "fa-rupee",
                          "pay_in": "monthly", "show_salary": 1, **(job or {})},
            "regnRequirements": {"end_regn_dt": f"{day(closes)}T23:59:00+05:30", "min_team_size": 1, "max_team_size": 1}, **extra}


class ReadingTests(unittest.TestCase):
    def test_pay(self):
        pay = lambda **job: internships.read_details({"paid_unpaid": "paid", "pay_in": "monthly", "currency": "fa-rupee", **job}, "")["stipend"]
        self.assertEqual(pay(min_salary=5000, max_salary=12000), "₹5,000–₹12,000 a month")
        self.assertEqual(pay(min_salary=25000, max_salary=25000), "₹25,000 a month")
        self.assertEqual(pay(min_salary=5000, show_salary=0), "Paid, amount not stated")
        self.assertEqual(pay(paid_unpaid="unpaid"), "Unpaid")
        self.assertIsNone(internships.read_details({}, "")["stipend"])

    def test_hours_and_duration(self):
        read = lambda text: (internships.read_details({}, text)["weekly_hours"], internships.read_details({}, text)["duration"])
        self.assertEqual(read("Requires 8–12 hours per week. <b>Duration:</b> 3 months"), (12, "3 months"))
        self.assertEqual(read("Working Hours: Approximately 6 hours/day. Internship duration is 2-6 months."), (30, "2–6 months"))
        self.assertEqual(read("We reply within 24 hours. Founded 5 months ago."), (None, None))

    def test_fees(self):
        self.assertIn("6,000", internships.find_fee("Work with the team. A training fee of ₹6,000 is payable by candidates."))
        self.assertIsNotNone(internships.find_fee("A refundable security deposit applies."))
        for fine in ("No application, registration or training fee is required.", "We never charge a registration fee.", "Great team."):
            self.assertIsNone(internships.find_fee(fine), fine)


class InternshipTests(FeedTests):
    # Only the internship cases below; the shared hackathon tests run in test_feeds.
    def hunt(self, query):
        result = opportunities.discover_opportunities(query, "internship", db_path=self.db)
        return [s["title"] for s in result["saved"]]

    def save(self, **changes):
        base = {"title": "Python Intern", "opportunity_type": "internship", "organizer": "Acme", "registration_deadline": day(20).isoformat(),
                "commitment": "part_time", "work_mode": "remote", "stipend": "₹5,000 a month"}
        return opportunities.save_opportunity({**base, **changes}, self.db)["id"]

    def routine(self):
        availability.create_recurring_schedule("Sleep", "everyday", "23:00", "07:00", "sleep", db_path=self.db)
        availability.create_recurring_schedule("Lectures", "weekdays", "09:00", "13:00", "class", db_path=self.db)

    def test_office_jobs_are_not_called_online(self):
        self.unstop = [listing(1, "Data Intern", job={"type": "in_office"}, cities=["Pune", "Delhi"]), listing(2, "Closed Intern", closes=-1)]
        self.assertEqual(self.hunt("data"), ["Data Intern"])
        saved = opportunities.list_opportunities(db_path=self.db)[0]
        self.assertEqual((saved["is_online"], saved["location"], saved["work_mode"], saved["event_end_date"]), (0, "Pune, Delhi", "office", None))
        self.assertTrue(all("unstop" in url for url, _ in self.asked))  # Devpost has no internships

    def test_conditions_in_the_search(self):
        self.unstop = [listing(1, "Web Intern"), listing(2, "Web Trainee", job={"paid_unpaid": "unpaid"}), listing(3, "Web Associate", job={"timing": "full_time"}),
                       listing(4, "Web Designer", job={"type": "in_office"}, cities=["Bengaluru"]), listing(5, "Sales Intern")]
        self.assertEqual(self.hunt("paid remote part-time web"), ["Web Intern"])
        self.assertEqual(self.hunt("web in Bangalore"), ["Web Designer"])
        self.assertEqual(dict(self.asked[-1][1])["searchTerm"], "web")

    def test_says_which_condition_ruled_everything_out(self):
        self.unstop = [listing(1, "Web Intern", job={"timing": "full_time"}), listing(2, "Web Trainee", job={"timing": "full_time"})]
        result = opportunities.discover_opportunities("paid part time web", "internship", db_path=self.db)
        self.assertEqual((result["saved"], result["note"]), ([], "2 came close, but none are part time."))

    def test_business_development_is_not_web_development(self):
        self.unstop = [listing(1, "Business Development Intern", details="Manage our web pages"), listing(2, "Full Stack Web Developer")]
        self.assertEqual(self.hunt("web development"), ["Full Stack Web Developer"])

    def test_short_words_match_whole(self):
        self.unstop = [listing(1, "AI Intern"), listing(2, "Sales Intern", details="We aim high")]
        self.assertEqual(self.hunt("AI"), ["AI Intern"])

    def test_site_down_is_an_error_not_an_empty_result(self):
        self.unstop = OSError("down")
        self.assertFalse(opportunities.discover_opportunities("web", "internship", db_path=self.db)["success"])

    def test_refresh_keeps_job_details(self):
        self.unstop = [listing(1, "Data Intern", job={"type": "in_office"}, cities=["Pune"])]
        self.hunt("data")
        again = listing(1, "Data Intern", closes=9)
        del again["jobDetail"]  # the detail feed leaves it out
        self.detail = {"1": {**again, "locations": []}}
        opportunities.refresh_saved(self.db)
        saved = opportunities.list_opportunities(db_path=self.db)[0]
        self.assertEqual((saved["work_mode"], saved["location"], saved["stipend"], saved["is_online"]), ("office", "Pune", "₹5,000–₹8,000 a month", 0))
        self.assertEqual(saved["registration_deadline"], day(9).isoformat())

    def test_weekly_fit(self):
        one = self.save()
        self.assertEqual(pipeline.check_capacity(one, db_path=self.db)["weekly"]["verdict"], "unknown")
        self.routine()
        self.assertEqual(pipeline.check_capacity(one, db_path=self.db)["verdict"], "fits")
        self.assertEqual(pipeline.check_capacity(one, weekly_hours=70, db_path=self.db)["verdict"], "does_not_fit")
        full = self.save(title="Full", commitment="full_time")
        result = pipeline.check_capacity(full, db_path=self.db)
        self.assertEqual(result["verdict"], "does_not_fit")
        self.assertIn("20h of your classes", result["message"])
        fewer = pipeline.check_capacity(full, weekly_hours=20, db_path=self.db)
        self.assertEqual(fewer["verdict"], "tight")  # a guess of 20h must not turn a full-time job into a yes
        self.assertIn("listing says full time", fewer["message"])
        self.assertTrue(any("assumes 40" in w for w in result["warnings"]))

    def test_applying_and_following_up(self):
        one = self.save()
        self.assertTrue(pipeline.pursue(one, confirmed=True, db_path=self.db)["success"])
        added = tasks.list_tasks(db_path=self.db)
        self.assertEqual({t["title"] for t in added}, {"Python Intern at Acme: adapt CV and write a note", "Python Intern at Acme: apply"})
        self.assertTrue(all(t["due_at"] <= day(6).isoformat() for t in added))
        for name, stored in (("applied", "registered"), ("Interview", "in_progress"), ("offer", "submitted"), ("closed", "skipped")):
            self.assertIn(name.lower(), pipeline.set_stage(one, name, db_path=self.db)["message"])
            self.assertEqual(pipeline.get_pipeline(self.db)[0]["stage"], stored)
        with self.assertRaises(ValueError):
            pipeline.set_stage(one, "hired", db_path=self.db)

    def test_track_one_already_applied_for(self):
        one = self.save()
        self.assertIn("tracking", pipeline.pursue(one, already_registered=True, confirmed=True, db_path=self.db)["message"])
        self.assertEqual(tasks.list_tasks(db_path=self.db), [])
        self.assertEqual(pipeline.get_pipeline(self.db)[0]["stage"], "registered")

    def test_paid_ranks_above_unpaid_and_fees_rank_last(self):
        self.save(title="Fee", fee_warning="A training fee of ₹6,000 is payable.")
        self.save(title="Unpaid", stipend="Unpaid")
        self.save(title="Paid")
        ranked = rank_student_opportunities(active_only=True, db_path=self.db)["ranked_opportunities"]
        titles = {o["id"]: o["title"] for o in opportunities.list_opportunities(db_path=self.db)}
        self.assertEqual([titles[r["opportunity_id"]] for r in ranked], ["Paid", "Unpaid", "Fee"])

    def test_names_only_the_skills_you_lack(self):
        save_profile({"skills": "Python"}, db_path=self.db)
        self.save(required_skills="Python, Version Control (Git, SVN), React, Docker, SQL, Figma, Excel")
        text = str(rank_student_opportunities(active_only=True, db_path=self.db)["ranked_opportunities"])
        self.assertIn("not in your profile: Version Control (Git, SVN), React, Docker, SQL and 2 more.", text)


# Reuse FeedTests' fake sites without running its tests a second time.
for _name in [n for n in dir(FeedTests) if n.startswith("test_")]:
    setattr(InternshipTests, _name, None)
del FeedTests


if __name__ == "__main__":
    unittest.main()
