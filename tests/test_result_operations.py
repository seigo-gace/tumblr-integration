import unittest

from tumblrkit.assistant import Assistant, ScriptedProvider
from tumblrkit.bridge import Bridge
from tumblrkit.result_operations import compose, validate_steps
from tests.assistant_acceptance_support import app, request


def rows():
    return [
        {"blog":"alpha","candidate_id":"alpha:1","title":"first","type":"video","url":"https://alpha.tumblr.com/post/1","result_index":1},
        {"blog":"alpha","candidate_id":"alpha:2","title":"second","type":"image","url":"https://alpha.tumblr.com/post/2","result_index":2},
        {"blog":"beta","candidate_id":"beta:3","title":"third","type":"video","url":"https://beta.tumblr.com/post/3","result_index":3},
    ]


class ReadAdapter:
    def __init__(self):
        self.calls=[]
    def perform(self,action,target,payload):
        self.calls.append((action,target))
        if action!="tumblr.discover":
            raise AssertionError("candidate preparation must not write")
        return {"verified":True,"rows":rows()}


class ResultOperationsTests(unittest.TestCase):
    def test_typed_composition_preserves_identity_and_order(self):
        view=compose(rows()+[rows()[0],{"blog":"alpha","candidate_id":"beta:4"}],[
            {"op":"type","value":"video"},{"op":"distinct_blogs"},
            {"op":"limit","value":1},{"op":"candidates","actions":["follow","reblog"]}])
        self.assertEqual(view["source_count"],3)
        self.assertEqual([r["candidate_id"] for r in view["rows"]],["alpha:1"])
        self.assertTrue(view["candidate_selection"])

    def test_reject_unregistered_unsafe_or_invalid_steps(self):
        for plan in ([],[{"op":"http","url":"https://example.com"}],
            [{"op":"limit","value":True},{"op":"candidates","actions":["view"]}],
            [{"op":"candidates","actions":["delete"]}],
            [{"op":"type","value":[]}],
            [{"op":"candidates","actions":["follow"]},{"op":"limit","value":2}]):
            with self.subTest(plan=plan),self.assertRaises(ValueError):
                validate_steps(plan)

    def test_patrol_choice_then_read_only_reblog_candidates(self):
        adapter=ReadAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        out=assistant.turn("巡回後リブログして",session_id="owner")
        self.assertEqual(out["state"],"input_required",out)
        self.assertTrue(out["choices"])
        self.assertEqual(adapter.calls,[])
        out=assistant.turn("タグ",session_id="owner",request_id=out["request_id"])
        self.assertEqual(out["state"],"input_required",out)
        out=assistant.turn("art",session_id="owner",request_id=out["request_id"])
        self.assertEqual(out["state"],"completed",out)
        candidate=out["views"][-1]
        self.assertEqual(candidate["candidate_actions"],["reblog"])
        self.assertEqual(candidate["total"],3)
        self.assertEqual(adapter.calls,[("tumblr.discover","tag:art")])
        self.assertTrue(out["context_id"])

    def test_authenticated_followup_uses_same_snapshot_and_no_api(self):
        adapter=ReadAdapter()
        with app(adapters={"tumblr":adapter}) as (server,root,oauth):
            first=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            self.assertEqual(first["state"],"completed",first)
            out=request(server,message="その中から動画だけ見せて",request_id=first["context_id"])
            self.assertEqual(out["state"],"completed",out)
            self.assertEqual([r["candidate_id"] for r in out["views"][-1]["rows"]],["alpha:1","beta:3"])
            self.assertEqual(len(adapter.calls),1)
            self.assertFalse(out["executed"])
            self.assertTrue(out["context_id"])

    def test_model_composes_read_only_steps_from_existing_snapshot(self):
        adapter=ReadAdapter()
        model=ScriptedProvider("openrouter",{"result_steps":[{"op":"type","value":"video"},
            {"op":"limit","value":1},{"op":"candidates","actions":["reblog"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        first=assistant.turn(selected_action="tumblr.discover",selected_target="tag:art",session_id="owner")
        out=assistant.turn("先程の映像を一つ選びたい",request_id=first["context_id"],session_id="owner")
        self.assertEqual(out["state"],"completed",out)
        self.assertEqual(out["views"][-1]["rows"][0]["candidate_id"],"alpha:1")
        self.assertEqual(len(adapter.calls),1)
        self.assertIn("result_steps",model.prompts[-1])
        self.assertFalse(out["executed"])

    def test_context_cannot_be_used_by_other_session(self):
        adapter=ReadAdapter()
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
        first=assistant.turn(selected_action="tumblr.discover",selected_target="tag:art",session_id="owner")
        out=assistant.turn("その中から動画だけ",request_id=first["context_id"],session_id="other")
        self.assertEqual(out["state"],"failed")
        self.assertEqual(len(adapter.calls),1)

    def test_refine_active_selection_and_restore_without_scope_expansion(self):
        adapter=ReadAdapter()
        with app(adapters={"tumblr":adapter}) as (server,root,oauth):
            first=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            videos=request(server,message="その中から動画だけ見せて",request_id=first["context_id"])
            self.assertEqual([r["candidate_id"] for r in videos["views"][-1]["rows"]],["alpha:1","beta:3"])
            selected=request(server,message="その中からリブログして",request_id=videos["context_id"])
            self.assertEqual(selected["views"][-1]["candidate_actions"],["reblog"])
            self.assertEqual([r["candidate_id"] for r in selected["views"][-1]["rows"]],["alpha:1","beta:3"])
            restored=request(server,resume_snapshot=selected["resume_snapshot"])
            self.assertEqual([r["candidate_id"] for r in restored["view"]["rows"]],["alpha:1","beta:3"])
            self.assertEqual([r["result_index"] for r in restored["view"]["rows"]],[1,3])
            self.assertEqual(len(adapter.calls),1)

    def test_empty_selection_does_not_restore_original_candidates(self):
        adapter=ReadAdapter()
        with app(adapters={"tumblr":adapter}) as (server,root,oauth):
            first=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            videos=request(server,message="その中から動画だけ見せて",request_id=first["context_id"])
            empty=request(server,message="その中から画像だけ見せて",request_id=videos["context_id"])
            self.assertEqual(empty["views"][-1]["rows"],[])
            restored=request(server,resume_snapshot=empty["resume_snapshot"])
            self.assertEqual(restored["view"]["rows"],[])
            next_turn=request(server,message="その中からリブログして",request_id=restored["context_id"])
            self.assertEqual(next_turn["views"][-1]["rows"],[])
            self.assertEqual(len(adapter.calls),1)


    def test_model_fresh_read_and_candidate_composition_single_turn(self):
        adapter=ReadAdapter()
        model=ScriptedProvider("openrouter",{"operations":[{"action":"discovery.05","fields":{"target":"art"}}],
            "result_steps":[{"op":"type","value":"video"},{"op":"limit","value":1},
                            {"op":"candidates","actions":["follow","reblog"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        out=assistant.turn("映像のある新しい交流対象を探したい",session_id="owner")
        self.assertEqual(out["state"],"completed",out)
        self.assertEqual(out["views"][-1]["candidate_actions"],["follow","reblog"])
        self.assertEqual([r["candidate_id"] for r in out["views"][-1]["rows"]],["alpha:1"])
        self.assertEqual(adapter.calls,[("tumblr.discover","tag:art")])
        self.assertEqual(len(model.prompts),1)
        followup=assistant.turn("その中からリブログして",request_id=out["context_id"],session_id="owner")
        self.assertEqual([r["candidate_id"] for r in followup["views"][-1]["rows"]],["alpha:1"])
        self.assertEqual(len(adapter.calls),1)

    def test_model_fresh_plan_refuses_write_source_before_any_operation(self):
        adapter=ReadAdapter()
        model=ScriptedProvider("openrouter",{"operations":[{"action":"engagement.01","fields":{"target":"alpha:1"}}],
            "result_steps":[{"op":"candidates","actions":["reblog"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        result=assistant.turn("新しい交流対象を選びたい",session_id="owner")
        self.assertEqual(result["state"],"invalid_response",result)
        self.assertEqual(adapter.calls,[])

    def test_fresh_failed_source_does_not_compose_previous_snapshot(self):
        class Failure(ReadAdapter):
            def perform(self,action,target,payload):
                if target=="tag:new":
                    self.calls.append((action,target))
                    raise ValueError("fixture_failure")
                return super().perform(action,target,payload)
        adapter=Failure()
        model=ScriptedProvider("openrouter",{"operations":[{"action":"discovery.05","fields":{"target":"new"}}],
            "result_steps":[{"op":"candidates","actions":["reblog"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        prior=assistant.turn(selected_action="tumblr.discover",selected_target="tag:art",session_id="owner")
        result=assistant.turn("別の新しい交流対象を探したい",request_id=prior["context_id"],session_id="owner")
        self.assertEqual(result["state"],"failed",result)
        self.assertFalse(any(v.get("candidate_selection") for v in result.get("views",[])))
        self.assertEqual(adapter.calls,[("tumblr.discover","tag:art"),("tumblr.discover","tag:new")])
        self.assertNotIn("context_id",result)


    def test_fresh_result_contract_lists_exact_schema_without_prior_snapshot(self):
        adapter=ReadAdapter()
        model=ScriptedProvider("openrouter",{"operations":[{"action":"discovery.05","fields":{"target":"art"}}],
            "result_steps":[{"op":"candidates","actions":["view"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        result=assistant.turn("新しい交流対象を調べてほしい",session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertIn('"result_steps":[{"op":"type","value":"video"}',model.prompts[-1])
        self.assertIn('"operations":[{"action":"discovery.05","fields":{"target":"art"}}]',model.prompts[-1])

    def test_fresh_cached_result_does_not_become_current_selection(self):
        class Cached(ReadAdapter):
            def perform(self,action,target,payload):
                result=super().perform(action,target,payload)
                if target=="tag:new":
                    result.update(from_cache=True,next_target="tag:new")
                return result
        adapter=Cached()
        model=ScriptedProvider("openrouter",{"operations":[{"action":"discovery.05","fields":{"target":"new"}}],
            "result_steps":[{"op":"candidates","actions":["follow"]}]},paid=False)
        assistant=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[model])
        prior=assistant.turn(selected_action="tumblr.discover",selected_target="tag:art",session_id="owner")
        result=assistant.turn("別の新しい交流対象を調べてほしい",request_id=prior["context_id"],session_id="owner")
        self.assertEqual(result["state"],"failed",result)
        self.assertNotIn("context_id",result)
        self.assertFalse(any(v.get("candidate_selection") for v in result.get("views",[])))


    def test_numbered_follow_then_reblog_reuses_dependency_executor(self):
        from tests.assistant_acceptance_support import candidate
        from tests.test_engagement_runtime import Reader,Writer,Budget
        from tumblrkit.engagement_runtime import EngagementAdapter
        class Source(ReadAdapter):
            def perform(self,action,target,payload):
                self.calls.append((action,target))
                return {"verified":True,"rows":[{"blog":"source","candidate_id":"source:123","title":"fixture","type":"text","url":"https://source.tumblr.com/post/123"}]}
        source=Source()
        with app(adapters={"tumblr":source}) as (server,root,oauth):
            store=server.httpd.discovery_store
            candidate(store)
            reader=Reader()
            writer=Writer(reader)
            server.assistant.bridge.adapters["engagement"]=EngagementAdapter("owner",store,lambda:"valid-owner-token",reader,Budget(),writer)
            first=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            proposed=request(server,message="1番の投稿をフォローしてリブログして",request_id=first["context_id"])
            self.assertEqual(proposed["state"],"confirmation_required",proposed)
            self.assertEqual([r["action"] for r in proposed["execution_steps"]],["engagement.05","engagement.03"])
            self.assertEqual(writer.calls,[])
            next_step=request(server,confirm=True,request_id=proposed["request_id"])
            self.assertEqual(next_step["state"],"confirmation_required",next_step)
            self.assertEqual([r["state"] for r in next_step["execution_steps"]],["SUCCEEDED","NEEDS_USER_ACTION"])
            self.assertEqual([x[0] for x in writer.calls],["/v2/user/follow"])
            done=request(server,confirm=True,request_id=next_step["request_id"])
            self.assertEqual(done["state"],"completed",done)
            self.assertEqual([r["state"] for r in done["execution_steps"]],["SUCCEEDED","SUCCEEDED"])
            self.assertEqual([x[0] for x in writer.calls],["/v2/user/follow","/v2/blog/owner.tumblr.com/post/reblog"])

    def test_numbered_composition_failure_never_executes_dependent_reblog(self):
        from tests.assistant_acceptance_support import candidate
        from tests.test_engagement_runtime import Reader,Writer,Budget
        from tumblrkit.engagement_runtime import EngagementAdapter
        class Source(ReadAdapter):
            def perform(self,action,target,payload):
                self.calls.append((action,target))
                return {"verified":True,"rows":[{"blog":"source","candidate_id":"source:123","title":"fixture","type":"text","url":"https://source.tumblr.com/post/123"}]}
        with app(adapters={"tumblr":Source()}) as (server,root,oauth):
            store=server.httpd.discovery_store
            candidate(store)
            reader=Reader()
            writer=Writer(reader)
            writer.failure="engagement_post_uncertain"
            server.assistant.bridge.adapters["engagement"]=EngagementAdapter("owner",store,lambda:"valid-owner-token",reader,Budget(),writer)
            first=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            proposed=request(server,message="1番をフォローしてからリブログして",request_id=first["context_id"])
            result=request(server,confirm=True,request_id=proposed["request_id"])
            self.assertEqual(result["state"],"input_required",result)
            result=request(server,message="続ける",request_id=result["request_id"])
            self.assertEqual(result["state"],"failed",result)
            self.assertEqual([r["state"] for r in result["execution_steps"]],["UNKNOWN","SKIPPED"])
            self.assertEqual([x[0] for x in writer.calls],["/v2/user/follow"])

    def test_numbered_sequence_parser_rejects_ambiguous_and_negative_requests(self):
        from tumblrkit.conversation import numbered_engagement_sequence
        self.assertEqual(numbered_engagement_sequence("2番目の投稿をいいねして、リブログしてからフォローして"),(2,["engagement.01","engagement.03","engagement.05"]))
        for text in ("1番をフォローしないでリブログして","1番をフォローして2番をリブログして","1番をフォローしてフォローして","1番をリブログする方法"):
            self.assertIsNone(numbered_engagement_sequence(text),text)


class FullCandidateScopeTests(unittest.TestCase):
    @staticmethod
    def many():
        return [{"blog":"alpha","candidate_id":"alpha:"+str(i),"title":str(i),"type":"video" if i>100 else "image","result_index":i} for i in range(1,151)]

    def test_selection_not_limited_by_display_size(self):
        view=compose(self.many(),[{"op":"candidates","actions":["reblog"]}])
        self.assertEqual(view["total"],150)
        self.assertEqual(len(view["rows"]),150)
        self.assertFalse(view["truncated"])
        result=compose(view["rows"],[{"op":"type","value":"video"},{"op":"candidates","actions":["like"]}])
        self.assertEqual([r["result_index"] for r in result["rows"]],list(range(101,151)))
        limited=compose(view["rows"],[{"op":"limit","value":20},{"op":"candidates","actions":["view"]}])
        self.assertEqual(len(limited["rows"]),20)

    def test_assistant_refinement_and_snapshot_restart_keep_all(self):
        from tumblrkit.assistant_snapshot import SnapshotStore
        from tumblrkit.drafts import DraftStore
        from tempfile import TemporaryDirectory
        from pathlib import Path
        assistant=Assistant(bridge=Bridge({}),providers=[])
        assistant.dialog["result_snapshot"]=self.many()
        first=assistant._append_result_candidates({"text":""},[{"op":"candidates","actions":["reblog"]}])
        self.assertEqual(first["views"][-1]["total"],150)
        self.assertEqual(len(assistant.dialog["result_selection"]),150)
        with TemporaryDirectory() as root:
            assistant.snapshot_store=SnapshotStore(DraftStore(Path(root)/"drafts.db"),"scope")
            token=assistant.snapshot_store.save(assistant.dialog["result_snapshot"],assistant.dialog["result_selection"])
            restored=assistant.restore_snapshot("owner",token)
            self.assertEqual(len(restored["view"]["rows"]),150)
            response=assistant.turn("その中から動画だけ見せて",request_id=restored["context_id"],session_id="owner")
            self.assertEqual([r["result_index"] for r in response["views"][-1]["rows"]],list(range(101,151)))
            self.assertFalse(response["executed"])


class SukiTerminologyTests(unittest.TestCase):
    def test_canonical_suki_and_input_aliases(self):
        from tumblrkit.conversation import numbered_engagement_sequence, single_owner_request, find_actions
        from tumblrkit.assistant import Assistant
        for term in ("スキ","好き","すき","いいね"):
            self.assertEqual(single_owner_request("https://source.tumblr.com/post/123 を"+term+"して"),("engagement.01","https://source.tumblr.com/post/123"))
            self.assertEqual(single_owner_request("https://source.tumblr.com/post/123 を"+term+"解除して"),("tumblr_api.unlike","https://source.tumblr.com/post/123"))
            self.assertEqual(numbered_engagement_sequence("2番目の投稿を"+term+"して、リブログして"),(2,["engagement.01","engagement.03"]))
            self.assertTrue(Assistant._candidate_request(term+"候補"))
        self.assertEqual(single_owner_request("https://source.tumblr.com/post/123 をスキを付けて"),("engagement.01","https://source.tumblr.com/post/123"))
        self.assertIsNone(single_owner_request("好きにして"))
        self.assertEqual(find_actions("指定ブログのスキ投稿を見る"),["tumblr_api.blog_likes"])
        self.assertEqual(find_actions("自分がスキを付けたTumblr投稿を見る"),["tumblr_api.user_likes"])
