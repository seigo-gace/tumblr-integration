import json
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant, ProviderError, ScriptedProvider, providers_from_env
from tumblrkit.bridge import Bridge, ActionRequest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHA = "c" * 40
TOKEN = "test-access-token-1"


class RecordingAdapter:
    def __init__(self):
        from types import SimpleNamespace
        self.calls = 0
        self.publisher=SimpleNamespace(drafts=SimpleNamespace(
            get=lambda target: {"text":"公開前に確認する固定下書き文"}
        ))
    def perform(self, action, target, payload):
        self.calls += 1
        return {"verified": True, "provider_id": "fake"}


def post(url, token, payload):
    request = Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    })
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode())
    except HTTPError as error:
        return error.code, error.read()


class AssistantTests(unittest.TestCase):
    def test_ai_catalog_question_does_not_execute_and_media_rights_are_owner_input(self):
        from tests.assistant_acceptance_support import app,candidate,request
        provider=ScriptedProvider("openrouter",{"action":"library.04","fields":{"candidate_id":"source:123"},
                    "question":"どの投稿にしますか？"},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store,media=[{"type":"image","url":"https://64.media.tumblr.com/a.png"}])
            out=request(server,message="あとで見つけられる印をつけたい")
            self.assertEqual(out["state"],"guidance")
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            self.assertIn("library.04(candidate_id=候補ID)",provider.prompts[-1])
            provider.payload={"action":"media.03","fields":{"candidate_id":"source:123","media_index":0,"rights":"承諾"}}
            out=request(server,message="source:123 の静止画を保管したい")
            self.assertEqual(out["state"],"input_required")
            self.assertIn("承諾",out["text"])
            self.assertEqual(server.httpd.media_save.list()["total"],0)
            stopped=request(server,abort=True,request_id=out["request_id"])
            self.assertEqual(stopped["state"],"aborted")
            provider.payload={"action":"library.04","fields":{"candidate_id":"source:123"}}
            out=request(server,message="source:123 に後で見つける目印を付けたい")
            self.assertEqual(out["state"],"completed")
            self.assertEqual(out["provider"],"openrouter")
            self.assertTrue(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])

    def test_explicit_how_to_question_does_not_execute_named_operation(self):
        from tests.assistant_acceptance_support import app,candidate,request
        provider=ScriptedProvider("openrouter",{"action":"library.04","fields":{"candidate_id":"source:123"},"reply":"保存方法の説明です。"},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            result=request(server,message="お気に入り登録の方法を教えてください。候補ID: source:123")
            self.assertEqual(result["state"],"guidance")
            self.assertFalse(result["executed"])
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            self.assertIn("今回は説明のみ",provider.prompts[-1])
            server.assistant.providers=[]
            result=request(server,message="投稿を削除する方法を教えて")
            self.assertEqual(result["state"],"not_connected")
            self.assertFalse(result["executed"])

    def test_read_permissions_paraphrase_and_owner_field_conflict(self):
        from tests.assistant_acceptance_support import app,candidate,request
        from tumblrkit.account_runtime import OwnerOAuth
        from tests.test_account_runtime import FakeTransport
        provider=ScriptedProvider("openrouter",{"action":"account.04","fields":{}},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            server.httpd.owner_oauth=OwnerOAuth(oauth,"owner",FakeTransport(("owner",)))
            result=request(server,message="認証で許可された権限を確認したい")
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(result["action"],"account.04")
            self.assertEqual(result["provider"],"openrouter")
            candidate(server.httpd.discovery_store)
            candidate(server.httpd.discovery_store,post="124")
            provider.payload={"action":"library.04","fields":{"candidate_id":"source:124"}}
            result=request(server,message="好みの印を付けたい\n候補ID: source:123")
            self.assertEqual(result["state"],"guidance")
            self.assertFalse(any(x["favorite"] for x in server.httpd.library.selected(["source:123","source:124"])["items"]))
            self.assertEqual(request(server,message="操作権限を追加して")["state"],"refused_unlisted")
            self.assertEqual(len(provider.prompts),2)
            provider.payload={"action":"library.04","fields":{}}
            result=request(server,message="好みの印を付けたい\n候補ID: source:123")
            self.assertEqual(result["state"],"completed")
            self.assertTrue(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])

    def test_verified_results_have_stable_columns_and_bounded_rows(self):
        class ListAdapter:
            def perform(self, action, target, payload):
                return {"verified": True, "rows": [
                    {"title": "投稿A", "type": "video", "date": "2026-11-11",
                     "url": "https://example.org/post", "unexpected": "not exposed"}
                ]}
        assistant = Assistant(bridge=Bridge({"tumblr": ListAdapter()}), providers=[])
        result = assistant.turn("投稿一覧を見せて 対象 myblog")
        self.assertTrue(result["executed"])
        view = result["view"]
        self.assertEqual(["title", "type", "date", "thumbnail_url", "url"], view["columns"])
        self.assertEqual("投稿A", view["rows"][0]["title"])
        self.assertNotIn("unexpected", view["rows"][0])

    def test_unconnected_action_does_not_return_fabricated_view(self):
        result = Assistant(providers=[]).turn("投稿一覧を見せて 対象 myblog")
        self.assertEqual("not_connected", result["state"])
        self.assertNotIn("view", result)

    def test_rendered_rows_are_bounded_and_only_expected_columns(self):
        view = Assistant._result_view("analytics.get_summary", {
            "rows": [{"label": "閲覧", "value": i, "unexpected": "x"} for i in range(150)]
        })
        self.assertEqual(100, len(view["rows"]))
        self.assertEqual(150, view["total"])
        self.assertTrue(view["truncated"])
        self.assertEqual(["label", "value", "period", "url"], view["columns"])

    def test_assistant_draft_requires_persistent_store_not_ephemeral_success(self):
        standalone=Assistant(providers=[])
        response=standalone.turn("保存されていない本文",draft=True)
        self.assertEqual(response["state"],"not_connected")
        self.assertFalse(response["executed"])
        self.assertFalse(hasattr(standalone,"drafts"))

    def test_assistant_draft_is_same_persistent_owner_draft_as_ui(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            release=build_release(ROOT/"app",Path(folder),SHA)
            owner_assistant=Assistant(providers=[])
            with AppServer(release,TOKEN,assistant=owner_assistant) as server:
                status,result=post(f"http://127.0.0.1:{server.port}/assistant",
                                   TOKEN,{"message":"共通の永続下書き","draft":True})
                self.assertEqual(status,200)
                self.assertEqual(result["state"],"draft_saved")
                self.assertFalse(result["executed"])
                draft_id=result["draft_id"]
                self.assertRegex(draft_id,r"^[0-9a-f]{32}$")
                self.assertEqual(server.httpd.draft_store.get(draft_id)["text"],
                                 "共通の永続下書き")
                status,body=post(f"http://127.0.0.1:{server.port}/assistant",
                                 TOKEN,{"message":"","draft":True})
                self.assertEqual(status,200)
                self.assertEqual(body["state"],"failed")
            from tumblrkit.drafts import DraftStore
            reopened=DraftStore(Path(folder)/"data"/"drafts.sqlite3")
            self.assertEqual(reopened.get(draft_id)["text"],"共通の永続下書き")


    def test_telegram_announcement_keeps_text_in_existing_confirmation(self):
        class ExistingTelegram:
            def __init__(self):
                self.calls=[]
            def perform(self, action, target, payload):
                self.calls.append((action,target,dict(payload)))
                return {"verified":True,"status":"published"}
        owner=ExistingTelegram()
        assistant=Assistant(bridge=Bridge({"telegram":owner}),providers=[])
        preview=assistant.turn(
            "告知 対象: area_bbs\n本文: 今週のご案内です")
        self.assertEqual(preview["state"],"confirmation_required")
        self.assertIn("今週のご案内です",preview["text"])
        self.assertEqual(owner.calls,[])
        result=assistant.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(result["state"],"completed")
        self.assertEqual(owner.calls,[(
            "telegram.publish_announcement","area_bbs",
            {"text":"今週のご案内です","operation_key":preview["request_id"]})])
        self.assertFalse(assistant.turn(confirm=True,
            request_id=preview["request_id"])["executed"])
        self.assertEqual(len(owner.calls),1)

    def test_cm_preview_shows_footer_and_pins_confirmation_operation(self):
        class CMOwner:
            def __init__(self):
                self.preview_calls = []
                self.publish_calls = []
            def preview_cm(self, destination, operation):
                self.preview_calls.append((destination, operation))
                return [{"id": "a", "label": "案内", "url": "https://example.org"}]
            def perform(self, action, target, payload):
                self.publish_calls.append((action, target, payload))
                return {"verified": True, "status": "published"}
        owner = CMOwner()
        assistant = Assistant(bridge=Bridge({"telegram": owner}), providers=[])
        preview = assistant.turn("告知 対象: 100\n本文: 新しい案内")
        self.assertEqual(preview["state"], "confirmation_required")
        self.assertIn("PR / 案内", preview["text"])
        self.assertEqual(owner.preview_calls, [("100", preview["request_id"])])
        self.assertEqual(owner.publish_calls, [])
        result = assistant.turn(confirm=True, request_id=preview["request_id"])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(owner.publish_calls[0][2]["operation_key"],
                         preview["request_id"])

    def test_cm_none_is_confirmed_without_preview_or_cm_buttons(self):
        class OptionalCM:
            def __init__(self):
                self.calls = []
            def preview_cm(self, *_):
                raise AssertionError("CM preview must be skipped")
            def perform(self, action, target, payload):
                self.calls.append((action, target, payload))
                return {"verified": True}
        owner = OptionalCM()
        assistant = Assistant(bridge=Bridge({"telegram": owner}), providers=[])
        preview = assistant.turn("告知 対象: 100\nCMなし\n本文: テスト")
        self.assertEqual(preview["state"], "confirmation_required")
        self.assertIn("CM：なし", preview["text"].replace("掲載予定", ""))
        result = assistant.turn(confirm=True, request_id=preview["request_id"])
        self.assertEqual(result["state"], "completed")
        self.assertTrue(owner.calls[0][2]["cm_disabled"])
        self.assertEqual(owner.calls[0][2]["text"],"テスト")
        after_body=assistant.turn("告知 対象: 100\n本文: 追加説明\nCM非表示")
        self.assertEqual(after_body["state"],"confirmation_required")
        assistant.turn(confirm=True,request_id=after_body["request_id"])
        self.assertEqual(owner.calls[1][2]["text"],"追加説明")
        self.assertTrue(owner.calls[1][2]["cm_disabled"])

    def test_telegram_announcement_needs_body_and_existing_owner(self):
        class ExistingTelegram:
            def perform(self, *_):
                raise AssertionError("must not publish without body")
        missing=Assistant(providers=[]).turn(
            "告知 対象: area_bbs\n本文: hello")
        self.assertEqual(missing["state"],"not_connected")
        ready=Assistant(bridge=Bridge({"telegram":ExistingTelegram()}),providers=[])
        no_body=ready.turn("告知 対象: area_bbs")
        self.assertEqual(no_body["state"],"unclear")
        self.assertIsNone(no_body["request_id"])

    def test_five_goals_not_flattened_into_single_action_or_omitted(self):
        adapter=RecordingAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        result=assistant.turn(goals=[
            "巡回","投稿","キャンペーン","集計","メディア"])
        self.assertEqual(result["state"],"guidance")
        self.assertFalse(result["executed"])
        self.assertIn("どれを実行しますか", result["text"])
        self.assertEqual(result["plan"]["goals"],[
            "巡回","投稿","キャンペーン","集計","メディア"])
        self.assertEqual(result["plan"]["not_connected_goals"],[])
        self.assertEqual(result["plan"]["recommendations"],[])
        self.assertEqual(result["plan"]["all_actions_count"],0)
        self.assertEqual(adapter.calls,0)

    def test_goal_text_with_no_provider_must_plan_before_execution(self):
        adapter=RecordingAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        result=assistant.turn("検索して 対象: tag:travel",goals=["巡回","集計"])
        self.assertEqual(result["state"],"guidance")
        self.assertFalse(result["executed"])
        self.assertEqual(result["plan"]["goals"],["巡回","集計"])
        self.assertEqual(adapter.calls,0)
        selected=assistant.turn(selected_action="tumblr.discover",
                                selected_target="tag:travel")
        self.assertEqual(selected["state"],"completed")
        self.assertEqual(adapter.calls,1)

    def test_owner_selected_actions_enforce_confirmation_and_allowlist(self):
        adapter=RecordingAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        invalid=assistant.turn(selected_action="tumblr.delete_blog",selected_target="demo")
        self.assertEqual(invalid["state"],"invalid_tool")
        self.assertEqual(adapter.calls,0)
        proposed=assistant.turn(selected_action="tumblr.publish_draft",
                                selected_target="myblog")
        self.assertEqual(proposed["state"],"confirmation_required")
        self.assertEqual(adapter.calls,0)
        result=assistant.turn(confirm=True,request_id=proposed["request_id"])
        self.assertEqual(result["state"],"completed")
        self.assertEqual(adapter.calls,1)

    def test_bound_catalog_operations_are_assistant_actions(self):
        calls=[]
        def perform(action, payload):
            calls.append((action, dict(payload)))
            if action=="engagement.07":
                return {"verified": True}
            if action=="analytics.09":
                return {"verified": True, "kind": "telegram", "total": 0}
            raise ValueError("catalog_operation_invalid")
        assistant=Assistant(providers=[], catalog_perform=perform)
        goals=assistant.turn(goals=["キャンペーン","集計"])
        self.assertEqual(goals["plan"]["not_connected_goals"], [])
        self.assertEqual(goals["plan"]["recommendations"], [])
        self.assertIn("どれを実行しますか", goals["text"])
        inflow=assistant.turn(catalog_action="analytics.09", catalog_payload={})
        self.assertEqual(inflow["state"], "completed")
        self.assertFalse(inflow["executed"])
        self.assertEqual(calls, [("analytics.09", {})])
        undo=assistant.turn(catalog_action="engagement.07",
                            catalog_payload={"engagement_action":"like","target":"post-1"})
        self.assertEqual(undo["state"], "confirmation_required")
        self.assertEqual(len(calls), 1)
        done=assistant.turn(confirm=True, request_id=undo["request_id"])
        self.assertEqual(done["state"], "completed")
        self.assertTrue(done["executed"])
        self.assertEqual(calls[-1][0], "engagement.07")
        missing=Assistant(providers=[]).turn(catalog_action="publisher.01", catalog_payload={"text":"下書き"})
        self.assertEqual(missing["state"], "not_connected")

    def test_unconfigured_goals_do_not_claim_an_action_is_implemented(self):
        assistant=Assistant(providers=[])
        result=assistant.turn(goals=["キャンペーン","集計"])
        self.assertEqual(result["plan"]["recommendations"],[])
        self.assertEqual(result["plan"]["not_connected_goals"],[])
        self.assertIn("どれを実行しますか", result["text"])
        self.assertFalse(result["executed"])

    def test_invalid_goal_data_is_rejected_without_dispatch(self):
        adapter=RecordingAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        for goals in (["巡回","巡回"],["made_up"],"巡回",[1],["投稿"]*7):
            with self.subTest(goals=goals):
                result=assistant.turn(goals=goals)
                self.assertEqual(result["state"],"invalid_goals")
        self.assertEqual(adapter.calls,0)

    def test_http_structured_goals_go_to_authenticated_assistant(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            release=build_release(ROOT/"app",Path(folder),SHA)
            adapter=RecordingAdapter()
            with AppServer(release,TOKEN,assistant=Assistant(
                    bridge=Bridge({"tumblr":adapter}),providers=[])) as server:
                url=f"http://127.0.0.1:{server.port}/assistant"
                status,response=post(url,TOKEN,{"message":"","goals":["巡回","集計"]})
                self.assertEqual(status,200)
                self.assertEqual(response["plan"]["goals"],["巡回","集計"])
                self.assertFalse(response["executed"])
                self.assertEqual(adapter.calls,0)
                status,response=post(url,TOKEN,{"selected_action":"tumblr.discover",
                                                  "selected_target":"tag:travel"})
                self.assertEqual(status,200)
                self.assertEqual(response["state"],"completed")
                self.assertEqual(adapter.calls,1)
                status,response=post(url,TOKEN,{"catalog_action":"analytics.09","catalog_payload":{}})
                self.assertEqual(status,200)
                self.assertNotEqual(response["state"],"not_connected")
                self.assertFalse(response["executed"])
                status,planned=post(url,TOKEN,{"message":"","goals":["キャンペーン"]})
                self.assertEqual(status,200)
                self.assertEqual(planned["plan"]["recommendations"], [])
                self.assertIn("企画ID", planned["text"])
                status,asked=post(url,TOKEN,{"message":"企画文を作る","goals":["キャンペーン"]})
                self.assertEqual(status,200)
                self.assertIn("企画ID", asked["text"])
                self.assertNotEqual(asked["state"], "completed")

    def test_chat_does_not_require_a_module_and_does_not_execute(self):
        result = Assistant(providers=[]).turn("募集の状況を分析して 対象 campaign-1")
        self.assertFalse(result["executed"])
        self.assertEqual("not_connected", result["state"])
        self.assertIn("実行していません", result["text"])

    def test_unconnected_publish_refuses_false_confirmation(self):
        assistant = Assistant(providers=[])
        preview = assistant.turn("下書きを公開して 対象 recruit-blog")
        self.assertEqual("not_connected", preview["state"])
        self.assertFalse(preview["executed"])
        self.assertIn("未連携", preview["text"])
        self.assertIsNone(preview["request_id"])

    def test_unknown_tool_and_delete_are_not_called(self):
        adapter = RecordingAdapter()
        assistant = Assistant(bridge=Bridge({"tumblr": adapter}), providers=[
            ScriptedProvider("gemini", {"action": "tumblr.delete_blog", "target": "x"}),
        ])
        result = assistant.turn("消して")
        self.assertEqual("invalid_tool", result["state"])
        self.assertFalse(result["executed"])
        self.assertEqual(0, adapter.calls)
        refused = Assistant(providers=[]).turn("ブログを削除して")
        self.assertEqual("refused_unlisted", refused["state"])
        self.assertFalse(refused["executed"])

    def test_secret_text_is_removed_before_the_provider(self):
        provider = ScriptedProvider("gemini", {"action": "", "target": "", "question": ""})
        Assistant(providers=[provider]).turn("連絡は owner@example.com と bearer abcdefghijklmnop")
        self.assertNotIn("owner@example.com", provider.prompts[0])
        self.assertNotIn("abcdefghijklmnop", provider.prompts[0])

    def test_claim_and_reverse_capabilities_do_not_enter_ai_prompt(self):
        provider = ScriptedProvider("gemini", {"action": "", "target": "", "question": ""})
        values = ("a"*43, "b"*43, "c"*43, "d"*43)
        text = ("これらのリンクについて教えて https://tumblr.example/participate/claim?ticket="+values[0]
                +" https://tumblr.example/participate?reverse="+values[1]
                +" https://tumblr.example/oauth/callback?code="+values[2]+"&state="+values[3])
        Assistant(providers=[provider]).turn(text)
        self.assertEqual(len(provider.prompts),1)
        for value in values:
            self.assertNotIn(value,provider.prompts[0])
        self.assertIn("ticket=[redacted]",provider.prompts[0])
        self.assertIn("reverse=[redacted]",provider.prompts[0])

    def test_community_invite_capabilities_do_not_enter_model_prompt(self):
        provider=ScriptedProvider("openrouter",{"action":"","reply":"説明"},paid=False)
        text=("この招待情報について説明して https://www.tumblr.com/join/SecretAbc123 "
              "https://tumblr.com/join/SecondToken https://example.test/?invite_hash=ThirdToken "
              "invite_hash: FourthToken 招待コード： FifthToken 招待ハッシュ=SixthToken")
        Assistant(providers=[provider]).turn(text)
        self.assertEqual(len(provider.prompts),1)
        for secret in ("SecretAbc123","SecondToken","ThirdToken","FourthToken","FifthToken","SixthToken"):
            self.assertNotIn(secret,provider.prompts[0])
        self.assertIn("https://www.tumblr.com/join/[redacted]",provider.prompts[0])

    def test_rate_limit_stops_without_consuming_fallback(self):
        paid = ScriptedProvider("groq", error="rate_limited")
        other_paid = ScriptedProvider("gemini", {"action": "analytics.get_summary", "target": "week"})
        free = ScriptedProvider("openrouter", {"action": "analytics.get_summary", "target": "week"}, paid=False)
        result = Assistant(providers=[paid, other_paid, free]).turn("短文")
        self.assertEqual("rate_limited", result["state"])
        self.assertFalse(result["executed"])
        self.assertEqual(1, len(paid.prompts))
        self.assertEqual([], other_paid.prompts)
        self.assertEqual(0, len(free.prompts))

    def test_paid_openrouter_model_is_rejected(self):
        with self.assertRaises(ProviderError):
            providers_from_env({
                "TUMBLR_OPENROUTER_API_KEY": "test-key-value-1234",
                "TUMBLR_OPENROUTER_MODEL": "openai/gpt-4o",
            })

    def test_confirmed_readback_completes_once(self):
        adapter = RecordingAdapter()
        assistant = Assistant(bridge=Bridge({"tumblr": adapter}), providers=[])
        preview = assistant.turn("下書きを公開して 対象 recruit-blog")
        done = assistant.turn(confirm=True, request_id=preview["request_id"])
        again = assistant.turn(confirm=True, request_id=preview["request_id"])
        self.assertTrue(done["executed"])
        self.assertEqual("completed", done["state"])
        self.assertFalse(again["executed"])
        self.assertEqual(1, adapter.calls)

    def test_http_chat_without_a_module_is_authorized_and_not_executed(self):
        dest = Path(self.id() + "-dist")
        release = build_release(ROOT / "app", dest, SHA)
        self.addCleanup(lambda: __import__("shutil").rmtree(dest, ignore_errors=True))
        with AppServer(release, TOKEN, assistant=Assistant(providers=[])) as server:
            status, body = post(f"http://127.0.0.1:{server.port}/assistant", TOKEN, {"message": "分析して 対象 week"})
        self.assertEqual(200, status)
        self.assertFalse(body["executed"])
        self.assertIn("実行していません", body["text"])

    def test_malformed_provider_payload_fails_closed(self):
        adapter = RecordingAdapter()
        provider = ScriptedProvider("gemini", {"action": ["tumblr.publish_draft"], "target": "demo"})
        result = Assistant(bridge=Bridge({"tumblr": adapter}), providers=[provider]).turn("投稿を希望")
        self.assertEqual("invalid_response", result["state"])
        self.assertFalse(result["executed"])
        self.assertTrue(result["recovery"])
        self.assertEqual(0, adapter.calls)

    def test_provider_returns_non_object_fails_closed(self):
        provider = ScriptedProvider("gemini", {"action": "tumblr.discover", "target": {"unsafe": True}})
        result = Assistant(providers=[provider]).turn("検索して")
        self.assertEqual("invalid_response", result["state"])
        self.assertFalse(result["executed"])

    def test_invalid_http_model_response_does_not_execute(self):
        from tumblrkit.assistant import HttpProvider
        class Transport:
            def post(self, url, headers, body):
                return 200, {"choices": [{"message": {"content": "[1,2,3]"}}]}
        provider = HttpProvider("groq", "https://example.invalid", {}, False, Transport())
        result = Assistant(providers=[provider]).turn("検索して")
        self.assertEqual("invalid_response", result["state"])
        self.assertFalse(result["executed"])

    def test_actual_http_transport_invalid_body_stays_in_assistant_recovery(self):
        from tumblrkit.assistant import HttpProvider, UrllibTransport
        from unittest.mock import patch
        from io import BytesIO
        from urllib.error import HTTPError
        class Response(BytesIO):
            status = 200
        for body in (b"<html>invalid</html>", b"\xff",
                     b"x" * (UrllibTransport.MAX_RESPONSE_BYTES + 1)):
            with self.subTest(length=len(body)):
                adapter = RecordingAdapter()
                provider = HttpProvider("openrouter", "https://example.invalid", {},
                                        False, UrllibTransport())
                with patch("tumblrkit.assistant.urlopen", return_value=Response(body)):
                    result = Assistant(bridge=Bridge({"tumblr": adapter}),
                                       providers=[provider]).turn("検索して")
                self.assertEqual("invalid_response", result["state"])
                self.assertFalse(result["executed"])
                self.assertTrue(result["recovery"])
                self.assertEqual(0, adapter.calls)
        error = HTTPError("https://example.invalid", 429, "limited", {},
                          BytesIO(b"not json"))
        provider = HttpProvider("openrouter", "https://example.invalid", {},
                                False, UrllibTransport())
        with patch("tumblrkit.assistant.urlopen", side_effect=error):
            result = Assistant(providers=[provider]).turn("検索して")
        self.assertEqual("rate_limited", result["state"])
        self.assertFalse(result["executed"])

    def test_provider_request_identifies_the_client(self):
        from tumblrkit.assistant import HttpProvider, UrllibTransport
        from unittest.mock import patch
        from urllib.error import URLError
        seen = {}
        def capture(request, timeout):
            seen["agent"] = request.get_header("User-agent")
            seen["accept"] = request.get_header("Accept")
            raise URLError("stop")
        with patch("tumblrkit.assistant.urlopen", side_effect=capture):
            with self.assertRaises(ProviderError):
                HttpProvider("groq", "https://example.invalid", {"authorization": "Bearer test"}, True, UrllibTransport()).complete("確認")
        self.assertEqual("tgtumbler-assistant", seen["agent"])
        self.assertEqual("application/json", seen["accept"])

    def test_retired_groq_model_permission_is_not_a_quota_failure(self):
        from tumblrkit.assistant import HttpProvider
        class Transport:
            def post(self, url, headers, body):
                return 403, {"error": {"type": "permissions_error", "code": "model_permission_blocked_org"}}
        provider = HttpProvider("groq", "https://example.invalid", {}, True, Transport())
        with self.assertRaises(ProviderError) as error:
            provider.complete("確認")
        self.assertEqual("model_forbidden", error.exception.code)
        self.assertEqual("openai/gpt-oss-20b", provider._body("確認")["model"])

    def test_transport_unavailable_replies_without_execution(self):
        from tumblrkit.assistant import UrllibTransport
        from unittest.mock import patch
        from urllib.error import URLError
        with patch("tumblrkit.assistant.urlopen", side_effect=URLError("offline")):
            provider = providers_from_env({"TUMBLR_AI_ROUTING_MODE": "legacy_split", "TUMBLR_GROQ_API_KEY": "test-key"}, transport=UrllibTransport())[0]
            result = Assistant(providers=[provider]).turn("検索して")
        self.assertEqual("network_unavailable", result["state"])
        self.assertFalse(result["executed"])
        self.assertTrue(result["recovery"])

    def test_ai_guides_without_a_tool_or_module_selection(self):
        provider = ScriptedProvider("gemini", {
            "action": "", "target": "",
            "reply": "まず募集投稿の目的と対象読者を整理しましょう。",
            "question": "どの層に届けたいですか？",
        })
        result = Assistant(providers=[provider]).turn("今週のTumblr運用を相談したい")
        self.assertEqual("guidance", result["state"])
        self.assertFalse(result["executed"])
        self.assertEqual("gemini", result["provider"])
        self.assertTrue(result["recovery"])
        self.assertIn("目的と対象読者", result["text"])
        self.assertIn("どの層", result["text"])

    def test_ai_guidance_does_not_call_adapter(self):
        adapter = RecordingAdapter()
        provider = ScriptedProvider("gemini", {
            "action": "", "reply": "下書きの構成案は導入、本文、誘導文です。",
        })
        result = Assistant(bridge=Bridge({"tumblr": adapter}), providers=[provider]).turn("投稿の文章を考えて")
        self.assertEqual("guidance", result["state"])
        self.assertFalse(result["executed"])
        self.assertEqual(0, adapter.calls)

    def test_consultation_reply_cannot_initiate_catalog_operation(self):
        seen = []
        provider = ScriptedProvider("gemini", {
            "action": "", "reply": "例えば、応募状況を見るという方法があります。",
            "question": "どの方法がよいですか？",
        })
        assistant = Assistant(providers=[provider], catalog_perform=lambda action,payload:
                              seen.append(action) or {"verified":True,"summary":"done"})
        result = assistant.turn("運用方法を相談したい",session_id="owner")
        self.assertEqual(result["state"],"guidance")
        self.assertFalse(result["executed"])
        self.assertIsNone(result.get("request_id"))
        self.assertIn("どの方法がよいですか",result["text"])
        self.assertEqual(seen,[])

    def test_ai_empty_reply_asks_for_details_instead_of_guessing(self):
        result = Assistant(providers=[ScriptedProvider("gemini", {})]).turn("よろしく")
        self.assertEqual("unclear", result["state"])
        self.assertFalse(result["executed"])
        self.assertTrue(result["recovery"])

    def test_ai_reply_wrong_type_is_rejected(self):
        result = Assistant(providers=[ScriptedProvider("gemini", {"reply": ["unexpected"]})]).turn("相談")
        self.assertEqual("invalid_response", result["state"])
        self.assertFalse(result["executed"])

    def test_http_assistant_guidance_without_module_selection(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            release = build_release(ROOT / "app", Path(folder), SHA)
            assistant = Assistant(providers=[ScriptedProvider("gemini", {
                "action": "", "target": "", "reply": "募集文の構成を提案します。",
                "question": "告知対象を教えてください。",
            })])
            with AppServer(release, TOKEN, assistant=assistant) as server:
                status, body = post(f"http://127.0.0.1:{server.port}/assistant", TOKEN, {
                    "message": "投稿案を相談したい",
                })
        self.assertEqual(200, status)
        self.assertEqual("guidance", body["state"])
        self.assertFalse(body["executed"])
        self.assertIn("募集文の構成", body["text"])
        self.assertIn("告知対象", body["text"])

    def test_http_assistant_without_auth_rejected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            release = build_release(ROOT / "app", Path(folder), SHA)
            with AppServer(release, TOKEN, assistant=Assistant(providers=[])) as server:
                status, _ = post(f"http://127.0.0.1:{server.port}/assistant", "invalid", {
                    "message": "下書き案を作って",
                })
        self.assertEqual(401, status)


class GeminiWritingContractTests(unittest.TestCase):
    class Transport:
        def __init__(self, payload):
            self.payload = payload
            self.calls = []
        def post(self, url, headers, body):
            self.calls.append(json.loads(body))
            return 200, self.payload

    @staticmethod
    def payload(plan, reason="STOP"):
        return {"candidates": [{"finishReason": reason, "content": {"parts": [
            {"text": "private reasoning", "thought": True},
            {"text": json.dumps(plan, ensure_ascii=False)}]}}]}

    def assistant(self, payload):
        from tumblrkit.assistant import HttpProvider
        transport = self.Transport(payload)
        provider = HttpProvider("gemini", "https://example.invalid", {}, True, transport)
        adapter = RecordingAdapter()
        assistant = Assistant(bridge=Bridge({"tumblr": adapter}), providers=[provider])
        return assistant, transport, adapter

    def test_campaign_consultation_uses_small_schema_without_dispatch(self):
        app, transport, adapter = self.assistant(self.payload({
            "reply": "お年玉プレゼントの告知原稿です。", "question": ""}))
        response = app.turn("キャンペーン告知文の文章構成の方法を教えて。完成原稿を作成してください。")
        self.assertEqual(response["state"], "guidance")
        self.assertEqual(response["provider"], "gemini")
        self.assertIn("お年玉プレゼント", response["text"])
        self.assertFalse(response["executed"])
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(len(transport.calls), 1)
        request = transport.calls[0]
        schema = request["generationConfig"]["responseJsonSchema"]
        self.assertEqual(set(schema["required"]), {"reply", "question"})
        self.assertNotIn("library.04", request["contents"][0]["parts"][0]["text"])
        self.assertNotIn("private reasoning", response["text"])

    def test_compose_uses_compatible_fields_text_schema(self):
        app, transport, adapter = self.assistant(self.payload({
            "action": "publisher.01", "question": "", "fields": {"text": "告知の導入文です。"}}))
        response = app.author_copy("campaign", {"prize": "景品"})
        self.assertEqual(response["provider"], "gemini")
        self.assertEqual(response["text"], "告知の導入文です。")
        schema = transport.calls[0]["generationConfig"]["responseJsonSchema"]
        self.assertEqual(schema["properties"]["fields"]["required"], ["text"])
        self.assertEqual(adapter.calls, 0)

    def test_gemini_incomplete_and_invalid_json_stay_closed(self):
        cases = [
            (self.payload({"reply": "partial"}, "MAX_TOKENS"), "output_truncated"),
            (self.payload({"reply": "blocked"}, "SAFETY"), "provider_safety"),
            ({"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": "{not json"}]}}]}, "invalid_json"),
            (self.payload({"reply": None, "question": ""}), "field_type"),
            ({"candidates": []}, "response_envelope"),
        ]
        for payload, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                app, transport, adapter = self.assistant(payload)
                response = app.turn("告知文の文章構成の方法を教えて")
                self.assertEqual(response["state"], "invalid_response")
                self.assertEqual(response["diagnostic"], diagnostic)
                self.assertFalse(response["executed"])
                self.assertEqual(adapter.calls, 0)
                self.assertEqual(len(transport.calls), 1)

    def test_normal_gemini_operation_retains_existing_contract(self):
        app, transport, adapter = self.assistant(self.payload({
            "action": "", "reply": "説明", "question": ""}))
        app._ask("運営計画について")
        request = transport.calls[0]
        self.assertNotIn("responseJsonSchema", request["generationConfig"])
        self.assertIn("library.04", request["contents"][0]["parts"][0]["text"])


