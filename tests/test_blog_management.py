import unittest
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from tumblrkit.blog_management import ACTIONS,prepare,wire
from tumblrkit.official_controls import perform,FilterWriter
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.drafts import DraftStore
from tests.assistant_acceptance_support import app,request


class Fixture:
    def __init__(self):
        self.budget=self
        self.calls=[]
        self.blocks=set()
        self.queue=["10","20","30"]
        self.unknown=False
        self.partial=False
        self.missing_links=False
        self.muted={}
        self.mute_fields_missing=False
        self.mute_expiry_wrong=False

    def reserve(self,n):self.calls.append(("reserve",n))
    def get(self,path,bearer):
        self.calls.append(("GET",path))
        if path=="/v2/user/info":result={"user":{"blogs":[{"name":"owner"}]}}
        elif "/blocks?" in path:
            result={"blocked_tumblelogs":[{"name":x} for x in sorted(self.blocks)]}
            if not self.missing_links:result["_links"]={}
            if self.partial:result["_links"]={"next":{"href":"/unsafe"}}
        elif "/posts/queue?" in path:result={"posts":[{"id_string":x} for x in self.queue]}
        elif "/posts?id=" in path:
            ident=path.split("id=",1)[1].split("&",1)[0]
            item={"id_string":ident}
            if not self.mute_fields_missing:
                item.update(muted=ident in self.muted,mute_end_timestamp=self.muted.get(ident,0))
            result={"blog":{"name":"owner"},"posts":[item]}
        else:raise AssertionError(path)
        return {"meta":{"status":200},"response":result}

    def send(self,path,method,body,expected,bearer,budget):
        self.calls.append(("write",path,method,body))
        if path.endswith("/blocks") and "blocked_tumblelog" in body:
            if method=="POST":self.blocks.add(body["blocked_tumblelog"])
            else:self.blocks.discard(body["blocked_tumblelog"])
        elif path.endswith("/blocks/bulk"):self.blocks.update(body["blocked_tumblelogs"].split(","))
        elif path.endswith("/reorder"):
            target=body["post_id"]
            self.queue.remove(target)
            self.queue.insert(0 if body["insert_after"]=="0" else self.queue.index(body["insert_after"])+1,target)
        elif path.endswith("/mute") and "/posts/" in path:
            ident=path.split("/posts/",1)[1].split("/",1)[0]
            if method=="DELETE":self.muted.pop(ident,None)
            else:
                duration=body["mute_length_seconds"]
                self.muted[ident]=int(time.time())+duration+(500 if self.mute_expiry_wrong else 0) if duration else 0
        if self.unknown:raise ValueError("connection_lost")
        return {"meta":{"status":expected[0]},"response":{}}


def reader(f):
    a=TumblrReadAdapter("owner","unused",transport=f,token_provider=lambda:"read-token")
    a.publisher=SimpleNamespace(token_provider=lambda:"write-token")
    a.management_writer=f
    return a


