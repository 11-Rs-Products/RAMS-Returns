"""Import, reminders and learned pace."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import testing_env  # noqa: F401

from rams.ai import document_reader
from rams.db import init_db
from rams.services import availability, importer, opportunities, pace, pipeline, planning, reminders, tasks
from rams.services.settings import save_settings
from rams.timeutil import today_local


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "t.db"
        init_db(db_path=self.db)

    def day(self, n):
        return today_local() + timedelta(days=n)


def calendar(*events):
    return "BEGIN:VCALENDAR\r\n" + "".join("BEGIN:VEVENT\r\n" + "\r\n".join(e) + "\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR\r\n"


class ImportTests(Base):
    def test_weekly_classes_from_a_calendar(self):
        found = importer.parse_ics(calendar(
            ["SUMMARY:Physics\\, group A", "DTSTART;TZID=Asia/Kolkata:20260907T090000", "DTEND;TZID=Asia/Kolkata:20260907T103000", "RRULE:FREQ=WEEKLY;BYDAY=MO,WE"],
            ["SUMMARY:Finished course", "DTSTART:20200106T090000", "DTEND:20200106T100000", "RRULE:FREQ=WEEKLY;UNTIL=20200501T000000Z"]))
        with patch.dict("os.environ", {"RAMS_TIMEZONE": "Asia/Kolkata"}):
            self.assertEqual(len(found["classes"]), 1)
        self.assertEqual((found["classes"][0]["name"], found["classes"][0]["days"]), ("Physics, group A", ["monday", "wednesday"]))

    def test_utc_times_become_local(self):
        with patch.dict("os.environ", {"RAMS_TIMEZONE": "Asia/Kolkata"}):
            found = importer.parse_ics(calendar(["SUMMARY:Lab", f"DTSTART:{self.day(2):%Y%m%d}T043000Z", f"DTEND:{self.day(2):%Y%m%d}T063000Z"]))
        self.assertEqual((found["events"][0]["start_time"], found["events"][0]["end_time"]), ("10:00", "12:00"))

    def test_separately_exported_lectures_become_one_class(self):
        lecture = [["SUMMARY:Maths", f"DTSTART:{self.day(1 + 7 * w):%Y%m%d}T110000", f"DTEND:{self.day(1 + 7 * w):%Y%m%d}T120000"] for w in range(4)]
        found = importer.parse_ics(calendar(*lecture))
        self.assertEqual((len(found["classes"]), len(found["events"])), (1, 0))

    def test_deadlines_become_tasks_and_past_items_are_left_out(self):
        found = importer.parse_ics(calendar(
            ["SUMMARY:Essay is due", f"DTSTART:{self.day(4):%Y%m%d}T235900", f"DTEND:{self.day(4):%Y%m%d}T235900"],
            ["SUMMARY:Old quiz", f"DTSTART;VALUE=DATE:{self.day(-4):%Y%m%d}"]))
        self.assertEqual([(t["title"], t["due_date"]) for t in found["tasks"]], [("Essay is due", self.day(4).isoformat())])

    def test_not_a_calendar(self):
        with self.assertRaises(ValueError):
            importer.parse_ics("hello")

    def test_saving_twice_adds_nothing_and_bad_rows_are_reported(self):
        rows = {"classes": [{"name": "Physics", "days": "Mon, Wed", "start_time": "9:00", "end_time": "10:30"}, {"name": "Broken", "days": "Someday", "start_time": "9:00", "end_time": "10:00"}],
                "events": [{"name": "Exam", "date": self.day(9), "start_time": "10:00", "end_time": "12:00"}],
                "tasks": [{"title": "Essay", "due_date": self.day(5), "hours": 3, "priority": "high"}]}
        first = importer.save(rows, self.db)
        self.assertEqual((first["classes"], first["events"], first["tasks"], len(first["problems"])), (1, 1, 1, 1))
        again = importer.save(rows, self.db)
        self.assertEqual((again["classes"], again["events"], again["tasks"], again["already_there"]), (0, 0, 0, 3))
        self.assertEqual(tasks.list_tasks(db_path=self.db)[0]["estimated_minutes"], 180)
        self.assertEqual(availability.list_recurring_schedules(db_path=self.db)[0]["days_list"], ["monday", "wednesday"])

    def test_ai_rows_are_checked(self):
        found = document_reader.clean("<think>{}</think>```json\n" + json.dumps({
            "classes": [{"name": "Bio", "days": ["Tue"], "start_time": "14:00", "end_time": "15:00"}, {"name": "No time", "days": ["Tue"], "start_time": "later", "end_time": ""}],
            "events": [{"name": "Past exam", "date": "2020-01-01", "start_time": "09:00", "end_time": "10:00"}],
            "tasks": [{"title": "Report", "due_date": "soon", "hours": None}, {"title": ""}]}) + "\n```")
        self.assertEqual([c["name"] for c in found["classes"]], ["Bio"])
        self.assertEqual(found["events"], [])
        self.assertEqual([(t["title"], t["due_date"], t["hours"]) for t in found["tasks"]], [("Report", None, 2.0)])


class ReminderTests(Base):
    now = datetime(2027, 1, 6, 6, 0)  # a Wednesday, early

    def plan(self):
        tasks.create_task("Essay", estimated_minutes=60, db_path=self.db)
        plan = planning.generate_weekly_plan("this week", db_path=self.db, now=self.now)
        planning.activate_plan(plan["plan_id"], db_path=self.db)
        return plan["sessions"][0]

    def test_a_session_is_announced_once(self):
        session = self.plan()
        start = datetime.fromisoformat(f"{session['date']}T{session['start_time']}")
        self.assertEqual(reminders.due_reminders(start - timedelta(minutes=30), 10, self.db), [])
        with patch.object(reminders, "send", return_value=True) as send, patch.object(reminders, "supported", return_value=True):
            self.assertEqual(reminders.check(start - timedelta(minutes=8), self.db), 1)
            self.assertEqual(reminders.check(start - timedelta(minutes=7), self.db), 0)
        self.assertEqual(send.call_args.args[0], "Essay")
        self.assertIn("8 min", send.call_args.args[1])

    def test_one_morning_summary(self):
        tasks.create_task("Lab report", due_at="2027-01-06", db_path=self.db)
        tasks.create_task("Quiz", due_at="2027-01-07", db_path=self.db)
        tasks.create_task("Far away", due_at="2027-02-07", db_path=self.db)
        hack = opportunities.add_own({"title": "Big Hack", "opportunity_type": "hackathon", "registration_deadline": "2027-01-08"}, self.db)
        pipeline.set_stage(hack["id"], "interested", db_path=self.db)
        self.assertEqual(reminders.due_reminders(self.now, 10, self.db), [])  # too early in the day
        summary = reminders.due_reminders(self.now.replace(hour=9), 10, self.db)
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["body"], "Due today: Lab report. Due tomorrow: Quiz. Registration closes soon: Big Hack.")

    def test_turned_off(self):
        tasks.create_task("Lab report", due_at="2027-01-06", db_path=self.db)
        save_settings({"reminders": False}, self.db)
        with patch.object(reminders, "send") as send, patch.object(reminders, "supported", return_value=True):
            reminders.check(self.now.replace(hour=9), self.db)
        send.assert_not_called()

    def test_text_is_never_run_as_code(self):
        nasty = '" & do shell script "touch /tmp/x" & "'
        with patch.object(reminders.platform, "system", return_value="Darwin"), patch.object(reminders.subprocess, "run") as run:
            reminders.send(nasty, nasty)
        command = run.call_args.args[0]
        self.assertEqual(command[-2:], [nasty, nasty])
        self.assertFalse(any(nasty in part for part in command[:-2]))


class PaceTests(Base):
    def finish(self, guess, took):
        task = tasks.create_task(f"T{guess}-{took}", estimated_minutes=guess, db_path=self.db)["id"]
        tasks.complete_task(task, db_path=self.db)
        tasks.set_actual_time(task, took, db_path=self.db)

    def test_pace_needs_evidence_and_ignores_one_odd_task(self):
        self.finish(60, 90)
        self.finish(100, 150)
        self.assertEqual(pace.get_pace(self.db)["factor"], 1.0)
        self.finish(60, 600)
        self.assertEqual(pace.get_pace(self.db), {"factor": 1.5, "count": 3, "known": True})

    def test_plans_use_the_pace_only_when_asked(self):
        for guess in (60, 120, 180):
            self.finish(guess, guess * 2)
        tasks.create_task("Essay", estimated_minutes=60, db_path=self.db)
        minutes = lambda: sum(planning._open_tasks_and_remaining(self.db)[1].values())
        self.assertEqual(minutes(), 60)
        save_settings({"use_pace": True}, self.db)
        self.assertEqual(minutes(), 120)


if __name__ == "__main__":
    unittest.main()
