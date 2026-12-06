"""Full offline Engagement path: observed target -> owner preview -> consented
single official call -> provider readback -> durable at-most-once receipt.

No real social-media action or external network request occurs in these tests.
"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge
from tumblrkit.discovery_store import DiscoveryStore
from tumblrkit.engagement_runtime import EngagementAdapter


class Budget:
    def __init__(self):
        self.calls=[]
    def reserve(self,count=2):
        self.calls.append(count)
    def pause_after_limit(self):
        pass


class Reader:
    def __init__(self):
        self.calls=[]
        self.liked=False
        self.followed=False
        self.reblog_parent="123"
        self.fail_readback=False
        self.deleted=False

    def get(self,path,bearer):
        assert bearer=="valid-owner-token"
        self.calls.append(path)
        if "/user/following?" in path:
            return {"meta":{"status":200},"response":{
                "total_blogs":1 if self.followed else 0,
                "blogs":[{"name":"source"}] if self.followed else []}}
        if "/info" in path:
            return {"meta":{"status":200},"response":{"blog":{
                "name":"source","followed":self.followed}}}
        if "/source.tumblr.com/posts/123?" in path:
            post={"blog_name":"source","id_string":"123",
                  "reblog_key":"verified-key","liked":self.liked,
                  "state":"published"}
            if self.fail_readback and self.liked:
                post["id_string"]="999"
            return {"meta":{"status":200},"response":post}
        if self.deleted and "/owner.tumblr.com/posts/456?" in path:
            raise ValueError("tumblr_post_unavailable")
        if "/owner.tumblr.com/posts/456?" in path:
            post={"blog_name":"owner","id_string":"456","parent_post_id":
                  self.reblog_parent,"state":"published"}
            return {"meta":{"status":200},"response":post}
        raise AssertionError("Unexpected external request")


class Writer:
    def __init__(self,reader):
        self.reader=reader
        self.calls=[]
        self.failure=None

    def post(self,path,bearer,params,budget):
        assert bearer=="valid-owner-token"
        self.calls.append((path,params))
        if self.failure:
            raise ValueError(self.failure)
        if path=="/v2/user/like":
            self.reader.liked=True
            return 200,{"meta":{"status":200},"response":{}}
        if path=="/v2/user/follow":
            self.reader.followed=True
            return 200,{"meta":{"status":200},"response":{}}
        if path=="/v2/blog/owner.tumblr.com/post/reblog":
            return 201,{"meta":{"status":201},"response":{"id":"456"}}
        if path=="/v2/user/unlike":
            self.reader.liked=False
            return 200,{"meta":{"status":200},"response":{}}
        if path=="/v2/user/unfollow":
            self.reader.followed=False
            return 200,{"meta":{"status":200},"response":{}}
        if path=="/v2/blog/owner.tumblr.com/post/delete":
            self.reader.deleted=True
            return 200,{"meta":{"status":200},"response":{}}
        raise AssertionError("Unsafe path")


class EngagementTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        os.chmod(root,0o700)
        self.store=DiscoveryStore(root/"discovery.sqlite3")
        self.store.save_page("tag:topic",
            [{"name":"source","url":"https://source.tumblr.com"}],
            [{"candidate_id":"source:123","blog":"source","post_id":"123",
              "url":"https://source.tumblr.com/post/123",
              "title":"actual observed post","type":"text",
              "date":"","thumbnail_url":"","text_excerpt":"",
              "tags":[],"note_count":0,"media_refs":[]}],
            1,complete=True)
        self.reader=Reader()
        self.writer=Writer(self.reader)
        self.budget=Budget()
        self.adapter=EngagementAdapter("owner",self.store,
            lambda:"valid-owner-token",self.reader,self.budget,self.writer)

    def bot(self):
        return Assistant(bridge=Bridge({"engagement":self.adapter}),providers=[])

    def test_owner_receipt_history_is_read_only_bounded_and_status_aware(self):
        self.assertEqual(self.adapter.history()["items"],[])
        with sqlite3.connect(self.store.path) as db:
            from tumblrkit.engagement_runtime import RECEIPTS
            db.executescript(RECEIPTS)
            db.executemany(
                "INSERT INTO engagement_receipts(action,target,state,provider_post_id,updated_at)"
                " VALUES(?,?,?,?,?)",[
                    ("engagement.like","source:123","verified","123",100),
                    ("engagement.follow","source","sent","secret",200),
                    ("engagement.reblog","source:123","reserved","",300),
                ])
        history=self.adapter.history(offset=0,limit=2)
        self.assertTrue(history["verified"])
        self.assertEqual(history["total"],3)
        self.assertEqual([x["state"] for x in history["items"]],["reserved","sent"])
        self.assertEqual(history["items"][1]["provider_post_id"],"")
        last=self.adapter.history(offset=2,limit=2)
        self.assertEqual(last["items"][0]["state"],"verified")
        self.assertEqual(last["items"][0]["provider_post_id"],"123")
        for offset,limit in ((-1,50),(0,101),(0,0),(True,50)):
            with self.assertRaises(ValueError):
                self.adapter.history(offset,limit)
        self.assertEqual(self.writer.calls,[])
        self.assertEqual(self.reader.calls,[])

    def test_conversation_history_shows_real_receipts_and_unknown_undo_without_provider(self):
        from tumblrkit.conversation_ops import perform
        from tumblrkit.engagement_runtime import RECEIPTS, UNDOS
        with sqlite3.connect(self.store.path) as db:
            db.executescript(RECEIPTS)
            db.executescript(UNDOS)
            db.executemany("INSERT INTO engagement_receipts(action,target,state,provider_post_id,updated_at) VALUES(?,?,?,?,?)", [
                ("engagement.follow","source","verified","",1000),
                ("engagement.like","source:123","verified","123",999),
                ("engagement.reblog","source:123","sent","",998),
            ] + [("engagement.like","source:"+str(i),"reserved","",i) for i in range(1,100)])
            db.execute("INSERT INTO engagement_undos(action,target,state,updated_at) VALUES(?,?,?,?)",("engagement.follow","source","sent",1001))
            db.execute("INSERT INTO engagement_undos(action,target,state,updated_at) VALUES(?,?,?,?)",("engagement.like","source:123","verified",1001))
        result=perform("engagement.06",{},{"engagement":self.adapter})
        view=result["view"]
        self.assertEqual(result["total"],102)
        self.assertEqual(view["total"],102)
        self.assertEqual(len(view["rows"]),100)
        self.assertTrue(view["truncated"])
        self.assertIn("取消未確認",view["rows"][0]["status"])
        self.assertIn("取消確認済み",view["rows"][1]["status"])
        self.assertIn("送信済み・未確認",view["rows"][2]["status"])
        self.assertEqual(view["rows"][0]["name"],"source")
        self.assertEqual(self.writer.calls,[])
        self.assertEqual(self.reader.calls,[])

    def test_like_requires_confirmation_real_candidate_and_readback(self):
        chat=self.bot()
        preview=chat.turn(selected_action="engagement.like",
                          selected_target="source:123")
        self.assertEqual(preview["state"],"confirmation_required")
        self.assertIn("actual observed post",preview["text"])
        self.assertEqual(self.writer.calls,[])
        done=chat.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(done["state"],"completed")
        self.assertTrue(done["executed"])
        self.assertEqual(done["view"]["title"],"いいね確認結果")
        self.assertEqual(len(self.writer.calls),1)
        self.assertEqual(self.writer.calls[0][0],"/v2/user/like")
        self.assertEqual(self.writer.calls[0][1],
                         {"id":"123","reblog_key":"verified-key"})
        self.assertEqual(self.budget.calls,[3])
        self.assertEqual(len(self.reader.calls),2)
        # Repeated request after process restart never sends another Like.
        restarted=EngagementAdapter("owner",self.store,
            lambda:"valid-owner-token",self.reader,self.budget,self.writer)
        replay=restarted.perform("engagement.like","source:123",{})
        self.assertTrue(replay["verified"])
        self.assertTrue(replay["reused_existing_receipt"])
        self.assertEqual(len(self.writer.calls),1)

    def test_explicit_single_follow_does_not_require_prior_discovery_or_second_confirmation(self):
        chat=self.bot()
        # No observed row is needed if the owner names the exact blog;
        # the real adapter performs the official identity read first.
        with sqlite3.connect(self.store.path) as db:
            db.execute("DELETE FROM discovery_blogs WHERE name='source'")
        result=chat.turn("https://source.tumblr.com をフォロして",session_id="owner")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(self.writer.calls,[("/v2/user/follow",{"url":"https://source.tumblr.com"})])
        self.assertEqual(len(self.reader.calls),2)
        self.assertEqual(self.budget.calls,[3])
        self.assertEqual(chat.turn("フォロして",session_id="owner")["state"],"input_required")
        self.assertEqual(len(self.writer.calls),1)

    def test_follow_selected_blog_with_explicit_authorization(self):
        chat=self.bot()
        preview=chat.turn(selected_action="engagement.follow",
                          selected_target="source")
        self.assertEqual(preview["state"],"confirmation_required")
        result=chat.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(result["state"],"completed")
        self.assertEqual(self.writer.calls[0],
                         ("/v2/user/follow",
                          {"url":"https://source.tumblr.com"}))
        self.assertEqual(self.budget.calls,[3])
        self.assertEqual(len(self.reader.calls),2)

    def test_reblog_writes_only_to_preselected_owner_blog_and_verifies_parent(self):
        chat=self.bot()
        preview=chat.turn(selected_action="engagement.reblog",
                          selected_target="source:123")
        self.assertEqual(preview["state"],"confirmation_required")
        result=chat.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(result["state"],"completed")
        self.assertEqual(self.writer.calls[0][0],
                         "/v2/blog/owner.tumblr.com/post/reblog")
        self.assertEqual(self.writer.calls[0][1],
                         {"id":"123","reblog_key":"verified-key"})
        self.assertEqual(result["view"]["rows"][0]["url"],
                         "https://owner.tumblr.com/post/456")
        self.assertEqual(self.budget.calls,[3])
        self.assertEqual(len(self.reader.calls),2)

    def test_unknown_post_reply_is_not_retried_after_restart(self):
        self.writer.failure="engagement_post_uncertain"
        chat=self.bot()
        preview=chat.turn(selected_action="engagement.like",
                          selected_target="source:123")
        outcome=chat.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(outcome["state"],"failed")
        self.assertIn("自動再送しません",outcome["text"])
        self.writer.failure=None
        with self.assertRaisesRegex(ValueError,"engagement_reconcile_required"):
            EngagementAdapter("owner",self.store,lambda:"valid-owner-token",
                self.reader,self.budget,self.writer).perform(
                    "engagement.like","source:123",{})
        self.assertEqual(len(self.writer.calls),1)

    def test_uncertain_readback_keeps_sent_and_rechecks_without_reposting(self):
        self.reader.fail_readback=True
        with self.assertRaisesRegex(ValueError,"engagement_readback_unverified"):
            self.adapter.perform("engagement.like","source:123",{})
        self.assertEqual(len(self.writer.calls),1)
        with sqlite3.connect(self.store.path) as db:
            row=db.execute("SELECT state FROM engagement_receipts").fetchone()
        self.assertEqual(row[0],"sent")
        self.reader.fail_readback=False
        result=self.adapter.perform("engagement.like","source:123",{})
        self.assertTrue(result["verified"])
        self.assertEqual(self.budget.calls,[3,1])
        self.assertEqual(len(self.writer.calls),1)

    def test_malformed_readback_after_post_stays_sent_without_reposting(self):
        original=self.reader.get
        def malformed_after_write(path,bearer):
            if self.reader.liked:
                return {"meta":None,"response":{}}
            return original(path,bearer)
        self.reader.get=malformed_after_write
        with self.assertRaisesRegex(ValueError,"engagement_readback_unverified"):
            self.adapter.perform("engagement.like","source:123",{})
        self.assertEqual(len(self.writer.calls),1)
        with sqlite3.connect(self.store.path) as db:
            state=db.execute("SELECT state FROM engagement_receipts").fetchone()[0]
        self.assertEqual(state,"sent")
        self.reader.get=original
        result=self.adapter.perform("engagement.like","source:123",{})
        self.assertTrue(result["verified"])
        self.assertEqual(len(self.writer.calls),1)
        self.assertEqual(self.budget.calls,[3,1])

    def test_excluded_unknown_or_self_target_does_not_touch_provider(self):
        for action,target in (("engagement.like","other:123"),
                              ("engagement.reblog","source:999"),
                              ("engagement.follow","owner"),
                              ("engagement.follow","notobserved"),
                              ("engagement.follow","https://evil.example")):
            with self.subTest(action=action,target=target):
                result=self.bot().turn(selected_action=action,selected_target=target)
                self.assertEqual(result["state"],"failed")
        self.store.exclude_blog("source")
        result=self.bot().turn(selected_action="engagement.like",
                               selected_target="source:123")
        self.assertEqual(result["state"],"failed")
        self.assertEqual(self.writer.calls,[])
        self.assertEqual(self.reader.calls,[])
        self.assertEqual(self.budget.calls,[])

    def test_write_permission_missing_prevents_all_post_calls(self):
        def no_write():
            raise ValueError("tumblr_write_consent_required")
        adapter=EngagementAdapter("owner",self.store,no_write,
                                 self.reader,self.budget,self.writer)
        chat=Assistant(bridge=Bridge({"engagement":adapter}),providers=[])
        proposal=chat.turn(selected_action="engagement.follow",
                           selected_target="source")
        result=chat.turn(confirm=True,request_id=proposal["request_id"])
        self.assertEqual(result["state"],"failed")
        self.assertIn("投稿権限",result["text"])
        self.assertEqual(self.writer.calls,[])
        self.assertEqual(self.reader.calls,[])

    def test_official_post_malformed_envelope_is_uncertain_not_retryable(self):
        from unittest.mock import patch
        from tumblrkit.engagement_runtime import EngagementTransport
        class FakeResponse:
            status=200
            def __init__(self, data):
                self.data=data
            def __enter__(self):
                return self
            def __exit__(self,*args):
                return False
            def read(self, limit):
                return self.data
        class FakeOpener:
            def __init__(self, data):
                self.data=data
            def open(self, request, timeout):
                return FakeResponse(self.data)
        for raw in (b'{"meta":null}', b'{"meta":[]}',
                    b'{"meta":{"status":201}}', b'[]'):
            with self.subTest(response=raw):
                with patch("tumblrkit.engagement_runtime.build_opener",
                           return_value=FakeOpener(raw)):
                    with self.assertRaisesRegex(ValueError,"engagement_post_uncertain"):
                        EngagementTransport().post("/v2/user/like",
                            "valid-owner-token",{"id":"123","reblog_key":"verified-key"},
                            self.budget)

    def test_verified_like_reblog_and_follow_can_be_undone_once(self):
        chat=self.bot()
        for action,target,undo_path in (
                ("engagement.like","source:123","/v2/user/unlike"),
                ("engagement.reblog","source:123","/v2/blog/owner.tumblr.com/post/delete"),
                ("engagement.follow","source","/v2/user/unfollow")):
            proposal=chat.turn(selected_action=action,selected_target=target)
            done=chat.turn(confirm=True,request_id=proposal["request_id"])
            self.assertEqual(done["state"],"completed")
            before=len(self.writer.calls)
            undone=self.adapter.undo(action,target)
            self.assertEqual(undone["state"],"undone")
            self.assertTrue(undone["provider_call"])
            self.assertEqual(self.writer.calls[before][0],undo_path)
            again=self.adapter.undo(action,target)
            self.assertTrue(again["reused_existing_receipt"])
            self.assertEqual(len(self.writer.calls),before+1)
        self.assertTrue(self.adapter.history()["items"])

    def test_no_unlisted_action_or_batch_payload(self):
        with self.assertRaises(ValueError):
            self.adapter.perform("engagement.bulk_like","source:123",{})
        with self.assertRaises(ValueError):
            self.adapter.perform("engagement.like","source:123",
                                 {"targets":["source:123","source:124"]})
        self.assertEqual(self.writer.calls,[])


    def test_direct_undo_without_forward_receipt_and_noop(self):
        self.reader.followed=self.reader.liked=True
        for action,target in (("engagement.follow","source"),("engagement.like","source:123")):
            self.assertTrue(self.adapter.undo_explicit(action,target)["provider_call"])
            self.assertFalse(self.adapter.undo_explicit(action,target)["provider_call"])
        self.assertEqual(len(self.writer.calls),2)
        self.assertEqual(self.adapter.history()["total"],2)
        self.assertTrue(all(x["state"]=="undo_only" and x["undone"] for x in self.adapter.history()["items"]))

    def test_direct_uncertain_blocks_forward_and_retry_then_readback_recovers(self):
        self.reader.followed=True
        self.writer.failure="engagement_post_uncertain"
        with self.assertRaisesRegex(ValueError,"engagement_post_uncertain"):
            self.adapter.undo_explicit("engagement.follow","source")
        self.writer.failure=None
        with self.assertRaisesRegex(ValueError,"engagement_reconcile_required"):
            self.adapter.undo_explicit("engagement.follow","source")
        with self.assertRaisesRegex(ValueError,"engagement_reconcile_required"):
            self.adapter.perform("engagement.follow","source",{})
        self.assertEqual(len(self.writer.calls),1)
        self.reader.followed=False
        self.assertFalse(self.adapter.undo_explicit("engagement.follow","source")["provider_call"])
        self.assertEqual(len(self.writer.calls),1)
        self.adapter.perform("engagement.follow","source",{})
        self.assertEqual(self.budget.calls[-1],3)
        self.assertEqual(len(self.writer.calls),2)

    def test_direct_removal_natural_request(self):
        from tumblrkit.official_controls import perform
        self.reader.followed=True
        bot=Assistant(providers=[],catalog_perform=lambda a,f:perform(None,a,f,None,self.adapter))
        proposal=bot.turn("sourceをフォロー解除して",session_id="fixture")
        self.assertEqual(proposal["state"],"confirmation_required",proposal)
        self.assertEqual(self.writer.calls,[])
        result=bot.turn(confirm=True,request_id=proposal["request_id"],session_id="fixture")
        self.assertEqual(result["state"],"completed",result)
        self.assertEqual(self.writer.calls[0][0],"/v2/user/unfollow")

    def test_explicit_url_engagement_without_discovery(self):
        with sqlite3.connect(self.store.path) as db:
            db.execute("DELETE FROM discovery_posts")
        bot=self.bot()
        for instruction,action,path in (
            ("https://source.tumblr.com/post/123 をいいねして","engagement.like","/v2/user/like"),
            ("source:123をリブログして","engagement.reblog","/v2/blog/owner.tumblr.com/post/reblog")):
            before=len(self.writer.calls)
            proposal=bot.turn(instruction,session_id="owner")
            self.assertEqual(proposal["state"],"confirmation_required",proposal)
            self.assertEqual(proposal["action"],action)
            self.assertEqual(len(self.writer.calls),before)
            result=bot.turn(confirm=True,request_id=proposal["request_id"],session_id="owner")
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(self.writer.calls[-1][0],path)
            self.assertEqual(len(self.writer.calls),before+1)
            self.assertFalse(bot.turn(confirm=True,request_id=proposal["request_id"],session_id="owner")["executed"])
        self.assertEqual(self.adapter.undo("engagement.like","source:123")["state"],"undone")

    def test_explicit_url_requires_exact_public_post_and_respects_exclusion(self):
        with sqlite3.connect(self.store.path) as db:
            db.execute("DELETE FROM discovery_posts")
        original=self.reader.get
        def private(path,bearer):
            data=original(path,bearer)
            data["response"]["state"]="private"
            return data
        self.reader.get=private
        with self.assertRaisesRegex(ValueError,"engagement_target_missing"):
            self.adapter.perform("engagement.like","source:123",{"explicit_target":True})
        self.assertEqual(self.writer.calls,[])
        self.reader.get=original
        self.store.exclude_blog("source")
        before=len(self.reader.calls)
        with self.assertRaisesRegex(ValueError,"engagement_target_missing"):
            self.adapter.perform("engagement.like","source:123",{"explicit_target":True})
        self.assertEqual(len(self.reader.calls),before)
        self.assertEqual(self.writer.calls,[])

if __name__=="__main__":
    unittest.main()
