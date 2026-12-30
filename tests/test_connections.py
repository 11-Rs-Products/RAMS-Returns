"""Phone reminders and the plan in Google Calendar, against pretend services."""
import os
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import testing_env  # noqa: F401

from rams import accounts
from rams.db import get_db, init_db
from rams.services import background, calendar_sync, connections, google_calendar, phone, planning, reminders, tasks
from rams.services.data_export import export_json
from rams.services.settings import save_settings
from rams.timeutil import now_local


REAL_CALL = phone._call


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "t.db"
        init_db(db_path=self.db)
        for p in (patch.object(accounts, "ENV_FILE", Path(folder.name) / ".env"), patch.dict(os.environ), patch.dict(phone._quiet_until, clear=True),
                  patch.dict(google_calendar._access, clear=True), patch.dict(google_calendar._waiting, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.now = now_local().replace(second=0, microsecond=0)

    def session(self, start, title="Essay", minutes=60):
        """An accepted plan with one session, exactly when the test needs it."""
        monday = (start - timedelta(days=start.weekday())).date()
        task = tasks.create_task(title, estimated_minutes=minutes, db_path=self.db)["id"]
        with get_db(self.db) as conn:
            row = conn.execute("SELECT id FROM study_plans WHERE week_start = ? AND status = 'active';", (monday.isoformat(),)).fetchone()
            plan = row["id"] if row else conn.execute("INSERT INTO study_plans (week_start, week_end, status) VALUES (?, ?, 'active');",
                                                      (monday.isoformat(), (monday + timedelta(days=6)).isoformat())).lastrowid
            return conn.execute("INSERT INTO study_sessions (plan_id, task_id, date, start_time, end_time, duration_minutes) VALUES (?, ?, ?, ?, ?, ?);",
                                (plan, task, start.date().isoformat(), f"{start:%H:%M}", f"{min(start + timedelta(minutes=minutes), start.replace(hour=23, minute=59)):%H:%M}", minutes)).lastrowid

    def run_sql(self, query, *values):
        with get_db(self.db) as conn:
            conn.execute(query, values)


class PhoneTests(Base):
    def setUp(self):
        super().setUp()
        self.now = self.now.replace(hour=9, minute=0)
        self.held, self.broken = {}, False  # what the pretend service is holding

        def call(method, path="/", body=None):
            if self.broken:
                raise ValueError("The phone service could not be reached.")
            if method == "DELETE":
                self.held.pop(path.rsplit("/", 1)[1])
            else:
                self.held[body.get("sequence_id", "test")] = body
        p = patch.object(phone, "_call", side_effect=call)
        self.calls = p.start()
        self.addCleanup(p.stop)

    def sync(self, now=None):
        return phone.sync(now or self.now, self.db)

    def test_nothing_is_sent_until_the_student_sets_it_up(self):
        self.session(self.now + timedelta(hours=3))
        self.assertEqual((self.sync(), self.calls.call_count), (0, 0))

    def test_the_name_is_long_random_and_typeable(self):
        name = phone.connect()
        self.assertRegex(name, r"^rams(-[a-z2-9]{4}){4}$")
        self.assertEqual(phone.connect(), name)
        phone.disconnect(self.db)
        self.assertEqual(phone.channel(), "")
        self.assertNotEqual(phone.connect(), name)
        self.assertNotIn(phone.channel(), export_json(self.db))

    def test_three_days_are_handed_over_once(self):
        phone.connect()
        starts = [self.now + timedelta(hours=3), self.now + timedelta(days=2), self.now + timedelta(days=5)]
        for start in starts:
            self.session(start)
        self.assertEqual(self.sync(), 2)
        self.assertEqual(sorted(int(b["delay"]) for b in self.held.values()), [int((s - timedelta(minutes=10)).timestamp()) for s in starts[:2]])
        self.assertEqual({b["title"] for b in self.held.values()}, {"Essay"})
        self.assertEqual(self.sync(), 0)

    def test_a_changed_plan_moves_and_cancels(self):
        phone.connect()
        first, second = self.session(self.now + timedelta(hours=3)), self.session(self.now + timedelta(hours=6), "Lab")
        self.sync()
        self.run_sql("UPDATE study_sessions SET start_time = '18:00', end_time = '19:00' WHERE id = ?;", first)
        planning.complete_session(second, self.db)
        self.sync()
        self.assertEqual([b["message"] for b in self.held.values()], ["18:00 to 19:00."])
        save_settings({"reminder_minutes": 30}, self.db)
        self.sync()
        self.assertEqual(int(next(iter(self.held.values()))["delay"]), int(self.now.replace(hour=17, minute=30).timestamp()))

    def test_replanning_the_same_time_sends_nothing_again(self):
        phone.connect()
        start = self.now + timedelta(hours=3)
        old = self.session(start)
        self.sync()
        self.run_sql("DELETE FROM study_sessions WHERE id = ?;", old)
        self.session(start)
        self.assertEqual(self.sync(), 0)

    def test_a_session_about_to_start_is_sent_at_once_and_only_once(self):
        phone.connect()
        self.session(self.now + timedelta(minutes=5))
        self.assertEqual(self.sync(), 1)
        self.assertNotIn("delay", next(iter(self.held.values())))
        self.assertEqual(self.sync(self.now + timedelta(minutes=1)), 0)
        self.assertEqual(self.sync(self.now + timedelta(minutes=20)), 0)
        self.assertEqual(len(self.held), 1)  # what already arrived is not taken back

    def test_task_names_can_be_left_out(self):
        phone.connect()
        save_settings({"phone_names": False}, self.db)
        self.session(self.now + timedelta(hours=3), "Therapy notes")
        tasks.create_task("Secret thing", due_at=(self.now + timedelta(days=1)).date().isoformat(), db_path=self.db)
        self.sync()
        self.assertGreaterEqual(len(self.held), 2)  # the session and a morning summary
        self.assertNotIn("Therapy", str(self.held))
        self.assertNotIn("Secret", str(self.held))

    def test_morning_summary_names_what_is_due_then(self):
        phone.connect()
        tomorrow = self.now + timedelta(days=1)
        tasks.create_task("Lab report", due_at=tomorrow.date().isoformat(), db_path=self.db)
        self.sync()
        self.assertEqual(self.held[f"d-{tomorrow.date()}"]["message"], "Due today: Lab report.")

    def test_after_a_failure_it_waits_and_then_catches_up(self):
        phone.connect()
        self.session(self.now + timedelta(hours=3))
        self.broken = True
        with self.assertLogs("rams.services.phone", "WARNING"):
            self.assertEqual(self.sync(), 0)
        self.broken = False
        self.assertEqual((self.sync(), len(self.held)), (0, 0))  # still waiting
        phone._quiet_until.clear()
        self.assertEqual((self.sync(), len(self.held)), (1, 1))

    def test_turning_it_off_cancels_what_is_waiting(self):
        phone.connect()
        self.session(now_local() + timedelta(hours=1) if now_local().hour < 22 else now_local() + timedelta(days=1))
        phone.sync(db_path=self.db)
        self.assertTrue(self.held)
        phone.disconnect(self.db)
        self.assertEqual(self.held, {})

    def test_errors_never_show_the_channel(self):
        name = phone.connect()
        with patch("rams.services.phone.urlopen", side_effect=OSError(f"https://ntfy.sh/{name}")), self.assertRaises(ValueError) as caught:
            REAL_CALL("DELETE", f"/{name}/x")
        self.assertNotIn(name, str(caught.exception))


class WindowsNotificationTests(unittest.TestCase):
    def test_text_is_never_run_as_code(self):
        nasty = "'); Remove-Item x; ('"
        with patch.object(reminders.platform, "system", return_value="Windows"), patch.object(reminders.subprocess, "run") as run:
            self.assertTrue(reminders.supported())
            reminders.send(nasty, nasty)
        self.assertFalse(any(nasty in part for part in run.call_args.args[0]))
        self.assertEqual(run.call_args.kwargs["env"]["RAMS_BODY"], nasty)


class PretendGoogle:
    """Just enough of Google's sign-in and calendar service, with the same answers."""

    def __init__(self):
        self.calendars, self.codes, self.tokens, self.refuse, self.scope, self.log, self.n = {}, {}, set(), None, google_calendar.SCOPE, [], 0

    def new(self, prefix):
        self.n += 1
        return f"{prefix}{self.n}"

    def request(self, method, url, body=None, form=None, token=""):
        self.log.append((method, urlsplit(url).path))
        if self.refuse:
            raise self.refuse
        if url == google_calendar.REVOKE:
            self.tokens.discard(form["token"])
            return {}
        if url == google_calendar.TOKEN:
            if form["grant_type"] == "refresh_token":
                if form["refresh_token"] not in self.tokens:
                    raise google_calendar.AccessEnded("Google ended RAMS's permission. Connect again.")
                return {"access_token": "pass", "expires_in": 3600}
            fresh = self.new("refresh")
            self.tokens.add(fresh)
            return {"access_token": "pass", "refresh_token": fresh, "expires_in": 3600, "scope": self.scope}
        assert token == "pass"
        parts = urlsplit(url).path.split("/")[3:]  # after /calendar/v3
        if method == "POST" and parts == ["calendars"]:
            found = self.new("cal")
            self.calendars[found] = {}
            return {"id": found}
        events = self.calendars.get(parts[1])
        if events is None:
            raise google_calendar._Missing()
        if method == "GET":
            return {"items": [dict(e) for e in events.values()]}
        if method == "POST":
            found = self.new("ev")
            events[found] = {**body, "id": found}
        elif parts[3] not in events:
            raise google_calendar._Missing()
        elif method == "PATCH":
            events[parts[3]].update(body)
        else:
            del events[parts[3]]
        return {}


class GoogleTests(Base):
    def setUp(self):
        super().setUp()
        self.google = PretendGoogle()
        p = patch.object(google_calendar, "_request", side_effect=self.google.request)
        p.start()
        self.addCleanup(p.stop)
        os.environ.update(GOOGLE_CLIENT_ID="1.apps.googleusercontent.com", GOOGLE_CLIENT_SECRET="s")
        self.soon = (self.now + timedelta(days=1)).replace(hour=10, minute=0)

    def connect(self):
        asked = parse_qs(urlsplit(google_calendar.begin("http://localhost:8501/settings?x=1")).query)
        return google_calendar.finish({"state": asked["state"][0], "code": "c"}, self.db)

    def events(self):
        return [e for c in self.google.calendars.values() for e in c.values()]

    def test_what_google_is_asked(self):
        address = google_calendar.begin("http://localhost:8501/settings?x=1")
        asked = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        self.assertEqual((asked["redirect_uri"], asked["scope"], asked["code_challenge_method"]), ("http://localhost:8501/", google_calendar.SCOPE, "S256"))
        self.assertNotIn(google_calendar._waiting[""]["verifier"], address)
        self.assertEqual(google_calendar.begin("http://localhost:8501/"), address)  # drawing the page again keeps the question

    def test_only_the_answer_to_its_own_question_is_accepted(self):
        for answer in ({"state": "x", "code": "c"}, {"code": "c"}):
            with self.assertRaises(ValueError):
                google_calendar.finish(answer, self.db)
        google_calendar.begin("http://localhost:8501/")
        with self.assertRaises(ValueError):
            google_calendar.finish({"state": "someone else's", "code": "c"}, self.db)
        state = google_calendar._waiting[""]["state"]
        with self.assertRaisesRegex(ValueError, "permission was not given"):
            google_calendar.finish({"state": state, "error": "access_denied"}, self.db)
        with self.assertRaises(ValueError):  # used up
            google_calendar.finish({"state": state, "code": "c"}, self.db)
        google_calendar.begin("http://localhost:8501/")
        google_calendar._waiting[""]["at"] -= 3600
        with self.assertRaises(ValueError):
            google_calendar.finish({"state": google_calendar._waiting[""]["state"], "code": "c"}, self.db)
        self.assertFalse(google_calendar.connected())
        self.assertEqual(self.google.log, [])

    def test_an_unticked_box_is_noticed(self):
        self.google.scope = "openid"
        with self.assertRaisesRegex(ValueError, "leave the box ticked"):
            self.connect()
        self.assertFalse(google_calendar.connected())

    def test_the_plan_is_written_once_and_follows_changes(self):
        first = self.session(self.soon)
        self.session(self.soon + timedelta(hours=3), "Lab")
        self.assertEqual(self.connect(), {"added": 2, "changed": 0, "removed": 0})
        event = min(self.events(), key=lambda e: e["start"]["dateTime"])
        self.assertEqual((event["summary"], event["start"]["dateTime"]), ("Study: Essay", google_calendar._utc(self.soon)))
        self.assertEqual(google_calendar.sync(self.db), {"added": 0, "changed": 0, "removed": 0})
        self.assertFalse(google_calendar.sync_if_needed(self.db))
        self.run_sql("UPDATE study_sessions SET start_time = '08:00', end_time = '09:00' WHERE id = ?;", first)
        self.assertTrue(google_calendar.sync_if_needed(self.db))
        self.assertEqual({e["start"]["dateTime"] for e in self.events()}, {google_calendar._utc(self.soon.replace(hour=8)), google_calendar._utc(self.soon + timedelta(hours=3))})

    def test_drafts_stay_out(self):
        self.session(self.soon)
        self.run_sql("UPDATE study_plans SET status = 'draft';")
        self.assertEqual(self.connect()["added"], 0)

    def test_the_past_and_the_students_own_events_are_left_alone(self):
        self.session(self.soon)
        self.connect()
        calendar = next(iter(self.google.calendars.values()))
        past = google_calendar._utc(self.now - timedelta(days=1))
        calendar["old"] = {"id": "old", "extendedProperties": {"private": {"rams_slot": past}}}
        calendar["mine"] = {"id": "mine", "summary": "Dentist"}
        self.run_sql("DELETE FROM study_sessions;")
        self.assertEqual(google_calendar.sync(self.db)["removed"], 1)
        self.assertEqual(set(calendar), {"old", "mine"})

    def test_a_session_moved_or_deleted_in_google_is_put_back(self):
        self.session(self.soon)
        self.session(self.soon + timedelta(hours=3))
        self.connect()
        calendar = next(iter(self.google.calendars.values()))
        moved, gone = list(calendar)
        calendar[moved]["start"] = {"dateTime": google_calendar._utc(self.soon + timedelta(days=1))}
        del calendar[gone]
        self.assertEqual(google_calendar.sync(self.db), {"added": 1, "changed": 1, "removed": 0})
        self.assertIn(google_calendar._utc(self.soon), {e["start"]["dateTime"] for e in calendar.values()})

    def test_a_deleted_calendar_is_made_again(self):
        self.session(self.soon)
        self.connect()
        self.google.calendars.clear()
        self.assertEqual(google_calendar.sync(self.db)["added"], 1)

    def test_connecting_again_uses_the_same_calendar(self):
        self.session(self.soon)
        self.connect()
        google_calendar.disconnect(self.db)
        self.assertEqual((google_calendar.connected(), self.google.tokens), (False, set()))
        self.assertEqual(self.connect()["added"], 0)
        self.assertEqual(len(self.google.calendars), 1)

    def test_when_google_ends_the_permission(self):
        self.session(self.soon)
        self.connect()
        self.google.tokens.clear()
        google_calendar._access.clear()
        with self.assertRaises(ValueError):
            google_calendar.sync(self.db)
        self.assertFalse(google_calendar.connected())
        self.assertIn("Connect again", google_calendar.status(self.db)["error"])

    def test_after_a_failure_it_waits_and_then_catches_up(self):
        self.session(self.soon)
        self.connect()
        self.session(self.soon + timedelta(hours=3))
        self.google.refuse = ValueError("Google Calendar could not be reached. RAMS will try again.")
        with self.assertLogs("rams.services.google_calendar", "WARNING"):
            google_calendar.sync_if_needed(self.db)
        self.google.refuse = None
        self.assertFalse(google_calendar.sync_if_needed(self.db))
        self.run_sql("UPDATE google_calendar SET tried_at = ?;", int(time.time()) - 3600)
        self.assertTrue(google_calendar.sync_if_needed(self.db))
        self.assertEqual((len(self.events()), google_calendar.status(self.db)["error"]), (2, None))

    def test_only_one_of_google_and_the_phone_reminds(self):
        self.session(self.soon)
        self.connect()
        self.assertEqual(self.events()[0]["reminders"]["overrides"], [{"method": "popup", "minutes": 10}])
        phone.connect()
        google_calendar.sync(self.db)
        self.assertEqual(self.events()[0]["reminders"]["overrides"], [])

    def test_the_permission_stays_out_of_the_database(self):
        self.session(self.soon)
        self.connect()
        self.assertNotIn(accounts.get_secret(google_calendar.VARIABLE), export_json(self.db))

    def test_rams_does_not_read_its_own_calendar_as_busy_time(self):
        with patch.object(calendar_sync, "_fetch", return_value=b"BEGIN:VCALENDAR\r\nX-WR-CALNAME:RAMS study plan\r\nEND:VCALENDAR"), self.assertRaisesRegex(ValueError, "RAMS writes"):
            calendar_sync.connect("https://calendar.google.com/calendar/ical/x/private-1/basic.ics", self.db)

    def test_the_client_is_checked(self):
        for number, secret in (("abc", "s"), ("1.apps.googleusercontent.com", ""), ("1.apps.googleusercontent.com", "a b")):
            with self.assertRaises(ValueError):
                google_calendar.save_client(number, secret)


class BackgroundTests(Base):
    def test_one_failing_job_does_not_stop_the_others_or_tell_its_secret(self):
        ran = []

        def bad():
            raise RuntimeError("s3cret")
        with patch.object(background, "JOBS", (bad, lambda: ran.append(1))), self.assertLogs("rams.services.background", "ERROR") as logs:
            background.run_once()
        self.assertEqual(ran, [1])
        self.assertNotIn("s3cret", str(logs.output))

    def test_ending_every_connection_works_when_there_are_none(self):
        with patch.object(phone, "_call") as sent, patch.object(google_calendar, "_request") as asked:
            connections.end_all()
        sent.assert_not_called()
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
