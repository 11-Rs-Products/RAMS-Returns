"""Study habits: when and how much a student studies, and everything that must follow them."""
from __future__ import annotations

import testing_env  # noqa: F401  isort:skip
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from rams.ai.context import build_availability_context_block
from rams.ai.runtime import execute_model_tool
from rams.db import init_db
from rams.services import habits, internships, planning
from rams.services.availability import create_one_time_commitment, create_recurring_schedule
from rams.services.planning import _hhmm_to_min
from rams.services.tasks import create_task

MONDAY = datetime(2030, 1, 7, 6, 0, tzinfo=timezone.utc)
NIGHT_OWL = {"study_start": "18:00", "study_end": "02:00"}


class HabitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        change = patch("rams.db.DEFAULT_DB_PATH", Path(folder.name) / "habits.db")
        change.start()
        self.addCleanup(change.stop)
        init_db()

    def plan(self, now=MONDAY, **options):
        return planning.generate_weekly_plan("this week", now=now, **options)

    def test_wrong_values_are_refused_and_nothing_is_saved(self):
        for wrong in ({"study_start": "late"}, {"study_end": "07:00"}, {"study_hours": 0}, {"study_hours": 30}, {"session_minutes": 5},
                      {"break_minutes": -1}, {"days_off": ["someday"]}, {"days_off": list(planning.ORDERED_WEEKDAYS)}, {"provider": "x"}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                habits.save_habits({"session_minutes": 45, **wrong})
        self.assertFalse(habits.are_set())

    def test_plans_follow_every_habit(self):
        habits.save_habits({"study_start": "17:00", "study_end": "21:00", "study_hours": 2, "session_minutes": 45, "break_minutes": 10, "days_off": ["Tuesday"]})
        create_task("Thesis", estimated_minutes=900)
        sessions = self.plan()["sessions"]
        self.assertEqual({s["date"][-2:] for s in sessions}, {"07", "09", "10", "11", "12", "13"})
        for s in sessions:
            self.assertTrue("17:00" <= s["start_time"] < s["end_time"] <= "21:00" and s["duration_minutes"] <= 45, s)
        self.assertEqual(sum(s["duration_minutes"] for s in sessions if s["date"].endswith("07")), 120)

    def test_studying_past_midnight(self):
        habits.save_habits({**NIGHT_OWL, "study_hours": 3})
        create_task("Thesis", estimated_minutes=600)
        sessions = self.plan()["sessions"]
        # The evening is used before the small hours, and midday never is.
        self.assertTrue(all(s["start_time"] >= "18:00" for s in sessions), sessions)
        create_recurring_schedule("Shift", list(planning.ORDERED_WEEKDAYS), "17:00", "23:59", "work")
        sessions = self.plan()["sessions"]
        self.assertTrue(sessions)
        self.assertTrue(all(s["end_time"] <= "02:00" for s in sessions), sessions)

    def test_a_day_off_includes_its_night(self):
        habits.save_habits({**NIGHT_OWL, "study_hours": 16, "days_off": ["saturday"]})
        create_task("Endless", estimated_minutes=6000)
        sessions = self.plan()["sessions"]
        saturday = [s["start_time"] for s in sessions if s["date"] == "2030-01-12"]
        sunday = [s["start_time"] for s in sessions if s["date"] == "2030-01-13"]
        self.assertTrue(saturday and all(t < "02:00" for t in saturday), saturday)  # Friday night runs into Saturday
        self.assertTrue(sunday and all(t >= "18:00" for t in sunday), sunday)

    def test_time_set_aside_for_study_counts_outside_the_usual_hours(self):
        habits.save_habits({"study_start": "18:00", "study_end": "20:00", "days_off": ["sunday"]})
        create_one_time_commitment("Library", "2030-01-13", "05:00", "06:30")
        with patch.object(planning, "list_one_time_commitments", return_value=[
                {"date": "2030-01-13", "start_time": "05:00", "end_time": "06:30", "treat_as": "study", "activity_name": "Library"}]):
            create_task("Endless", estimated_minutes=6000)
            sunday = [(s["start_time"], s["end_time"]) for s in self.plan()["sessions"] if s["date"] == "2030-01-13"]
        self.assertEqual(sunday, [("05:00", "06:30")])

    def test_random_habits_never_break_their_own_rules(self):
        dice = random.Random(5)
        for number in range(40):
            clock = [f"{dice.randrange(24):02d}:{dice.choice(('00', '30'))}" for _ in range(2)]
            if clock[0] == clock[1]:
                continue
            mine = habits.save_habits({"study_start": clock[0], "study_end": clock[1], "study_hours": dice.choice([1, 3, 8]), "session_minutes": dice.choice([25, 60, 120]),
                                       "days_off": dice.sample(planning.ORDERED_WEEKDAYS, dice.randrange(4))})
            create_task(f"Work {number}", estimated_minutes=dice.randrange(30, 900), due_at=f"2030-01-{dice.randrange(8, 20):02d}")
            now = MONDAY + timedelta(hours=dice.randrange(60))
            by_day = {}
            for s in self.plan(now)["sessions"]:
                day = datetime.fromisoformat(s["date"])
                start = _hhmm_to_min(s["start_time"])
                self.assertTrue(any(a <= start and start + s["duration_minutes"] <= b for a, b in habits.study_windows(day.weekday(), mine)), (mine, s))
                self.assertLessEqual(s["duration_minutes"], mine["session_minutes"])
                self.assertGreaterEqual((s["date"], s["start_time"]), (now.date().isoformat(), now.strftime("%H:%M") if day.date() == now.date() else ""))
                by_day[s["date"]] = by_day.get(s["date"], 0) + s["duration_minutes"]
            self.assertLessEqual(max(by_day.values(), default=0), mine["study_hours"] * 60)

    def test_what_now_respects_study_hours(self):
        habits.save_habits({"study_start": "17:00", "study_end": "21:00", "days_off": ["tuesday"]})
        self.assertIn("first task", planning.what_now(now=MONDAY)["reason"])
        create_task("Essay", due_at="2030-01-20", estimated_minutes=300)
        early = planning.what_now(now=MONDAY)
        self.assertEqual((early["action"], early["until"]), ("rest", "17:00"))
        evening = planning.what_now(now=MONDAY.replace(hour=20, minute=30))
        self.assertEqual((evening["action"], evening["minutes"]), ("task", 30))
        self.assertIn("on Wednesday at 17:00", planning.what_now(now=MONDAY.replace(hour=22))["reason"])
        create_task("Due this morning", due_at="2030-01-07T09:00:00+00:00", estimated_minutes=300)
        with patch.dict("os.environ", {"RAMS_TIMEZONE": "UTC"}):
            urgent = planning.what_now(now=MONDAY)
        self.assertEqual((urgent["action"], urgent["title"], urgent["minutes"]), ("task", "Due this morning", 90))

    def test_time_checks_use_the_same_hours(self):
        create_recurring_schedule("Class", ["monday"], "09:00", "10:00", "class")
        habits.save_habits({"study_start": "17:00", "study_end": "20:00", "study_hours": 2, "days_off": ["sunday"]})
        self.assertEqual(internships.typical_week()["free"], 12)
        self.assertEqual(planning.upcoming_free_minutes(now=MONDAY), 12 * 60)
        self.assertEqual(planning.simulate_extra_work([], MONDAY.date() + timedelta(days=6), now=MONDAY)["available_minutes"], 12 * 60)

    def test_chat_can_change_habits(self):
        result = str(execute_model_tool("set_study_habits", {"study_from": "20:00", "study_until": "01:00", "days_off": ["Sunday"]}))
        self.assertIn("20:00 to 01:00", result)
        self.assertEqual(habits.get_habits()["session_minutes"], 90)
        self.assertIn("no Sundays", build_availability_context_block())
        # One AI sends the days as plain text.
        for text, days in (("saturday", ["saturday"]), ("Sat and Sun", ["saturday", "sunday"]), ("none", [])):
            execute_model_tool("set_study_habits", {"days_off": text})
            self.assertEqual(habits.get_habits()["days_off"], days)
        self.assertIn("not a time", str(execute_model_tool("set_study_habits", {"study_from": "evening"})))


if __name__ == "__main__":
    unittest.main()
