"""Stdlib unittest suite — no network, no real credentials.

Run:  python -m unittest discover -s tests -v
groq/httpx are stubbed when not installed so the suite runs on a bare clone.
"""
import os
import sys
import types
import unittest

# --- env must be set before config.py is imported ---
os.environ.setdefault("INSTA_USERNAME", "testbot")
os.environ.setdefault("INSTA_PASSWORD", "testpass")
os.environ.setdefault("BOT_USERNAME", "testbot")
os.environ.setdefault("OWNER_USERNAME", "theowner")
os.environ.setdefault("GROQ_API_KEY", "test-key")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

for _mod, _attrs in (("groq", {"Groq": object}), ("httpx", {}), ("dotenv", {"load_dotenv": lambda *a, **k: None})):
    try:
        __import__(_mod)
    except ImportError:
        stub = types.ModuleType(_mod)
        for k, v in _attrs.items():
            setattr(stub, k, v)
        if _mod == "httpx":
            stub.Timeout = lambda **kw: kw  # noqa: ARG005
            stub.AsyncClient = object
        sys.modules[_mod] = stub

import config  # noqa: E402
import ig_handler  # noqa: E402
from ai_handler import _sanitize_reply  # noqa: E402
from image_handler import _is_image_bytes  # noqa: E402

config.REPLY_COOLDOWN_SEC = 0.0
config.IMAGE_COOLDOWN_SEC = 30


class TestConfigParsing(unittest.TestCase):
    def test_int_clamps(self):
        self.assertEqual(config._get_int("NOPE_X", 10, minimum=5, maximum=120), 10)
        os.environ["TMP_INT"] = "1"
        self.assertEqual(config._get_int("TMP_INT", 10, minimum=5), 5)
        os.environ["TMP_INT"] = "9999"
        self.assertEqual(config._get_int("TMP_INT", 10, maximum=120), 120)
        os.environ["TMP_INT"] = "garbage"
        self.assertEqual(config._get_int("TMP_INT", 7), 7)
        del os.environ["TMP_INT"]

    def test_bool(self):
        os.environ["TMP_BOOL"] = "yes"
        self.assertTrue(config._get_bool("TMP_BOOL", default=False))
        os.environ["TMP_BOOL"] = "off"
        self.assertFalse(config._get_bool("TMP_BOOL", default=True))
        del os.environ["TMP_BOOL"]
        self.assertFalse(config._get_bool("TMP_BOOL", default=False))


class TestMentionsAndCommands(unittest.TestCase):
    def test_mentioned(self):
        self.assertTrue(ig_handler.is_mentioned("@testbot hi"))
        self.assertTrue(ig_handler.is_mentioned("hey @TestBot!"))
        self.assertTrue(ig_handler.is_mentioned("@testbot."))
        self.assertFalse(ig_handler.is_mentioned("@testbot2 hi"))  # different user
        self.assertFalse(ig_handler.is_mentioned("@testbot_foo hi"))
        self.assertFalse(ig_handler.is_mentioned("no mention"))
        self.assertFalse(ig_handler.is_mentioned(""))

    def test_strip_mention_case_insensitive(self):
        self.assertEqual(ig_handler._strip_mention("@TestBot hello"), "hello")
        self.assertEqual(ig_handler._strip_mention("hi @TESTBOT"), "hi")

    def test_admin_command(self):
        self.assertEqual(ig_handler._admin_command("!pause"), "!pause")
        self.assertEqual(ig_handler._admin_command("@testbot !health"), "!health")
        self.assertEqual(ig_handler._admin_command("@TestBot: !stats"), "!stats")
        self.assertIsNone(ig_handler._admin_command("!unknown"))
        self.assertIsNone(ig_handler._admin_command("just chatting"))
        self.assertIsNone(ig_handler._admin_command(""))

    def test_extract_image_prompt(self):
        self.assertEqual(ig_handler._extract_image_prompt("@testbot !image a cat"), "a cat")
        self.assertEqual(ig_handler._extract_image_prompt("!image: a dog"), "a dog")
        self.assertEqual(ig_handler._extract_image_prompt("hello"), "")

    def test_is_admin(self):
        self.assertTrue(ig_handler.is_admin("999", "TheOwner"))
        self.assertTrue(ig_handler.is_admin("999", "@theowner"))
        self.assertFalse(ig_handler.is_admin("111", "someoneelse"))


class TestSeenEviction(unittest.TestCase):
    def setUp(self):
        ig_handler._seen_ids.clear()

    def test_fifo_eviction_never_bulk_clears(self):
        # Regression: old code clear()ed the whole set at 2000, causing
        # the next poll to re-reply to everything.
        for i in range(ig_handler.MAX_SEEN_IDS + 100):
            ig_handler._mark_seen(f"t:{i}")
        self.assertEqual(len(ig_handler._seen_ids), ig_handler.MAX_SEEN_IDS)
        self.assertNotIn("t:0", ig_handler._seen_ids)  # oldest evicted
        self.assertIn(f"t:{ig_handler.MAX_SEEN_IDS + 99}", ig_handler._seen_ids)  # newest kept
        # Re-marking an existing id is a no-op (order/size unchanged).
        ig_handler._mark_seen(f"t:{ig_handler.MAX_SEEN_IDS + 99}")
        self.assertEqual(len(ig_handler._seen_ids), ig_handler.MAX_SEEN_IDS)


