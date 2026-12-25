"""Regression tests for the database, memory, eligibility, tools, plans and data controls."""
import contextlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import testing_env  # noqa: F401
from google.genai import types
from demo_data import fill

from rams.ai import chat, memory_extractor, nvidia
from rams.ai.context import build_history_context
from rams.ai.tools import calculate, execute_tool
from rams.db import get_db, init_db
from rams.services import availability, eligibility, memory, opportunities, planning, ranking, tasks
from rams.services.conversations import load_messages, save_message
from rams.services.data_export import erase_everything, export_json
from rams.services.profile import get_profile, save_profile
from rams.services.settings import get_settings, save_settings
from rams.timeutil import today_local


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "t.db"
        init_db(db_path=self.db)

    def day(self, n):
        return (today_local() + timedelta(days=n)).isoformat()


class DatabaseTests(Base):
    def test_old_database_gains_missing_columns_and_keeps_rows(self):
        old = self.db.with_name("old.db")
        conn = sqlite3.connect(old)
        conn.executescript("CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL);"
                           "INSERT INTO messages VALUES (1, 'a', 'user', 'hello');")
        conn.close()
        init_db(db_path=old)
        init_db(db_path=old)
        self.assertEqual(load_messages("a", db_path=old)[0]["content"], "hello")

    def test_export_holds_everything_and_erase_leaves_nothing(self):
        fill(self.db)
        data = json.loads(export_json(self.db))["data"]
        self.assertEqual(len(data["tasks"]), 8)
        erase_everything(self.db)
        self.assertFalse(any(json.loads(export_json(self.db))["data"].values()))

    def test_settings_round_trip(self):
        save_settings({"use_memory": False}, db_path=self.db)
        self.assertFalse(get_settings(self.db)["use_memory"])
        with self.assertRaises(ValueError):
            save_settings({"api_key": "secret"}, db_path=self.db)

    def test_recent_messages_are_the_latest_ones(self):
        for n in range(5):
            save_message("c", "user", str(n), db_path=self.db)
        self.assertEqual([m["content"] for m in load_messages("c", limit=2, db_path=self.db)], ["3", "4"])

    def test_a_long_message_is_never_dropped_from_the_prompt(self):
        self.assertEqual(len(build_history_context("c", [{"role": "user", "content": "x" * 100_000}])), 1)


class MemoryTests(Base):
    def test_profile_saves_exactly_what_was_typed(self):
        save_profile({"skills": "Python, SQL"}, db_path=self.db)
        save_profile({"skills": "Python, SQL, C"}, db_path=self.db)
        self.assertEqual(get_profile(self.db)["skills"], "Python, SQL, C")
        save_profile({"skills": ""}, db_path=self.db)
        self.assertEqual(get_profile(self.db)["skills"], "")

    def test_common_words_do_not_match_memories(self):
        memory.set_fact("profile", "hometown", "The city of Pune", db_path=self.db)
        memory.set_fact("technology", "library", "PyTorch", db_path=self.db)
        found = memory.search_memories_for_context("what is the PyTorch version", db_path=self.db)
        self.assertEqual([m["value"] for m in found], ["PyTorch"])

    def test_nvidia_can_extract_memories(self):
        reply = '<think>hmm</think>```json\n{"memories": [{"category": "profile", "key": "name", "value": "Sam"}]}\n```'
        with patch.object(memory_extractor, "generate_nvidia_response", return_value={"text": reply}):
            memory_extractor.extract_and_save_memories([{"role": "user", "content": "I'm Sam"}], provider="nvidia", db_path=self.db)
        self.assertEqual(memory.get_memories(db_path=self.db)[0]["value"], "Sam")


