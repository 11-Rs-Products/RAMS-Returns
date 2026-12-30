"""Teams shared between accounts: everyone in it sees the same thing, and no one else sees anything."""
import unittest
from unittest.mock import patch

import testing_env  # noqa: F401
from streamlit.testing.v1 import AppTest
from test_accounts import ASHA, BEN, WebsiteCase

from rams import accounts
from rams.ai.tools import execute_tool
from rams.db import get_db, init_db
from rams.services import background, connections, shared_teams, teams
from rams.services.availability import create_recurring_schedule

CARA = accounts.student_id("https://sign.in", "3")
as_ = accounts.acting_as


class SharedTeamTests(WebsiteCase):
    def setUp(self):
        super().setUp()
        with as_(CARA):
            init_db()
        with as_(ASHA):
            local = teams.create_team("Rockets")["id"]
            me = teams.add_member(local, "Asha", "Backend", "python", 8, True)["id"]
            ben = teams.add_member(local, "Ben", "Design")["id"]
            teams.add_availability(ben, "monday", "18:00", "21:00")
            late = teams.add_task(local, "Demo", owner_id=ben)["id"]
            early = teams.add_task(local, "Build", owner_id=me)["id"]
            with get_db() as conn:  # an earlier task that waits for a later one
                conn.execute("UPDATE team_tasks SET depends_on_id = ? WHERE id = ?;", (early, late))
            create_recurring_schedule("Therapy", "monday", "07:00", "20:00", category="other")
            self.team = shared_teams.share(local)
            self.code = shared_teams.invite(self.team)

    def ben_joins(self):
        with as_(BEN):
            who = {name: i for i, name in shared_teams.look_inside(self.code)["waiting"].items()}
            return shared_teams.join(self.code, member_id=who["Ben"])

    def view(self, student, number):
        with as_(student):
            return teams.team_overview(*shared_teams.locate(number))

    def test_sharing_moves_the_whole_team(self):
        view = self.view(ASHA, self.team)
        self.assertEqual({(m["name"], bool(m["is_self"]), m["joined"]) for m in view["members"]}, {("Asha", True, True), ("Ben", False, False)})
        self.assertEqual({(t["title"], t["owner"], t["depends_on"]) for t in view["tasks"]}, {("Build", "Asha", None), ("Demo", "Ben", "Build")})
        with as_(ASHA):
            self.assertEqual([t["shared"] for t in shared_teams.everything()], [True])

    def test_both_see_each_others_changes(self):
        number = self.ben_joins()
        with as_(BEN):
            team, place = shared_teams.locate(number)
            teams.add_task(team, "Slides", db_path=place)
        self.assertIn("Slides", [t["title"] for t in self.view(ASHA, self.team)["tasks"]])
        self.assertEqual({m["name"]: bool(m["is_self"]) for m in self.view(BEN, number)["members"]}, {"Asha": False, "Ben": True})

    def test_free_time_is_shared_and_nothing_else(self):
        number = self.ben_joins()
        view = self.view(BEN, number)
        free = {m["name"]: m["free"] for m in view["members"]}
        self.assertEqual(free["Asha"]["monday"], [(20 * 60, 23 * 60)])
        self.assertEqual(free["Ben"], {})  # what Asha guessed is gone, and Ben has no routine yet
        self.assertNotIn("Therapy", str(view))
        self.assertNotIn(ASHA, str(view))
        with as_(ASHA):
            self.assertNotIn(b"Therapy", shared_teams.locate(self.team)[1].read_bytes())
        with as_(BEN):
            create_recurring_schedule("Work", "monday", "07:00", "21:00", category="other")
        with patch.object(background, "JOBS", (shared_teams.share_free_time,)):
            background.run_once()
        with as_(ASHA):
            window = teams.shared_windows(*[shared_teams.locate(self.team)[0]], db_path=shared_teams.locate(self.team)[1])["windows"]
        self.assertIn(("monday", "21:00", "23:00"), {(w["day"], w["start_time"], w["end_time"]) for w in window})

    def test_outsiders_get_nothing(self):
        with as_(BEN):
            self.assertEqual(shared_teams.everything(), [])
            for action in (shared_teams.locate, shared_teams.invite, shared_teams.delete, shared_teams.leave):
                with self.assertRaises(ValueError):
                    action(self.team)
            key = self.code.replace("-", "")[:8]
            with get_db() as conn:  # even with the team's key in their own database
                conn.execute("INSERT INTO linked_teams (id, team_key) VALUES (1, ?);", (key,))
            with self.assertRaises(ValueError):
                shared_teams.locate(shared_teams.FIRST_NUMBER + 1)
            answer = execute_tool("get_team_overview", {"team_id": shared_teams.FIRST_NUMBER + 1})
            self.assertFalse(answer["success"])
            self.assertEqual(shared_teams.everything(), [])

    def test_only_a_good_code_opens_a_team(self):
        clean = self.code.replace("-", "")
        with as_(CARA):
            for wrong in ("", "ABC", clean[:8] + "A" * 12, "A" * 8 + clean[8:], "../" + clean, clean[:8]):
                with self.assertRaises(ValueError, msg=wrong):
                    shared_teams.look_inside(wrong)
            self.assertEqual(shared_teams.look_inside(f" {self.code.lower()} ")["name"], "Rockets")
        with as_(ASHA):
            self.assertEqual(shared_teams.invite(self.team), self.code)
            with get_db(shared_teams.locate(self.team)[1]) as conn:
                conn.execute("UPDATE team_invites SET expires_at = 1;")
        with as_(CARA), self.assertRaises(ValueError):
            shared_teams.join(self.code, "Cara")
        with as_(ASHA):
            self.assertNotEqual(shared_teams.invite(self.team), self.code)

    def test_a_name_is_taken_only_once(self):
        with as_(BEN):
            who = next(iter(shared_teams.look_inside(self.code)["waiting"]))
        self.ben_joins()
        with as_(CARA):
            with self.assertRaises(ValueError):
                shared_teams.join(self.code, member_id=who)
            with self.assertRaises(ValueError):
                shared_teams.join(self.code, "ben")
            self.assertEqual(shared_teams.everything(), [])
            shared_teams.join(self.code, "Cara")
        self.assertEqual(self.ben_joins_again(), 3)

    def ben_joins_again(self):
        with as_(BEN):
            shared_teams.join(self.code, "Ben two")
            return len(self.view(BEN, shared_teams.everything()[0]["id"])["members"])

    def test_who_may_remove_and_delete(self):
        number = self.ben_joins()
        ids = {m["name"]: m["id"] for m in self.view(ASHA, self.team)["members"]}
        with as_(BEN):
            for action in (lambda: shared_teams.delete(number), lambda: shared_teams.remove_member(number, ids["Asha"]),
                           lambda: teams.remove_member(ids["Asha"], shared_teams.locate(number)[1]), lambda: teams.clear_availability(ids["Asha"], shared_teams.locate(number)[1]),
                           lambda: teams.add_availability(ids["Asha"], "monday", "08:00", "09:00", shared_teams.locate(number)[1])):
                with self.assertRaises(ValueError):
                    action()
        with as_(ASHA):
            shared_teams.remove_member(self.team, ids["Ben"])
        with as_(BEN):
            self.assertEqual(shared_teams.everything(), [])
            with self.assertRaises(ValueError):  # the old code no longer lets them back in
                shared_teams.join(self.code, "Ben")

    def test_leaving_hands_the_team_on_and_the_last_one_ends_it(self):
        number = self.ben_joins()
        with as_(ASHA):
            file = shared_teams.locate(self.team)[1]
            connections.end_all()  # what erasing or deleting an account does
            self.assertEqual(shared_teams.everything(), [])
        with as_(BEN):
            self.assertTrue(shared_teams.is_owner(number))
            self.assertEqual([t["owner"] for t in self.view(BEN, number)["tasks"] if t["title"] == "Build"], [None])
            shared_teams.leave(number)
        self.assertFalse(file.exists())

    def test_chat_works_with_shared_teams(self):
        number = self.ben_joins()
        with as_(BEN):
            self.assertEqual(execute_tool("get_team_overview", {})["result"]["teams"], [{"id": number, "name": "Rockets", "shared": True}])
            self.assertTrue(execute_tool("add_team_task", {"team_id": number, "title": "Poster"})["success"])
            self.assertTrue(execute_tool("suggest_team_task_owners", {"team_id": number})["success"])
            self.assertTrue(execute_tool("find_team_meeting_times", {"team_id": number})["success"])
        self.assertIn("Poster", [t["title"] for t in self.view(ASHA, self.team)["tasks"]])


