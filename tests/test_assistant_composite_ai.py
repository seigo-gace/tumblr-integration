"""AI-selected ordered operations use the existing authenticated owner pipeline."""
import unittest
from tumblrkit.assistant import ScriptedProvider
from tests.assistant_acceptance_support import app,candidate,request

class CompositeAI(unittest.TestCase):
    def test_two_local_mutations_and_readback_use_one_model_call(self):
        provider=ScriptedProvider("openrouter",{"operations":[
            {"action":"library.03","fields":{"candidate_id":"source:123"}},
            {"action":"library.04","fields":{"candidate_id":"source:124"}},
            {"action":"library.01","fields":{}}]},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            candidate(server.httpd.discovery_store,post="124")
            result=request(server,message="最初の項目には閲覧済みの印、二番目には好みの印を付け、まとめて見せて。")
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(result["provider"],"openrouter")
            self.assertEqual(len(provider.prompts),1)
            rows={r["candidate_id"]:r for r in server.httpd.library.selected(["source:123","source:124"])["items"]}
            self.assertTrue(rows["source:123"]["seen"])
            self.assertFalse(rows["source:123"]["favorite"])
            self.assertTrue(rows["source:124"]["favorite"])
            self.assertEqual(result["view"]["data"]["total"],2)

    def test_invalid_later_operation_prevents_any_execution(self):
        first={"action":"library.04","fields":{"candidate_id":"source:123"}}
        bad=[{"operations":[first,{"action":"unknown","fields":{}}]},
             {"operations":[first,{"action":"library.05","fields":{"wrong":"source:123"}}]},
             {"operations":[first],"action":"library.04"},
             {"operations":[first]*9},
             {"operations":[first],"question":"対象はどれですか？"}]
        provider=ScriptedProvider("openrouter",paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            for payload in bad:
                with self.subTest(payload=payload):
                    provider.payload=payload
                    result=request(server,message="このアプリ内の項目に印を付けたい")
                    self.assertIn(result["state"],("invalid_response","invalid_tool","guidance"))
                    self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])

    def test_failed_operation_stops_later_operations(self):
        provider=ScriptedProvider("openrouter",{"operations":[
            {"action":"library.03","fields":{"candidate_id":"missing:1"}},
            {"action":"library.04","fields":{"candidate_id":"source:123"}}]},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            result=request(server,message="順番に処理を行いたい")
            self.assertEqual(result["state"],"input_required")
            self.assertEqual(result["operation_state"],"failed")
            self.assertEqual(result["remaining_operations"],1)
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            stopped=request(server,abort=True,request_id=result["request_id"])
            self.assertEqual(stopped["state"],"aborted")
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])

    def test_missing_input_and_abort_do_not_execute_later_operations(self):
        provider=ScriptedProvider("openrouter",{"operations":[
            {"action":"library.03","fields":{}},
            {"action":"library.04","fields":{"candidate_id":"source:123"}}]},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            result=request(server,message="二つの処理をお願いします")
            self.assertEqual(result["state"],"input_required")
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            result=request(server,message="source:123",request_id=result["request_id"])
            self.assertEqual(result["state"],"completed")
            item=server.httpd.library.selected(["source:123"])["items"][0]
            self.assertTrue(item["seen"] and item["favorite"])
            self.assertEqual(len(provider.prompts),1)

    def test_model_cannot_supply_rights_and_question_cannot_authorize_bridge(self):
        provider=ScriptedProvider("openrouter",{"operations":[
            {"action":"media.03","fields":{"candidate_id":"source:123","media_index":0,"rights":"承諾"}},
            {"action":"library.04","fields":{"candidate_id":"source:123"}}]},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store,media=[{"type":"image","url":"https://64.media.tumblr.com/a.png"}])
            result=request(server,message="この画像を保管し目印も付けたい")
            self.assertEqual(result["state"],"input_required")
            self.assertEqual(server.httpd.media_save.list()["total"],0)
            request(server,abort=True,request_id=result["request_id"])
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            provider.payload={"action":"analytics.get_summary","target":"today","question":"どの期間ですか？"}
            result=request(server,message="数値で把握したい")
            self.assertEqual(result["state"],"guidance")
            self.assertFalse(result["executed"])

    def test_confirmed_external_operation_keeps_order_and_blocks_replay(self):
        from tests.test_engagement_runtime import Reader,Writer,Budget
        from tumblrkit.engagement_runtime import EngagementAdapter
        provider=ScriptedProvider("openrouter",{"operations":[
            {"action":"engagement.01","fields":{"target":"source:123"}},
            {"action":"library.04","fields":{"candidate_id":"source:123"}}]},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            reader=Reader()
            writer=Writer(reader)
            server.assistant.bridge.adapters["engagement"]=EngagementAdapter(
                "owner",server.httpd.discovery_store,lambda:"valid-owner-token",reader,Budget(),writer)
            result=request(server,message="外部に一つ反応して、内部にも印を付けたい")
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertEqual(writer.calls,[])
            self.assertFalse(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            ident=result["request_id"]
            done=request(server,confirm=True,request_id=ident)
            self.assertEqual(done["state"],"completed",done)
            self.assertTrue(reader.liked)
            self.assertEqual(len(writer.calls),1)
            self.assertTrue(server.httpd.library.selected(["source:123"])["items"][0]["favorite"])
            replay=request(server,confirm=True,request_id=ident)
            self.assertEqual(replay["state"],"failed")
            self.assertEqual(len(writer.calls),1)
            self.assertEqual(len(provider.prompts),1)