class BlogManagementTests(unittest.TestCase):
    def test_all_nine_actions_use_confirmed_http_route(self):
        f=Fixture()
        inputs={
            "block_add":{"target":"source"}, "block_anonymous":{"target":"123"},
            "block_bulk":{"target":"one,two"}, "block_remove":{"target":"source"},
            "block_anonymous_clear":{}, "queue_reorder":{"target":"30","insert_after":"10"},
            "queue_shuffle":{}, "post_mute":{"target":"123","mute_seconds":"60"}, "post_unmute":{"target":"123"},
        }
        with app(adapters={"tumblr":reader(f)}) as (server,root,oauth):
            for key,payload in inputs.items():
                action="tumblr_api."+key
                before=len(f.calls)
                result=request(server,catalog_action=action,catalog_payload=payload)
                self.assertEqual(result["state"],"confirmation_required",result)
                self.assertEqual(len(f.calls),before)
                result=request(server,confirm=True,request_id=result["request_id"])
                self.assertEqual(result["state"],"completed",result)
                if key in ("block_anonymous","block_anonymous_clear","queue_shuffle"):
                    self.assertIn("独立した状態読戻しは未確認",result["text"])
                else:self.assertIn("状態を照合",result["text"])
        self.assertEqual(len([x for x in f.calls if x[0]=="write"]),9)
        self.assertEqual(f.queue,["10","30","20"])

    def test_unknown_write_recovery_only_reads_and_blocks_conflict(self):
        f=Fixture();f.unknown=True
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            a=reader(f)
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(a,"tumblr_api.block_add",{"target":"source"},drafts)
            with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                perform(a,"tumblr_api.block_remove",{"target":"source"},drafts)
            f.unknown=False
            result=perform(reader(f),"tumblr_api.block_add",{"target":"source"},DraftStore(drafts.path))
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_ack_only_unknown_never_replays(self):
        f=Fixture();f.unknown=True
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            for code in ("management_write_uncertain","management_unknown_write_no_replay"):
                with self.assertRaisesRegex(ValueError,code):
                    perform(reader(f),"tumblr_api.queue_shuffle",{},drafts)
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_block_absence_on_partial_list_does_not_claim_success(self):
        f=Fixture();f.partial=True;f.blocks={"source"}
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"management_readback_unresolved"):
                perform(reader(f),"tumblr_api.block_remove",{"target":"source"},drafts)
            with self.assertRaisesRegex(ValueError,"management_readback_unresolved"):
                perform(reader(f),"tumblr_api.block_remove",{"target":"source"},drafts)
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_invalid_target_unknown_fields_and_self_block(self):
        f=Fixture()
        for action,payload in [
            ("block_add",{"target":"../"}),
            ("block_bulk",{"target":"one,one"}),
            ("block_bulk",{"target":"one","force":True}),
            ("queue_reorder",{"target":"12","insert_after":"12"}),
            ("post_mute",{"target":"12","mute_seconds":"-1"}),
            ("queue_shuffle",{"url":"https://example.com"}),
        ]:
            with self.subTest(action=action),self.assertRaises(ValueError):prepare("tumblr_api."+action,payload)
        with TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError,"management_self_block"):
                perform(reader(f),"tumblr_api.block_add",{"target":"owner"},DraftStore(Path(root)/"state.db"))
        self.assertEqual(f.calls,[])

    def test_fixed_wire_and_delete_query(self):
        import json
        class Response:
            status=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return b'{"meta":{"status":200},"response":{}}'
        with patch("tumblrkit.official_controls.build_opener") as build:
            build.return_value.open.return_value=Response()
            fields,_=prepare("tumblr_api.block_remove",{"target":"source"})
            path,method,body,status,_=wire("owner","tumblr_api.block_remove",fields)
            FilterWriter().send(path,method,body,status,"token",Fixture())
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,"https://api.tumblr.com/v2/blog/owner.tumblr.com/blocks?blocked_tumblelog=source")
            self.assertEqual(req.get_method(),"DELETE")
            self.assertIsNone(req.data)
            fields,_=prepare("tumblr_api.block_bulk",{"target":"one,two"})
            path,method,body,status,_=wire("owner","tumblr_api.block_bulk",fields)
            FilterWriter().send(path,method,body,status,"token",Fixture())
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(json.loads(req.data),{"blocked_tumblelogs":"one,two","force":False})

    def test_missing_pagination_is_not_proof_of_block_removal(self):
        f=Fixture();f.missing_links=True;f.blocks={"source"}
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"management_readback_unresolved"):
                perform(reader(f),"tumblr_api.block_remove",{"target":"source"},drafts)
            f.missing_links=False
            result=perform(reader(f),"tumblr_api.block_remove",{"target":"source"},drafts)
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_acknowledged_write_is_not_verified_dependency(self):
        from tumblrkit.assistant import Assistant,ScriptedProvider
        from tests.test_dependent_plan import plan_step
        f=Fixture()
        seen=[]
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            def owner(action,fields):
                seen.append(action)
                return perform(reader(f),action,fields,drafts) if action=="tumblr_api.queue_shuffle" else {"verified":True,"summary":"完了"}
            model=ScriptedProvider("openrouter",{"dependent_operations":[
                plan_step("shuffle","tumblr_api.queue_shuffle"),
                plan_step("dependent","tumblr_api.limits",{},["shuffle"]),
                plan_step("independent","media.07")]},paid=False)
            assistant=Assistant(providers=[model],catalog_perform=owner)
            first=assistant.turn("投稿管理の処理と利用上限を順に進めたい",session_id="owner")
            self.assertEqual(first["state"],"confirmation_required",first)
            final=assistant.turn(confirm=True,session_id="owner",request_id=first["request_id"])
            if final["state"]=="input_required":
                final=assistant.turn("続ける",session_id="owner",request_id=final["request_id"])
            self.assertEqual([x["state"] for x in final["execution_steps"]],["UNKNOWN","SKIPPED","SUCCEEDED"])
            self.assertEqual(seen,["tumblr_api.queue_shuffle","media.07"])
            self.assertNotEqual(final["state"],"completed")


    def test_post_mute_timing_and_unknown_recovery(self):
        f=Fixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            payload={"target":"123","mute_seconds":"600"}
            f.unknown=True
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.post_mute",payload,drafts)
            f.unknown=False
            result=perform(reader(f),"tumblr_api.post_mute",payload,DraftStore(drafts.path))
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
            result=perform(reader(f),"tumblr_api.post_unmute",{"target":"123"},drafts)
            self.assertIn("状態を照合",result["summary"])
            self.assertFalse(f.muted)
            result=perform(reader(f),"tumblr_api.post_mute",{"target":"123","mute_seconds":"0"},drafts)
            self.assertIn("状態を照合",result["summary"])
            self.assertEqual(f.muted["123"],0)

    def test_mute_missing_or_wrong_duration_never_succeeds_or_replays(self):
        for flag in ("mute_fields_missing","mute_expiry_wrong"):
            with self.subTest(flag=flag),TemporaryDirectory() as root:
                f=Fixture();setattr(f,flag,True)
                drafts=DraftStore(Path(root)/"state.db")
                for _ in range(2):
                    with self.assertRaisesRegex(ValueError,"management_readback_unresolved"):
                        perform(reader(f),"tumblr_api.post_mute",{"target":"123","mute_seconds":"600"},drafts)
                self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
