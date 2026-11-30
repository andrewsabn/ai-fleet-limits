import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fleet_limits import adapters
from fleet_limits.model import timestamp

FIXTURES = Path(__file__).with_name("fixtures")
AT = timestamp("2030-01-07T10:00:00Z")


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text())


class AdapterTests(unittest.TestCase):
    def test_fixture_parsers(self):
        cases = [
            (adapters.claude(fixture("claude")), {"5h": 84, "7d": 22}),
            (adapters.codex(fixture("codex")), {"7d": 19}),
            (adapters.gemini(fixture("gemini"), "Example Two"), {"7d": 39}),
            (adapters.ollama(fixture("ollama")), {"session": 61, "7d": 12}),
            (adapters.ollama(fixture("ollama-billing")), {"billing": 35}),
            (adapters.kimi(fixture("kimi")), {"5h": 85, "7d": 39}),
            (adapters.kimi(fixture("kimi-alternate")), {"billing": 75}),
            (adapters.kimi(fixture("kimi-billing")), {"billing": 20, "5h": 60}),
        ]
        for (windows, blocked), expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual({name: round(w.remaining, 6) for name, w in windows.items()}, expected)
                self.assertFalse(blocked)
                self.assertTrue(all(w.resets_at for w in windows.values()))

    def test_codex_reports_explicit_block_and_ignores_missing_usage(self):
        reply = fixture("codex")
        reply["result"]["rateLimits"]["rateLimitReachedType"] = "rate_limit_reached"
        reply["result"]["rateLimits"]["secondary"] = {"windowDurationMins": 300}
        windows, blocked = adapters.codex(reply)
        self.assertTrue(blocked)
        self.assertNotIn("5h", windows)

    def test_claude_unknown_fraction_is_not_a_full_balance(self):
        windows, _ = adapters.claude({"rate_limits": {
            "five_hour": {"used_percentage": "NaN"},
            "seven_day": {"used_percentage": 140}}})
        self.assertEqual(windows, {})

    def test_gemini_requires_unambiguous_group(self):
        with self.assertRaises(ValueError):
            adapters.gemini(fixture("gemini"))
        with self.assertRaises(ValueError):
            adapters.gemini(fixture("gemini"), "Missing")

    def test_codex_local_fallback_uses_event_timestamp(self):
        cache = FIXTURES / "codex-session.jsonl"
        with patch.object(adapters, "app_server", side_effect=TimeoutError):
            sample = adapters.collect("builder", {"adapter": "codex", "session_logs": str(cache)}, AT + 3600)
        self.assertEqual(sample["source"], "session-log-undocumented")
        self.assertEqual(sample["observed_at"], AT)
        self.assertEqual(sample["windows"]["5h"].remaining, 60)

    def test_codex_rpc_waits_for_initialization_and_skips_notifications(self):
        server = """
import json, sys
def reply(data):
    print(json.dumps(data), flush=True)
first = json.loads(input())
assert first["method"] == "initialize"
reply({"method": "notification"})
reply({"id": first["id"], "result": {}})
assert json.loads(input())["method"] == "initialized"
request = json.loads(input())
assert request["method"] == "account/rateLimits/read"
reply({"id": request["id"], "result": {"rateLimits": {"primary": {
    "usedPercent": 30, "windowDurationMins": 10080}}}})
"""
        reply = adapters.app_server(command=[sys.executable, "-c", server], timeout=3)
        self.assertEqual(adapters.codex(reply)[0]["7d"].remaining, 70)

    def test_ollama_prefers_official_endpoint_and_can_fall_back(self):
        provider = {"adapter": "ollama", "local_daemon": True}
        with patch.dict(os.environ, {"OLLAMA_API_KEY": "synthetic"}):
            with patch.object(adapters, "http_json", return_value=fixture("ollama")) as request:
                result = adapters.collect("quota", provider, AT)
                request.assert_called_once_with("https://ollama.com/api/balance", "synthetic")
                self.assertEqual(result["source"], "cloud-balance")
            with patch.object(adapters, "http_json", side_effect=[OSError, fixture("ollama")]) as request:
                result = adapters.collect("quota", provider, AT)
                self.assertEqual(request.call_args.args, ("http://localhost:11434/api/balance",))
                self.assertEqual(result["source"], "local-daemon-version-dependent")

    def test_kimi_uses_only_environment_key(self):
        with patch.dict(os.environ, {"KIMI_CODE_API_KEY": "synthetic"}):
            with patch.object(adapters, "http_json", return_value=fixture("kimi")) as request:
                result = adapters.collect("quota", {"adapter": "kimi"}, AT)
        request.assert_called_once_with("https://api.kimi.com/coding/v1/usages", "synthetic")
        self.assertEqual(result["source"], "coding-api-unofficial")
