"""On the website every student has their own private place, and RAMS stops when it cannot tell who is asking."""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import testing_env  # noqa: F401
from streamlit.testing.v1 import AppTest
from test_assist import calendar
from test_calendar_sync import event

from rams import accounts
from rams.ai.chat import get_gemini_client
from rams.ai.runtime import execute_model_tool
from rams.db import get_db, init_db
from rams.services import availability, calendar_sync, reminders, tasks
from rams.services.data_export import erase_everything, export_json
from rams.timeutil import get_configured_timezone, today_local
from rams.ui import chat, signin  # noqa: F401

ASHA, BEN = accounts.student_id("https://sign.in", "1"), accounts.student_id("https://sign.in", "2")


class WebsiteCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        mode = patch.dict(os.environ, {"RAMS_MODE": "website", "RAMS_DATA_DIR": folder.name, "RAMS_SECRET": "s" * 40,
                                       "GEMINI_API_KEY": "the-websites-own-key", "CALENDAR_ICS_URL": "https://example.com/owner.ics"})
        mode.start()
        self.addCleanup(mode.stop)
        for student in (ASHA, BEN):
            with accounts.acting_as(student):
                init_db()


class PrivacyTests(WebsiteCase):
    def test_nothing_opens_without_a_student(self):
        for action in (accounts.current, accounts.folder, init_db, tasks.list_tasks, export_json, erase_everything, get_configured_timezone,
                       calendar_sync.links, lambda: accounts.get_secret("GEMINI_API_KEY"), lambda: accounts.save_secret("X", "y"), accounts.delete_account):
            with self.assertRaises(accounts.NotSignedIn):
                action()

    def test_only_real_ids_are_accepted(self):
        for made_up in ("../" + ASHA, "", "x", ASHA + "/..", ASHA.upper(), ASHA + "\n"):
            with accounts.acting_as(made_up), self.assertRaises(accounts.NotSignedIn):
                accounts.folder()

    def test_students_have_separate_data(self):
        with accounts.acting_as(ASHA):
            number = tasks.create_task("Asha's essay")["id"]
            accounts.save_secret("GEMINI_API_KEY", "asha-key")
        with accounts.acting_as(BEN):
            self.assertEqual(tasks.list_tasks(), [])
            self.assertIsNone(tasks.get_task(number))
            self.assertNotIn("Asha", export_json())
            self.assertEqual(accounts.get_secret("GEMINI_API_KEY"), "")
            erase_everything()
        with accounts.acting_as(ASHA):
            self.assertEqual([t["title"] for t in tasks.list_tasks()], ["Asha's essay"])

    def test_chat_cannot_open_another_database(self):
        with accounts.acting_as(ASHA):
            tasks.create_task("Asha's essay")
            path = str(accounts.folder() / "rams.db")
        with accounts.acting_as(BEN):
            self.assertNotIn("Asha", str(execute_model_tool("list_student_tasks", {"db_path": path})))

    def test_two_students_at_the_same_moment(self):
        together, seen = threading.Barrier(2), {}

        def work(student, name):
            with accounts.acting_as(student):
                for i in range(15):
                    together.wait()
                    tasks.create_task(f"{name} {i}")
                seen[name] = {t["title"].split()[0] for t in tasks.list_tasks()}
        threads = [threading.Thread(target=work, args=a) for a in ((ASHA, "Asha"), (BEN, "Ben"))]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(seen, {"Asha": {"Asha"}, "Ben": {"Ben"}})

    def test_background_work_does_not_inherit_a_student(self):
        problems = []

        def forgot():
            try:
                tasks.list_tasks()
            except accounts.NotSignedIn as exc:
                problems.append(exc)
        with accounts.acting_as(ASHA):
            thread = threading.Thread(target=forgot)
            thread.start()
            thread.join()
        self.assertEqual(len(problems), 1)

    def test_learning_from_a_chat_is_saved_for_the_right_student(self):
        def learn(*args, **kwargs):
            tasks.create_task("Learned")
            return []
        with patch("rams.ui.chat.extract_and_save_memories", side_effect=learn):
            chat._learn(BEN, [], 1, "gemini", "m", "k", [])
        for student, count in ((ASHA, 0), (BEN, 1)):
            with accounts.acting_as(student):
                self.assertEqual(len(tasks.list_tasks()), count)

    def test_delete_account_removes_only_that_student(self):
        with accounts.acting_as(ASHA):
            accounts.delete_account()
        self.assertEqual(accounts.everyone(), [BEN])


