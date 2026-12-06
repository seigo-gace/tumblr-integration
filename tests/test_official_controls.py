import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from tumblrkit.drafts import DraftStore
from types import SimpleNamespace
from tumblrkit.assistant import ScriptedProvider
from tumblrkit.official_controls import FILTER_CONTROLS as CONTROLS,perform,target_value,FilterWriter
from tumblrkit.tumblr_read import TumblrReadAdapter
from tests.assistant_acceptance_support import app,request


class FilterFixture:
    def __init__(self,owner="owner"):
        self.owner=owner
        self.values={"filtered_tags":[],"filtered_content":[]}
        self.calls=[]
        self.budget=self
        self.mismatch=False
        self.uncertain=False
    def reserve(self,count):
        self.calls.append(("reserve",count))
    def get(self,path,bearer):
        self.calls.append(("GET",path))
        if path=="/v2/user/info":
            response={"user":{"blogs":[{"name":self.owner}]}}
        else:
            key=path.rsplit("/",1)[-1]
            response={key:list(self.values[key])}
        return {"meta":{"status":200},"response":response}
    def change(self,key,value,add,bearer,budget):
        self.calls.append(("change",key,value,add))
        if self.uncertain:raise ValueError("filter_write_uncertain")
        if self.mismatch:return
        if add:self.values[key].extend(value if isinstance(value,list) else [value])
        else:self.values[key].remove(value)


def adapter(fixture):
    result=TumblrReadAdapter("owner","unused",transport=fixture,token_provider=lambda:"fixture-read")
    result.publisher=SimpleNamespace(token_provider=lambda:"fixture-write")
    result.filter_writer=fixture
    return result


class OfficialControlTests(unittest.TestCase):
    def test_four_controls_confirm_and_readback(self):
        t=FilterFixture()
        with app(adapters={"tumblr":adapter(t)}) as (server,root,oauth):
            for ident,(name,key,add) in CONTROLS.items():
                with self.subTest(ident=ident):
                    before=len(t.calls)
                    proposal=request(server,message=name+"\n対象: fixture filter")
                    self.assertEqual(proposal["state"],"confirmation_required",proposal)
                    self.assertIn("fixture filter",proposal["text"])
                    self.assertEqual(len(t.calls),before)
                    result=request(server,confirm=True,request_id=proposal["request_id"])
                    self.assertEqual(result["state"],"completed",result)
                    self.assertEqual(t.calls[before:],[("reserve",3),("GET","/v2/user/info"),("change",key,"fixture filter",add),("GET","/v2/user/"+key)])
                    self.assertEqual("fixture filter" in t.values[key],add)
                    self.assertEqual(request(server,confirm=True,request_id=proposal["request_id"])["state"],"failed")

    def test_catalog_route_cannot_bypass_confirmation(self):
        t=FilterFixture()
        with app(adapters={"tumblr":adapter(t)}) as (server,root,oauth):
            result=request(server,catalog_action="tumblr_api.filter_tag_add",catalog_payload={"target":"sample"})
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertEqual(t.calls,[])
            result=request(server,abort=True,request_id=result["request_id"])
            self.assertEqual(result["state"],"aborted")
            self.assertEqual(t.calls,[])

    def test_owner_mismatch_and_no_write_consent(self):
        t=FilterFixture("other")
        a=adapter(t)
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
                perform(a,"tumblr_api.filter_tag_add",{"target":"sample"},drafts)
            self.assertFalse(any(c[0]=="change" for c in t.calls))
            del a.publisher
            with self.assertRaisesRegex(ValueError,"tumblr_write_not_connected"):
                perform(a,"tumblr_api.filter_tag_add",{"target":"sample"},drafts)

    def test_uncertain_or_unverified_result_never_succeeds(self):
        for flag in ("uncertain","mismatch"):
            t=FilterFixture()
            setattr(t,flag,True)
            with app(adapters={"tumblr":adapter(t)}) as (server,root,oauth):
                p=request(server,catalog_action="tumblr_api.filter_tag_add",catalog_payload={"target":"sample"})
                r=request(server,confirm=True,request_id=p["request_id"])
                self.assertEqual(r["state"],"failed",r)
                self.assertEqual(len([c for c in t.calls if c[0]=="change"]),1)

    def test_model_selected_control_still_requires_confirmation(self):
        t=FilterFixture()
        p=ScriptedProvider("openrouter",{"action":"tumblr_api.filter_content_add","fields":{"target":"sample"}},paid=False)
        with app(adapters={"tumblr":adapter(t)},providers=[p]) as (server,root,oauth):
            r=request(server,message="指定した文字列を見えなくしたい\n対象: sample")
            self.assertEqual(r["state"],"confirmation_required",r)
            self.assertEqual(t.calls,[])

    def test_invalid_targets(self):
        for value in (""," ",".","..",". "," .. ","\n",123,"x"*251):
            with self.subTest(value=value),self.assertRaises(ValueError):
                target_value({"target":value})

    def test_unknown_receipt_survives_restart_and_never_replays(self):
        t=FilterFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            t.uncertain=True
            with self.assertRaisesRegex(ValueError,"effect_unknown"):
                perform(adapter(t),"tumblr_api.filter_tag_add",{"target":"sample"},drafts)
            # The provider performed the effect but the reply was lost.
            t.values["filtered_tags"].append("sample")
            t.uncertain=False
            before=len(t.calls)
            result=perform(adapter(t),"tumblr_api.filter_tag_add",{"target":"sample"},DraftStore(drafts.path))
            self.assertTrue(result["verified"])
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(t.calls[before:],[("reserve",2),("GET","/v2/user/info"),("GET","/v2/user/filtered_tags")])
            self.assertEqual(len([c for c in t.calls if c[0]=="change"]),1)

    def test_unknown_mismatch_never_replays(self):
        t=FilterFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            t.uncertain=True
            with self.assertRaises(ValueError):perform(adapter(t),"tumblr_api.filter_tag_add",{"target":"sample"},drafts)
            t.uncertain=False
            with self.assertRaisesRegex(ValueError,"reconcile_required"):
                perform(adapter(t),"tumblr_api.filter_tag_add",{"target":"sample"},drafts)
            self.assertEqual(len([c for c in t.calls if c[0]=="change"]),1)

    def test_negative_and_invalid_direct_payload_do_not_prepare_change(self):
        t=FilterFixture()
        with app(adapters={"tumblr":adapter(t)}) as (server,root,oauth):
            result=request(server,message="Tumblrのタグフィルターを追加しない")
            self.assertNotEqual(result["state"],"confirmation_required")
            self.assertEqual(t.calls,[])
            invalid=request(server,catalog_action="tumblr_api.filter_tag_add",catalog_payload={"target":"sample","url":"arbitrary"})
            self.assertEqual(invalid["state"],"invalid_response")
            self.assertEqual(t.calls,[])

    def test_wire_format_uses_documented_fixed_paths(self):
        import json
        class Response:
            def __init__(self,status):self.status=status
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def read(self,*args):return json.dumps({"meta":{"status":self.status},"response":{}}).encode()
        calls=[]
        class Opener:
            def open(self,req,timeout):
                calls.append(req)
                return Response(201 if req.method=="POST" else 200)
        with patch("tumblrkit.official_controls.build_opener",return_value=Opener()):
            for key in ("filtered_tags","filtered_content"):
                FilterWriter().change(key,"a/b c",True,"fixture-token",None)
                FilterWriter().change(key,"a/b c",False,"fixture-token",None)
        self.assertEqual([r.method for r in calls],["POST","DELETE","POST","DELETE"])
        self.assertEqual(json.loads(calls[0].data),{"filtered_tags":["a/b c"]})
        self.assertTrue(calls[1].full_url.endswith("/filtered_tags/a%2Fb%20c"))
        self.assertEqual(json.loads(calls[2].data),{"filtered_content":["a/b c"]})
        self.assertTrue(calls[3].full_url.endswith("/filtered_content?filtered_content=a%2Fb+c"))


