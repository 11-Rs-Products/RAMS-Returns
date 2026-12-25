import testing_env  # noqa: F401  isort:skip
import os
import unittest
from unittest.mock import patch

from rams.ai.nvidia import generate_nvidia_response, nvidia_config


class NvidiaIntegrationTests(unittest.TestCase):
    def test_missing_credentials_are_clear(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "NVIDIA_API_KEY"):
                nvidia_config()

    def test_invalid_endpoint_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "BASE_URL"):
            nvidia_config(api_key="test", base_url="not-a-url")

    def test_mocked_nemotron_response(self):
        with patch("rams.ai.nvidia._request", return_value={"choices": [{"message": {"content": "Hello from Nemotron"}}]}):
            result = generate_nvidia_response([{"role": "user", "content": "Hello"}], api_key="test")
        self.assertEqual("Hello from Nemotron", result["text"])
        self.assertEqual("nvidia", result["provider"])

    def test_mocked_nemotron_tool_call_uses_existing_dispatcher(self):
        responses = [
            {"choices": [{"message": {"content": None, "tool_calls": [{"id": "call-1", "function": {"name": "calculate", "arguments": '{"expression":"2 + 2"}'}}]}}]},
            {"choices": [{"message": {"content": "The answer is 4."}}]},
        ]
        with patch("rams.ai.nvidia._request", side_effect=responses):
            result = generate_nvidia_response([{"role": "user", "content": "Calculate 2 + 2"}], api_key="test")
        self.assertEqual("The answer is 4.", result["text"])


if __name__ == "__main__":
    unittest.main()
