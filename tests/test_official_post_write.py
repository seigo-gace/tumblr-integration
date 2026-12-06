import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from tumblrkit.official_post_write import ACTIONS,prepare
from tumblrkit.official_controls import perform
from tumblrkit.drafts import DraftStore
from tumblrkit.tumblr_read import TumblrReadAdapter

def cases():
    for fmt in ("npf","legacy"):
        spec={"content":[{"type":"text","text":"hello"}],"state":"draft"} if fmt=="npf" else {"type":"text","body":"hello","state":"draft"}
        yield "tumblr_api.post_"+fmt+"_create",{"post_spec":json.dumps(spec)}
        yield "tumblr_api.post_"+fmt+"_edit",{"target":"123","post_spec":json.dumps(spec)}
        yield "tumblr_api.post_"+fmt+"_reblog",{"target":"source:234","post_spec":json.dumps({"state":"private"})}
    yield "tumblr_api.post_delete",{"target":"123"}

class PostFixture:
    def __init__(self):
        self.calls=[];self.budget=self;self.posts={};self.seq=500;self.fail=False;self.deleted=set()
    def adapter(self):
        a=TumblrReadAdapter("owner","unused",transport=self,token_provider=lambda:"fixture")
        a.publisher=SimpleNamespace(token_provider=lambda:"fixture")
        a.management_writer=self
        return a
    def reserve(self,count):self.calls.append(("reserve",count))
    def get(self,path,bearer):
        self.calls.append(("GET",path))
        if path=="/v2/user/info":data={"user":{"blogs":[{"name":"owner"}]}}
        else:
            blog=path.split("/")[3].split(".")[0]
            ident=path.split("/")[5].split("?")[0]
            if ident in self.deleted:raise ValueError("tumblr_post_unavailable")
            if self.fail and ident in self.posts:raise ValueError("fixture_read_failed")
            data={"id":ident,"blog_name":blog,"state":"published","type":"text","content":[{"type":"text","text":"original"}],"reblog_key":"key123","tumblelog_uuid":"t:abc","body":"original",**self.posts.get(ident,{})}
        return {"meta":{"status":200},"response":data}
    def send_legacy(self,path,method,body,files,status,bearer,budget):
        self.uploads=list(files)
        result=self.send(path,method,body,status,bearer,budget)
        ident=result["response"]["id"]
        if files:
            if body["type"]=="photo":self.posts[ident]["photos"]=[{"original_size":{"url":"https://64.media.tumblr.com/x.png"}} for _ in files]
            elif body["type"]=="audio":self.posts[ident]["audio_url"]="https://a.tumblr.com/x.mp3"
            else:self.posts[ident]["video_url"]="https://v.tumblr.com/x.mp4"
        return result
    def send_npf_media(self,path,method,body,files,status,bearer,budget):
        import copy
        self.uploads=list(files)
        result=self.send(path,method,copy.deepcopy(body),status,bearer,budget)
        ident=result["response"]["id"]
        for block in self.posts[ident]["content"]:
            media=block.get("media")
            for obj in (media if isinstance(media,list) else [media]):
                if isinstance(obj,dict) and "identifier" in obj:
                    obj.pop("identifier")
                    obj["url"]="https://64.media.tumblr.com/fixture"
        return result
    def send(self,path,method,body,status,bearer,budget):
        self.calls.append(("write",path,method,body))
        if path.endswith("/post/delete"):
            self.deleted.add(body["id"]);return {"meta":{"status":200},"response":{}}
        if method=="PUT":ident=path.rsplit("/",1)[-1]
        elif path.endswith("/post/edit"):ident=body["id"]
        else:self.seq+=1;ident=str(self.seq)
        data=dict(body)
        # Tumblr request tags are comma-separated; readback returns an array.
        if isinstance(data.get("tags"),str):data["tags"]=data["tags"].split(",") if data["tags"] else []
        if "parent_post_id" in data:data["parent_post_id"]=str(data["parent_post_id"])
        if path.endswith("/post/reblog"):data["parent_post_id"]=str(data["id"])
        data.pop("id",None);self.posts[ident]=data
        return {"meta":{"status":status[0]},"response":{"id":ident}}