class FreeModelContractTests(unittest.TestCase):
    def test_complete_fenced_json_requires_exact_object_and_requests_json(self):
        from tumblrkit.assistant import HttpProvider
        class Transport:
            def post(self,url,headers,body):
                self.body=json.loads(body)
                return 200,{"choices":[{"finish_reason":"stop","message":{"content":"```json\\n{\\\"action\\\":\\\"tumblr_api.limits\\\",\\\"fields\\\":{}}\\n```".replace("\\n","\n").replace('\\\"','"')}}]}
        transport=Transport()
        provider=HttpProvider("openrouter","https://example.invalid",{},False,transport)
        self.assertEqual(provider.complete("fixture"),{"action":"tumblr_api.limits","fields":{}})
        self.assertEqual(transport.body["response_format"],{"type":"json_object"})
        self.assertEqual(transport.body["provider"],{"require_parameters":True})

    def test_reject_ambiguous_json_and_provider_partial_output(self):
        from tumblrkit.assistant import HttpProvider
        class Transport:
            def post(self,url,headers,body):return 200,self.payload
        t=Transport()
        p=HttpProvider("openrouter","https://example.invalid",{},False,t)
        cases=[('{"action":"a","action":"b"}',"stop","duplicate_json_key"),
               ('{"action":NaN}',"stop","invalid_json_constant"),
               ('prefix {"action":"a"}',"stop","invalid_json"),
               ('{"action":"a"} trailing',"stop","invalid_json"),
               ('{"action":"a"}',"length","output_truncated"),
               ('{"action":"a"}',"content_filter","provider_safety"),
               (None,"stop","non_text_content"),("","stop","empty_visible_text")]
        for raw,reason,detail in cases:
            with self.subTest(detail=detail):
                t.payload={"choices":[{"finish_reason":reason,"message":{"content":raw}}]}
                result=Assistant(providers=[p]).turn("処理を希望")
                self.assertEqual(result["state"],"invalid_response")
                self.assertEqual(result["provider"],"openrouter")
                self.assertEqual(result["diagnostic"],detail)
                self.assertFalse(result["executed"])

    def test_compound_plan_conflict_never_executes(self):
        seen=[]
        p=ScriptedProvider("openrouter",{"operations":[{"action":"tumblr_api.blog_info","fields":{"target":"other"}},{"action":"tumblr_api.limits","fields":{}}]},paid=False)
        a=Assistant(providers=[p],catalog_perform=lambda act,fields:seen.append(act))
        result=a.turn("二つの情報を調べたい\n対象: source")
        self.assertEqual(result["state"],"invalid_response",result)
        self.assertEqual(seen,[])

if __name__ == "__main__":
    unittest.main()
