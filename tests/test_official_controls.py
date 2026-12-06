import unittest
from types import SimpleNamespace
from tumblrkit.assistant import ScriptedProvider
from tumblrkit.official_controls import CONTROLS,perform,target_value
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
        if add:self.values[key].append(value)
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
        with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
            perform(a,"tumblr_api.filter_tag_add",{"target":"sample"})
        self.assertFalse(any(c[0]=="change" for c in t.calls))
        del a.publisher
        with self.assertRaisesRegex(ValueError,"tumblr_write_not_connected"):
            perform(a,"tumblr_api.filter_tag_add",{"target":"sample"})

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
        for value in (""," ",".","..","\n",123,"x"*251):
            with self.subTest(value=value),self.assertRaises(ValueError):
                target_value({"target":value})
