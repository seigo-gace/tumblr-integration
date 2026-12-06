import tempfile
import unittest
from pathlib import Path

from tumblrkit.assistant import Assistant,ScriptedProvider
from tumblrkit.conversation import blank_dialog
from tumblrkit.dependent_plan import initialize,advance,mark
from tumblrkit.drafts import DraftStore
from tumblrkit.plan_checkpoint import PlanCheckpoint,TTL
from tests.test_dependent_plan import plan_step
from tests.assistant_acceptance_support import app,request


class PlanCheckpointTests(unittest.TestCase):
    def test_inflight_unknown_and_cas_after_restart(self):
        with tempfile.TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"owner.sqlite3")
            clock=[1000]
            store=PlanCheckpoint(drafts,"owner",clock=lambda:clock[0])
            dialog=blank_dialog()
            initialize(dialog,[plan_step("first","publisher.01",{"text":"draft"}),
                plan_step("preview","publisher.06",{"draft_id":{"from":"first","key":"draft_id"}},["first"]),
                plan_step("capacity","media.07")])
            advance(dialog)
            mark(dialog,{},wait="RUNNING")
            token=store.save(dialog)
            restored=PlanCheckpoint(drafts,"owner",clock=lambda:clock[0]).restore(token)
            self.assertEqual(restored["dependent_plan"]["first"]["state"],"UNKNOWN")
            self.assertIsNone(restored["current"])
            with self.assertRaisesRegex(ValueError,"stale_plan_checkpoint"):
                store.save(dialog)
            advance(restored)
            self.assertEqual(restored["dependent_plan"]["preview"]["state"],"SKIPPED")
            self.assertEqual(restored["current"],"media.07")
            with self.assertRaises(ValueError):
                PlanCheckpoint(drafts,"other",clock=lambda:clock[0]).restore(token)
            clock[0]+=TTL+1
            with self.assertRaises(ValueError):store.restore(token)

    def test_http_restart_recovery_requires_new_input_and_preserves_result(self):
        model=ScriptedProvider("openrouter",{"dependent_operations":[
            plan_step("draft","publisher.01",{"text":"復元試験"}),
            plan_step("preview","publisher.06",{},["draft"])]},paid=False)
        with app(providers=[model]) as (server,root,oauth):
            first=request(server,message="文章を準備して次の内容を確認したい")
            self.assertEqual(first["state"],"input_required",first)
            token=first["resume_plan"]
            drafts=server.httpd.draft_store.list()
            self.assertEqual(len(drafts),1)
            restored=request(server,resume_plan=token)
            self.assertEqual(restored["state"],"input_required",restored)
            self.assertFalse(restored["executed"])
            self.assertEqual([x["state"] for x in restored["execution_steps"]],["SUCCEEDED","NEEDS_INPUT"])
            # An older tab must not execute anything.
            stale=request(server,message="下書きID: "+drafts[0]["id"],request_id=first["request_id"])
            self.assertEqual(stale["state"],"failed",stale)
            result=request(server,message="下書きID: "+drafts[0]["id"],request_id=restored["request_id"])
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(len(server.httpd.draft_store.list()),1)

    def test_recovered_approval_is_not_reused(self):
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            d=blank_dialog()
            initialize(d,[plan_step("draw","campaign.07",{"campaign_id":"a"*32})])
            advance(d)
            mark(d,{},wait="NEEDS_USER_ACTION")
            token=store.save(d)
            engine=Assistant(providers=[])
            engine.plan_checkpoint=store
            result=engine.restore_plan("session",token)
            self.assertEqual(result["state"],"input_required",result)
            self.assertEqual(result["execution_steps"][0]["state"],"READY")
            self.assertEqual(engine.turn(confirm=True,request_id=result["request_id"],session_id="session")["state"],"failed")

    def test_rate_wait_restart_preserves_verified_output_and_exact_next_step(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            seen=[]
            def owner(action,fields):
                seen.append((action,dict(fields)))
                if action=="tumblr_api.limits" and sum(a=="tumblr_api.limits" for a,_ in seen)==1:
                    raise TumblrBudgetCooldown(20)
                return {"verified":True,"summary":"完了","draft_id":"a"*32}
            model=ScriptedProvider("openrouter",{"dependent_operations":[
                plan_step("draft","publisher.01",{"text":"fixture"}),
                plan_step("limits","tumblr_api.limits",{},["draft"]),
                plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["limits","draft"])]},paid=False)
            first_engine=Assistant(providers=[model],catalog_perform=owner)
            first_engine.plan_checkpoint=store
            first=first_engine.turn("文章を準備して利用上限と内容を確認したい",session_id="owner")
            self.assertEqual([x["state"] for x in first["execution_steps"]],["SUCCEEDED","RATE_WAIT","PLANNED"])
            self.assertEqual(len(seen),2)
            second_engine=Assistant(providers=[],catalog_perform=owner)
            second_engine.plan_checkpoint=store
            restored=second_engine.restore_plan("owner",first["resume_plan"])
            self.assertFalse(restored["executed"])
            self.assertEqual(len(seen),2)
            self.assertEqual([x["state"] for x in restored["execution_steps"]],["SUCCEEDED","READY","PLANNED"])
            final=second_engine.turn("続ける",session_id="owner",request_id=restored["request_id"])
            self.assertEqual(final["state"],"completed",final)
            self.assertEqual(seen,[("publisher.01",{"text":"fixture"}),("tumblr_api.limits",{}),
                ("tumblr_api.limits",{}),("publisher.06",{"draft_id":"a"*32})])
            self.assertEqual([x["state"] for x in final["execution_steps"]],["SUCCEEDED"]*3)

    def test_cancel_rate_wait_remains_cancelled_on_restart(self):
        from tumblrkit.api_safety import TumblrBudgetCooldown
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            seen=[]
            def owner(action,fields):
                seen.append(action)
                if action=="tumblr_api.limits":raise TumblrBudgetCooldown(20)
                return {"verified":True,"summary":"完了","draft_id":"a"*32}
            model=ScriptedProvider("openrouter",{"dependent_operations":[
                plan_step("draft","publisher.01",{"text":"fixture"}),
                plan_step("limits","tumblr_api.limits",{},["draft"]),
                plan_step("preview","publisher.06",{"draft_id":{"from":"draft","key":"draft_id"}},["limits","draft"])]},paid=False)
            engine=Assistant(providers=[model],catalog_perform=owner)
            engine.plan_checkpoint=store
            first=engine.turn("文章を準備して利用上限と内容を確認したい",session_id="owner")
            self.assertEqual([x["state"] for x in first["execution_steps"]],["SUCCEEDED","RATE_WAIT","PLANNED"])
            cancelled=engine.turn(abort=True,session_id="owner",request_id=first["request_id"])
            self.assertEqual(cancelled["state"],"aborted",cancelled)
            self.assertEqual([x["state"] for x in cancelled["execution_steps"]],["SUCCEEDED","CANCELLED","CANCELLED"])
            other=Assistant(providers=[],catalog_perform=owner)
            other.plan_checkpoint=store
            restored=other.restore_plan("owner",first["resume_plan"])
            self.assertEqual(restored["state"],"aborted",restored)
            self.assertEqual([x["state"] for x in restored["execution_steps"]],["SUCCEEDED","CANCELLED","CANCELLED"])
            self.assertEqual(seen,["publisher.01","tumblr_api.limits"])


    def test_registered_all_patrol_restart_and_single_batch_confirmation(self):
        from tumblrkit.bridge import Bridge
        from tumblrkit.api_safety import TumblrBudgetWait
        from tests.test_conversation import Probe
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            tags=["tag"+str(i) for i in range(7)]
            seen=[];writes=[]
            probe=Probe()
            probe.preview=lambda action,target:{"blog":target}
            def perform(action,target,payload):
                if action=="tumblr.discover":
                    if target=="refresh:tag:tag2" and target not in seen:
                        seen.append(target)
                        raise TumblrBudgetWait("tumblr_budget_exhausted",1800)
                    seen.append(target)
                    blog=target.rsplit(":",1)[1]
                    return {"verified":True,"rows":[],"page_blogs":[blog,"shared"]}
                writes.append(target)
                return {"verified":True,"rows":[]}
            probe.perform=perform
            model=ScriptedProvider("openrouter",error="unexpected_model_call",paid=False)
            def engine():
                bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[model],
                    catalog_perform=lambda *_:{"verified":True,"tags":tags})
                bot.plan_checkpoint=store
                return bot
            first=engine().turn("登録タグを巡回してフォローできるものは全部フォローして",session_id="owner")
            self.assertEqual(first.get("patrol_resume_after_seconds"),1800,first)
            self.assertEqual(store.pending_patrol(),first["resume_plan"])
            self.assertEqual(writes,[])
            bot=engine()
            restored=bot.restore_plan("owner",first["resume_plan"])
            self.assertFalse(restored["executed"])
            result=bot.turn("続ける",request_id=restored["request_id"],session_id="owner")
            while result["state"]=="input_required":
                result=bot.turn("続ける",request_id=result["request_id"],session_id="owner")
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertIn("8件",result["text"])
            self.assertEqual(writes,[])
            result=bot.turn(confirm=True,request_id=result["request_id"],session_id="owner")
            while result["state"]=="input_required":
                result=bot.turn("続ける",request_id=result["request_id"],session_id="owner")
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(set(writes),set(tags+["shared"]))
            self.assertEqual(len(writes),8)
            self.assertEqual(model.prompts,[])
            self.assertIsNone(store.pending_patrol())


    def test_provider_rejection_keeps_exact_unprocessed_read_without_model(self):
        from tumblrkit.bridge import Bridge
        from tests.test_conversation import Probe
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            probe=Probe()
            seen=[]
            def perform(action,target,payload):
                seen.append(target)
                if len(seen)==1:
                    raise ValueError("tumblr_rate_limited")
                return {"verified":True,"rows":[],"page_blogs":[]}
            probe.perform=perform
            model=ScriptedProvider("openrouter",error="unexpected_model_call",paid=False)
            def engine():
                bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[model],
                    catalog_perform=lambda *_:{"verified":True,"tags":["first","second"]})
                bot.plan_checkpoint=store
                return bot
            bot=engine()
            first=bot.turn("登録タグを巡回して",session_id="owner")
            self.assertEqual(first["state"],"input_required",first)
            self.assertFalse(first["continue_patrol"])
            self.assertNotIn("patrol_resume_after_seconds",first)
            self.assertEqual(seen,["refresh:tag:first"])
            bot=engine()
            restored=bot.restore_plan("owner",first["resume_plan"])
            final=bot.turn("続ける",request_id=restored["request_id"],session_id="owner")
            self.assertEqual(final["state"],"completed",final)
            self.assertEqual(seen,["refresh:tag:first","refresh:tag:first","refresh:tag:second"])
            self.assertEqual(model.prompts,[])

    def test_partial_read_range_status_is_consistent_after_restore(self):
        with tempfile.TemporaryDirectory() as root:
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner")
            dialog=blank_dialog()
            dialog.update(registered_job=True,registered_active=False,patrol_partial=["tag"],
                          registered_failed=[],bulk_follow_failed=[],tag_queue=[],bulk_follow_queue=[])
            token=store.save(dialog)
            bot=Assistant(providers=[])
            bot.plan_checkpoint=store
            result=bot.restore_plan("owner",token)
            self.assertEqual(result["state"],"completed",result)
            self.assertTrue(result["patrol_partial"])
            self.assertIn("全履歴の取得ではありません",result["text"])


    def test_server_read_tick_survives_restart_and_never_executes_follow(self):
        from tumblrkit.bridge import Bridge
        from tests.test_conversation import Probe
        with tempfile.TemporaryDirectory() as root:
            clock=[1000]
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner",clock=lambda:clock[0])
            tags=["tag"+str(i) for i in range(7)]
            reads=[];writes=[]
            probe=Probe()
            probe.preview=lambda action,target:{"blog":target}
            def perform(action,target,payload):
                if action=="tumblr.discover":
                    reads.append(target)
                    return {"verified":True,"rows":[],"page_blogs":[target.rsplit(":",1)[1]]}
                writes.append(target)
                return {"verified":True,"rows":[]}
            probe.perform=perform
            model=ScriptedProvider("openrouter",error="unexpected_model_call",paid=False)
            def engine():
                bot=Assistant(bridge=Bridge({"tumblr":probe,"engagement":probe}),providers=[model],
                    catalog_perform=lambda *_:{"verified":True,"tags":tags})
                bot.plan_checkpoint=store
                return bot
            first=engine().turn("登録タグを巡回してフォローできるものは全部フォローして",session_id="owner")
            self.assertEqual(len(reads),5)
            bot=engine()
            self.assertTrue(bot.tick_registered_patrol())
            self.assertEqual(len(reads),7)
            self.assertFalse(bot.tick_registered_patrol())
            self.assertEqual(writes,[])
            self.assertEqual(store.patrol_summaries()[0]["status"],"review")
            restored=bot.restore_plan("owner",first["resume_plan"])
            self.assertTrue(restored["continue_follow_batch"])
            proposed=bot.turn("続ける",request_id=restored["request_id"],session_id="owner")
            self.assertEqual(proposed["state"],"confirmation_required",proposed)
            self.assertEqual(writes,[])
            self.assertEqual(model.prompts,[])

    def test_server_read_tick_respects_due_time_and_returns_browser_progress(self):
        from tumblrkit.bridge import Bridge
        from tumblrkit.api_safety import TumblrBudgetWait
        from tests.test_conversation import Probe
        with tempfile.TemporaryDirectory() as root:
            clock=[1000]
            store=PlanCheckpoint(DraftStore(Path(root)/"owner.sqlite3"),"owner",clock=lambda:clock[0])
            probe=Probe()
            reads=[]
            def perform(action,target,payload):
                reads.append(target)
                if len(reads)==1:raise TumblrBudgetWait("tumblr_budget_exhausted",1800)
                return {"verified":True,"rows":[],"page_blogs":[]}
            probe.perform=perform
            model=ScriptedProvider("openrouter",error="unexpected_model_call",paid=False)
            bot=Assistant(bridge=Bridge({"tumblr":probe}),providers=[model],
                catalog_perform=lambda *_:{"verified":True,"tags":["first","second"]})
            bot.plan_checkpoint=store
            first=bot.turn("登録タグを巡回して",session_id="owner")
            self.assertEqual(first["patrol_resume_after_seconds"],1800)
            self.assertFalse(bot.tick_registered_patrol())
            clock[0]+=1800
            self.assertTrue(bot.tick_registered_patrol())
            self.assertEqual(reads,["refresh:tag:first","refresh:tag:first","refresh:tag:second"])
            final=bot.turn("続ける",request_id=first["request_id"],session_id="owner")
            self.assertEqual(final["state"],"completed",final)
            self.assertEqual(len(reads),3)
            self.assertIsNone(store.pending_patrol())
            self.assertEqual(store.patrol_summaries()[0]["status"],"finished")
            self.assertEqual(model.prompts,[])
