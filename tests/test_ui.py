"""Opens every page with no data and with a realistic student, and uses the main controls."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import testing_env  # noqa: F401
from demo_data import fill
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.element_tree import ButtonGroup

from rams import accounts
from rams.ai.runtime import execute_model_tool, list_pending_actions
from rams.db import get_db, init_db
from rams.services import calendar_sync, drafts, habits, memory, opportunities, phone, pipeline, planning, tasks
from rams.services.conversations import load_all_conversations
from rams.services.profile import get_profile
from rams.services.settings import get_settings, save_settings
from rams.services.tasks import create_task
from rams.timeutil import now_local, today_local

PAGES = ["today", "chat", "tasks", "week", "routine", "import_page", "opportunities", "drafts", "team", "about", "settings"]
ROOT = Path(__file__).resolve().parent.parent


# Streamlit's test harness assumes every button group is multi-select; ours pick one option.
def _indices(group):
    chosen = group.value
    chosen = [] if chosen is None else chosen if isinstance(chosen, (list, tuple)) else [chosen]
    return [group.options.index(group.format_func(v)) for v in chosen]


ButtonGroup.indices = property(_indices)


def script(name):
    return f"from rams.ui import common, {name}\ncommon.show_notices()\n{name}.render()"


class PageTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        change = patch("rams.db.DEFAULT_DB_PATH", Path(self.folder.name) / "ui.db")
        change.start()
        self.addCleanup(change.stop)
        init_db()

    def open(self, name):
        page = AppTest.from_string(script(name), default_timeout=30).run()
        self.check(page, name)
        return page

    def check(self, page, name=""):
        self.assertFalse(page.exception, f"{name}: {[e.value for e in page.exception]}")
        return page

    def button(self, page, label):
        return next(b for b in page.button if b.label == label)

    def test_first_time_setup_ends_with_a_plan(self):
        page = self.open("today")
        self.assertEqual(page.title[0].value, "Welcome to RAMS")
        page = self.check(self.button(page, "Continue").click().run())
        self.assertTrue(habits.are_set())
        self.check(self.button(self.open("today"), "Continue").click().run())
        page = self.open("today")
        self.assertTrue(self.button(page, "Make my plan").disabled)
        page.text_input[0].input("Physics essay")
        page = self.check(self.button(page, "Add").click().run())
        with patch.object(planning, "now_local", return_value=now_local().replace(hour=8) - timedelta(days=today_local().weekday())):
            page = self.check(self.button(page, "Make my plan").click().run())
        self.assertNotIn("Set up RAMS", [t.value for t in page.title])
        self.assertTrue(self.button(page, "Use this plan"))

    def test_setup_can_be_skipped_and_is_not_shown_to_others(self):
        page = self.check(self.button(self.open("today"), "Skip setup").click().run())
        self.assertNotEqual(page.title[0].value, "Welcome to RAMS")
        self.assertNotEqual(self.open("today").title[0].value, "Welcome to RAMS")
        save_settings({"setup_step": 0})
        create_task("Already here")
        self.assertNotEqual(self.open("today").title[0].value, "Welcome to RAMS")

    def test_study_hours_can_be_changed_on_the_week_page(self):
        self.check(self.button(self.open("week"), "Study hours").click().run())
        page = AppTest.from_string("from rams.ui import study_hours\nstudy_hours.form('Save', 'Saved.')").run()
        next(s for s in page.slider if "one day" in s.label).set_value(3.0)
        self.check(self.button(page, "Save").click().run())
        self.assertEqual(habits.get_habits()["study_hours"], 3)

    def test_every_page_opens_without_data(self):
        for name in PAGES:
            with self.subTest(name):
                self.open(name)

    def test_every_page_opens_with_data(self):
        fill()
        for name in PAGES:
            with self.subTest(name):
                self.assertFalse(self.open(name).error)

    def test_app_starts(self):
        self.check(AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run())

    def test_add_and_finish_a_task(self):
        page = self.open("tasks")
        page.text_input[0].input("Essay draft")
        self.check(self.button(page, "Add").click().run())
        task = tasks.list_tasks()[0]
        self.assertEqual((task["title"], task["estimated_minutes"]), ("Essay draft", 60))
        self.check(page.checkbox[0].check().run())
        self.assertEqual(tasks.get_task(task["id"])["status"], "completed")

    def test_an_empty_task_name_is_explained(self):
        page = self.open("tasks")
        self.check(self.button(page, "Add").click().run())
        self.assertTrue(page.error)

    def test_plan_is_proposed_then_accepted(self):
        tasks.create_task("Essay", due_at=(today_local() + timedelta(days=9)).isoformat(), estimated_minutes=60)
        page = self.open("week")
        page.button_group[0].set_value("Next week").run()
        self.check(self.button(page, "Make a plan").click().run())
        next_week = (today_local() + timedelta(days=7)).isoformat()
        self.assertEqual(planning.get_plan_covering(next_week)["status"], "draft")
        self.check(self.button(page, "Use this plan").click().run())
        self.assertEqual(planning.get_plan_covering(next_week)["status"], "active")

    def test_a_chat_request_waits_for_confirm(self):
        task = tasks.create_task("Old task")
        execute_model_tool("delete_student_task", {"task_id": task["id"]})
        page = self.open("today")
        self.assertIsNotNone(tasks.get_task(task["id"]))
        self.check(self.button(page, "Confirm").click().run())
        self.assertIsNone(tasks.get_task(task["id"]))
        self.assertFalse(list_pending_actions())

    def test_capacity_check_adds_tasks(self):
        fill()
        before = len(tasks.list_tasks(status="all", limit=500))
        chosen = next(o["id"] for o in opportunities.list_opportunities() if o["title"] == "Health AI Hackathon")
        # The dialog is opened directly: the harness cannot keep one open between clicks.
        page = self.check(AppTest.from_string(
            "from rams.ui.opportunities import _capacity\nfrom rams.services.opportunities import get_opportunity\n"
            f"_capacity(get_opportunity({chosen}))", default_timeout=30).run())
        add = next(b for b in page.button if b.label in ("Add these tasks", "Add them anyway"))
        self.check(add.click().run())
        self.assertGreater(len(tasks.list_tasks(status="all", limit=500)), before)

    def test_internship_time_check_tracks_an_application(self):
        fill()
        chosen = next(o["id"] for o in opportunities.list_opportunities("internship"))
        page = self.check(AppTest.from_string(
            "from rams.ui.opportunities import _capacity\nfrom rams.services.opportunities import get_opportunity\n"
            f"_capacity(get_opportunity({chosen}))", default_timeout=30).run())
        self.assertIn("15h a week", " ".join(m.value for m in page.success))
        self.check(page.checkbox[0].check().run())
        self.check(self.button(page, "Track this application").click().run())
        row = next(r for r in pipeline.get_pipeline() if r["opportunity_id"] == chosen)
        self.assertEqual((row["stage"], row["task_count"]), ("registered", 0))
        page = self.open("opportunities")
        self.assertIn("Python Developer Internship", " ".join(m.value for m in page.markdown))
        self.check(self.button(page, "Follow up").click().run())
        self.assertEqual((page.session_state["draft_kind"], page.session_state["draft_opp"]), ("follow_up", chosen))

    def test_write_edit_and_delete_a_draft(self):
        fill()
        page = self.open("drafts")
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                patch("rams.ui.drafts.write", return_value={"subject": "Hello", "body": "I won 9 medals."}) as write:
            page = self.check(self.button(page, "Write a draft").click().run())
        self.assertEqual(write.call_args[0][0], "application")
        saved = drafts.list_drafts()[0]
        self.assertIn("9", " ".join(m.value for m in page.markdown if "Check these figures" in m.value))
        self.check(page.text_area(key=f"db_{saved['id']}").input("I know Python.").run())
        self.assertEqual(drafts.list_drafts()[0]["body"], "I know Python.")
        self.assertIsNotNone(page.button(key=f"dd_{saved['id']}"))

    def test_save_and_remove_a_key_in_settings(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}), patch.object(accounts, "ENV_FILE", Path(self.folder.name) / ".env"):
            save_settings({"provider": "gemini"})
            page = self.open("settings")
            next(t for t in page.text_input if t.label == "API key").input("two words")
            page = self.button(page, "Save key").click().run()
            self.assertIn("without spaces", " ".join(e.value for e in page.error))
            next(t for t in page.text_input if t.label == "API key").input("my-key")
            page = self.check(self.button(page, "Save key").click().run())
            self.assertEqual(accounts.get_secret("GEMINI_API_KEY"), "my-key")
            self.assertEqual([t.value for t in page.text_input if t.label == "API key"], [""])
            self.assertTrue(self.button(page, "Remove key"))

    def test_connect_calendar_from_settings(self):
        text = f"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Exam\r\nDTSTART:{today_local() + timedelta(days=1):%Y%m%d}T100000\r\nDURATION:PT2H\r\nEND:VEVENT\r\nEND:VCALENDAR"
        with patch.dict("os.environ", {"CALENDAR_ICS_URL": ""}), patch.object(accounts, "ENV_FILE", Path(self.folder.name) / ".env"), \
                patch.object(calendar_sync, "_fetch", return_value=text.encode()):
            page = self.open("settings")
            next(t for t in page.text_input if t.label == "Private calendar link").input("https://example.com/a.ics")
            page = self.check(self.button(page, "Connect").click().run())
            self.assertIn("1 event in the next 60 days", " ".join(m.value for m in page.markdown))
            self.assertEqual([t.value for t in page.text_input if t.label == "Private calendar link"], [""])
            self.assertIn("from your calendar", " ".join(m.value for m in self.open("routine").markdown))
            page = self.open("settings")
            self.check(next(b for b in page.selectbox if b.label == "Exam").select("ignore").run())
            self.assertNotIn("Exam", " ".join(m.value for m in self.open("routine").markdown))
            page = self.open("settings")
            self.check(next(b for b in page.selectbox if b.label == "Exam").select("study").run())
            self.assertIn("study time", " ".join(m.value for m in self.open("routine").markdown))
            calendar_sync.disconnect()
            self.assertNotIn("from your calendar", " ".join(m.value for m in self.open("routine").markdown))

    def test_phone_reminders_can_be_switched_on_and_off(self):
        with patch.object(accounts, "ENV_FILE", Path(self.folder.name) / ".env"), patch.dict("os.environ"), patch.object(phone, "_call") as sent:
            page = self.check(self.button(self.open("settings"), "Set up phone reminders").click().run())
            self.assertIn(phone.channel(), [c.value for c in page.code])
            page = self.check(next(b for b in page.button if b.key == "phone_test").click().run())
            self.assertEqual(sent.call_args.kwargs["body"]["topic"], phone.channel())
            phone.disconnect()
            self.assertTrue(self.button(self.open("settings"), "Set up phone reminders"))

    def test_the_google_client_is_asked_for_and_then_offered(self):
        with patch.object(accounts, "ENV_FILE", Path(self.folder.name) / ".env"), patch.dict("os.environ"):
            page = self.open("settings")
            next(t for t in page.text_input if t.label == "Client ID").input("1.apps.googleusercontent.com")
            next(t for t in page.text_input if t.label == "Client secret").input("secret")
            self.check(self.button(page, "Save").click().run())
            self.assertIn("a calendar of its own", " ".join(m.value for m in self.open("settings").markdown))

    def test_a_returned_answer_is_used_once_and_removed_from_the_address(self):
        page = AppTest.from_string("from rams.ui import common, settings\ncommon.show_notices()\nsettings.answer_from_google()", default_timeout=30)
        page.query_params["state"], page.query_params["code"] = "x", "y"
        page = self.check(page.run())
        self.assertIn("not meant for you", page.error[0].value)
        self.assertEqual(dict(page.query_params), {})

    def ongoing_chat(self):
        page = AppTest.from_string(script("chat"), default_timeout=30)
        page.session_state["conversation_id"], page.session_state["messages"] = "c", [{"role": "user", "content": "Hello"}]
        return self.check(page.run())

    def test_an_answer_is_read_aloud_when_asked_for(self):
        save_settings({"read_aloud": True, "learn_memories": False})
        with patch("rams.ui.chat.api_key", return_value="k"), patch("rams.ui.chat.stream_chat_response", return_value=iter(["Rest **now**."])), \
                patch("rams.ui.voice.components.html") as html:
            page = self.ongoing_chat()
            page = self.check(page.chat_input[0].set_value("What now?").run())
            self.assertIn('["Rest now."]', html.call_args.args[0])
            html.reset_mock()
            self.check(self.button(page, "Stop reading").click().run())
            self.assertEqual(html.call_count, 1)
            self.assertNotIn("Rest", html.call_args.args[0])

    def test_speech_is_answered_once(self):
        class Sound:
            type = "audio/wav"

            def getvalue(self):
                return b"sound"
        save_settings({"learn_memories": False})
        with patch("rams.ui.chat.api_key", return_value="k"), patch("rams.ui.chat.stream_chat_response", side_effect=lambda *a, **k: iter(["Sure."])) as ask, \
                patch("rams.ui.voice.st.audio_input", return_value=Sound()), patch("rams.ui.voice.write_down", return_value="Plan my week") as hear:
            page = self.ongoing_chat()
            self.check(page.run())
        self.assertEqual((ask.call_count, hear.call_count), (1, 1))
        self.assertEqual([m["content"] for m in page.session_state["messages"]], ["Hello", "Plan my week", "Sure."])

    def test_profile_form_saves(self):
        page = self.open("about")
        next(t for t in page.text_input if t.label == "Course and year").input("MSc, 1st year")
        self.check(self.button(page, "Save").click().run())
        self.assertEqual(get_profile()["education"], "MSc, 1st year")

    def test_chat_reply_is_shown_and_saved(self):
        save_settings({"learn_memories": False})
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                patch("rams.ui.chat.stream_chat_response", side_effect=lambda *a, **k: iter(["Hel", "lo"])):
            page = self.open("chat")
            self.check(page.chat_input[0].set_value("Hi").run())
            self.assertEqual(page.chat_message[-1].markdown[0].value, "Hello")
        self.assertEqual((load_all_conversations()[0]["title"], load_all_conversations()[0]["message_count"]), ("Hi", 2))

    def test_chat_failure_is_not_saved_as_an_answer(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": "test"}), \
                patch("rams.ui.chat.stream_chat_response", side_effect=RuntimeError("offline")):
            page = self.open("chat")
            self.check(page.chat_input[0].set_value("Hi").run())
            self.assertIn("offline", page.error[0].value)
        self.assertEqual(load_all_conversations()[0]["message_count"], 1)

    def test_chat_without_a_key_explains_itself(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "NVIDIA_API_KEY": ""}):
            page = self.open("chat")
        self.assertTrue(page.chat_input[0].disabled)
        self.assertIn("API key", page.info[0].value)

    def test_settings_are_remembered(self):
        page = self.open("settings")
        self.check(page.toggle[0].set_value(False).run())
        self.assertFalse(get_settings()["use_tools"])

    def test_web_text_cannot_inject_markup(self):
        opportunities.save_opportunity({
            "title": "Win ![x](https://evil.example/p.png) <b>now</b>", "opportunity_type": "hackathon",
            "source_url": "https://evil-demo.devpost.com/", "registration_deadline": (today_local() + timedelta(days=9)).isoformat()})
        shown = " ".join(m.value for m in self.open("opportunities").markdown)
        self.assertNotIn("![x](", shown)

    def test_conflict_can_be_settled(self):
        memory.set_fact("profile", "hometown", "Pune")
        memory.upsert_memory("profile", "hometown", "Delhi", confidence=0.4)
        page = self.open("about")
        self.check(self.button(page, "Delhi").click().run())
        self.assertEqual(memory.get_memories(search="hometown")[0]["value"], "Delhi")
        self.assertFalse(memory.pending_conflicts())
        with get_db() as conn:
            self.assertGreater(conn.execute("SELECT COUNT(*) FROM memory_history;").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
