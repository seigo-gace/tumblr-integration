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
    def send(self,path,method,body,status,bearer,budget):
        self.calls.append(("write",path,method,body))
        if path.endswith("/post/delete"):
            self.deleted.add(body["id"]);return {"meta":{"status":200},"response":{}}
        if method=="PUT":ident=path.rsplit("/",1)[-1]
        elif path.endswith("/post/edit"):ident=body["id"]
        else:self.seq+=1;ident=str(self.seq)
        data=dict(body)
        if "parent_post_id" in data:data["parent_post_id"]=str(data["parent_post_id"])
        if path.endswith("/post/reblog"):data["parent_post_id"]=str(data["id"])
        data.pop("id",None);self.posts[ident]=data
        return {"meta":{"status":status[0]},"response":{"id":ident}}

class OfficialPostWriteTests(unittest.TestCase):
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