class PrivateValueTests(WebsiteCase):
    def test_keys_are_encrypted(self):
        with accounts.acting_as(ASHA):
            accounts.save_secret("GEMINI_API_KEY", "asha-key")
            accounts.save_secret("CALENDAR_ICS_URL", "https://example.com/private-s3cret.ics")
            self.assertEqual(accounts.get_secret("GEMINI_API_KEY"), "asha-key")
            stored = b"".join(p.read_bytes() for p in accounts.folder().iterdir())
            self.assertNotIn(b"asha-key", stored)
            self.assertNotIn(b"s3cret", stored)
            if os.name == "posix":  # Windows has no such permissions, and the website runs on Linux
                self.assertEqual((accounts.folder() / "private").stat().st_mode & 0o077, 0)
            accounts.save_secret("GEMINI_API_KEY", "")
            self.assertEqual((accounts.get_secret("GEMINI_API_KEY"), len(calendar_sync.links())), ("", 1))
            with patch.dict(os.environ, {"RAMS_SECRET": "t" * 40}), self.assertLogs("rams.accounts", "ERROR"):
                self.assertEqual(calendar_sync.links(), [])

    def test_the_websites_own_key_is_never_used_for_a_student(self):
        with accounts.acting_as(ASHA):
            self.assertEqual((accounts.get_secret("GEMINI_API_KEY"), calendar_sync.links()), ("", []))
            with self.assertRaises(ValueError):
                get_gemini_client()

    def test_a_weak_website_secret_is_refused(self):
        with patch.dict(os.environ, {"RAMS_SECRET": "short"}), accounts.acting_as(ASHA):
            self.assertIn("32", accounts.setup_problem())
            with self.assertRaises(RuntimeError):
                accounts.save_secret("GEMINI_API_KEY", "asha-key")

    def test_each_student_has_their_own_clock(self):
        for student, zone in ((ASHA, "Asia/Kolkata"), (BEN, "America/New_York")):
            with accounts.acting_as(student):
                accounts.save_timezone(zone)
        for student, zone in ((ASHA, "Asia/Kolkata"), (BEN, "America/New_York")):
            with accounts.acting_as(student):
                self.assertEqual(str(get_configured_timezone()), zone)

    def test_the_websites_calendar_check_serves_everyone(self):
        day = f":{today_local_for(ASHA):%Y%m%d}"
        pages = {"https://example.com/a.ics": calendar(event("Asha's exam", day + "T100000", day + "T110000")),
                 "https://example.com/b.ics": calendar(event("Ben's match", day + "T100000", day + "T110000"))}
        for student, link in zip((ASHA, BEN), pages):
            with accounts.acting_as(student):
                accounts.save_secret("CALENDAR_ICS_URL", link)
        with patch.object(calendar_sync, "_fetch", side_effect=lambda link: pages[link].encode()):
            calendar_sync._sync_everyone()
        for student, name in ((ASHA, "Asha's exam"), (BEN, "Ben's match")):
            with accounts.acting_as(student):
                self.assertEqual([c["activity_name"] for c in availability.list_one_time_commitments()], [name])

    def test_calendar_links_cannot_reach_the_servers_own_network(self):
        with accounts.acting_as(ASHA):
            for host in ("localhost", "127.0.0.1", "169.254.169.254", "10.0.0.5", "[::1]", "[::ffff:127.0.0.1]", "0.0.0.0", "8.8.8.8:8080"):
                with self.assertRaises(ValueError, msg=host):
                    calendar_sync._check_host(f"https://{host}/basic.ics")
            calendar_sync._check_host("https://8.8.8.8/basic.ics")

    def test_no_notifications_from_a_server(self):
        self.assertFalse(reminders.supported())


def today_local_for(student):
    with accounts.acting_as(student):
        return today_local()


class SignedOutPageTests(WebsiteCase):
    def test_every_page_stays_closed(self):
        with accounts.acting_as(ASHA):
            tasks.create_task("Asha's essay")
        for signin_ready in (False, True):
            with patch("rams.ui.signin._setup_problem", return_value=None if signin_ready else "Sign-in is not set up."):
                page = AppTest.from_file(str(accounts.BASE_DIR / "app.py"), default_timeout=30).run()
            shown = " ".join(e.value for kind in (page.title, page.markdown, page.error, page.caption) for e in kind)
            self.assertFalse(page.exception)
            self.assertIn("Know what to do next" if signin_ready else "Sign-in is not set up.", shown)
            self.assertNotIn("Asha", shown)
            self.assertEqual([b.label for b in page.button], ["Continue with Google"] if signin_ready else [])


class OwnComputerTests(unittest.TestCase):
    def test_no_account_is_needed(self):
        self.assertEqual((accounts.current(), accounts.everyone(), accounts.setup_problem()), ("", [""], None))
        with self.assertRaises(ValueError):
            accounts.delete_account()
        with get_db() as conn:
            conn.execute("SELECT 1;")

    def test_keys_are_saved_in_env_and_leave_the_rest_alone(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(accounts, "ENV_FILE", Path(folder) / ".env"), patch.dict(os.environ):
            accounts.ENV_FILE.write_text("# mine\nOTHER=1\n")
            accounts.save_secret("GEMINI_API_KEY", "my-key")
            self.assertEqual((accounts.get_secret("GEMINI_API_KEY"), accounts.ENV_FILE.stat().st_size > 20), ("my-key", True))
            accounts.save_secret("GEMINI_API_KEY", "")
            self.assertEqual((accounts.get_secret("GEMINI_API_KEY"), accounts.ENV_FILE.read_text()), ("", "# mine\nOTHER=1\n"))


class StartTests(unittest.TestCase):
    def test_website_settings_are_checked(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("website_start", accounts.BASE_DIR / "website" / "start.py")
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        good = {"RAMS_URL": "https://rams.example.com/", "RAMS_SECRET": "s" * 32, "SIGN_IN_CLIENT_ID": "id", "SIGN_IN_CLIENT_SECRET": 'a"b\nc'}
        self.assertEqual((len(start.problems({})), start.problems(good)), (4, []))
        for name, bad in (("RAMS_URL", "http://rams.example.com"), ("RAMS_SECRET", "short"), ("SIGN_IN_CLIENT_ID", " ")):
            self.assertEqual(len(start.problems({**good, name: bad})), 1)
        text = start.sign_in_settings(good)
        self.assertIn('redirect_uri = "https://rams.example.com/oauth2callback"', text)
        self.assertEqual(len(text.strip().splitlines()), 6)  # a value cannot add a line of its own
        self.assertNotIn("s" * 32, text)


if __name__ == "__main__":
    unittest.main()
