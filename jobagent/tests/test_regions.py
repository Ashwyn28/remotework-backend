import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from jobagent.chat import STREAMING_TOOLS, Agent, Config, MemoryQuota
from jobagent.prompt import SYSTEM, TOOLS, for_region

from .test_chat import HELLO, ORIGIN, FakeClient, body

# the UK prompt and tools as they were before regions existed; change only with a UK wording change
UK_SYSTEM_SHA256 = "9f672c69df69bcfcd85634a0c08eb37b8cfdfe63449682a8eccf340808cb1244"
UK_TOOLS_SHA256 = "f2dd4b9835d138a2d24e09e1cebb939550b935c0bacb1e5a1bc1edaac98855f1"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def agent(region=None, client=None):
    config = Config(site_origin=ORIGIN, region=region) if region else Config(site_origin=ORIGIN)
    return Agent(config, MemoryQuota(), client)


def ask(a):
    return a.handle("POST", {"origin": ORIGIN}, body(HELLO), "ip")


class RegionTest(unittest.TestCase):
    def test_uk_is_the_default_and_byte_identical(self):
        client = FakeClient()
        ask(agent(client=client))
        call = client.calls[0]
        self.assertEqual(sha(call["system"]), UK_SYSTEM_SHA256)
        self.assertEqual(sha(json.dumps(call["tools"], ensure_ascii=False)), UK_TOOLS_SHA256)
        self.assertEqual(for_region("uk"), (SYSTEM, TOOLS))
        self.assertIs(agent().streaming_tools, STREAMING_TOOLS)

    def test_mauritius_prompt_and_tools(self):
        client = FakeClient()
        ask(agent("mu", client))
        system, tools = client.calls[0]["system"], client.calls[0]["tools"]
        for expected in ("Mauritius", "rupees a month", '"open_to"', "remote role open to people in Mauritius", "Say the pay is not stated", "(estimated)", "occupation permit"):
            self.assertIn(expected, system)
        for wrong in ("in the UK", "trading firms", "every morning", "UK English", "worldwide"):
            self.assertNotIn(wrong, system)
        text = json.dumps(tools)
        for wrong in ("london", "magnificent", "pounds", "daily"):
            self.assertNotIn(wrong, text.lower())
        search = tools[0]["input_schema"]["properties"]
        self.assertIn("ebene", search["places"]["items"]["enum"])
        self.assertIn("it-services", search["industries"]["items"]["enum"])
        self.assertIn("private", search["stages"]["items"]["enum"])
        self.assertEqual([t["name"] for t in tools], [t["name"] for t in TOOLS])
        self.assertTrue(all(t["eager_input_streaming"] for t in agent("mu").streaming_tools))

    def test_unknown_region_is_refused(self):
        with self.assertRaises(KeyError):
            agent("fr")


class NotSetUpTest(unittest.TestCase):
    def assert_503(self, a):
        reply = ask(a)
        self.assertEqual((reply.status, reply.body), (503, {"error": "the assistant is not set up here"}))
        events = [json.loads(line) for line in a.stream(HELLO)]
        self.assertEqual([(e["type"], e["status"]) for e in events], [("error", 503)])

    def test_missing_package(self):
        with mock.patch.dict(sys.modules, {"anthropic": None}):
            self.assert_503(agent("mu"))

    def test_missing_key(self):
        try:
            import anthropic  # noqa: F401
        except ImportError:
            self.skipTest("anthropic is not installed")
        # an empty environment and home: no key, token or login profile to find
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}, clear=True):
            self.assert_503(agent("mu"))


if __name__ == "__main__":
    unittest.main()
