"""Speaking to RAMS and reading answers aloud."""
import json
import unittest
from unittest.mock import patch

import testing_env  # noqa: F401

from rams.ai import voice
from rams.ui import voice as voice_ui


class VoiceTests(unittest.TestCase):
    def test_only_the_words_come_back(self):
        with patch.object(voice, "ask_json", return_value='{"text": " Maths test on Friday "}') as ask:
            self.assertEqual(voice.write_down(b"sound", "audio/wav", "k"), "Maths test on Friday")
        self.assertEqual(ask.call_args.args[0][0].inline_data.data, b"sound")
        for silence in ("{}", '{"text": null}', '{"text": ""}'):
            with patch.object(voice, "ask_json", return_value=silence):
                self.assertEqual(voice.write_down(b"", "", "k"), "")

    def test_long_recordings_are_refused(self):
        with patch.object(voice, "MAX_BYTES", 3), patch.object(voice, "ask_json") as ask, self.assertRaises(ValueError):
            voice.write_down(b"four", "audio/wav", "k")
        ask.assert_not_called()

    def test_marks_are_not_read_out(self):
        answer = "## Today\n\n- **Essay**, 18:00–19:30 🎉\n- [Guide](https://x.y/z) https://a.b\n\n| Day | Task |\n|---|---|\n| Mon | Lab_report |\n```\ncode\n```\nWell-known 5 - 3."
        self.assertEqual(voice.speakable(answer), "Today\nEssay, 18:00 to 19:30\nGuide\nDay Task\nMon Lab report\nWell-known 5 - 3.")

    def test_an_answer_cannot_run_code(self):
        nasty = '</script><script>alert(1)</script> "); alert(2); ("'
        with patch.object(voice_ui.components, "html") as html:
            voice_ui.say(nasty)
        page = html.call_args.args[0]
        self.assertEqual((page.count("<script"), page.count("</script")), (1, 1))
        pieces = page.split("const piece of ", 1)[1].split("]) speech", 1)[0] + "]"
        self.assertIn('"); alert(2); ("', " ".join(json.loads(pieces)))


if __name__ == "__main__":
    unittest.main()
