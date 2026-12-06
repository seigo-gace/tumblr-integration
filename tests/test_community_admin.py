import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from tumblrkit.community_admin import ACTIONS,prepare,wire
from tumblrkit.official_controls import perform,FilterWriter
from tumblrkit.drafts import DraftStore
from tests.test_blog_management import Fixture,reader
from tests.assistant_acceptance_support import app,request

class CommunityFixture(Fixture):
    def __init__(self):
        super().__init__()
        self.info={"name":"example","is_member":False,"title":"old","visibility":"public","settings":{"invite_links_enabled":True},"join_type":"free"}
        self.roles={"source":"member"}
        self.invites=set()

    def get(self,path,bearer):
        if path=="/v2/user/info":return super().get(path,bearer)
        self.calls.append(("GET",path))
        if path in ("/v2/communities/example","/v2/communities/example?context=edit"):
            result=self.info
        elif path=="/v2/communities/example/members?page=1&filter=all":
            result={"members":[{"name":name,"is_admin":role=="admin","is_moderator":role=="moderator"} for name,role in self.roles.items()]}
        elif path=="/v2/communities/example/invitations":
            result={"invitations":[{"recipient":{"name":name}} for name in sorted(self.invites)]}
        else:raise AssertionError(path)
        return {"meta":{"status":200},"response":result}

    def send(self,path,method,body,expected,bearer,budget):
        self.calls.append(("write",path,method,body))
        result={}
        base="/v2/communities/example"
        if path==base and method=="PUT":
            for key,value in body.items():
                if key=="privacy":self.info["visibility"]="private" if value else "public"
                elif key=="invite_links_enabled":self.info["settings"][key]=value
                else:self.info[key]=value
        elif path==base+"/members" and method=="PUT":self.info["is_member"]=True
        elif path.startswith(base+"/members/"):
            name=path.rsplit("/",1)[-1].removesuffix(".tumblr.com")
            if method=="DELETE":
                if name=="owner":self.info["is_member"]=False
                else:self.roles.pop(name,None)
            else:self.roles[name]=body["role"]
        elif path==base+"/invitations" and method=="PUT":
            self.invites.add(body["recipient_blog"].removesuffix(".tumblr.com"))
        elif path.startswith(base+"/invitations/") and method=="DELETE":
            self.invites.discard(path.rsplit("/",1)[-1].removesuffix(".tumblr.com"))
        elif path==base+"/invite_hash":
            result={"invite_link":"https://www.tumblr.com/join/fixture123"}
        else:raise AssertionError((path,method))
        if self.unknown:raise ValueError("fixture_timeout")
        return {"meta":{"status":expected[0]},"response":result}