class OfficialPostWriteTests(unittest.TestCase):
    def test_native_video_limit_keeps_third_party_video_available(self):
        native={"type":"video","provider":"tumblr","media":{"url":"https://example.org/native.mp4"}}
        external={"type":"video","provider":"youtube","url":"https://www.youtube.com/watch?v=abc"}
        action="tumblr_api.post_npf_create"
        prepare(action,{"post_spec":json.dumps({"content":[native,external,external],"state":"draft"})})
        with self.assertRaisesRegex(ValueError,"official_post_spec_invalid"):
            prepare(action,{"post_spec":json.dumps({"content":[native,native],"state":"draft"})})

    def test_schedule_readback_accepts_iso_field_and_rejects_conflicts(self):
        from tumblrkit.official_post_write import verify
        from datetime import datetime,timezone
        f=PostFixture()
        stamp="2099-01-01T00:00:00+00:00"
        body={"content":[{"type":"text","text":"scheduled"}],"state":"queue","publish_on":stamp}
        action="tumblr_api.post_npf_create"
        fields,_=prepare(action,{"post_spec":json.dumps(body)})
        f.posts["123"]={**body,"state":"queued"}
        result=verify(f.adapter(),"owner",action,fields,"123","fixture")
        self.assertNotEqual(result.get("effect_verification"),"acknowledged")
        f.posts["123"]["scheduled_publish_time"]=int(datetime.fromisoformat(stamp).timestamp())+60
        with self.assertRaisesRegex(ValueError,"official_post_spec_invalid"):
            verify(f.adapter(),"owner",action,fields,"123","fixture")
        del f.posts["123"]["scheduled_publish_time"]
        del f.posts["123"]["publish_on"]
        self.assertEqual(verify(f.adapter(),"owner",action,fields,"123","fixture").get("effect_verification"),"acknowledged")

    def test_all_routes_and_readback(self):
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            for action,payload in cases():
                before=len(f.calls)
                r=perform(f.adapter(),action,payload,drafts)
                self.assertTrue(r["verified"],r)
                self.assertEqual(len([x for x in f.calls[before:] if x[0]=="write"]),1)
                self.assertEqual(f.calls[before][0],"reserve")
            writes=[x for x in f.calls if x[0]=="write"]
            self.assertEqual(writes[0][1:3],("/v2/blog/owner.tumblr.com/posts","POST"))
            self.assertEqual(writes[1][1:3],("/v2/blog/owner.tumblr.com/posts/123","PUT"))
            self.assertEqual(writes[2][3]["parent_tumblelog_uuid"],"t:abc")
            self.assertEqual(writes[2][3]["parent_post_id"],234)
            self.assertEqual(writes[3][1],"/v2/blog/owner.tumblr.com/post")
            self.assertEqual(writes[4][1],"/v2/blog/owner.tumblr.com/post/edit")
            self.assertEqual(writes[5][1],"/v2/blog/owner.tumblr.com/post/reblog")
            self.assertEqual(writes[6][1],"/v2/blog/owner.tumblr.com/post/delete")
    def test_known_created_id_reconciles_without_second_post(self):
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            action,payload=next(cases())
            f.fail=True
            with self.assertRaisesRegex(ValueError,"management_readback_unavailable"):
                perform(f.adapter(),action,payload,drafts)
            f.fail=False
            r=perform(f.adapter(),action,payload,DraftStore(drafts.path))
            self.assertTrue(r["verified"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
    def test_no_raw_keys_or_unapproved_owner_override(self):
        for payload in ({"post_spec":'{"content":[]}'},{"post_spec":'{"content":[{"type":"text","text":"x"}],"blog":"other"}'},
                        {"post_spec":'{"content":[{"type":"text","text":"x"}],"reblog_key":"fake"}'}):
            with self.assertRaises(ValueError):prepare("tumblr_api.post_npf_create",payload)
    def test_all_seven_legacy_types(self):
        for spec in ({"type":"text","body":"a"},{"type":"photo","source":"https://example.org/p.jpg"},
                     {"type":"quote","quote":"a"},{"type":"link","url":"https://example.org"},
                     {"type":"chat","conversation":"A: hi"},{"type":"audio","external_url":"https://example.org/a.mp3"},
                     {"type":"video","embed":"https://example.org/v"}):
            fields,_=prepare("tumblr_api.post_legacy_create",{"post_spec":json.dumps(spec)})
            self.assertEqual(json.loads(fields["post_spec"])["type"],spec["type"])

    def test_edit_needs_explicit_state_and_queue_time(self):
        for body in ({"content":[{"type":"text","text":"a"}]},
                     {"content":[{"type":"text","text":"a"}],"state":"queue"}):
            with self.assertRaises(ValueError):
                prepare("tumblr_api.post_npf_edit",{"target":"123","post_spec":json.dumps(body)})


    def test_npf_mentions_attribution_and_embeds(self):
        body={"state":"draft","content":[
            {"type":"text","text":"🌳 @a","formatting":[{"start":2,"end":4,"type":"mention","blog":{"uuid":"t:abc"}}]},
            {"type":"image","media":[{"url":"https://example.org/a.jpg","type":"image/jpeg"}],"attribution":{"type":"post","url":"https://source.tumblr.com/post/123","post":{"id":123},"blog":{"uuid":"t:abc"}}},
            {"type":"video","provider":"youtube","url":"https://www.youtube.com/watch?v=abc","embed_iframe":{"url":"https://www.youtube.com/embed/abc","width":640,"height":360},"embed_html":"<iframe src='https://www.youtube.com/embed/abc'></iframe>"}]}
        fields,_=prepare("tumblr_api.post_npf_create",{"post_spec":json.dumps(body,ensure_ascii=False)})
        self.assertEqual(json.loads(fields["post_spec"])["content"],body["content"])
        bad=dict(body)
        bad["content"]=[{"type":"text","text":"hi","formatting":[{"type":"mention","start":0,"end":2,"blog":{"uuid":"fake"}}]}]
        with self.assertRaises(ValueError):prepare("tumblr_api.post_npf_create",{"post_spec":json.dumps(bad)})

    def test_returned_identity_can_edit_and_delete_only_configured_owner(self):
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            action,payload=next(cases())
            made=perform(f.adapter(),action,payload,drafts)
            target=made["target"]
            self.assertTrue(target.startswith("owner:"))
            edited=perform(f.adapter(),"tumblr_api.post_npf_edit",{"target":target,"post_spec":json.dumps({"state":"draft","content":[{"type":"text","text":"updated"}]})},drafts)
            self.assertEqual(edited["target"],target)
            before=list(f.calls)
            with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
                perform(f.adapter(),"tumblr_api.post_delete",{"target":"other:123"},drafts)
            self.assertEqual(f.calls,before)
            self.assertTrue(perform(f.adapter(),"tumblr_api.post_delete",{"target":target},drafts)["verified"])


    def test_local_media_uses_fixed_multipart_fields_no_raw_ids(self):
        from tumblrkit.attachments import AttachmentStore
        from unittest.mock import patch
        from tumblrkit.official_controls import FilterWriter
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            store=AttachmentStore(root)
            image=store.save("a.png",b"\x89PNG\r\n\x1a\nfixture")
            audio=store.save("a.mp3",b"ID3\x04\x00\x00fixture")
            video=store.save("a.mp4",b"\x00\x00\x00\x18ftypmp42fixture")
            a=f.adapter()
            a.publisher.attachments=store
            a.publisher.media=None
            spec={"state":"draft","content":[
                {"type":"image","media":[{"attachment_id":image["id"]}],"alt_text":"caption"},
                {"type":"audio","media":{"attachment_id":audio["id"]}},
                {"type":"video","media":{"attachment_id":video["id"]}}]}
            result=perform(a,"tumblr_api.post_npf_create",{"post_spec":json.dumps(spec)},drafts)
            self.assertEqual(result["effect_verification"],"acknowledged")
            self.assertEqual([x[1] for x in f.uploads],["image/png","audio/mpeg","video/mp4"])
            write=[x for x in f.calls if x[0]=="write"][-1]
            self.assertNotIn("attachment_id",str(write))
            self.assertEqual(write[3]["content"][1]["provider"],"tumblr")
            for kind,record in (("photo",image),("audio",audio),("video",video)):
                spec={"type":kind,"state":"draft","upload_refs":[{"attachment_id":record["id"]}]}
                result=perform(a,"tumblr_api.post_legacy_create",{"post_spec":json.dumps(spec)},drafts)
                self.assertEqual(result["effect_verification"],"acknowledged")
                write=[x for x in f.calls if x[0]=="write"][-1]
                self.assertNotIn("upload_refs",str(write))
                self.assertEqual(len(f.uploads),1)
            writer=FilterWriter()
            with patch.object(writer,"send") as send:
                writer.send_legacy("/v2/blog/owner.tumblr.com/post","POST",{"type":"photo","state":"draft"},[("media0","image/png",b"one"),("media1","image/png",b"two")],(201,),"fixture",None)
                args=send.call_args.args
                self.assertIn(b'name="data[0]"',args[2])
                self.assertIn(b'name="data[1]"',args[2])
                self.assertIn(b"one",args[2])
                self.assertTrue(args[-1].startswith("multipart/form-data;"))
                writer.send_npf_media("/v2/blog/owner.tumblr.com/posts","POST",{"content":[]},[("media0","audio/mpeg",b"audio")],(201,),"fixture",None)
                args=send.call_args.args
                self.assertIn(b'name="json"',args[2])
                self.assertIn(b'name="media0"',args[2])
                writer.send_legacy("/v2/blog/owner.tumblr.com/post","POST",{"type":"text","body":"a b"},[],(201,),"fixture",None)
                self.assertIn(b"body=a+b",send.call_args.args[2])
                self.assertEqual(send.call_args.args[-1],"application/x-www-form-urlencoded")

    def test_upload_reference_rejected_before_mutation_when_missing_or_wrong_mime(self):
        from tumblrkit.attachments import AttachmentStore
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            a=f.adapter();a.publisher.attachments=AttachmentStore(root);a.publisher.media=None
            image=a.publisher.attachments.save("a.png",b"\x89PNG\r\n\x1a\nfixture")
            for ident in ("0"*32,image["id"]):
                spec={"state":"draft","content":[{"type":"audio","media":{"attachment_id":ident}}]}
                with self.assertRaises(ValueError):
                    perform(a,"tumblr_api.post_npf_create",{"post_spec":json.dumps(spec)},drafts)
            self.assertFalse(any(c[0]=="write" for c in f.calls))


    def test_model_post_contract_selects_server_draft_and_confirms_exact_spec(self):
        from tumblrkit.assistant import Assistant,ScriptedProvider
        f=PostFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            for action,spec in (
                ("tumblr_api.post_npf_create",{"state":"draft","content":[{"type":"text","text":"hello"}]}),
                ("tumblr_api.post_legacy_create",{"state":"draft","type":"text","body":"hello"}),
            ):
                model=ScriptedProvider("openrouter",{"action":action,"fields":{"post_spec":json.dumps(spec)}},paid=False)
                assistant=Assistant(providers=[model],catalog_perform=lambda a,p:perform(f.adapter(),a,p,drafts))
                before=len([x for x in f.calls if x[0]=="write"])
                result=assistant.turn("公式投稿APIで文章をサーバー側に下書きとして登録したい",session_id="owner")
                self.assertEqual(result["state"],"confirmation_required",result)
                self.assertEqual(result["action"],action)
                self.assertEqual(len([x for x in f.calls if x[0]=="write"]),before)
                self.assertIn("fields.post_spec",model.prompts[-1])
                self.assertIn("ローカル下書き保存(publisher.01)",model.prompts[-1])
                done=assistant.turn("",confirm=True,request_id=result["request_id"],session_id="owner")
                self.assertEqual(done["state"],"completed",done)
                writes=[x for x in f.calls if x[0]=="write"]
                self.assertEqual(len(writes),before+1)
                for key,value in spec.items():
                    self.assertEqual(writes[-1][3][key],value)
                self.assertEqual(len(model.prompts),1)
