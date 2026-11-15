import os
import unittest

from meeting_rag.runtime_config import ModelRuntime


class RuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        self.names = ["CONFERENCE_MODEL_MODE", "CONFERENCE_MODEL_URL", "CONFERENCE_MODEL_API_KEY", "DEEPSEEK_API_URL", "DEEPSEEK_API_KEY"]
        self.saved = {name: os.environ.get(name) for name in self.names}
        for name in self.names:
            os.environ.pop(name, None)

    def tearDown(self):
        for name in self.names:
            if self.saved[name] is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = self.saved[name]

    def test_mock_needs_no_credentials(self):
        os.environ["CONFERENCE_MODEL_MODE"] = "mock"
        config = ModelRuntime.from_env()
        self.assertEqual(config.mode, "mock")

    def test_private_requires_explicit_endpoint_and_key(self):
        os.environ["CONFERENCE_MODEL_MODE"] = "private"
        with self.assertRaises(RuntimeError):
            ModelRuntime.from_env()
        os.environ["CONFERENCE_MODEL_URL"] = "http://model.internal/v1/chat/completions"
        os.environ["CONFERENCE_MODEL_API_KEY"] = "test-only"
        config = ModelRuntime.from_env()
        self.assertEqual(config.endpoint, "http://model.internal/v1/chat/completions")

    def test_private_does_not_use_public_credentials(self):
        os.environ["CONFERENCE_MODEL_MODE"] = "private"
        os.environ["DEEPSEEK_API_KEY"] = "public-key"
        with self.assertRaises(RuntimeError):
            ModelRuntime.from_env()

    def test_public_can_use_explicit_legacy_configuration(self):
        os.environ["CONFERENCE_MODEL_MODE"] = "public"
        os.environ["DEEPSEEK_API_URL"] = "https://example.invalid/v1/chat/completions"
        os.environ["DEEPSEEK_API_KEY"] = "test-only"
        config = ModelRuntime.from_env()
        self.assertEqual(config.mode, "public")


if __name__ == "__main__":
    unittest.main()