class EligibilityTests(Base):
    def outcome(self, mine, required):
        save_profile({"education": mine}, db_path=self.db)
        attrs = eligibility.load_profile_with_reliability(db_path=self.db)
        return eligibility._check_education({"eligible_education_levels": required}, attrs).outcome

    def test_education_levels(self):
        for mine, required, expected in [
            ("BTech 2nd year", "Undergraduate students", "satisfied"),
            ("BTech student", "PhD students only", "not_satisfied"),
            ("BTech student", "Postgraduate students only", "not_satisfied"),
            ("Undergraduate student", "Graduate students", "not_satisfied"),
            ("High school student", "Undergraduate students", "not_satisfied"),
            ("PhD candidate", "Undergraduate students", "not_satisfied"),
            ("MSc student", "Undergraduate and postgraduate students", "satisfied"),
            ("MTech student", "Undergraduate or above", "satisfied"),
            ("BTech student", "All college students", "satisfied"),
            ("Diploma", "Must be 18 or older", "unknown"),
        ]:
            with self.subTest(mine=mine, required=required):
                self.assertEqual(self.outcome(mine, required), expected)

    def test_old_sqlite_timestamps_count_as_outdated(self):
        memory.set_fact("profile", "education", "BTech", db_path=self.db)
        with get_db(self.db) as conn:
            conn.execute("UPDATE memories SET updated_at = '2020-01-01 10:00:00';")
        self.assertTrue(eligibility.load_profile_with_reliability(db_path=self.db)["education"].is_outdated)

    def test_combined_skills_are_only_as_reliable_as_the_weakest(self):
        memory.upsert_memory("technology", "language", "Python", confidence=1.0, db_path=self.db)
        memory.upsert_memory("technology", "framework", "Django", confidence=0.5, db_path=self.db)
        self.assertEqual(eligibility.load_profile_with_reliability(db_path=self.db)["skills"].confidence_level, "uncertain")

    def test_workload_uses_real_free_time(self):
        tasks.create_task("Thesis", estimated_minutes=20 * 60, due_at=self.day(20), db_path=self.db)
        availability.create_recurring_schedule("Work", "everyday", "07:00", "21:00", "work", db_path=self.db)
        score, text, _ = ranking._score_workload_compatibility({}, db_path=self.db)
        self.assertLess(score, 5)
        self.assertIn("free in the next 7 days", text)


class ServiceTests(Base):
    def test_overnight_sleep_blocks_both_days(self):
        availability.create_recurring_schedule("Sleep", "Sunday", "23:00", "07:00", "sleep", db_path=self.db)
        rows = {(r["days_of_week"].lower(), r["start_time"], r["end_time"]) for r in availability.list_recurring_schedules(db_path=self.db)}
        self.assertEqual(rows, {("sunday", "23:00", "23:59"), ("monday", "00:00", "07:00")})

    def test_next_week_does_not_repeat_work_accepted_for_this_week(self):
        now = datetime(2027, 1, 6, 8, 0)  # a Wednesday
        essay = tasks.create_task("Essay", estimated_minutes=120, db_path=self.db)["id"]
        this_week = planning.generate_weekly_plan("this week", db_path=self.db, now=now)
        self.assertTrue(this_week["sessions"])
        before = planning.generate_weekly_plan("next week", db_path=self.db, now=now)
        self.assertEqual({s["task_id"] for s in before["sessions"]}, {essay})  # only proposed so far
        planning.activate_plan(this_week["plan_id"], db_path=self.db)
        after = planning.generate_weekly_plan("next week", db_path=self.db, now=now)
        self.assertEqual(after["sessions"], [])
        self.assertIsNone(after["summary"]["overload_warning"])

    def test_a_chat_plan_leaves_the_accepted_plan_alone(self):
        tasks.create_task("Essay", estimated_minutes=60, db_path=self.db)
        first = planning.generate_weekly_plan("next week", db_path=self.db)["plan_id"]
        planning.activate_plan(first, db_path=self.db)
        execute_tool("generate_weekly_plan", {"week_start_date": "next week", "db_path": self.db})
        self.assertEqual(planning.get_plan_covering(self.day(7), db_path=self.db)["id"], first)
        proposal = planning.get_proposal(self.day(7), db_path=self.db)
        self.assertNotEqual(proposal["id"], first)
        planning.activate_plan(proposal["id"], db_path=self.db)
        self.assertIsNone(planning.get_proposal(self.day(7), db_path=self.db))

    def test_dates_the_student_checked_survive_a_new_search(self):
        found = {"title": "Hack", "opportunity_type": "hackathon", "source_url": "https://x-demo.devpost.com/",
                 "source_trust": "secondary", "registration_deadline": self.day(5)}
        saved = opportunities.save_opportunity(found, db_path=self.db)
        opportunities.set_dates(saved["id"], {"registration_deadline": self.day(9)}, db_path=self.db)
        opportunities.save_opportunity(found, db_path=self.db)
        self.assertEqual(opportunities.get_opportunity(saved["id"], self.db)["registration_deadline"][:10], self.day(9))

    def test_own_opportunity_from_any_site(self):
        saved = opportunities.add_own({"title": "Campus Hack", "opportunity_type": "hackathon", "source_url": "https://college.example/hack"}, db_path=self.db)
        self.assertIsNone(saved["platform"])
        opportunities.delete_opportunity(saved["id"], db_path=self.db)
        self.assertFalse(opportunities.list_opportunities(db_path=self.db))

    def test_calculator(self):
        self.assertEqual(calculate("25 * 4 + 10"), "110")
        self.assertEqual(calculate("sqrt(144) + 2^3"), "20.0")
        for bad in ("9**9**9**9", "__import__('os')", "(1).__class__", "open('x')", "'a' * 9", "1 +"):
            with self.subTest(bad), self.assertRaises(ValueError):
                calculate(bad)


