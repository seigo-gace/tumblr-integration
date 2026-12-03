"""Offline-only regression checks. No provider tokens or external requests."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tumblrkit.assistant import DurableFreeQuota, ProviderError, Assistant, ScriptedProvider


class DurableFreeQuotaTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "quota.sqlite3")
        Path(self.db).touch(mode=0o600)

    def quota(self, enabled=True, path=True):
        return DurableFreeQuota({
            "TUMBLR_AI_LIVE_ENABLED": "1" if enabled else "0",
            "TUMBLR_AI_QUOTA_DB": self.db if path else "",
        })

    def assert_code(self, func, code):
        with self.assertRaises(ProviderError) as error:
            func()
        self.assertEqual(error.exception.code, code)

    def test_missing_enable_or_persistent_store_fails_closed(self):
        self.assert_code(lambda: self.quota(enabled=False).reserve("groq"), "ai_disabled")
        self.assert_code(lambda: self.quota(path=False).reserve("groq"), "ai_disabled")

    def test_persists_across_restart_and_limits_each_provider(self):
        for i in range(5):
            with patch("time.time", return_value=86400 * 100 + i * 61):
                self.quota().reserve("gemini")
        with patch("time.time", return_value=86400 * 100 + 400):
            self.assert_code(lambda: self.quota().reserve("gemini"), "quota_exhausted")
        # Different provider has an independent cap, but shares the same cooldown.
        with patch("time.time", return_value=86400 * 100 + 500):
            self.quota().reserve("groq")

    def test_global_limit_and_no_reset_on_process_recreation(self):
        for i in range(5):
            with patch("time.time", return_value=86400 * 100 + i * 61):
                self.quota().reserve("gemini")
        for i in range(5):
            with patch("time.time", return_value=86400 * 100 + 400 + i * 61):
                self.quota().reserve("groq")
        with patch("time.time", return_value=86400 * 100 + 800):
            self.assert_code(lambda: self.quota().reserve("openrouter"), "quota_exhausted")

    def test_cooldown_does_not_consume_extra_reservation(self):
        with patch("time.time", return_value=86400 * 100 + 10):
            self.quota().reserve("groq")
        with patch("time.time", return_value=86400 * 100 + 20):
            self.assert_code(lambda: self.quota().reserve("gemini"), "quota_cooldown")
        with patch("time.time", return_value=86400 * 100 + 71):
            self.quota().reserve("gemini")

    def test_cooldown_is_not_reset_at_utc_midnight(self):
        with patch("time.time", return_value=86400 * 100 - 10):
            self.quota().reserve("groq")
        with patch("time.time", return_value=86400 * 100 + 10):
            self.assert_code(lambda: self.quota().reserve("gemini"), "quota_cooldown")
        with patch("time.time", return_value=86400 * 100 + 51):
            self.quota().reserve("gemini")

    def test_unwritable_quota_path_fails_closed(self):
        gate = DurableFreeQuota({
            "TUMBLR_AI_LIVE_ENABLED": "1",
            "TUMBLR_AI_QUOTA_DB": self.db + "/missing.sqlite3",
        })
        self.assert_code(lambda: gate.reserve("groq"), "quota_unavailable")

    def test_removed_quota_never_silently_resets_usage(self):
        with patch("time.time", return_value=86400 * 100 + 10):
            self.quota().reserve("openrouter")
        Path(self.db).unlink()
        self.assert_code(lambda: self.quota().reserve("openrouter"), "quota_unavailable")
        self.assertFalse(Path(self.db).exists())

    def test_symlink_and_nonprivate_quota_are_rejected(self):
        path = Path(self.db)
        path.chmod(0o644)
        self.assert_code(lambda: self.quota().reserve("openrouter"), "quota_unavailable")
        path.chmod(0o600)
        target = path.with_name("other.sqlite3")
        path.rename(target)
        path.symlink_to(target)
        self.assert_code(lambda: self.quota().reserve("openrouter"), "quota_unavailable")
        self.assertEqual(target.stat().st_size, 0)

    def test_all_three_live_providers_share_the_same_durable_quota(self):
        from tumblrkit.assistant import providers_from_env
        env={
            "TUMBLR_AI_ROUTING_MODE":"legacy_split",
            "TUMBLR_AI_LIVE_ENABLED":"1",
            "TUMBLR_AI_QUOTA_DB":self.db,
            "TUMBLR_GEMINI_API_KEY":"example-gemini",
            "TUMBLR_GROQ_API_KEY":"example-groq",
            "TUMBLR_OPENROUTER_API_KEY":"example-openrouter",
        }
        providers=providers_from_env(env)
        self.assertEqual({p.name for p in providers},{"gemini","groq","openrouter"})
        self.assertTrue(all(p.quota is providers[0].quota for p in providers))

    def test_default_uses_only_free_router_even_with_all_keys(self):
        from tumblrkit.assistant import providers_from_env
        env = {
            "TUMBLR_GEMINI_API_KEY": "example-gemini",
            "TUMBLR_GROQ_API_KEY": "example-groq",
            "TUMBLR_OPENROUTER_API_KEY": "example-router",
        }
        providers = providers_from_env(env)
        self.assertEqual([p.name for p in providers], ["openrouter"])
        self.assertEqual(providers[0]._body("test")["model"], "openrouter/free")
        self.assertFalse(providers[0].paid)
        del env["TUMBLR_OPENROUTER_API_KEY"]
        self.assertEqual(providers_from_env(env), [])

    def test_split_routes_simple_and_compose_without_calling_backup(self):
        groq = ScriptedProvider("groq", {"reply": "simple"})
        gemini = ScriptedProvider("gemini", {"reply": "plan"})
        backup = ScriptedProvider("openrouter", {"reply": "backup"}, paid=False)
        app = Assistant(providers=[gemini, groq, backup])
        self.assertEqual(app._ask("短文")[1], "groq")
        self.assertEqual(app._ask("短文", compose=True)[1], "gemini")
        self.assertEqual(app._ask("企画を提案")[1], "gemini")
        self.assertEqual(len(groq.prompts), 1)
        self.assertEqual(len(gemini.prompts), 2)
        self.assertEqual(backup.prompts, [])

    def test_transient_outage_uses_backup_only_on_next_request_with_same_quota(self):
        from tumblrkit.assistant import HttpProvider
        import json
        class Transport:
            def __init__(self):
                self.calls = []
            def post(self, url, headers, body):
                self.calls.append(url)
                if url.endswith("/groq"):
                    return 503, {}
                return 200, {"choices": [{"message": {"content": json.dumps({"reply": "ok"})}}]}
        transport = Transport()
        guard = self.quota()
        groq = HttpProvider("groq", "https://example.invalid/groq", {}, True, transport, quota=guard)
        gemini = ScriptedProvider("gemini", {"reply": "plan"})
        backup = HttpProvider("openrouter", "https://example.invalid/free", {}, False, transport, quota=guard)
        app = Assistant(providers=[groq, gemini, backup])
        with patch("time.time", return_value=8640000), patch("time.monotonic", return_value=100):
            self.assert_code(lambda: app._ask("短文"), "free_backup_available")
            self.assertEqual(transport.calls, ["https://example.invalid/groq"])
        with patch("time.time", return_value=8640010), patch("time.monotonic", return_value=110):
            self.assert_code(lambda: app._ask("短文"), "quota_cooldown")
            self.assertEqual(len(transport.calls), 1)
        with patch("time.time", return_value=8640061), patch("time.monotonic", return_value=161):
            self.assertEqual(app._ask("短文")[1], "openrouter")
            self.assertEqual(app._ask("短文", compose=True)[1], "gemini")
            self.assertEqual(transport.calls, ["https://example.invalid/groq", "https://example.invalid/free"])
        with patch("time.time", return_value=8640301), patch("time.monotonic", return_value=401):
            self.assert_code(lambda: app._ask("短文"), "free_backup_available")
            self.assertEqual(transport.calls[-1], "https://example.invalid/groq")

    def test_auth_or_quota_errors_never_arm_backup(self):
        for code in ("rate_limited", "free_tier_exhausted", "model_forbidden",
                     "provider_auth_failed", "provider_access_denied", "ai_disabled",
                     "quota_exhausted", "quota_cooldown", "quota_unavailable", "invalid_response"):
            primary = ScriptedProvider("groq", error=code)
            backup = ScriptedProvider("openrouter", {"reply": "unused"}, paid=False)
            app = Assistant(providers=[primary, backup])
            self.assert_code(lambda: app._ask("短文"), code)
            self.assertEqual(app._provider_outage_until, {})
            self.assertEqual(backup.prompts, [])

    def test_429_does_not_try_another_provider(self):
        primary = ScriptedProvider("groq", error="rate_limited")
        fallback = ScriptedProvider("openrouter", {"reply": "would consume more"}, paid=False)
        result = Assistant(providers=[primary, fallback]).turn("短文")
        self.assertEqual(result["state"], "rate_limited")
        self.assertEqual(len(primary.prompts), 1)
        self.assertEqual(len(fallback.prompts), 0)

    def test_disabled_provider_explains_zero_calls(self):
        primary = ScriptedProvider("groq", error="ai_disabled")
        fallback = ScriptedProvider("openrouter", {"reply": "unexpected"}, paid=False)
        result = Assistant(providers=[primary, fallback]).turn("短文")
        self.assertEqual(result["state"], "ai_disabled")
        self.assertEqual(len(fallback.prompts), 0)
        self.assertFalse(result["executed"])


if __name__ == "__main__":
    unittest.main()
