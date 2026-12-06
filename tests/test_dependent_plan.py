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

    def test_preflight_cooldown_keeps_exact_step_and_does_not_repeat_completed_step(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        seen=[]
        def owner(action,fields):
            seen.append(action)
            if action=="tumblr_api.limits" and seen.count(action)==1:
                raise TumblrBudgetCooldown(20)
            return {"verified":True,"summary":"完了","draft_id":"a"*32}
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"fixture"}),
            plan_step("limits","tumblr_api.limits",{},["draft"]),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["limits","draft"])]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=owner)
        first=assistant.turn("文章を準備して利用上限と内容を確認したい",session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual([x["state"] for x in first["execution_steps"]],["SUCCEEDED","RATE_WAIT","PLANNED"])
        self.assertEqual(seen,["publisher.01","tumblr_api.limits"])
        final=assistant.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(final["state"],"completed",final)
        self.assertEqual(seen,["publisher.01","tumblr_api.limits","tumblr_api.limits","publisher.06"])
        self.assertEqual([x["state"] for x in final["execution_steps"]],["SUCCEEDED"]*3)

    def test_unknown_mutation_never_replays_effect(self):
        seen=[]
        def owner(action,fields):
            seen.append(action)
            if action=="publisher.01":raise ValueError("tumblr_mutation_uncertain")
            return {"verified":True,"summary":"完了"}
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"fixture"}),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["draft"]),
            plan_step("limits","tumblr_api.limits")]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=owner)
        first=assistant.turn("文章と上限を確認したい",session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual(first["execution_steps"][0]["state"],"UNKNOWN")
        self.assertEqual(first["execution_steps"][0]["reason"],"tumblr_mutation_uncertain")
        final=assistant.turn("続ける",session_id="owner",request_id=first["request_id"])
        self.assertEqual(final["state"],"failed",final)
        self.assertEqual(seen,["publisher.01","tumblr_api.limits"])
        self.assertEqual([x["state"] for x in final["execution_steps"]],["UNKNOWN","SKIPPED","SUCCEEDED"])

    def test_management_uncertain_codes_are_not_false_failures_or_successes(self):
        from tumblrkit import dependent_plan
        for code in ("management_write_uncertain","management_readback_unavailable","management_readback_unresolved","management_unknown_write_no_replay","management_receipt_unavailable"):
            with self.subTest(code=code):
                dialog={}
                dependent_plan.initialize(dialog,[plan_step("first","tumblr_api.filter_tag_add",{"target":"x"}),plan_step("second","tumblr_api.limits",{},["first"])])
                dependent_plan.advance(dialog)
                dependent_plan.mark(dialog,{"state":"failed","error_code":code})
                dependent_plan.advance(dialog)
                self.assertEqual(dialog["dependent_plan"]["first"]["state"],"UNKNOWN")
                self.assertEqual(dialog["dependent_plan"]["second"]["state"],"SKIPPED")


    def test_prompt_contract_examples_are_actual_json_and_match_registry(self):
        import json
        from tumblrkit import dependent_plan
        prompt=dependent_plan.prompt_contract()
        lines=prompt.splitlines()
        example=json.loads(next(line for line in lines if line.startswith('{"action"')))
        self.assertEqual(example["dependent_operations"][1]["fields"]["draft_id"],{"from":"s1","key":"draft_id"})
        self.assertEqual(normalize(example["dependent_operations"],ALL_FIELDS,{}),example["dependent_operations"])
        actual=json.loads(next(line for line in lines if line.startswith("参照可能出力=")).split("=",1)[1])
        self.assertEqual(actual,{k:sorted(v) for k,v in dependent_plan.OUTPUTS.items()})

    def test_reference_diagnostics_reject_without_any_execution(self):
        cases=[
            ("reference_shape",{"from":"draft"},["draft"],"publisher.01",{}),
            ("reference_source",{"from":"missing","key":"draft_id"},["draft"],"publisher.01",{}),
            ("reference_not_dependency",{"from":"draft","key":"draft_id"},[],"publisher.01",{}),
            ("reference_field_mismatch",{"from":"draft","key":"id"},["draft"],"publisher.01",{}),
            ("reference_output_unsupported",{"from":"draft","key":"draft_id"},["draft"],"tumblr_api.limits",{}),
            ("reference_explicit_conflict",{"from":"draft","key":"draft_id"},["draft"],"publisher.01",{"draft_id":"explicit"}),
        ]
        from tumblrkit import dependent_plan
        for detail,ref,deps,producer,explicit in cases:
            with self.subTest(detail=detail):
                plan=[plan_step("draft",producer),plan_step("preview","publisher.06",{"draft_id":ref},deps)]
                with self.assertRaises(dependent_plan.PlanReferenceError) as failure:
                    normalize(plan,ALL_FIELDS,explicit)
                self.assertEqual(str(failure.exception),"plan_reference_invalid")
                self.assertEqual(failure.exception.detail,detail)

    def test_model_prompt_and_failure_detail_use_same_contract(self):
        seen=[]
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"原稿"}),
            plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"id"}},["draft"])]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=lambda a,f:seen.append(a))
        result=assistant.turn("原稿を保存し内容を見たい",session_id="owner")
        self.assertEqual(result["state"],"invalid_response",result)
        self.assertEqual(result["diagnostic_detail"],"reference_field_mismatch")
        self.assertEqual(seen,[])
        self.assertIn('{"from":"s1","key":"draft_id"}',model.prompts[-1])
        self.assertIn('参照可能出力=',model.prompts[-1])