class ChatTests(unittest.TestCase):
    class Busy(Exception):
        code = 503

    def ask(self, stream):
        client = type("Client", (), {"models": type("Models", (), {"generate_content_stream": staticmethod(stream)})})
        with patch.object(chat, "get_gemini_client", return_value=client):
            return "".join(chat.stream_chat_response([{"role": "user", "content": "hi"}], provider="gemini", api_key="k"))

    @staticmethod
    def chunk(text=None, call=None):
        part = types.Part(text=text) if call is None else types.Part(
            function_call=types.FunctionCall(name=call[0], args=call[1]), thought_signature=b"sig")
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])

    def test_a_tool_result_goes_back_and_the_answer_is_shown(self):
        seen = []

        def stream(model, contents, config):
            seen.append(list(contents))
            yield self.chunk("The answer is 42.") if len(seen) == 2 else self.chunk(call=("calculate", {"expression": "6*7"}))
        self.assertEqual(self.ask(stream), "The answer is 42.")
        asked, answered = seen[1][-2:]
        self.assertEqual(asked.parts[0].thought_signature, b"sig")
        self.assertIn("42", json.dumps(answered.parts[0].function_response.response))

    def test_endless_tool_calls_are_stopped(self):
        def stream(model, contents, config):
            yield self.chunk(call=("calculate", {"expression": "1+1"}))
        self.assertIn("too many steps", self.ask(stream))

    def test_busy_model_falls_back(self):
        used = []

        def stream(model, contents, config):
            used.append(model)
            if len(used) == 1:
                raise self.Busy()
            yield self.chunk("Hello")
        self.assertEqual(self.ask(stream), "Hello")
        self.assertEqual(len(used), 2)

    def test_never_retries_after_a_tool_ran(self):
        used = []

        def stream(model, contents, config):
            used.append(model)
            next(t for t in config.tools if t.__name__ == "calculate")(expression="1+1")
            raise self.Busy()
            yield
        self.assertIn("calculate", self.ask(stream))
        self.assertEqual(len(used), 1)


class NvidiaStreamTests(unittest.TestCase):
    """Replies are faked at the network level, as the server-sent events NVIDIA returns."""

    def ask(self, *rounds):
        def reply(deltas):
            lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n".encode() for d in deltas] + [b"data: [DONE]\n"]
            return contextlib.nullcontext(iter(lines))
        self.sent = []

        def fake(request, timeout):
            self.sent.append(json.loads(request.data))
            step = rounds[len(self.sent) - 1]
            if isinstance(step, Exception):
                raise step
            return reply(step)
        with patch("rams.ai.nvidia.urlopen", side_effect=fake):
            return list(nvidia.stream_nvidia_chat_response([{"role": "user", "content": "hi"}], api_key="k", base_url="https://x.example/v1"))

    TOOL = [{"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "calculate", "arguments": '{"expres'}}]},
            {"tool_calls": [{"index": 0, "function": {"arguments": 'sion": "6*7"}'}}]}]

    def test_text_arrives_in_pieces(self):
        self.assertEqual(self.ask([{"reasoning_content": "hmm"}, {"content": "Hel"}, {"content": "lo"}]), ["Hel", "lo"])

    def test_fragmented_tool_call_is_run_and_answered(self):
        self.assertEqual("".join(self.ask(self.TOOL, [{"content": "42"}])), "42")
        self.assertIn('"42"', self.sent[1]["messages"][-1]["content"])

    def test_failure_after_a_tool_says_what_ran(self):
        answer = "".join(self.ask(self.TOOL, URLError("down")))
        self.assertIn("down", answer)
        self.assertIn("calculate", answer)

    def test_failure_before_anything_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.ask(URLError("down"))


if __name__ == "__main__":
    unittest.main()
