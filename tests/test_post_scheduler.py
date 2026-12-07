import hashlib
import tempfile
import unittest
from pathlib import Path

from tumblrkit.drafts import DraftStore
from tumblrkit.post_scheduler import ScheduledPublisher


class FakePublisher:
    def __init__(self,success=True):
        self.calls=[]
        self.success=success

    def perform(self,action,target,payload):
        self.calls.append((action,target,payload))
        if not self.success:
            raise OSError("uncertain provider")
        return {"verified":True,"provider_post_id":"987"}


class ScheduledPublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"drafts.sqlite3"
        self.drafts=DraftStore(self.path)
        self.draft=self.drafts.save("投稿本文")
        self.digest=hashlib.sha256(self.draft["text"].encode("utf-8")).hexdigest()
        self.now=1000
        self.remote=FakePublisher()
        self.owner=ScheduledPublisher(self.drafts,self.remote,lambda:self.now)

    def test_queue_then_reschedule_and_execute_once(self):
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.assertEqual(item["state"],"pending")
        duplicate=self.owner.queue(self.draft["id"],1200,self.digest)
        self.assertEqual(duplicate["state"],"already_scheduled")
        self.assertEqual(duplicate["schedule_id"],item["schedule_id"])
        self.assertEqual(self.owner.reschedule(item["schedule_id"],1300,self.digest)["publish_at"],1300)
        self.now=1200
        self.assertEqual(self.owner.dispatch_due()["state"],"idle")
        self.now=1301
        first=self.owner.dispatch_due()
        self.assertEqual(first["state"],"verified")
        self.assertEqual(first["provider_post_id"],"987")
        self.assertEqual(self.owner.dispatch_due()["state"],"idle")
        self.assertEqual(len(self.remote.calls),1)
        reopened=ScheduledPublisher(self.drafts,self.remote,lambda:self.now)
        self.assertEqual(reopened.list()[0]["state"],"verified")

    def test_natural_language_reservation_and_reschedule_store_exact_time(self):
        from tumblrkit.conversation_ops import perform
        from tumblrkit.conversation import operation_timestamp
        services = {"drafts": self.drafts, "scheduler": self.owner}
        requested = "2030年12月10日 21時00分 JST"
        result = perform("publisher.08", {"draft_id": self.draft["id"], "publish_at": requested}, services)
        self.assertTrue(result["verified"])
        saved = self.owner.list()[0]
        self.assertEqual(saved["publish_at"], operation_timestamp("2030-12-10T12:00Z"))
        result = perform("publisher.09", {"schedule_id": saved["schedule_id"], "publish_at": "2030-12-11T21:00+09:00"}, services)
        self.assertTrue(result["verified"])
        self.assertEqual(self.owner.list()[0]["publish_at"], operation_timestamp("2030-12-11T12:00Z"))
        self.assertEqual(self.remote.calls, [])

    def test_assistant_reservation_and_reschedule_bind_confirmation_snapshot(self):
        from tumblrkit.assistant import Assistant
        from tumblrkit.conversation_ops import perform
        services={"drafts":self.drafts,"scheduler":self.owner}
        assistant=Assistant(providers=[],catalog_perform=lambda a,p:perform(a,p,services))
        command="予約投稿\n下書きID: "+self.draft["id"]+"\n予約時刻: 2000000000"
        first=assistant.turn(command)
        self.assertEqual(first["state"],"confirmation_required")
        self.assertIn(self.draft["text"],first["text"])
        self.drafts.update(self.draft["id"],"変更後",self.draft["text"])
        failure=assistant.turn(confirm=True,request_id=first["request_id"])
        self.assertEqual(failure["state"],"failed")
        self.assertEqual(self.owner.list(),[])
        again=assistant.turn(command)
        self.assertEqual(again["state"],"confirmation_required")
        self.assertIn("変更後",again["text"])
        self.assertEqual(assistant.turn(confirm=True,request_id=again["request_id"])["state"],"completed")
        row=self.owner.list()[0]
        proposal=assistant.turn("予約を変更\n予約ID: "+row["schedule_id"]+"\n予約時刻: 2000000200")
        self.assertEqual(proposal["state"],"confirmation_required")
        self.owner.reschedule(row["schedule_id"],2000000100,row["expected_digest"])
        result=assistant.turn(confirm=True,request_id=proposal["request_id"])
        self.assertEqual(result["state"],"failed")
        self.assertEqual(self.owner.list()[0]["publish_at"],2000000100)
        self.assertEqual(self.remote.calls,[])

    def test_cancelled_schedule_never_sends(self):
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.assertTrue(self.owner.cancel(item["schedule_id"]))
        self.assertFalse(self.owner.cancel(item["schedule_id"]))
        self.now=1400
        self.assertEqual(self.owner.dispatch_due()["state"],"idle")
        self.assertEqual(self.remote.calls,[])

    def test_schedule_locks_draft_until_cancelled(self):
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.assertTrue(self.drafts.list()[0]["locked"])
        with self.assertRaisesRegex(ValueError,"DRAFT_PUBLISH_LOCKED"):
            self.drafts.update(self.draft["id"],"編集後",self.draft["text"])
        with self.assertRaisesRegex(ValueError,"DRAFT_PUBLISH_LOCKED"):
            self.drafts.delete(self.draft["id"])
        self.assertTrue(self.owner.cancel(item["schedule_id"]))
        self.assertFalse(self.drafts.list()[0]["locked"])
        self.assertEqual(self.drafts.update(
            self.draft["id"],"編集後",self.draft["text"])["text"],"編集後")

    def test_delete_cancelled_draft_preserves_schedule_foreign_keys(self):
        import sqlite3
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        other=self.drafts.save("別の予約")
        other_digest=hashlib.sha256(other["text"].encode("utf-8")).hexdigest()
        other_item=self.owner.queue(other["id"],1300,other_digest)
        self.assertTrue(self.owner.cancel(item["schedule_id"]))
        self.assertTrue(self.drafts.delete(self.draft["id"]))
        self.assertEqual([x["schedule_id"] for x in self.owner.list()],[other_item["schedule_id"]])
        with sqlite3.connect(str(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
        self.now=1301
        self.assertEqual(self.owner.dispatch_due()["state"],"verified")
        self.assertEqual(len(self.remote.calls),1)
        with self.assertRaisesRegex(ValueError,"DRAFT_PUBLISH_LOCKED"):
            self.drafts.delete(other["id"])

    def test_unexpected_draft_change_at_due_time_cancels_without_posting(self):
        import sqlite3
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        # A corrupted/offline DB edit remains detectable even though the
        # normal owner DraftStore forbids editing an active reservation.
        with sqlite3.connect(str(self.path)) as db:
            db.execute("UPDATE operation_drafts SET text='破損' WHERE id=?",
                       (self.draft["id"],))
        self.now=1201
        self.assertEqual(self.owner.dispatch_due()["state"],"draft_changed")
        self.assertEqual(self.owner.list()[0]["state"],"cancelled")
        self.assertFalse(self.remote.calls)

    def test_unknown_send_is_never_repeated_even_after_restart(self):
        self.owner.publisher=FakePublisher(False)
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.now=1201
        self.assertEqual(self.owner.dispatch_due()["state"],"needs_reconcile")
        self.assertEqual(ScheduledPublisher(self.drafts,FakePublisher(),
                         lambda:self.now).dispatch_due()["state"],"idle")
        self.assertEqual(self.owner.list()[0]["state"],"needs_reconcile")

    def test_uncertain_schedule_reconciles_by_readback_without_reposting(self):
        class ReadbackPublisher(FakePublisher):
            def __init__(self):
                super().__init__()
                self.readbacks=[]
            def reconcile_published_draft(self,draft_id):
                self.readbacks.append(draft_id)
                return {"verified":True,"provider_post_id":"987"}
        first=FakePublisher(False)
        self.owner.publisher=first
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.now=1201
        self.assertEqual(self.owner.dispatch_due()["state"],"needs_reconcile")
        self.assertEqual(len(first.calls),1)
        recovery=ReadbackPublisher()
        reopened=ScheduledPublisher(self.drafts,recovery,lambda:self.now)
        result=reopened.reconcile(item["schedule_id"])
        self.assertEqual(result["state"],"verified")
        self.assertEqual(recovery.readbacks,[self.draft["id"]])
        self.assertEqual(recovery.calls,[])
        self.assertEqual(reopened.list()[0]["provider_post_id"],"987")
        self.assertEqual(reopened.dispatch_due()["state"],"idle")
        with self.assertRaisesRegex(ValueError,"schedule_not_reconcilable"):
            reopened.reconcile(item["schedule_id"])

    def test_dispatch_returns_already_reconciled_durable_result(self):
        owner=self.owner
        item=owner.queue(self.draft["id"],1200,self.digest)
        class ConcurrentReadback(FakePublisher):
            def reconcile_published_draft(self,draft_id):
                return {"verified":True,"provider_post_id":"987"}
            def perform(self,action,target,payload):
                self.calls.append((action,target,payload))
                recovered=owner.reconcile(item["schedule_id"])
                if recovered["state"]!="verified":
                    raise AssertionError("readback did not finalize")
                raise OSError("late send response lost")
        remote=ConcurrentReadback()
        owner.publisher=remote
        self.now=1201
        result=owner.dispatch_due()
        self.assertEqual(result["state"],"verified")
        self.assertEqual(result["provider_post_id"],"987")
        self.assertEqual(owner.list()[0]["state"],"verified")
        self.assertEqual(owner.dispatch_due()["state"],"idle")
        self.assertEqual(len(remote.calls),1)

    def test_unknown_schedule_cannot_claim_success_from_unverified_readback(self):
        class Unverified(FakePublisher):
            def reconcile_published_draft(self,draft_id):
                return {"verified":False,"provider_post_id":"987"}
        self.owner.publisher=FakePublisher(False)
        item=self.owner.queue(self.draft["id"],1200,self.digest)
        self.now=1201
        self.owner.dispatch_due()
        reopened=ScheduledPublisher(self.drafts,Unverified(),lambda:self.now)
        self.assertEqual(reopened.reconcile(item["schedule_id"])["state"],"needs_reconcile")
        self.assertEqual(reopened.list()[0]["state"],"needs_reconcile")

    def test_verified_schedule_cannot_be_queued_again_with_same_draft(self):
        self.owner.queue(self.draft["id"],1200,self.digest)
        self.now=1201
        self.assertEqual(self.owner.dispatch_due()["state"],"verified")
        with self.assertRaisesRegex(ValueError,"schedule_draft_locked"):
            self.owner.queue(self.draft["id"],1300,self.digest)
        self.assertEqual(len(self.owner.list()),1)
        reused=self.drafts.reuse(self.draft["id"])
        self.assertEqual(self.owner.queue(reused["id"],1300,self.drafts.preview(reused["id"])["publish_digest"])["state"],"pending")

    def test_verified_without_provider_identity_is_not_a_completed_schedule(self):
        self.owner.publisher.perform=lambda *args: {"verified":True}
        self.owner.queue(self.draft["id"],1200,self.digest)
        self.now=1201
        self.assertEqual(self.owner.dispatch_due()["state"],"needs_reconcile")
        self.assertEqual(self.owner.list()[0]["state"],"needs_reconcile")

    def test_scheduling_needs_exact_draft_digest(self):
        with self.assertRaisesRegex(ValueError,"schedule_draft_changed"):
            self.owner.queue(self.draft["id"],1200,"a"*64)
        with self.assertRaisesRegex(ValueError,"schedule_time_invalid"):
            self.owner.queue(self.draft["id"],1000,self.digest)


if __name__=="__main__":
    unittest.main()
