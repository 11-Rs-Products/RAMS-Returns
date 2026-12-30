"""Calendar sync: events are read correctly, kept up to date, planned around, and the private link stays private."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

import testing_env  # noqa: F401
from test_assist import calendar

from rams.ai.runtime import execute_model_tool
from rams.db import init_db
from rams.services import availability, calendar_sync, planning, tasks
from rams.services.data_export import export_json
from rams.timeutil import today_local

LINK = "https://calendar.google.com/calendar/ical/me%40example.com/private-s3cret/basic.ics"
MONDAY = date(2027, 3, 1)


def event(name, start, end, *extra, uid="a"):
    return [f"SUMMARY:{name}", f"DTSTART{start}", f"DTEND{end}", f"UID:{uid}@google.com", *extra]


class ReadingTests(unittest.TestCase):
    def setUp(self):
        zone = patch("rams.services.importer.get_configured_timezone", return_value=ZoneInfo("Asia/Kolkata"))
        zone.start()
        self.addCleanup(zone.stop)

    def read(self, *events, days=13):
        found, self.whole_days = calendar_sync.read_events(calendar(*events), MONDAY, MONDAY + timedelta(days=days))
        return sorted(found, key=lambda e: e[1:])

    def dates(self, *events, **kwargs):
        return [e[1][5:] for e in self.read(*events, **kwargs)]

    def test_time_zones_and_midnight(self):
        self.assertEqual(self.read(event("Call", ":20270302T043000Z", ":20270302T053000Z")), [("Call", "2027-03-02", "10:00", "11:00")])
        self.assertEqual(self.read(event("Party", ";TZID=Asia/Kolkata:20270302T220000", ";TZID=Asia/Kolkata:20270303T010000")),
                         [("Party", "2027-03-02", "22:00", "23:59"), ("Party", "2027-03-03", "00:00", "01:00")])

    def test_repeats_with_cancelled_and_moved_dates(self):
        series = event("Lab", ";TZID=Asia/Kolkata:20260105T140000", ";TZID=Asia/Kolkata:20260105T160000", "RRULE:FREQ=WEEKLY;BYDAY=MO,TH",
                       "EXDATE;TZID=Asia/Kolkata:20270304T140000")
        moved = event("Lab", ";TZID=Asia/Kolkata:20270309T100000", ";TZID=Asia/Kolkata:20270309T120000", "RECURRENCE-ID;TZID=Asia/Kolkata:20270308T140000")
        self.assertEqual(self.dates(series, moved), ["03-01", "03-09", "03-11"])
        self.assertEqual(self.dates(series, moved + ["STATUS:CANCELLED"]), ["03-01", "03-11"])

    def test_repeats_end_when_they_should(self):
        start, end = ";TZID=Asia/Kolkata:20270301T090000", ";TZID=Asia/Kolkata:20270301T100000"
        self.assertEqual(self.dates(event("A", start, end, "RRULE:FREQ=DAILY;UNTIL=20270303T033000Z")), ["03-01", "03-02", "03-03"])
        self.assertEqual(self.dates(event("A", start, end, "RRULE:FREQ=DAILY;UNTIL=20270302")), ["03-01", "03-02"])
        self.assertEqual(self.dates(event("A", start, end, "RRULE:FREQ=DAILY;COUNT=2")), ["03-01", "03-02"])
        self.assertEqual(self.dates(event("A", start, end, "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO"), days=15), ["03-01", "03-15"])
        for broken in ("RRULE:FREQ=DAILY;INTERVAL=0", "RRULE:FREQ=SECONDLY"):
            self.assertEqual(self.dates(event("A", start, end, broken)), ["03-01"])

    def test_summer_time_abroad(self):
        # 09:00 in New York is 19:30 in India until 14 March 2027, then 18:30.
        rows = self.read(event("Call", ";TZID=America/New_York:20270108T090000", ";TZID=America/New_York:20270108T100000", "RRULE:FREQ=WEEKLY"), days=20)
        self.assertEqual([(r[1][5:], r[2]) for r in rows], [("03-05", "19:30"), ("03-12", "19:30"), ("03-19", "18:30")])

    def test_what_does_not_make_you_busy(self):
        times = ":20270302T043000Z", ":20270302T053000Z"
        text = calendar(event("Maybe", *times, "TRANSP:TRANSPARENT"), event("Off", *times, "STATUS:CANCELLED"),
                        event("No thanks", *times, "ATTENDEE;PARTSTAT=DECLINED;CN=Me:mailto:me@example.com"),
                        ["SUMMARY:Study: Maths", "DTSTART:20270302T043000Z", "DTEND:20270302T053000Z", "UID:rams-session-4@rams.local"],
                        event("Birthday", ";VALUE=DATE:20270302", ";VALUE=DATE:20270303"),
                        event("Yes", *times, "ATTENDEE;PARTSTAT=DECLINED;CN=Other:mailto:other@example.com"))
        text = text.replace("BEGIN:VCALENDAR\r\n", "BEGIN:VCALENDAR\r\nX-WR-CALNAME:me@example.com\r\n")
        found, whole_days = calendar_sync.read_events(text, MONDAY, MONDAY + timedelta(days=6))
        self.assertEqual(([e[0] for e in found], whole_days), (["Yes"], 1))

    def test_a_broken_event_does_not_stop_the_rest(self):
        self.assertEqual(self.dates(event("Bad", ":soon", ":later"), event("Good", ":20270302T043000Z", ":20270302T053000Z")), ["03-02"])


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = Path(folder.name) / ".env"
        self.env.write_text("GEMINI_API_KEY=keep-me\n")
        self.day = today_local() + timedelta(days=1)
        for change in (patch("rams.db.DEFAULT_DB_PATH", Path(folder.name) / "c.db"), patch.object(calendar_sync, "ENV_FILE", self.env),
                       patch.dict(os.environ, {"CALENDAR_ICS_URL": ""}), patch.object(calendar_sync, "_fetch", side_effect=self.fetch)):
            change.start()
            self.addCleanup(change.stop)
        init_db()
        self.page = self.busy("Dentist", "1000", "1100")

    def fetch(self, link):
        if isinstance(self.page, Exception):
            raise self.page
        return self.page.encode()

    def busy(self, name, start, end, day=None):
        day = day or self.day
        return calendar(event(name, f":{day:%Y%m%d}T{start}00", f":{day:%Y%m%d}T{end}00"))

    def names(self):
        return [c["activity_name"] for c in availability.list_one_time_commitments()]

    def test_connect_follow_changes_and_disconnect(self):
        availability.create_one_time_commitment("Typed by me", self.day.isoformat(), "15:00", "16:00")
        self.assertEqual(calendar_sync.connect(LINK)["added"], 1)
        self.assertEqual(self.names(), ["Dentist", "Typed by me"])
        self.assertEqual(calendar_sync.sync(), {"events": 1, "added": 0, "removed": 0, "whole_days": 0})
        self.page = self.busy("Dentist", "1200", "1300")
        calendar_sync.sync()
        self.assertEqual([c["start_time"] for c in availability.list_one_time_commitments()], ["12:00", "15:00"])
        calendar_sync.disconnect()
        self.assertEqual((self.names(), calendar_sync.links()), (["Typed by me"], []))
        self.assertEqual(self.env.read_text(), "GEMINI_API_KEY=keep-me\n")

    def test_the_link_is_kept_private(self):
        with patch.object(calendar_sync, "build_opener"):
            calendar_sync.connect(LINK)
        self.assertIn("s3cret", self.env.read_text())
        self.assertNotIn("s3cret", export_json())
        for problem in (HTTPError(LINK, 404, "Not found", {}, None), HTTPError(LINK, 500, "Oops", {}, None), URLError(f"no route to {LINK}")):
            self.page = problem
            with self.assertRaises(ValueError) as caught:
                calendar_sync.sync()
            self.assertNotIn("s3cret", str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_a_failed_sync_keeps_what_was_there(self):
        calendar_sync.connect(LINK)
        self.page = URLError("offline")
        with self.assertRaises(ValueError):
            calendar_sync.sync()
        self.assertEqual(self.names(), ["Dentist"])
        self.assertIn("could not be reached", calendar_sync.status()["error"])

    def test_wrong_links_are_explained_and_not_saved(self):
        for link in ("", "hello", "http://calendar.google.com/x/basic.ics", "https://calendar.google.com/calendar/u/0/r"):
            with self.assertRaises(ValueError):
                calendar_sync.connect(link)
        self.page = "<html>Sign in</html>"
        with self.assertRaises(ValueError):
            calendar_sync.connect(LINK)
        self.assertEqual(calendar_sync.links(), [])
        self.assertEqual(calendar_sync.check_link("webcal://example.com/a.ics"), "https://example.com/a.ics")

    def test_a_refused_link_says_what_is_wrong_with_it(self):
        self.page = HTTPError(LINK, 404, "Not found", {}, None)
        for link, expected in ((LINK.replace("private-s3cret", "public"), "public address"), (LINK.replace("private-s3cret/", ""), "missing"),
                               (LINK, "Reset"), ("https://example.com/a.ics", "copy it again")):
            with self.assertRaises(ValueError) as caught:
                calendar_sync.connect(link)
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("example.com", str(caught.exception))
        self.assertEqual(calendar_sync.links(), [])

    def test_plans_avoid_the_calendar(self):
        start = today_local()
        self.page = calendar(event("Busy", f":{start:%Y%m%d}T000000", f":{start:%Y%m%d}T200000", "RRULE:FREQ=DAILY"))
        calendar_sync.connect(LINK)
        tasks.create_task("Essay", estimated_minutes=600)
        sessions = planning.generate_weekly_plan()["sessions"]
        self.assertTrue(sessions)
        for s in sessions:
            self.assertGreaterEqual(s["start_time"], "20:00")

    def test_a_new_event_on_a_study_session_is_reported(self):
        now = datetime.combine(today_local(), datetime.min.time()).replace(hour=6)
        tasks.create_task("Essay", estimated_minutes=60)
        plan = planning.generate_weekly_plan(week_start_date="this week", now=now)
        planning.activate_plan(plan["plan_id"])
        session = plan["sessions"][0]
        self.assertEqual(planning.get_clashing_sessions(now=now), [])
        self.page = self.busy("Exam", session["start_time"].replace(":", ""), "2300", date.fromisoformat(session["date"]))
        calendar_sync.connect(LINK)
        self.assertEqual([c["clashes_with"] for c in planning.get_clashing_sessions(now=now)], ["Exam"])
        again = planning.replan_week(now=now)
        planning.activate_plan(again["plan_id"])
        self.assertEqual(planning.get_clashing_sessions(now=now), [])

    def test_calendar_events_are_changed_in_the_calendar(self):
        calendar_sync.connect(LINK)
        number = availability.list_one_time_commitments()[0]["id"]
        for tool, args in (("update_one_time_commitment", {"commitment_id": number, "activity_name": "X"}), ("delete_one_time_commitment", {"commitment_id": number})):
            answer = execute_model_tool(tool, args)
            self.assertIn("comes from your calendar", str(answer))
        self.assertEqual(self.names(), ["Dentist"])

    def test_no_duplicate_of_what_was_already_entered(self):
        availability.create_one_time_commitment("dentist", self.day.isoformat(), "10:00", "11:00")
        calendar_sync.connect(LINK)
        self.assertEqual(self.names(), ["dentist"])


if __name__ == "__main__":
    unittest.main()
