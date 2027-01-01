"""The AI keys: that nothing plugin code can reach leads to them.

    python -m unittest discover tests
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

with mock.patch("docker.from_env"):  # the broker connects to Docker on import
    from broker import main as broker  # noqa: E402
from broker.providers.ai import gemini  # noqa: E402
from dopplerbot import logs  # noqa: E402

KEY = "AIza-not-a-real-key"


def bot_mounts() -> dict[str, str]:
    """{path in the project: options} of what docker-compose.yaml gives the bot."""
    compose = (ROOT / "docker-compose.yaml").read_text(encoding="utf-8")
    service = re.search(r"^  bot:\n(.*?)^  \w+:\n", compose, re.MULTILINE | re.DOTALL).group(1)
    volumes = re.search(r"^    volumes:\n((?:^      .*\n)+)", service, re.MULTILINE).group(1)
    mounts = re.findall(r"^      - (\S+?):/\S+?(?::(\w+))?$", volumes, re.MULTILINE)
    return dict(mounts)


class ComposeTest(unittest.TestCase):
    def test_the_bot_only_gets_folders_without_secrets(self):
        # Adding one here is a decision: plugins can read everything in it.
        self.assertLessEqual(set(bot_mounts()), {
            "./dopplerbot", "./config", "./plugins", "./packages", "./savedata", "./logs",
        })

    def test_the_bot_can_only_write_its_own_data(self):
        writable = {path for path, options in bot_mounts().items() if options != "ro"}
        self.assertEqual(writable, {"./savedata", "./logs"})


class LogTest(unittest.TestCase):
    def test_a_link_is_not_a_log(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            secret = directory / "secret"
            secret.write_text(KEY, encoding="utf-8")
            real = directory / "doppler-2026-01-01_00-00-00.log"
            real.touch()
            (directory / "doppler-9999.log").symlink_to(secret)
            with mock.patch.object(logs, "log_dir", return_value=directory):
                self.assertEqual(logs.current_log(), real)


class ErrorTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_refused_model_list_does_not_name_the_key(self):
        requests = []

        def refuse(request):
            requests.append(request)
            return httpx.Response(429)

        client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
        with mock.patch.object(gemini.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(httpx.HTTPStatusError) as raised:
                await gemini.list_models(KEY)
        self.assertNotIn(KEY, str(raised.exception))
        self.assertEqual(requests[0].headers["x-goog-api-key"], KEY)

    async def test_the_key_is_removed_from_errors(self):
        # What httpx says about a key that was pasted with a line break.
        failure = ValueError(f"Illegal header value b'Bearer {KEY}\\n'")
        config = {"provider": "chatgpt", "chatgpt_api_key": f"{KEY}\n"}
        provider = mock.Mock(generate_reply=mock.AsyncMock(side_effect=failure),
                             list_models=mock.AsyncMock(side_effect=failure))
        request = mock.Mock(json=mock.AsyncMock(return_value={"prompt": "hi"}), query={})
        with mock.patch.object(broker.secret_store, "get", return_value=config), \
                mock.patch.dict(broker.ai_providers.PROVIDERS, {"chatgpt": provider}):
            for handler in (broker.handle_ai_complete, broker.handle_ai_models):
                with self.subTest(handler.__name__), self.assertLogs("broker", "ERROR") as logged:
                    response = await handler(request)
                    self.assertEqual(response.status, 502)
                    self.assertIn("Illegal header value", json.loads(response.text)["message"])
                    self.assertNotIn(KEY, response.text + "".join(logged.output))


if __name__ == "__main__":
    unittest.main()