class BatchFilterTests(unittest.TestCase):
    def test_existing_actions_accept_one_confirmed_array_without_ai_recall(self):
        for action,key in (("tumblr_api.filter_tag_add","filtered_tags"),("tumblr_api.filter_content_add","filtered_content")):
            t=FilterFixture()
            provider=ScriptedProvider("openrouter",{"action":action,"fields":{"filter_values":'["alpha","beta"]'}},paid=False)
            with app(adapters={"tumblr":adapter(t)},providers=[provider]) as (server,root,oauth):
                proposal=request(server,message="この二項目を見えなくしたい")
                self.assertEqual(proposal["state"],"confirmation_required",proposal)
                self.assertEqual(t.calls,[])
                result=request(server,confirm=True,request_id=proposal["request_id"])
                self.assertEqual(result["state"],"completed",result)
                self.assertEqual(t.calls,[("reserve",3),("GET","/v2/user/info"),("change",key,["alpha","beta"],True),("GET","/v2/user/"+key)])
                self.assertEqual(t.values[key],["alpha","beta"])
                self.assertEqual(result["view"]["total"],2)
                self.assertEqual(len(provider.prompts),1)

    def test_overlap_with_uncertain_batch_never_resends(self):
        t=FilterFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            t.uncertain=True
            fields={"filter_values":'["alpha","beta"]'}
            with self.assertRaisesRegex(ValueError,"effect_unknown"):
                perform(adapter(t),"tumblr_api.filter_tag_add",fields,drafts)
            t.uncertain=False
            t.values["filtered_tags"].append("alpha")
            with self.assertRaisesRegex(ValueError,"reconcile_required"):
                perform(adapter(t),"tumblr_api.filter_tag_add",fields,drafts)
            with self.assertRaisesRegex(ValueError,"reconcile_required"):
                perform(adapter(t),"tumblr_api.filter_tag_add",{"target":"beta"},drafts)
            t.values["filtered_tags"].append("beta")
            r=perform(adapter(t),"tumblr_api.filter_tag_add",fields,DraftStore(drafts.path))
            self.assertTrue(r["verified"])
            self.assertEqual(len([x for x in t.calls if x[0]=="change"]),1)

    def test_invalid_arrays_and_conflicting_forms_fail_before_io(self):
        t=FilterFixture()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            for fields in ({"filter_values":"[]"},{"filter_values":'["a","A"]'},{"filter_values":'[1]'},{"target":"a","filter_values":'["b"]'}):
                with self.assertRaises(ValueError):
                    perform(adapter(t),"tumblr_api.filter_tag_add",fields,drafts)
            with self.assertRaises(ValueError):
                perform(adapter(t),"tumblr_api.filter_tag_remove",{"filter_values":'["a","b"]'},drafts)
            self.assertEqual(t.calls,[])

    def test_official_post_body_contains_flat_array(self):
        import json
        from unittest.mock import Mock
        writer=FilterWriter()
        writer.send=Mock()
        writer.change("filtered_tags",["alpha","beta"],True,"fixture",None)
        path,method,body,status,_,_=writer.send.call_args.args
        self.assertEqual((path,method,status),("/v2/user/filtered_tags","POST",(201,)))
        self.assertEqual(json.loads(body),{"filtered_tags":["alpha","beta"]})
