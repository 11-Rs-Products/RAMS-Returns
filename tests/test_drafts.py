"""Drafts: nothing invented gets past unnoticed, the signature is real, and the student stays in control."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import testing_env  # noqa: F401

from rams.ai import writer
from rams.ai.runtime import ACTIVE_AI, execute_model_tool
from rams.db import init_db
from rams.services import drafts, opportunities
from rams.services.data_export import erase_everything, export_json
from rams.services.profile import save_profile
from rams.timeutil import today_local


class DraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        change = patch("rams.db.DEFAULT_DB_PATH", Path(folder.name) / "d.db")
        change.start()
        self.addCleanup(change.stop)
        init_db()
        save_profile({"name": "Asha Rao", "education": "BTech, 2nd year", "skills": "Python, SQL, learning React",
                      "experience": "Built a Flask app that tracks library books. Finalist in a college data quiz."})
        self.opp = opportunities.get_opportunity(opportunities.save_opportunity({
            "title": "Web Development Internship", "opportunity_type": "internship", "organizer": "Acme", "registration_deadline": today_local().isoformat(),
            "required_skills": "JavaScript, Node.js, Python, Version Control (Git, SVN)", "description": "A 3 month role."})["id"])

    def check(self, text, purpose=""):
        return " ".join(drafts.check(text, purpose, self.opp))

    def test_true_statements_pass(self):
        for text in ("I am a second-year BTech student.", "I built a Flask app that tracks library books.", "I was a finalist in a college data quiz.",
                     "I know Python and I want to learn JavaScript.", "I am applying for the Web Development Internship at Acme.", "I am learning React.", "I know Python and SQL.", "I know you are busy.",
                     "The 3 month length suits me.", "You use Node.js, which I haven't tried yet."):
            self.assertEqual(self.check(text), "", text)

    def test_inventions_are_pointed_out(self):
        for text, expected in (("I have built small personal projects to practise frontend basics.", "can't find this"), ("In my coursework, I use Python.", "can't find this"),
                               ("I have strong experience.", "can't find this"), ("I won a national robotics medal.", "can't find this"), ("My grade is 9.2 out of 10.", "9.2"),
                               ("I completed two internships.", "two internships"), ("I know JavaScript, and I am eager to learn Node.js.", "doesn't mention JavaScript."),
                               ("I used Node.js daily.", "Node.js"), ("I know Docker and Kubernetes.", "can't find this"), ("Regards, [Your Name]", "[Your Name]"), ("See https://asha.dev", "https://asha.dev")):
            self.assertIn(expected, self.check(text), text)

    def test_what_the_student_typed_counts_as_true(self):
        self.assertEqual(self.check("I can work 15 hours a week.", "I can do 15 hours a week"), "")

    def test_signature_is_always_the_students(self):
        for ending in ("\n\nThank you for your time.\n\nBest regards,\nAisha Patel", "\n\nKind regards\n[Name]", "\n\nAsha Rao", " Thank you.", ""):
            self.assertEqual(drafts.sign("Hello,\n\nMy text." + ending, "Asha Rao"), "Hello,\n\nMy text.\n\nThank you,\nAsha Rao", ending)
        self.assertEqual(drafts.sign("Hello,\n\nMy text.", ""), "Hello,\n\nMy text.\n\nThank you.")

    def test_a_false_draft_is_sent_back_once(self):
        self.assertEqual(drafts.left_out("Web Development Internship. I know SQL.", self.opp), ["Python"])
        self.assertEqual(drafts.left_out("I would like to learn Python.", self.opp), ["Python"])
        self.assertIn("already have: Python, SQL\n", drafts.student_facts())
        replies = [json.dumps({"subject": "Hi", "body": b}) for b in ("I led a team of 12.", "I know Python.")]
        with patch.object(writer, "ask_json", side_effect=replies) as ask:
            draft = writer.write("application", "", self.opp)
        self.assertEqual(draft["body"], "I know Python.\n\nThank you,\nAsha Rao")
        self.assertIn("I led a team of 12.", ask.call_args[0][0][0].text)

    def test_a_reply_with_raw_line_breaks_is_read(self):
        with patch.object(writer, "ask_json", return_value='```json\n{"subject": "Hi", "body": "Hello,\n\nOne question."}\n```'):
            self.assertTrue(writer.write("question", "Hours?", self.opp)["body"].startswith("Hello,\n\nOne question."))

    def test_an_unreadable_reply_is_asked_for_again(self):
        with patch.object(writer, "ask_json", side_effect=['{"subject": "Hi", "body": "Say "no" now"}', '{"subject": "Hi", "body": "Fine."}']):
            self.assertTrue(writer.write("question", "Hours?", self.opp)["body"].startswith("Fine."))

    def test_missing_details_are_asked_for(self):
        for args in (("application", "", None), ("question", " ", self.opp), ("email", "", None)):
            with self.assertRaises(ValueError):
                writer.write(*args)

    def test_drafts_outlive_the_opportunity_and_can_be_erased(self):
        drafts.save("application", "Hi", "Text", "", self.opp["id"])
        opportunities.delete_opportunity(self.opp["id"])
        self.assertIsNone(drafts.list_drafts()[0]["opportunity_title"])
        self.assertIn('"body": "Text"', export_json())
        erase_everything()
        self.assertEqual(drafts.list_drafts(), [])

    def test_saved_search_matches_words_across_title_and_company(self):
        find = lambda q: len(opportunities.list_opportunities(query=q))
        self.assertEqual((find("web acme"), find("Acme development"), find("web globex"), find("")), (1, 1, 0, 1))

    def test_email_link_keeps_the_text(self):
        parts = parse_qs(urlsplit(drafts.mailto("Q & A?", "Line 1\n50% + more")).query)
        self.assertEqual((parts["subject"], parts["body"]), (["Q & A?"], ["Line 1\r\n50% + more"]))

    def test_chat_saves_and_reports_problems_but_never_sends(self):
        token = ACTIVE_AI.set(("nvidia", "some-model", "key"))
        self.addCleanup(ACTIVE_AI.reset, token)
        with patch.object(writer, "ask_json", return_value='{"subject": "Hi", "body": "I led a team of 12."}') as ask:
            result = execute_model_tool("write_draft", {"kind": "application", "request": "Apply", "opportunity_id": self.opp["id"]})["result"]
            email = execute_model_tool("write_draft", {"kind": "email", "request": "I led a team of 12", "opportunity_id": "None"})["result"]
        self.assertIn("nvidia", ask.call_args[0])  # the same AI the student is chatting with
        self.assertEqual(email["problems"], [])
        self.assertFalse(result["sent"])
        self.assertTrue(result["problems"])
        self.assertEqual(len(drafts.list_drafts()), 2)


if __name__ == "__main__":
    unittest.main()
