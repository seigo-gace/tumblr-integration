"""Offline probe checks. No provider tokens or external requests."""
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts.tumblr_ai_probe import run


class RecordingTransport:
    def __init__(self, status=200, payload=None, error=None):
        self.urls = []
        self.status = status
        self.payload = payload
        self.error = error

    def post(self, url, headers, body):
        self.urls.append(url)
        if self.error:
            raise self.error
        if "generativelanguage" in url:
            text = json.dumps(self.payload)
            return self.status, {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        return self.status, {"choices": [{"message": {"content": json.dumps(self.payload)}}]}


class ProbeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "quota.sqlite3")

    def env(self, **extra):
        base = {
            "TUMBLR_AI_LIVE_ENABLED": "1",
            "TUMBLR_AI_QUOTA_DB": self.db,
            "TUMBLR_GEMINI_API_KEY": "example-gemini",
            "TUMBLR_GROQ_API_KEY": "example-groq",
            "TUMBLR_OPENROUTER_API_KEY": "example-openrouter",
        }
        base.update(extra)
        return base

    def capture(self, env, transport):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = run(env, transport=transport, sleep=lambda _seconds: None)
        return code, buffer.getvalue()

    def test_development_calls_only_openrouter_free(self):
        transport = RecordingTransport(payload={"reply": "ok"})
        code, output = self.capture(self.env(), transport)
        self.assertEqual(code, 0)
        self.assertIn("ROUTING=free_router", output)
        self.assertIn("PROVIDERS=openrouter", output)
        self.assertIn("CALL provider=openrouter result=ok", output)
        self.assertEqual(len(transport.urls), 1)
        self.assertIn("openrouter.ai", transport.urls[0])
        self.assertNotIn("example-openrouter", output)
        self.assertEqual(stat.S_IMODE(os.stat(self.db).st_mode), 0o600)

    def test_legacy_switch_calls_gemini_and_groq_only(self):
        transport = RecordingTransport(payload={"reply": "ok"})
        code, output = self.capture(self.env(TUMBLR_AI_ROUTING_MODE="legacy_split"), transport)
        self.assertEqual(code, 0)
        self.assertIn("CALL provider=gemini result=ok", output)
        self.assertIn("CALL provider=groq result=ok", output)
        self.assertNotIn("provider=openrouter", output)
        self.assertEqual(len(transport.urls), 2)
        self.assertNotIn("example-gemini", output)
        self.assertNotIn("example-groq", output)

    def test_gemini_status_can_be_checked_without_calling_groq(self):
        transport = RecordingTransport(status=404, payload={"reply": "ok"})
        code, output = self.capture(
            self.env(TUMBLR_AI_ROUTING_MODE="legacy_split", TUMBLR_AI_PROBE_ONLY="gemini"),
            transport,
        )
        self.assertEqual(code, 1)
        self.assertIn("CALL provider=gemini result=model_forbidden http=404", output)
        self.assertNotIn("provider=groq", output)
        self.assertEqual(transport.urls, ["https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"])

    def test_private_probe_quota_never_follows_links_or_fixes_unsafe_existing_files(self):
        from scripts.tumblr_ai_probe import _private_quota
        path=Path(self.db)
        path.touch(mode=0o600)
        self.assertTrue(_private_quota(self.db))
        path.chmod(0o644)
        self.assertFalse(_private_quota(self.db))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o644)
        target=path.with_name("another.sqlite3")
        path.rename(target)
        path.symlink_to(target)
        self.assertFalse(_private_quota(self.db))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode),0o644)

    def test_natural_language_routing_probe_exercises_actual_local_adapter(self):
        from scripts.tumblr_ai_authoring_probe import verify_operation_selection
        from tumblrkit.assistant import ScriptedProvider
        provider=ScriptedProvider("openrouter",{"action":"analytics.01","target":"","fields":{}},paid=False)
        self.assertTrue(verify_operation_selection(provider))
        self.assertEqual(len(provider.prompts),1)
        wrong=ScriptedProvider("openrouter",{"action":"analytics.02","target":"","fields":{}},paid=False)
        self.assertFalse(verify_operation_selection(wrong))

    def test_catalog_mutation_probe_checks_real_persisted_result(self):
        from scripts.tumblr_ai_authoring_probe import verify_catalog_mutation
        from tumblrkit.assistant import ScriptedProvider
        good=ScriptedProvider("openrouter",{"action":"library.04","fields":{"candidate_id":"source:123"}},paid=False)
        self.assertTrue(verify_catalog_mutation(good))
        self.assertEqual(len(good.prompts),1)
        wrong=ScriptedProvider("openrouter",{"action":"library.05","fields":{"candidate_id":"source:123"}},paid=False)
        self.assertFalse(verify_catalog_mutation(wrong))

    def test_gemini_answer_skips_a_leading_thought(self):
        from tumblrkit.assistant import _provider_text
        text = _provider_text("gemini", {"candidates": [{"content": {"parts": [
            {"thought": True, "text": "thinking"},
            {"text": '{"reply":"ok"}'},
        ]}}]})
        self.assertEqual(text, '{"reply":"ok"}')

    def test_metadata_uses_only_fixed_read_only_provider_urls(self):
        from scripts.tumblr_ai_probe import metadata_run
        from tumblrkit.assistant import GEMINI_MODEL_URL, GROQ_MODEL_URL
        seen = []
        def get(url, headers):
            seen.append((url, headers))
            if url == GEMINI_MODEL_URL:
                return 200, {"name": "models/gemini-3.5-flash-lite",
                             "supportedGenerationMethods": ["generateContent"]}
            return 200, {"id": "openai/gpt-oss-20b", "active": True}
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(metadata_run(self.env(), get), 0)
        self.assertEqual(seen, [
            (GEMINI_MODEL_URL, {"x-goog-api-key": "example-gemini"}),
            (GROQ_MODEL_URL, {"Authorization": "Bearer example-groq"}),
        ])
        self.assertIn("MODEL_METADATA=PASS", buffer.getvalue())
        self.assertIn("GENERATION_CALLS=ZERO", buffer.getvalue())
        self.assertNotIn("example-gemini", buffer.getvalue())
        self.assertFalse(Path(self.db).exists())

    def test_metadata_auth_denial_is_not_availability_or_quota_success(self):
        from scripts.tumblr_ai_probe import metadata_run
        buffer = io.StringIO()
        def get(url, headers):
            return 401, {"error": {"message": "private-fixture-data"}}
        with redirect_stdout(buffer):
            self.assertEqual(metadata_run(self.env(), get), 1)
        self.assertEqual(buffer.getvalue().count("result=AUTH_FAILED"), 2)
        self.assertNotIn("private-fixture-data", buffer.getvalue())

    def test_current_groq_json_request_and_visible_gemini_parts(self):
        from tumblrkit.assistant import providers_from_env, _provider_text, ProviderError
        providers = providers_from_env(self.env(TUMBLR_AI_ROUTING_MODE="legacy_split"),
                                       RecordingTransport(payload={"reply": "ok"}))
        groq = next(p for p in providers if p.name == "groq")
        body = groq._body("JSON object only")
        self.assertEqual(body["model"], "openai/gpt-oss-20b")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIs(body["include_reasoning"], False)
        self.assertNotIn("reasoning_format", body)
        self.assertEqual(_provider_text("gemini", {"candidates": [{"finishReason": "STOP",
            "content": {"parts": [{"thought": True, "text": "hidden"},
                                  {"text": '{"reply":'}, {"text": '"ok"}'}]}}]}), '{"reply":"ok"}')
        for payload in (
            {"candidates": [{"content": {"parts": [{"thought": True, "text": "{}"}]}}]},
            {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{}"}]}}]},
        ):
            with self.assertRaisesRegex(ProviderError, "invalid_response"):
                _provider_text("gemini", payload)

    def test_provider_auth_model_and_access_errors_are_distinct(self):
        from tumblrkit.assistant import _http_failure, Assistant, ScriptedProvider
        for status, expected in [(401, "provider_auth_failed"), (403, "provider_access_denied"),
                                 (404, "model_forbidden"), (429, "rate_limited")]:
            self.assertEqual(_http_failure(status, {}), expected)
            first = ScriptedProvider("groq", error=expected)
            fallback = ScriptedProvider("openrouter", {"reply":"unused"}, paid=False)
            response = Assistant(providers=[first, fallback]).turn("短文")
            self.assertEqual(response["state"], expected)
            self.assertEqual(fallback.prompts, [])

    def test_groq_diagnostic_distinguishes_catalog_and_model_permissions(self):
        from scripts.tumblr_ai_probe import groq_diagnose, GROQ_LIST_URL
        from tumblrkit.assistant import GROQ_MODEL_URL
        seen = []
        def get(url, headers):
            seen.append(url)
            if url == GROQ_LIST_URL:
                return 200, {"data": [{"id": "openai/gpt-oss-20b", "active": True}]}
            return 403, {"error": {"code": "model_permission_blocked_project",
                                  "message": "secret-fixture"}}
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(groq_diagnose(self.env(), get), 1)
        self.assertEqual(seen, [GROQ_LIST_URL, GROQ_MODEL_URL])
        self.assertIn("selected_model_present=True", buffer.getvalue())
        self.assertIn("model_permission_blocked_project", buffer.getvalue())
        self.assertNotIn("secret-fixture", buffer.getvalue())

    def test_groq_diagnostic_stops_on_catalog_denial(self):
        from scripts.tumblr_ai_probe import groq_diagnose, GROQ_LIST_URL
        seen = []
        def get(url, headers):
            seen.append(url)
            return 403, {"error": {"code": "arbitrary-secret-value"}}
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(groq_diagnose(self.env(), get), 1)
        self.assertEqual(seen, [GROQ_LIST_URL])
        self.assertIn("UNCLASSIFIED_STRUCTURED_ERROR", buffer.getvalue())
        self.assertNotIn("arbitrary-secret-value", buffer.getvalue())
        self.assertFalse(Path(self.db).exists())

    def test_groq_protocol_denial_classification_does_not_emit_raw_values(self):
        from scripts.tumblr_ai_probe import groq_response_class
        for raw, headers, expected in (
            (b"<html>Cloudflare Error 1020 secret-fixture</html>", {"Server":"cloudflare"}, "EDGE_1020"),
            (b"<html>secret-fixture</html>", {"Content-Type":"text/html"}, "HTML_DENIAL"),
            (b"", {}, "EMPTY_BODY"),
            (b"secret-fixture", {}, "NON_JSON_RESPONSE"),
            (b'{"error":{"code":"model_permission_blocked_org","message":"secret-fixture"}}', {}, "model_permission_blocked_org"),
            (b'{"secret":"fixture"}', {}, "JSON_WITHOUT_ERROR"),
            (b"<html>Just a moment</html>", {"cf-mitigated":"challenge"}, "EDGE_CHALLENGE"),
        ):
            self.assertEqual(groq_response_class(raw, headers), expected)

    def test_provider_exception_text_is_not_printed(self):
        transport = RecordingTransport(error=RuntimeError("example-openrouter leaked"))
        code, output = self.capture(self.env(), transport)
        self.assertEqual(code, 1)
        self.assertIn("result=error", output)
        self.assertNotIn("example-openrouter", output)
        self.assertNotIn("leaked", output)


if __name__ == "__main__":
    unittest.main()
