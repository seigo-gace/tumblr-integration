import unittest
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tumblrkit.assistant import ScriptedProvider
from tumblrkit.filter_mutations import FILTER_CHANGES,FilterTransport,Rejected,perform_filter
from tumblrkit.official_operations import OPERATIONS
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.drafts import DraftStore
from tests.assistant_acceptance_support import app,request


class FixtureTransport:
    def __init__(self,owner="owner"):
        self.owner=owner
        self.values={"filtered_tags":set(),"filtered_content":set()}
        self.calls=[]
        self.writes=[]
        self.fail=None
        self.budget=self
        self.reservations=[]

    def reserve(self,count):
        self.reservations.append(count)

    def get(self,path,bearer):
        self.calls.append(path)
        if path=="/v2/user/info":
            data={"user":{"blogs":[{"name":self.owner}]}}
        else:
            kind=path.removeprefix("/v2/user/")
            data={kind:sorted(self.values[kind])}
        return {"meta":{"status":200},"response":data}

    def change(self,kind,desired,value,bearer,budget):
        self.writes.append((kind,desired,value))
        if self.fail=="reject":raise Rejected(403)
        if desired:self.values[kind].add(value)
        else:self.values[kind].discard(value)
        if self.fail=="unknown":raise ValueError("tumblr_filter_effect_unknown")


def reader(transport):
    adapter=TumblrReadAdapter("owner","unused",transport=transport,token_provider=lambda:"fixture-token")
    adapter.filter_transport=transport
    adapter.publisher=SimpleNamespace(token_provider=lambda:"fixture-write-token")
    return adapter


class FilterMutationTests(unittest.TestCase):
    def test_all_four_operations_require_exact_confirmation_through_http(self):
        transport=FixtureTransport()
        with app(adapters={"tumblr":reader(transport)}) as (server,root,oauth):
            for action,(kind,desired) in FILTER_CHANGES.items():
                value="検証 タグ"
                with self.subTest(action=action):
                    calls=len(transport.calls)
                    writes=len(transport.writes)
                    result=request(server,message=OPERATIONS[action].name+"\n対象: "+value)
                    self.assertEqual(result["state"],"confirmation_required",result)
                    self.assertIn(value,result["text"])
                    self.assertEqual(len(transport.calls),calls)
                    self.assertEqual(len(transport.writes),writes)
                    outcome=request(server,confirm=True,request_id=result["request_id"])
                    self.assertEqual(outcome["state"],"completed",outcome)
                    self.assertEqual(transport.writes[-1],(kind,desired,value))
                    self.assertEqual(len(transport.writes),writes+1)
                    self.assertEqual(value in transport.values[kind],desired)
                    self.assertEqual(request(server,confirm=True,request_id=result["request_id"])["state"],"failed")
                    self.assertEqual(len(transport.writes),writes+1)

    def test_direct_catalog_cannot_bypass_confirmation_and_negation(self):
        transport=FixtureTransport()
        with app(adapters={"tumblr":reader(transport)}) as (server,root,oauth):
            action="tumblr_api.filter_tag_add"
            first=request(server,catalog_action=action,catalog_payload={})
            self.assertEqual(first["state"],"input_required",first)
            result=request(server,message="タグA",request_id=first["request_id"])
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertIn("タグA",result["text"])
            self.assertEqual(transport.writes,[])
            denied=request(server,message=OPERATIONS[action].name+"しない")
            self.assertFalse(denied["executed"])
            self.assertNotEqual(denied["state"],"confirmation_required")
            self.assertEqual(transport.writes,[])
            invalid=request(server,catalog_action=action,catalog_payload={"target":".."})
            self.assertEqual(invalid["state"],"input_required")
            self.assertEqual(transport.calls,[])

    def test_unknown_effect_recovery_uses_readback_never_replay(self):
        transport=FixtureTransport()
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            adapter=reader(transport)
            action="tumblr_api.filter_tag_add"
            transport.fail="unknown"
            with self.assertRaisesRegex(ValueError,"effect_unknown"):
                perform_filter(adapter,action,{"target":"art"},drafts)
            self.assertEqual(len(transport.writes),1)
            self.assertEqual(transport.reservations,[3])
            self.assertIn("art",transport.values["filtered_tags"])
            transport.fail=None
            result=perform_filter(reader(transport),action,{"target":"art"},DraftStore(drafts.path))
            self.assertTrue(result["verified"])
            self.assertIn("再送していません",result["summary"])
            self.assertEqual(transport.reservations,[3,2])
            self.assertEqual(len(transport.writes),1)

    def test_rejected_and_owner_mismatch_do_not_claim_success(self):
        transport=FixtureTransport("different")
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
                perform_filter(reader(transport),"tumblr_api.filter_tag_add",{"target":"art"},drafts)
            self.assertEqual(transport.writes,[])
            transport.owner="owner"
            blocked=reader(transport)
            blocked.publisher=None
            with self.assertRaisesRegex(ValueError,"tumblr_write_not_connected"):
                perform_filter(blocked,"tumblr_api.filter_tag_add",{"target":"art"},drafts)
            self.assertEqual(transport.writes,[])
            transport.fail="reject"
            with self.assertRaises(Rejected):
                perform_filter(reader(transport),"tumblr_api.filter_tag_add",{"target":"art"},drafts)
            self.assertEqual(len(transport.writes),1)
            self.assertNotIn("art",transport.values["filtered_tags"])

    def test_model_selected_filter_needs_confirmation(self):
        t=FixtureTransport()
        model=ScriptedProvider("openrouter",{"action":"tumblr_api.filter_content_add","fields":{"target":"sample"}},paid=False)
        with app(adapters={"tumblr":reader(t)},providers=[model]) as (server,root,oauth):
            result=request(server,message="指定した文字列を見えなくしたい\n対象: sample")
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertEqual(t.calls,[])
            self.assertEqual(t.writes,[])
            self.assertEqual(t.reservations,[])

    def test_wire_methods_paths_and_json(self):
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
        with patch("tumblrkit.filter_mutations.build_opener",return_value=Opener()):
            for kind in ("filtered_tags","filtered_content"):
                FilterTransport().change(kind,True,"a/b c","fixture-token",None)
                FilterTransport().change(kind,False,"a/b c","fixture-token",None)
        self.assertEqual([r.method for r in calls],["POST","DELETE","POST","DELETE"])
        self.assertEqual(json.loads(calls[0].data),{"filtered_tags":["a/b c"]})
        self.assertTrue(calls[1].full_url.endswith("/filtered_tags/a%2Fb%20c"))
        self.assertEqual(json.loads(calls[2].data),{"filtered_content":["a/b c"]})
        self.assertTrue(calls[3].full_url.endswith("/filtered_content?filtered_content=a%2Fb+c"))
