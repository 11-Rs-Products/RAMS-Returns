"""MVP workflows: planning rules, replanning, capacity, confirmations, teams, export."""
import testing_env  # noqa: F401  isort:skip

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from rams.ai import runtime as runtime
from rams.services import pipeline as pipeline
from rams.services import planning as planner
from rams.services import teams as teams
from rams.services.availability import create_one_time_commitment, create_recurring_schedule
from rams.services.calendar_export import plan_to_ics
from rams.db import init_db
from rams.services.opportunities import platform_for_url, save_opportunity
from rams.services.tasks import create_task, get_task, list_tasks
from rams.timeutil import due_day_and_cutoff
from rams.ai.tools import TOOLS_REGISTRY

IST = ZoneInfo("Asia/Kolkata")
WED = datetime(2027, 3, 10, 10, 5, tzinfo=IST)  # a Wednesday
MON = "2027-03-08"


class Base(unittest.TestCase):
    def setUp(self):
        handle, self.db = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        init_db(db_path=self.db)
        env = patch.dict(os.environ, {"RAMS_TIMEZONE": "Asia/Kolkata"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(os.unlink, self.db)

    def task(self, title="T", minutes=60, due=None, priority="medium"):
        return create_task(title, due_at=due, priority=priority, estimated_minutes=minutes, db_path=self.db)

    def plan(self, week="this week", now=WED, **kw):
        return planner.generate_weekly_plan(week, now=now, db_path=self.db, **kw)

    def minutes(self, result, task):
        return sum(s["duration_minutes"] for s in result["sessions"] if s["task_id"] == task["id"])


class PlannerRules(Base):
    def test_short_task_does_not_block_others(self):
        short, big = self.task("short", 20, "2027-03-17", "high"), self.task("big", 120)
        r = self.plan("next week")
        self.assertEqual((20, 120), (self.minutes(r, short), self.minutes(r, big)))
        self.assertEqual({"2027-03-15"}, {s["date"] for s in r["sessions"]})

    def test_awkward_length_is_fully_scheduled(self):
        for n in (31, 100, 185):
            with self.subTest(n):
                t = self.task(f"t{n}", n)
                r = self.plan()
                self.assertEqual(n, self.minutes(r, t))
                self.assertNotIn(t["id"], r["summary"]["tasks_not_scheduled"])

    def test_nothing_in_the_past(self):
        self.task(minutes=600)
        self.assertTrue(all((s["date"], s["start_time"]) >= ("2027-03-10", "10:15") for s in self.plan()["sessions"]))

    def test_finished_week_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "already over"):
            self.plan("2027-03-01")

    def test_overdue_work_comes_first(self):
        self.task("later", 60, "2027-03-11", "high")
        late = self.task("late", 60, "2027-03-08", "low")
        first = self.plan()["sessions"][0]
        self.assertEqual(late["id"], first["task_id"])
        self.assertIn("OVERDUE", first["notes"])

    def test_deadline_time_is_local_and_respected(self):
        t = self.task("exam prep", 120, "2027-03-10T12:00:00+05:30")
        sessions = [s for s in self.plan()["sessions"] if s["task_id"] == t["id"]]
        self.assertTrue(sessions and all(s["date"] == "2027-03-10" and s["end_time"] <= "12:00" for s in sessions))

    def test_utc_deadline_lands_on_the_local_day(self):
        self.assertEqual("2027-03-11", due_day_and_cutoff("2027-03-10T20:00:00Z", IST)[0].isoformat())

    def test_avoidable_miss_is_avoided(self):
        self.task("huge", 40 * 60, "2027-03-21", "high")
        small = self.task("small", 60, "2027-03-16", "low")
        self.assertEqual(60, self.minutes(self.plan("next week"), small))

    def test_invariants_on_a_crowded_week(self):
        create_recurring_schedule("Class", "weekdays", "09:00", "15:00", category="class", db_path=self.db)
        create_one_time_commitment("Trip", "2027-03-13", "08:00", "20:00", db_path=self.db)
        made = [self.task(f"n{i}", 25 + 37 * i, f"2027-03-{10 + i % 5}", ("low", "medium", "high")[i % 3]) for i in range(14)]
        r = self.plan()
        by_day = {}
        for s in r["sessions"]:
            by_day.setdefault(s["date"], []).append((s["start_time"], s["end_time"]))
            self.assertLessEqual(s["date"], get_task(s["task_id"], self.db)["due_at"])
            if s["date"] < "2027-03-13":
                self.assertFalse(s["start_time"] < "15:00" and s["end_time"] > "09:00")
        for slots in by_day.values():
            slots.sort()
            self.assertTrue(all(a[1] <= b[0] for a, b in zip(slots, slots[1:])))
        for t in made:
            short = self.minutes(r, t) < t["estimated_minutes"]
            self.assertEqual(short, t["id"] in r["summary"]["tasks_not_scheduled"])

    def test_completed_sessions_reduce_remaining_work(self):
        t = self.task(minutes=120)
        r = self.plan()
        planner.complete_session(planner.get_plan(r["plan_id"], self.db)["sessions"][0]["id"], self.db)
        self.assertEqual(30, self.minutes(self.plan(), t))

    def test_move_cannot_overlap_a_class(self):
        self.task()
        create_recurring_schedule("Class", "friday", "09:00", "15:00", category="class", db_path=self.db)
        sid = planner.get_plan(self.plan()["plan_id"], self.db)["sessions"][0]["id"]
        with self.assertRaisesRegex(ValueError, "routine"):
            planner.move_session(sid, "2027-03-12", "14:00", "15:30", self.db)


class Replanning(Base):
    def test_missed_work_moves_and_old_plan_waits_for_approval(self):
        t = self.task(minutes=60)
        old = self.plan(now=WED - timedelta(days=2))
        planner.activate_plan(old["plan_id"], self.db)
        r = planner.replan_week(self.db, WED)
        self.assertEqual(1, len(r["missed"]))
        self.assertEqual(60, self.minutes(r, t))
        self.assertGreaterEqual(r["sessions"][0]["date"], "2027-03-10")
        self.assertEqual("active", planner.get_plan(old["plan_id"], self.db)["status"])
        planner.activate_plan(r["plan_id"], self.db)
        self.assertEqual("archived", planner.get_plan(old["plan_id"], self.db)["status"])
        self.assertEqual([], planner.get_missed_sessions(self.db, WED))

    def test_hand_moved_session_is_kept(self):
        t = self.task(minutes=60)
        old = self.plan()
        planner.activate_plan(old["plan_id"], self.db)
        sid = planner.get_plan(old["plan_id"], self.db)["sessions"][0]["id"]
        planner.move_session(sid, "2027-03-12", "18:00", "19:00", self.db)
        r = planner.replan_week(self.db, WED)
        self.assertEqual([("2027-03-12", "18:00")], [(s["date"], s["start_time"]) for s in r["sessions"]])
        self.assertEqual(60, self.minutes(r, t))
        self.assertEqual(1, planner.get_plan(r["plan_id"], self.db)["sessions"][0]["is_manual"])

    def test_what_now(self):
        self.assertEqual("free", planner.what_now(self.db, WED)["action"])
        self.task("near", 60, "2027-03-11")
        self.task("far", 60, "2027-03-20", "high")
        self.assertEqual("near", planner.what_now(self.db, WED)["title"])
        create_recurring_schedule("Class", "wednesday", "10:00", "11:00", category="class", db_path=self.db)
        self.assertEqual("busy", planner.what_now(self.db, WED)["action"])
        self.assertEqual("rest", planner.what_now(self.db, WED.replace(hour=23, minute=30))["action"])


class Capacity(Base):
    def opp(self, **kw):
        data = {"title": "Hack", "opportunity_type": "hackathon", "source_url": "https://hack.devpost.com/",
                "platform": "Devpost", "registration_deadline": "2027-03-12", "submission_deadline": "2027-03-16"}
        return save_opportunity({**data, **kw}, db_path=self.db)["id"]

    def check(self, oid, hours=10, **kw):
        return pipeline.check_capacity(oid, hours, now=WED, db_path=self.db, **kw)

    def test_fits_then_does_not(self):
        oid = self.opp()
        self.assertEqual("fits", self.check(oid)["verdict"])
        self.assertEqual("does_not_fit", self.check(oid, 200)["verdict"])
        self.assertEqual([], list_tasks(db_path=self.db))

    def test_reports_what_slips(self):
        create_recurring_schedule("Busy", "everyday", "07:00", "20:00", category="class", db_path=self.db)
        self.task("Essay", 600, "2027-03-15", "low")
        r = self.check(self.opp())
        self.assertEqual("does_not_fit", r["verdict"])
        self.assertEqual(["Essay"], [s["title"] for s in r["slipping"]])

    def test_unknown_or_closed_dates_are_not_guessed(self):
        self.assertEqual("unknown", self.check(self.opp(submission_deadline=None))["verdict"])
        closed = self.opp(title="Closed", source_url="https://closed.devpost.com/", registration_deadline="2027-03-01")
        self.assertIn("Registration closed", self.check(closed)["message"])
        self.assertTrue(self.check(closed, already_registered=True)["success"])

    def test_pursue_once_only_after_confirmation(self):
        oid = self.opp()
        self.assertTrue(pipeline.pursue(oid, 10, now=WED, db_path=self.db)["confirmation_required"])
        self.assertEqual([], list_tasks(db_path=self.db))
        self.assertTrue(pipeline.pursue(oid, 10, confirmed=True, now=WED, db_path=self.db)["success"])
        self.assertFalse(pipeline.pursue(oid, 10, confirmed=True, now=WED, db_path=self.db)["success"])
        self.assertEqual(4, len(list_tasks(db_path=self.db)))
        row = pipeline.get_pipeline(self.db)[0]
        self.assertEqual(("interested", 4, 0), (row["stage"], row["task_count"], row["tasks_done"]))

    def test_devpost_hosts(self):
        for url, ok in {"https://treehacks.devpost.com/": True, "https://x.devpost.com/rules": True,
                        "https://x.devpost.com/project-gallery": False, "https://help.devpost.com/": False,
                        "https://devpost.com/software/app": False, "https://devpost.com.evil.com/": False,
                        "https://evil-devpost.com/": False, "https://a.b.devpost.com/": False}.items():
            self.assertEqual("Devpost" if ok else None, platform_for_url(url, require_listing=True), url)


class Trust(Base):
    def test_every_tool_reaches_both_providers(self):
        names = set(TOOLS_REGISTRY)
        self.assertEqual(names, {t.__name__ for t in runtime.model_tools()})
        self.assertEqual(names, {d["function"]["name"] for d in runtime.openai_tool_definitions()})

    def test_gemini_accepts_every_tool(self):
        from google.genai import types
        for tool in runtime.model_tools():
            types.FunctionDeclaration.from_callable_with_api_option(callable=tool)

    def test_model_never_sees_confirmed(self):
        self.assertNotIn('"confirmed"', json.dumps(runtime.openai_tool_definitions()))

    def test_model_cannot_confirm_its_own_deletion(self):
        t, log = self.task(), []
        for _ in range(2):
            runtime.execute_model_tool("delete_student_task", {"task_id": t["id"], "confirmed": True}, log, self.db)
        self.assertIsNotNone(get_task(t["id"], self.db))
        pending = runtime.list_pending_actions(self.db)
        self.assertEqual(1, len(pending))
        self.assertIn("waiting for you", runtime.describe_turn(log))
        self.assertTrue(runtime.resolve_pending_action(pending[0]["id"], True, self.db)["success"])
        self.assertIsNone(get_task(t["id"], self.db))
        self.assertFalse(runtime.resolve_pending_action(pending[0]["id"], True, self.db)["success"])
        self.assertEqual(["success", "awaiting_confirmation", "awaiting_confirmation"],
                         [r["status"] for r in runtime.list_action_log(db_path=self.db)])

    def test_every_confirm_tool_is_gated(self):
        t = self.task()
        sid = planner.get_plan(self.plan()["plan_id"], self.db)["sessions"][0]["id"]
        rid = create_recurring_schedule("Gym", "friday", "17:00", "18:00", db_path=self.db)["id"]
        cid = create_one_time_commitment("Doctor", "2027-03-12", "10:00", "11:00", db_path=self.db)["id"]
        soon = (datetime.now(IST) + timedelta(days=10)).date().isoformat()
        oid = save_opportunity({"title": "H", "opportunity_type": "hackathon", "source_url": "https://h.devpost.com/",
                                "platform": "Devpost", "submission_deadline": soon}, db_path=self.db)["id"]
        args = {"delete_student_task": {"task_id": t["id"]}, "remove_study_session": {"session_id": sid},
                "delete_recurring_schedule": {"schedule_id": rid}, "delete_one_time_commitment": {"commitment_id": cid},
                "pursue_opportunity": {"opportunity_id": oid}}
        self.assertEqual(runtime.CONFIRM_TOOLS, set(args))
        for name, a in args.items():
            r = runtime.execute_model_tool(name, {**a, "confirmed": True}, db_path=self.db)
            self.assertTrue(r["result"]["confirmation_required"], name)
        self.assertEqual(5, len(runtime.list_pending_actions(self.db)))

    def test_cancel_changes_nothing(self):
        t = self.task()
        runtime.execute_model_tool("delete_student_task", {"task_id": t["id"]}, db_path=self.db)
        runtime.resolve_pending_action(runtime.list_pending_actions(self.db)[0]["id"], False, self.db)
        self.assertIsNotNone(get_task(t["id"], self.db))

    def test_silence_is_not_success(self):
        self.assertIn("no action was taken", runtime.describe_turn([]))
        log = []
        runtime.execute_model_tool("complete_student_task", {"task_id": 999}, log, self.db)
        self.assertIn("failed", runtime.describe_turn(log))

    def test_empty_gemini_reply_reports_real_outcome(self):
        from rams.ai import chat as llm_client

        class Models:
            def generate_content_stream(self, model, contents, config):
                next(t for t in config.tools if t.__name__ == "calculate")(expression="1/0")
                yield type("Chunk", (), {"candidates": []})()
        with patch.object(llm_client, "get_gemini_client", return_value=type("C", (), {"models": Models()})()):
            text = "".join(llm_client.stream_chat_response([{"role": "user", "content": "x"}], provider="gemini"))
        self.assertIn("`calculate` failed", text)
        self.assertNotIn("✅", text)


class Teams(Base):
    def setUp(self):
        super().setUp()
        self.team = teams.create_team("Rockets", self.db)["id"]
        self.a = teams.add_member(self.team, "Asha", skills="python backend", weekly_hours=5, db_path=self.db)["id"]
        self.b = teams.add_member(self.team, "Bo", skills="design", weekly_hours=10, db_path=self.db)["id"]

    def test_shared_windows_and_unknown_availability(self):
        teams.add_availability(self.a, "monday", "18:00", "21:00", self.db)
        self.assertEqual(["Bo"], teams.shared_windows(self.team, db_path=self.db)["missing_availability"])
        teams.add_availability(self.b, "monday", "19:00", "22:00", self.db)
        w = teams.shared_windows(self.team, db_path=self.db)["windows"]
        self.assertEqual([("monday", "19:00", "21:00")], [(x["day"], x["start_time"], x["end_time"]) for x in w])

    def test_partial_attendance_spans_arrivals(self):
        c = teams.add_member(self.team, "Cy", db_path=self.db)["id"]
        for m, s, e in ((self.a, "10:00", "12:00"), (self.b, "10:00", "12:00"), (c, "11:00", "12:00")):
            teams.add_availability(m, "friday", s, e, self.db)
        got = {(w["start_time"], w["end_time"], len(w["members"])) for w in teams.shared_windows(self.team, 60, 2, self.db)["windows"]}
        self.assertEqual({("11:00", "12:00", 3), ("10:00", "12:00", 2)}, got)

    def test_own_availability_comes_from_routine(self):
        teams.add_member(self.team, "Me", is_self=True, db_path=self.db)
        create_recurring_schedule("Class", "monday", "07:00", "20:00", category="class", db_path=self.db)
        me = teams.list_members(self.team, self.db)[-1]
        self.assertEqual([(1200, 1380)], me["free"]["monday"])

    def test_owner_suggestions_are_fair_and_capped(self):
        teams.add_task(self.team, "Python API", 240, db_path=self.db)
        teams.add_task(self.team, "Python tests", 120, db_path=self.db)
        teams.add_task(self.team, "Everything else", 6000, db_path=self.db)
        got = {s["title"]: s["owner"] for s in teams.suggest_owners(self.team, self.db)}
        self.assertEqual({"Python API": "Asha", "Python tests": "Bo", "Everything else": None}, got)
        self.assertTrue(all(t["owner_id"] is None for t in teams.list_tasks(self.team, self.db)))

    def test_issues(self):
        first = teams.add_task(self.team, "Build", 600, "2099-01-10", self.a, db_path=self.db)["id"]
        teams.add_task(self.team, "Demo", 60, "2099-01-05", depends_on_id=first, db_path=self.db)
        teams.add_task(self.team, "Now", 600, None, self.a, db_path=self.db)
        issues = " ".join(teams.team_overview(self.team, self.db)["issues"])
        for expected in ("Asha is overloaded", "'Demo' has no owner", "due before 'Build'", "availability is unknown"):
            self.assertIn(expected, issues)
        teams.remove_member(self.a, self.db)
        self.assertIsNone(teams.list_tasks(self.team, self.db)[0]["owner_id"])


class Export(Base):
    def test_ics(self):
        self.task("Essay, part 1; " + "é" * 60, 60)
        plan = planner.get_plan(self.plan()["plan_id"], self.db)
        ics = plan_to_ics(plan, IST)
        self.assertIn("DTSTART:20270310T044500Z", ics)
        self.assertIn("Essay\\, part 1\\;", ics)
        self.assertTrue(all(len(line.encode()) <= 75 for line in ics.split("\r\n")))


if __name__ == "__main__":
    unittest.main()