class TeamPageTests(WebsiteCase):
    def open(self, student):
        who = patch.object(accounts, "_find_student", lambda: student)
        who.start()
        self.addCleanup(who.stop)
        page = AppTest.from_string("from rams.ui import common, team\ncommon.show_notices()\nteam.render()", default_timeout=30).run()
        self.assertFalse(page.exception, [e.value for e in page.exception])
        return page

    def test_each_member_sees_what_they_may_do(self):
        with as_(ASHA):
            number = shared_teams.share(teams.create_team("Rockets")["id"], "Asha")
            code = shared_teams.invite(number)
            team, place = shared_teams.locate(number)
            teams.add_member(team, "Dev", db_path=place)
            teams.add_task(team, "Slides", db_path=place)
        with as_(BEN):
            shared_teams.join(code, "Ben")
        asha, ben = self.open(ASHA), self.open(BEN)
        self.assertIn("Delete team", [b.label for b in asha.button])
        self.assertNotIn("Delete team", [b.label for b in ben.button])
        # Asha may remove Ben and Dev. Ben may remove only Dev, who has no account.
        self.assertEqual([[b.label for b in p.button].count("Remove") for p in (asha, ben)], [2, 1])
        ben.checkbox[0].check().run()
        self.assertFalse(ben.exception)
        with as_(ASHA):
            self.assertEqual(teams.list_tasks(team, place)[0]["status"], "completed")

    def test_a_task_a_teammate_just_deleted_is_explained(self):
        with as_(ASHA):
            team, place = shared_teams.locate(shared_teams.share(teams.create_team("Rockets")["id"], "Asha"))
            task = teams.add_task(team, "Slides", db_path=place)["id"]
        page = self.open(ASHA)
        real = teams.update_task

        def late(*args, **changes):
            teams.delete_task(task, place)
            return real(*args, **changes)
        with patch.object(teams, "update_task", late):
            page.checkbox[0].check().run()
        self.assertFalse(page.exception)
        self.assertIn("not found", page.error[0].value)


class OwnComputerTests(unittest.TestCase):
    def test_sharing_needs_the_website(self):
        with self.assertRaisesRegex(ValueError, "website"):
            shared_teams.look_inside("A" * 20)
        self.assertFalse(any(t["shared"] for t in shared_teams.everything()))
        shared_teams.share_free_time()


if __name__ == "__main__":
    unittest.main()
