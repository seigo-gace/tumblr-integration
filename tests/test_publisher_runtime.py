"""Offline Publisher→Bridge→draft→official NPF→readback acceptance.

All official HTTP calls are replaced by explicitly local deterministic fakes.
No real post is created by these tests.
"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tumblrkit.drafts import DraftStore
from tumblrkit.publisher_runtime import PublisherAdapter
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.assistant import Assistant
from tumblrkit.bridge import Bridge


class OfflineBudget:
    def __init__(self):
        self.costs=[]
    def reserve(self,cost):
        self.costs.append(cost)
    def pause_after_limit(self):
        pass


class OfflinePost:
    def __init__(self,blog="owner",post_id="23456789"):
        self.blog=blog
        self.id=post_id
        self.posts=[]
        self.mismatch=False
        self.failed=None
    def post_json(self,path,bearer,body,budget):
        if self.failed:raise ValueError(self.failed)
        self.posts.append((path,bearer,body))
        return {"meta":{"status":201},"response":{"id":self.id}}
    def get(self,path,bearer):
        assert bearer=="sample-token"
        assert "/posts/"+self.id in path
        return {"meta":{"status":200},"response":{
            "id_string":self.id,
            "blog_name":"wrong" if self.mismatch else self.blog,
            "state":"published",
            "date":"2026-11-11",
            "content":[dict(self.posts[0][2]["content"][0])],
        }}


class PublisherRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        os.chmod(self.folder,0o700)
        self.drafts=DraftStore(self.folder/"drafts.sqlite3")
        self.draft=self.drafts.save("本人確認済みの募集文。")
        self.budget=OfflineBudget()
        self.provider=OfflinePost()
        self.publisher=PublisherAdapter("owner",self.drafts,
            lambda:"sample-token",read_transport=self.provider,
            write_transport=self.provider,budget=self.budget)

    def test_confirmed_campaign_result_announcement_uses_real_publisher_and_retention(self):
        from types import SimpleNamespace
        from tumblrkit.core import connect
        from tumblrkit.campaign_runtime import CampaignContest
        from tumblrkit import campaign_retention as retention,campaign_channels as channels
        from tumblrkit.campaign_participant import public_url
        from tumblrkit.campaign_publication import result_announcement_preview,publish_result_announcement
        db=connect(str(self.drafts.path));self.addCleanup(db.close)
        now=1000
        contest=CampaignContest(db,clock=lambda:now)
        contest.create("result-post","賞品",deadline=1100,winners=2,gate_topic_id="100",entry_mode="channels",
            owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},channel_draw_mode="channel_bonus",
            result_mode="self_check",reblog_post_id="123")
        link=public_url(db,"result-post")
        self.assertIsNone(result_announcement_preview(db,"result-post"))
        self.assertTrue(channels.record_tumblr(db,"result-post",{"subject":"t:ResultFixture001","followed":True,"observed_at":1001,
            "reblog_target":"123","reblog_id":"456","reblog_at":1001},1001)["qualified"])
        now=1101
        contest.draw("result-post")
        preview=result_announcement_preview(db,"result-post")
        self.assertIn(link,preview["text"])
        self.assertNotIn("t:ResultFixture001",preview["text"])
        self.assertFalse(retention.tick(db,now))
        with self.assertRaises(ValueError):retention.complete_manually(db,"result-post",now)
        adapter=SimpleNamespace(blog="owner",publisher=self.publisher)
        with self.assertRaises(ValueError):publish_result_announcement(db,self.drafts,adapter,"result-post","0"*64)
        self.assertEqual(self.provider.posts,[])
        with __import__("unittest.mock",fromlist=["patch"]).patch("tumblrkit.campaign_publication.time.time",return_value=1102):
            result=publish_result_announcement(db,self.drafts,adapter,"result-post",preview["digest"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["post_id"],self.provider.id)
        self.assertEqual(len(self.provider.posts),1)
        block=self.provider.posts[0][2]["content"][0]
        fmt=block["formatting"][0]
        self.assertEqual(block["text"][fmt["start"]:fmt["end"]],"🎁 抽選結果を確認する")
        self.assertEqual(fmt["url"],link)
        self.assertTrue(publish_result_announcement(db,self.drafts,adapter,"result-post",preview["digest"])["already_published"])
        self.assertEqual(len(self.provider.posts),1)
        self.assertIsNone(result_announcement_preview(db,"result-post"))
        retention.tick(db,1103)
        self.assertEqual(retention.status(db,"result-post")["expires_at"],1102+retention.DAYS)
        self.assertEqual(channels.terms(db,"result-post")["reblog_post_id"],"123")

    def test_rich_publication_binds_metadata_and_uploads_exact_parts(self):
        from types import SimpleNamespace
        ident="1"*32
        self.drafts.set_meta(self.draft["id"],self.draft["text"],
                             {"attachment_ids":[ident],"tags":["募集"]})
        self.publisher.attachments=SimpleNamespace(get=lambda key:
            {"media_type":"image/png","data":b"image-bytes"} if key==ident else None)
        def post_media(path,bearer,body,files,budget):
            self.assertEqual(files,[("media0","image/png",b"image-bytes")])
            self.assertEqual(body["tags"],"募集")
            self.assertEqual(body["content"][1]["media"][0]["identifier"],"media0")
            return self.provider.post_json(path,bearer,body,budget)
        self.provider.post_media=post_media
        original=self.provider.get
        def get(path,bearer):
            result=original(path,bearer)
            result["response"]["tags"]=["募集"]
            result["response"]["content"].append({"type":"image","media":[{"url":"https://64.media.tumblr.com/image.png"}]})
            return result
        self.provider.get=get
        before=self.drafts.preview(self.draft["id"])["publish_digest"]
        self.drafts.set_meta(self.draft["id"],self.draft["text"],
                             {"attachment_ids":[ident],"tags":["変更"]})
        with self.assertRaisesRegex(ValueError,"tumblr_publish_draft_changed"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{"expected_digest":before})
        self.assertEqual(self.provider.posts,[])
        self.drafts.set_meta(self.draft["id"],self.draft["text"],
                             {"attachment_ids":[ident],"tags":["募集"]})
        out=self.publisher.perform("tumblr.publish_draft",self.draft["id"],{"expected_digest":before})
        self.assertTrue(out["verified"])
        self.assertEqual(len(self.provider.posts),1)
        self.assertTrue(self.publisher.reconcile_published_draft(self.draft["id"])["verified"])
        self.assertEqual(len(self.provider.posts),1)

    def test_saved_draft_audio_video_large_image_upload_and_readback(self):
        from types import SimpleNamespace
        ids=["1"*32,"2"*32,"3"*32]
        items=dict(zip(ids,[("image/png",b"x"*(9*1024*1024)),
                            ("video/mp4",b"video"),("audio/mpeg",b"audio")]))
        self.publisher.attachments=SimpleNamespace(get=lambda key:
            {"media_type":items[key][0],"data":items[key][1]} if key in items else None)
        self.drafts.set_meta(self.draft["id"],self.draft["text"],{"attachment_ids":ids})
        expected=["image","video","audio"]
        def post_media(path,bearer,body,files,budget):
            self.assertEqual([b["type"] for b in body["content"][1:]],expected)
            self.assertEqual(files,[("media"+str(i),*items[key]) for i,key in enumerate(ids)])
            for i,block in enumerate(body["content"][1:]):
                media=block["media"][0] if i==0 else block["media"]
                self.assertEqual(media["identifier"],"media"+str(i))
                if i:
                    self.assertEqual(block["provider"],"tumblr")
            return self.provider.post_json(path,bearer,body,budget)
        self.provider.post_media=post_media
        original=self.provider.get
        def get(path,bearer):
            result=original(path,bearer)
            for kind in expected:
                media={"url":"https://64.media.tumblr.com/"+kind}
                result["response"]["content"].append(
                    {"type":kind,"media":[media] if kind=="image" else media})
            return result
        self.provider.get=get
        digest=self.drafts.preview(self.draft["id"])["publish_digest"]
        outcome=self.publisher.perform("tumblr.publish_draft",self.draft["id"],{"expected_digest":digest})
        self.assertTrue(outcome["verified"])
        self.assertEqual([a[0] for a in outcome["media_signature"]["assets"]],expected)
        self.assertTrue(self.publisher.reconcile_published_draft(self.draft["id"])["verified"])
        self.assertEqual(len(self.provider.posts),1)

    def test_saved_draft_rejects_documents_and_multiple_native_videos_before_io(self):
        from types import SimpleNamespace
        ids=["1"*32,"2"*32]
        self.drafts.set_meta(self.draft["id"],self.draft["text"],{"attachment_ids":ids})
        for mime in ("application/pdf","video/mp4"):
            self.publisher.attachments=SimpleNamespace(get=lambda key:
                {"media_type":mime,"data":b"data"})
            with self.assertRaisesRegex(ValueError,"tumblr_publish_media_(missing|invalid)"):
                self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(self.provider.posts,[])
        self.assertEqual(self.budget.costs,[])

    def test_multipart_transport_has_json_first_and_binary_parts(self):
        from tumblrkit.publisher_runtime import PostTransport
        transport=PostTransport()
        def capture(path,bearer,data,content_type,budget):
            self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
            self.assertLess(data.index(b'name="json"'),data.index(b'name="media0"'))
            self.assertIn(b"\x00\x01video",data)
            return {"meta":{"status":201},"response":{"id":"123"}}
        transport._post=capture
        self.assertEqual(transport.post_media("/v2/blog/owner.tumblr.com/posts","token",
            {"content":[{"type":"video","media":{"identifier":"media0","type":"video/mp4"}}]},
            [("media0","video/mp4",b"\x00\x01video")],self.budget)["meta"]["status"],201)

    def test_multipart_mutation_reuses_encoder_and_put_transport(self):
        from tumblrkit.publisher_runtime import PostTransport
        transport=PostTransport()
        def capture(method,path,bearer,data,content_type,budget):
            self.assertEqual(method,"PUT")
            self.assertTrue(path.endswith("/posts/123"))
            self.assertIn(b'name="json"',data)
            self.assertIn(b'name="media0"',data)
            return {"meta":{"status":200},"response":{"id":"123"}}
        transport._mutate=capture
        result=transport.mutate_media("/v2/blog/owner.tumblr.com/posts/123","token",
            {"content":[]},[("media0","image/png",b"png")],self.budget)
        self.assertEqual(result["meta"]["status"],200)

    def test_rich_missing_media_does_not_send_text_only(self):
        self.drafts.set_meta(self.draft["id"],self.draft["text"],{"media_job_ids":["2"*32]})
        with self.assertRaisesRegex(ValueError,"tumblr_publish_media_not_connected"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(self.provider.posts,[])

    def test_posted_once_after_exact_content_confirmation_then_readback(self):
        reader=TumblrReadAdapter("owner",self.folder/"access",
            transport=self.provider,token_provider=lambda:"sample-token")
        reader.publisher=self.publisher
        chat=Assistant(bridge=Bridge({"tumblr":reader}),providers=[])
        proposal=chat.turn(selected_action="tumblr.publish_draft",
                           selected_target=self.draft["id"])
        self.assertEqual(proposal["state"],"confirmation_required")
        self.assertIn("本人確認済みの募集文。",proposal["text"])
        self.assertEqual(self.provider.posts,[])
        finished=chat.turn(confirm=True,request_id=proposal["request_id"])
        self.assertEqual(finished["state"],"completed")
        self.assertTrue(finished["executed"])
        self.assertEqual(finished["view"]["rows"][0]["status"],"published")
        self.assertEqual(len(self.provider.posts),1)
        path,token,body=self.provider.posts[0]
        self.assertEqual(path,"/v2/blog/owner.tumblr.com/posts")
        self.assertEqual(token,"sample-token")
        self.assertEqual(body,{"state":"published",
            "content":[{"type":"text","text":"本人確認済みの募集文。"}],
            "send_to_twitter":False})
        self.assertEqual(self.budget.costs,[2])
        again=self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertTrue(again["verified"])
        self.assertEqual(len(self.provider.posts),1)
        self.assertEqual(self.budget.costs,[2,1])
        with sqlite3.connect(self.drafts.path) as db:
            self.assertEqual(db.execute(
                "SELECT state FROM tumblr_publish_receipts WHERE draft_id=?",
                (self.draft["id"],)).fetchone()[0],"verified")

    def test_changed_draft_between_preview_and_confirm_cannot_publish(self):
        reader=TumblrReadAdapter("owner",self.folder/"access",
            transport=self.provider,token_provider=lambda:"sample-token")
        reader.publisher=self.publisher
        chat=Assistant(bridge=Bridge({"tumblr":reader}),providers=[])
        before=chat.turn(selected_action="tumblr.publish_draft",
                         selected_target=self.draft["id"])
        self.assertEqual(before["state"],"confirmation_required")
        self.assertIn("本人確認済みの募集文。",before["text"])
        self.drafts.update(self.draft["id"],"全く違う新しい本文",
                           "本人確認済みの募集文。")
        denied=chat.turn(confirm=True,request_id=before["request_id"])
        self.assertEqual(denied["state"],"failed")
        self.assertFalse(denied["executed"])
        self.assertIn("変更",denied["text"])
        self.assertEqual(self.provider.posts,[])
        self.assertEqual(self.budget.costs,[])
        # A fresh preview of the changed text can be confirmed normally.
        next_preview=chat.turn(selected_action="tumblr.publish_draft",
                                selected_target=self.draft["id"])
        self.assertIn("全く違う新しい本文",next_preview["text"])
        approved=chat.turn(confirm=True,request_id=next_preview["request_id"])
        self.assertEqual(approved["state"],"completed")
        self.assertEqual(len(self.provider.posts),1)

    def test_edit_during_confirmation_is_refused_under_draft_db_lock(self):
        import hashlib
        approved=hashlib.sha256(self.draft["text"].encode("utf-8")).hexdigest()
        def adversarial_token_provider():
            # Simulates a real competing editor after preview/read but
            # before PublisherAdapter commits its idempotency reservation.
            self.drafts.update(self.draft["id"],"変更済みで未承諾の本文",
                               self.draft["text"])
            return "sample-token"
        publisher=PublisherAdapter("owner",self.drafts,
            adversarial_token_provider,read_transport=self.provider,
            write_transport=self.provider,budget=self.budget)
        with self.assertRaisesRegex(ValueError,"tumblr_publish_draft_changed"):
            publisher.perform("tumblr.publish_draft",self.draft["id"],
                              {"expected_digest":approved})
        self.assertEqual(self.provider.posts,[])
        with sqlite3.connect(self.drafts.path) as db:
            self.assertIsNone(db.execute(
                "SELECT state FROM tumblr_publish_receipts WHERE draft_id=?",
                (self.draft["id"],)).fetchone())
        # Failed approval has no durable reservation; the current owner may
        # preview the new text explicitly rather than being locked out.
        self.assertEqual(self.drafts.get(self.draft["id"])["text"],
                         "変更済みで未承諾の本文")

    def test_deleted_draft_between_preview_and_confirm_does_not_publish(self):
        reader=TumblrReadAdapter("owner",self.folder/"access",
            transport=self.provider,token_provider=lambda:"sample-token")
        reader.publisher=self.publisher
        chat=Assistant(bridge=Bridge({"tumblr":reader}),providers=[])
        preview=chat.turn(selected_action="tumblr.publish_draft",
                          selected_target=self.draft["id"])
        self.assertTrue(self.drafts.delete(self.draft["id"]))
        denied=chat.turn(confirm=True,request_id=preview["request_id"])
        self.assertEqual(denied["state"],"failed")
        self.assertFalse(denied["executed"])
        self.assertEqual(self.provider.posts,[])

    def test_numeric_receipt_and_nested_blog_identity_are_supported(self):
        class NumericProvider(OfflinePost):
            def post_json(self,path,bearer,body,budget):
                self.posts.append((path,bearer,body))
                return {"meta":{"status":201},"response":{"id":23456789}}
            def get(self,path,bearer):
                return {"meta":{"status":200},"response":{
                    "object_type":"post","type":"blocks",
                    "id":23456789,"blog":{"name":"owner"},"state":"published",
                    "content":[{"type":"text",
                                "text":self.posts[0][2]["content"][0]["text"]}]}}
        provider=NumericProvider()
        publisher=PublisherAdapter("owner",self.drafts,lambda:"sample-token",
            read_transport=provider,write_transport=provider,budget=self.budget)
        result=publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertTrue(result["verified"])
        self.assertEqual(result["provider_post_id"],"23456789")
        self.assertEqual(len(provider.posts),1)

    def test_unknown_result_blocks_duplicate_even_across_instance_restart(self):
        self.provider.failed="tumblr_publish_uncertain"
        with self.assertRaisesRegex(ValueError,"tumblr_publish_uncertain"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.provider.failed=None
        restored=PublisherAdapter("owner",DraftStore(self.drafts.path),
             lambda:"sample-token",read_transport=self.provider,
             write_transport=self.provider,budget=self.budget)
        with self.assertRaisesRegex(ValueError,"tumblr_publish_reconcile_required"):
            restored.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(self.provider.posts,[])

    def test_known_provider_refusal_can_be_explicitly_retried(self):
        self.provider.failed="tumblr_permission_denied"
        with self.assertRaisesRegex(ValueError,"tumblr_permission_denied"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.provider.failed=None
        result=self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertTrue(result["verified"])
        self.assertEqual(len(self.provider.posts),1)

    def test_failed_readback_never_reposts_and_can_reconcile(self):
        self.provider.mismatch=True
        with self.assertRaisesRegex(ValueError,"tumblr_publish_readback_unverified"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(len(self.provider.posts),1)
        self.provider.mismatch=False
        self.assertTrue(self.publisher.perform(
            "tumblr.publish_draft",self.draft["id"],{})["verified"])
        self.assertEqual(len(self.provider.posts),1)

    def test_explicit_schedule_reconcile_reads_only_known_post_id(self):
        self.provider.mismatch=True
        with self.assertRaisesRegex(ValueError,"tumblr_publish_readback_unverified"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.provider.mismatch=False
        before=len(self.provider.posts)
        result=self.publisher.reconcile_published_draft(self.draft["id"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["provider_post_id"],self.provider.id)
        self.assertEqual(len(self.provider.posts),before)
        self.assertEqual(self.budget.costs,[2,1])
        with sqlite3.connect(self.drafts.path) as db:
            self.assertEqual(db.execute(
                "SELECT state FROM tumblr_publish_receipts WHERE draft_id=?",
                (self.draft["id"],)).fetchone()[0],"verified")

    def test_reconcile_reserved_unknown_result_refuses_second_send(self):
        self.provider.failed="tumblr_publish_uncertain"
        with self.assertRaisesRegex(ValueError,"tumblr_publish_uncertain"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.provider.failed=None
        with self.assertRaisesRegex(ValueError,"tumblr_publish_reconcile_required"):
            self.publisher.reconcile_published_draft(self.draft["id"])
        self.assertEqual(self.provider.posts,[])
        self.assertEqual(self.budget.costs,[2])

    def test_malformed_post_envelope_never_retries_a_possible_publication(self):
        class BadEnvelope(OfflinePost):
            def post_json(self,path,bearer,body,budget):
                self.posts.append((path,bearer,body))
                return {"meta":None,"response":{"id":"23456789"}}
        provider=BadEnvelope()
        publisher=PublisherAdapter("owner",self.drafts,lambda:"sample-token",
            read_transport=provider,write_transport=provider,budget=self.budget)
        with self.assertRaisesRegex(ValueError,"tumblr_publish_uncertain"):
            publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(len(provider.posts),1)
        with self.assertRaisesRegex(ValueError,"tumblr_publish_reconcile_required"):
            publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(len(provider.posts),1)
        with sqlite3.connect(self.drafts.path) as db:
            state=db.execute("SELECT state FROM tumblr_publish_receipts").fetchone()[0]
        self.assertEqual(state,"reserved")

    def test_malformed_readback_preserves_sent_receipt_and_no_repost(self):
        original=self.provider.get
        self.provider.get=lambda path,bearer: {"meta":None,"response":{}}
        with self.assertRaisesRegex(ValueError,"tumblr_publish_readback_unverified"):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],{})
        self.assertEqual(len(self.provider.posts),1)
        with sqlite3.connect(self.drafts.path) as db:
            state=db.execute("SELECT state FROM tumblr_publish_receipts").fetchone()[0]
        self.assertEqual(state,"sent")
        self.provider.get=original
        self.assertTrue(self.publisher.perform(
            "tumblr.publish_draft",self.draft["id"],{})["verified"])
        self.assertEqual(len(self.provider.posts),1)

    def test_mutation_malformed_success_envelope_is_uncertain(self):
        from unittest.mock import patch
        from tumblrkit.publisher_runtime import PostTransport
        class Response:
            status=200
            def __enter__(self): return self
            def __exit__(self,*args): return False
            def read(self,max_size): return b'{"meta":null,"response":{}}'
        class Opener:
            def open(self,request,timeout): return Response()
        with patch("tumblrkit.publisher_runtime.build_opener",return_value=Opener()):
            with self.assertRaisesRegex(ValueError,"tumblr_mutation_uncertain"):
                PostTransport().mutate_json("POST",
                    "/v2/blog/owner.tumblr.com/post/delete",
                    "sample-token",{"id":"23456789"},self.budget)

    def test_no_unverified_target_payload_or_budget_leaves_no_post(self):
        with self.assertRaises(ValueError):
            self.publisher.perform("tumblr.publish_draft","invalid",{})
        with self.assertRaises(ValueError):
            self.publisher.perform("tumblr.publish_draft",self.draft["id"],
                                    {"state":"published"})
        with self.assertRaisesRegex(ValueError,"tumblr_shared_api_budget_required"):
            PublisherAdapter("owner",self.drafts,lambda:"sample-token")
        self.assertEqual(self.provider.posts,[])


if __name__=="__main__":
    unittest.main()