class TestReplySanitize(unittest.TestCase):
    def test_word_cap(self):
        long = " ".join(["word"] * 40)
        out = _sanitize_reply("HELLO " + long)
        self.assertEqual(len(out.split()), 15)
        self.assertEqual(out, out.lower())

    def test_collapses_newlines_and_quotes(self):
        self.assertEqual(_sanitize_reply('"line one\nline   two"'), "line one line two")


class TestAiClientFallback(unittest.TestCase):
    def test_falls_back_to_trust_env_false_client(self):
        # Regression: httpx env parsing (IPv6 NO_PROXY) crashing Groq()
        # construction used to silently degrade every reply to fallback.
        import ai_handler

        calls = []

        class FakeGroq:
            def __init__(self, **kwargs):
                calls.append(kwargs)
                if "http_client" not in kwargs:
                    raise ValueError("Invalid port (simulated NO_PROXY bug)")

        fake_httpx = types.SimpleNamespace(Client=lambda **kw: ("httpx-client", kw))
        orig_groq, orig_httpx, orig_client = ai_handler.Groq, ai_handler.httpx, ai_handler._client
        try:
            ai_handler.Groq = FakeGroq
            ai_handler.httpx = fake_httpx
            ai_handler._client = None
            client = ai_handler._get_client()
            self.assertIsNotNone(client)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1]["http_client"][0], "httpx-client")
            self.assertFalse(calls[1]["http_client"][1]["trust_env"])
        finally:
            ai_handler.Groq, ai_handler.httpx, ai_handler._client = orig_groq, orig_httpx, orig_client


class TestImageBytes(unittest.TestCase):
    def test_magic_bytes(self):
        self.assertTrue(_is_image_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100))
        self.assertTrue(_is_image_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100))
        self.assertTrue(_is_image_bytes(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 10))
        self.assertFalse(_is_image_bytes(b"<html>error page with plenty of bytes</html>" * 10))
        self.assertFalse(_is_image_bytes(b""))


class TestHandling(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ig_handler._history.clear()
        ig_handler._last_reply_by_thread.clear()
        ig_handler._last_image_by_user.clear()
        ig_handler.set_paused(False)
        ig_handler.set_image_enabled(True)
        ig_handler._bot_user_id = 424242
        self.sent = []
        self.ai_history = None

        async def fake_send(thread_id, text):
            self.sent.append((thread_id, text))
            return True

        def fake_ai(clean, sender, hist):
            self.ai_history = list(hist)
            return "nice try."

        self._orig_send = ig_handler._send_text
        self._orig_ai = ig_handler.generate_reply
        self._orig_img = ig_handler.generate_image
        ig_handler._send_text = fake_send
        ig_handler.generate_reply = fake_ai

    def tearDown(self):
        ig_handler._send_text = self._orig_send
        ig_handler.generate_reply = self._orig_ai
        ig_handler.generate_image = self._orig_img

    async def test_history_excludes_current_and_future(self):
        ig_handler._remember("t1", "alice", "earlier msg")
        await ig_handler._handle_item("t1", "@testbot roast me", "111", "bob")
        self.assertEqual(self.ai_history, [{"sender": "alice", "text": "earlier msg"}])
        self.assertEqual(self.sent, [("t1", "nice try.")])
        # current message is remembered for the *next* reply
        self.assertEqual(ig_handler._history["t1"][-1]["text"], "@testbot roast me")

    async def test_non_mention_no_reply_but_remembered(self):
        await ig_handler._handle_item("t1", "just gossip", "111", "bob")
        self.assertEqual(self.sent, [])
        self.assertEqual(ig_handler._history["t1"][-1]["text"], "just gossip")

    async def test_non_owner_command_ignored_owner_works(self):
        await ig_handler._handle_item("t1", "!pause", "111", "mallory")
        self.assertEqual(self.sent, [])
        self.assertFalse(ig_handler.get_status()["paused"])
        await ig_handler._handle_item("t1", "!pause", "999", "theowner")
        self.assertTrue(ig_handler.get_status()["paused"])
        self.assertEqual(self.sent[-1][1].startswith("paused."), True)

    async def test_paused_ignores_mentions_until_resume(self):
        ig_handler.set_paused(True)
        await ig_handler._handle_item("t1", "@testbot hi", "111", "bob")
        self.assertEqual(self.sent, [])
        await ig_handler._handle_item("t1", "!resume", "999", "theowner")
        self.assertFalse(ig_handler.get_status()["paused"])

    async def test_image_cooldown(self):
        calls = []

        async def fake_image(prompt):
            calls.append(prompt)
            return "/tmp/fake.jpg"

        async def fake_photo(thread_id, path):
            return True

        ig_handler.generate_image = fake_image
        orig_photo = ig_handler._send_photo
        ig_handler._send_photo = fake_photo
        try:
            await ig_handler._handle_item("t1", "@testbot !image a cat", "111", "bob")
            await ig_handler._handle_item("t1", "@testbot !image a dog", "111", "bob")
        finally:
            ig_handler._send_photo = orig_photo
        self.assertEqual(calls, ["a cat"])  # second request throttled
        self.assertTrue(any("recharges" in txt for _tid, txt in self.sent))

    async def test_legacy_aliases_track_state(self):
        ig_handler.set_paused(True)
        self.assertTrue(ig_handler.paused)
        ig_handler.set_image_enabled(False)
        self.assertFalse(ig_handler.image_enabled)


if __name__ == "__main__":
    unittest.main()
