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
