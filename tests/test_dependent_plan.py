import unittest
from tumblrkit.assistant import Assistant,ScriptedProvider
from tumblrkit.dependent_plan import normalize
from tumblrkit.conversation import ALL_FIELDS

def plan_step(ident,action,fields=None,deps=None):
    return {"id":ident,"action":action,"fields":fields or {},"depends_on":deps or []}


class DependentPlanTests(unittest.TestCase):
    def test_verified_generated_draft_id_is_used_by_next_owner(self):
        seen=[]
        def owner(action,fields):
            seen.append((action,dict(fields)))
            return {"verified":True,"summary":"完了","draft_id":"a"*32}
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"原稿"}),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["draft"])]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=owner)
        result=assistant.turn("下書きを用意して内容確認まで進めたい",session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(seen,[("publisher.01",{"text":"原稿"}),("publisher.06",{"draft_id":"a"*32})])
        self.assertEqual([r["state"] for r in result["execution_steps"]],["SUCCEEDED","SUCCEEDED"])

    def test_failure_blocks_dependent_step_even_after_continue(self):
        seen=[]
        def owner(action,fields):
            seen.append(action)
            if action=="publisher.01":raise ValueError("fixture_failure")
            return {"verified":True,"summary":"完了"}
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"原稿"}),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["draft"]),
            plan_step("capacity","media.07")]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=owner)
        result=assistant.turn("原稿の準備と容量の確認を進めたい",session_id="owner")
        self.assertEqual(result["state"],"input_required",result)
        self.assertEqual(seen,["publisher.01"])
        result=assistant.turn("続ける",session_id="owner",request_id=result["request_id"])
        self.assertEqual(result["state"],"failed",result)
        self.assertEqual(seen,["publisher.01","media.07"])
        self.assertEqual([r["state"] for r in result["execution_steps"]],["FAILED","SKIPPED","SUCCEEDED"])

    def test_invalid_forward_reference_or_wrong_type_never_executes(self):
        first=plan_step("draft","publisher.01",{"text":"原稿"})
        invalid=[
            [plan_step("a","publisher.06",{"draft_id":{"from":"b","key":"draft_id"}},["b"]),first],
            [first,plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"campaign_id"}},["draft"])],
            [first,plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},[])],
            [first,first],
        ]
        for items in invalid:
            with self.subTest(items=items),self.assertRaises(ValueError):
                normalize(items,ALL_FIELDS,{})

    def test_missing_output_skips_dependent(self):
        seen=[]
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"原稿"}),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["draft"])]},paid=False)
        def owner(action,fields):
            seen.append(action)
            return {"verified":True,"summary":"完了"}
        assistant=Assistant(providers=[model],catalog_perform=owner)
        result=assistant.turn("原稿準備と内容確認",session_id="owner")
        self.assertEqual(result["state"],"failed",result)
        self.assertEqual(seen,["publisher.01"])
        self.assertEqual(result["execution_steps"][1]["reason"],"dependency_output_missing")