class CommunityAdminTests(unittest.TestCase):
    def test_nine_actions_confirm_then_execute(self):
        f=CommunityFixture()
        cases=[
            ("community_join",{},True),
            ("community_settings",{"community_setting":"title","community_value":"new"},True),
            ("community_member_role",{"member_blog":"source","member_role":"moderator"},True),
            ("community_invite",{"member_blog":"guest","invite_message":"Welcome"},True),
            ("community_invite_cancel",{"member_blog":"guest"},False),
            ("community_invite_decline",{"do_not_invite":"true"},False),
            ("community_invite_regenerate",{},False),
            ("community_member_remove",{"member_blog":"source","removal_reason":"spam"},False),
            ("community_leave",{},True),
        ]
        with app(adapters={"tumblr":reader(f)}) as (server,root,oauth):
            for action,payload,verified in cases:
                before=len(f.calls)
                proposal=request(server,catalog_action="tumblr_api."+action,catalog_payload={"target":"example",**payload})
                self.assertEqual(proposal["state"],"confirmation_required",proposal)
                self.assertEqual(len(f.calls),before)
                result=request(server,confirm=True,request_id=proposal["request_id"])
                self.assertEqual(result["state"],"completed",result)
                self.assertEqual(result.get("effect_verification")=="acknowledged",not verified,result)
                if action=="community_invite_regenerate":
                    self.assertNotIn("fixture123",result["text"])
                    self.assertEqual(result["view"]["rows"][0]["value"],"https://www.tumblr.com/join/fixture123")
        self.assertEqual(len([x for x in f.calls if x[0]=="write"]),9)
        self.assertFalse(f.info["is_member"])
        self.assertEqual(f.info["title"],"new")
        self.assertEqual(f.roles,{})
        self.assertEqual(f.invites,set())

    def test_settings_typed_and_canonical_revalidation(self):
        cases=[("privacy","private",1),("privacy",0,0),("invite_links_enabled","true",True),
               ("tags",'["art","news"]',["art","news"]),("guidelines",["be kind"],["be kind"]),
               ("join_type","invite","invite"),("handle","New-Name","new-name"),("about","text","text")]
        for key,value,expected in cases:
            fields,_=prepare("tumblr_api.community_settings",{"target":"EXAMPLE","community_setting":key,"community_value":value})
            self.assertEqual(prepare("tumblr_api.community_settings",fields)[0],fields)
            self.assertEqual(wire("owner","tumblr_api.community_settings",fields)[2],{key:expected})
        for payload in [
            {"target":"example","community_setting":"unknown","community_value":"x"},
            {"target":"example","community_setting":"privacy","community_value":"2"},
            {"target":"example","community_setting":"tags","community_value":'{"x":1}'},
        ]:
            with self.assertRaises(ValueError):prepare("tumblr_api.community_settings",payload)
        with self.assertRaises(ValueError):
            prepare("tumblr_api.community_join",{"target":"example","invite_hash":"invalid/code"})
        with self.assertRaises(ValueError):
            prepare("tumblr_api.community_member_remove",{"target":"example","member_blog":"source","removal_reason":"other"})

    def test_join_unknown_reconciles_without_repeat(self):
        f=CommunityFixture();f.unknown=True
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.community_join",{"target":"example"},drafts)
            with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                perform(reader(f),"tumblr_api.community_leave",{"target":"example"},drafts)
            get=f.get
            def unavailable(path,bearer):
                if path=="/v2/communities/example":raise OSError("fixture readback unavailable")
                return get(path,bearer)
            f.get=unavailable
            with self.assertRaisesRegex(ValueError,"management_readback_unavailable"):
                perform(reader(f),"tumblr_api.community_join",{"target":"example"},DraftStore(drafts.path))
            f.get=get
            result=perform(reader(f),"tumblr_api.community_join",{"target":"example"},DraftStore(drafts.path))
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_community_member_delete_body_and_decline_query(self):
        class Response:
            status=200
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return b'{"meta":{"status":200},"response":{}}'
        with patch("tumblrkit.official_controls.build_opener") as build:
            build.return_value.open.return_value=Response()
            fields,_=prepare("tumblr_api.community_member_remove",{"target":"example","member_blog":"source","removal_reason":"other","removal_note":"fixture","ban_user":"false"})
            path,method,body,status,_=wire("owner","tumblr_api.community_member_remove",fields)
            FilterWriter().send(path,method,body,status,"fixture-token",Fixture())
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,"https://api.tumblr.com/v2/communities/example/members/source.tumblr.com")
            self.assertEqual(req.get_method(),"DELETE")
            self.assertEqual(json.loads(req.data),{"reason":"other","note":"fixture","ban_user":False})
            fields,_=prepare("tumblr_api.community_invite_decline",{"target":"example","do_not_invite":"true"})
            path,method,body,status,_=wire("owner","tumblr_api.community_invite_decline",fields)
            FilterWriter().send(path,method,body,status,"fixture-token",Fixture())
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,"https://api.tumblr.com/v2/communities/example/invitations/owner.tumblr.com?do_not_invite=true")
            self.assertIsNone(req.data)

    def test_invalid_invite_link_does_not_replay_regeneration(self):
        f=CommunityFixture()
        def unsafe(path,method,body,expected,bearer,budget):
            f.calls.append(("write",path,method,body))
            return {"meta":{"status":200},"response":{"invite_link":"https://example.org/join/x"}}
        f.send=unsafe
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"management_readback_unavailable"):
                perform(reader(f),"tumblr_api.community_invite_regenerate",{"target":"example"},drafts)
            with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                perform(reader(f),"tumblr_api.community_invite_regenerate",{"target":"example"},DraftStore(drafts.path))
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)


    def test_invite_code_owner_route_confirmation_and_recovery_no_secret_persistence(self):
        import hashlib
        from contextlib import closing
        from tumblrkit.assistant import ScriptedProvider
        from tumblrkit.conversation import ALL_FIELDS
        f=CommunityFixture()
        code="OwnerOnlyFixture123"
        model=ScriptedProvider("openrouter",{"action":"tumblr_api.community_join","fields":{"target":"example","invite_hash":code}},paid=False)
        self.assertNotIn("invite_hash",ALL_FIELDS["tumblr_api.community_join"])
        with app(adapters={"tumblr":reader(f)},providers=[model]) as (server,root,oauth):
            guidance=request(server,message="招待コードでコミュニティに参加したい")
            self.assertTrue(guidance["secure_invite_input"])
            self.assertFalse(guidance["executed"])
            self.assertEqual(model.prompts,[])
            self.assertEqual(f.calls,[])
            p=request(server,catalog_action="tumblr_api.community_join",catalog_payload={"target":"example","invite_hash":code})
            self.assertEqual(p["state"],"confirmation_required")
            self.assertNotIn(code,str(p))
            self.assertNotIn("resume_plan",p)
            self.assertEqual(f.calls,[])
            f.unknown=True
            result=request(server,confirm=True,request_id=p["request_id"])
            self.assertEqual(result["state"],"failed")
            self.assertNotIn(code,str(result))
            self.assertEqual([x for x in f.calls if x[0]=="write"],[("write","/v2/communities/example/members","PUT",{"invite_hash":code})])
            f.unknown=False
            # A different code refers to the same desired effect, not another write.
            p=request(server,catalog_action="tumblr_api.community_join",catalog_payload={"target":"example","invite_hash":"OtherFixture"})
            result=request(server,confirm=True,request_id=p["request_id"])
            self.assertEqual(result["state"],"completed",result)
            self.assertIn("再送していません",result["text"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
            self.assertEqual(model.prompts,[])
            with closing(server.httpd.draft_store._connect()) as db:
                receipt=db.execute("SELECT digest,state FROM tumblr_management_receipts").fetchone()
                expected=hashlib.sha256(json.dumps(["tumblr_api.community_join",{"target":"example"}],sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
                self.assertEqual(receipt,(expected,"verified"))
            self.assertNotIn(code.encode(),server.httpd.draft_store.path.read_bytes())

    def test_invite_code_from_model_cannot_enter_wire(self):
        from tumblrkit.assistant import ScriptedProvider
        f=CommunityFixture()
        model=ScriptedProvider("openrouter",{"action":"tumblr_api.community_join","fields":{"target":"example","invite_hash":"ModelInventedSecret"}},paid=False)
        with app(adapters={"tumblr":reader(f)},providers=[model]) as (server,root,oauth):
            p=request(server,message="この処理を進めたい")
            self.assertEqual(p["state"],"confirmation_required")
            result=request(server,confirm=True,request_id=p["request_id"])
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual([x for x in f.calls if x[0]=="write"],[("write","/v2/communities/example/members","PUT",{})])


    def test_uuid_membership_uses_same_receipt_and_stable_path(self):
        class AliasFixture(CommunityFixture):
            uuid="t:AbC123"
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                if path in ("/v2/communities/t%3AAbC123","/v2/communities/example"):
                    self.calls.append(("GET",path))
                    return {"meta":{"status":200},"response":{**self.info,"uuid":self.uuid}}
                return super().get(path,bearer)
            def send(self,path,method,body,expected,bearer,budget):
                if path.startswith("/v2/communities/t%3AAbC123"):
                    self.calls.append(("write",path,method,body))
                    self.info["is_member"]=method=="PUT"
                    if self.unknown:raise ValueError("fixture_timeout")
                    return {"meta":{"status":expected[0]},"response":{}}
                return super().send(path,method,body,expected,bearer,budget)
        f=AliasFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            f.unknown=True
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.community_join",{"target":f.uuid},drafts)
            f.unknown=False
            r=perform(reader(f),"tumblr_api.community_join",{"target":"example"},drafts)
            self.assertIn("再送していません",r["summary"])
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
            self.assertIn(("reserve",4),f.calls)
            r=perform(reader(f),"tumblr_api.community_leave",{"target":f.uuid},drafts)
            self.assertIn("状態を照合",r["summary"])
            self.assertFalse(f.info["is_member"])
