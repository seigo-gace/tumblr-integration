"""Complete additional API registry acceptance through the actual AI JSON parser.

Only model response and external provider transport are fixtures. The real
conversation dispatcher, operation owners, receipt database and confirmation
path execute. No live account is mutated.
"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from tumblrkit.assistant import Assistant,HttpProvider
from tumblrkit.conversation import ALL_FIELDS,QUESTIONS,LABELS,find_actions
from tumblrkit.official_operations import OPERATIONS,perform as read
from tumblrkit.official_controls import CONTROLS,FILTER_CONTROLS,DIRECT_CONTROLS,perform as write
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.drafts import DraftStore
from tests.test_official_operations import Transport
from tests.test_official_controls import FilterFixture,adapter
from tests.test_blog_management import Fixture,reader
from tests.test_community_admin import CommunityFixture


class ModelJSON:
    def __init__(self,action,fields):
        self.calls=[]
        self.plan={"action":action,"fields":fields,"question":"","target":"","reply":""}
    def post(self,url,headers,body):
        self.calls.append(json.loads(body))
        return 200,{"choices":[{"finish_reason":"stop","message":{"content":json.dumps(self.plan,ensure_ascii=False)}}]}


class OfficialModelCoverage(unittest.TestCase):
    def assistant(self,action,fields,owner):
        model=ModelJSON(action,fields)
        provider=HttpProvider("openrouter","https://example.invalid",{},False,model)
        assistant=Assistant(providers=[provider],catalog_perform=owner)
        first=assistant.turn("この処理を希望します。",session_id="fixture")
        self.assertEqual(len(model.calls),1,(action,first))
        self.assertEqual(first["provider"],"openrouter",(action,first))
        self.assertEqual(first["action"],action,(action,first))
        self.assertIn(action+"(",model.calls[0]["messages"][0]["content"])
        return assistant,first

    def test_every_registry_entry_has_name_fields_and_input_labels(self):
        labels={key for _,key in LABELS}
        for action,op in OPERATIONS.items():
            with self.subTest(action=action):
                self.assertEqual(find_actions(op.name),[action])
                self.assertEqual(ALL_FIELDS[action],op.fields)
                self.assertTrue(set(op.fields)<=labels)
                self.assertTrue(set(op.fields)<=set(QUESTIONS))
        for action,op in CONTROLS.items():
            with self.subTest(action=action):
                self.assertEqual(find_actions(op[0]),[action])
                self.assertTrue(set(ALL_FIELDS[action])<=labels)
                self.assertTrue(set(ALL_FIELDS[action])<=set(QUESTIONS))

    def test_every_read_action_from_model_json(self):
        t=Transport()
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        a.avatar_transport=SimpleNamespace(get=lambda blog,size:"https://64.media.tumblr.com/avatar.png")
        for action,op in OPERATIONS.items():
            with self.subTest(action=action):
                target="sample" if action.startswith("tumblr_api.community_") else "source:123" if action in ("tumblr_api.post","tumblr_api.notes") else "source"
                fields={"target":target} if "target" in op.fields else {}
                _,result=self.assistant(action,fields,lambda act,data:read(a,act,data))
                self.assertEqual(result["state"],"completed",result)
                self.assertTrue(result["view"]["rows"],result)

    def test_every_write_action_from_model_json_and_confirmed_owner(self):
        filters=FilterFixture()
        blog=Fixture()
        community=CommunityFixture()
        # Exact set comparison detects omissions when the registry grows.
        cases=[(ident,{"target":"sample"},filters,adapter(filters)) for ident in FILTER_CONTROLS]
        cases += [("tumblr_api."+name,payload,blog,reader(blog)) for name,payload in [
            ("block_add",{"target":"source"}),("block_anonymous",{"target":"123"}),
            ("block_bulk",{"target":"one,two"}),("block_remove",{"target":"source"}),
            ("block_anonymous_clear",{}),("queue_reorder",{"target":"30","insert_after":"10"}),
            ("queue_shuffle",{}),("post_mute",{"target":"123","mute_seconds":"60"}),("post_unmute",{"target":"123"})]]
        cases += [("tumblr_api."+name,payload,blog,reader(blog)) for name,payload in [
            ("community_mute",{"target":"example"}),("community_unmute",{"target":"example"}),
            ("community_reaction_add",{"target":"example","community_post_id":"123","reaction":"👍"}),
            ("community_reaction_remove",{"target":"example","community_post_id":"123","reaction":"👍"})]]
        cases += [("tumblr_api."+name,{"target":"example",**payload},community,reader(community)) for name,payload in [
            ("community_join",{}),("community_settings",{"community_setting":"title","community_value":"new"}),
            ("community_member_role",{"member_blog":"source","member_role":"moderator"}),
            ("community_invite",{"member_blog":"guest","invite_message":"Welcome"}),
            ("community_invite_cancel",{"member_blog":"guest"}),("community_invite_decline",{"do_not_invite":"true"}),
            ("community_invite_regenerate",{}),("community_member_remove",{"member_blog":"source","removal_reason":"spam"}),
            ("community_leave",{})]]
        from tumblrkit.official_post_write import ACTIONS as POST_ACTIONS
        from tests.test_official_post_write import PostFixture, cases as post_cases
        posts=PostFixture()
        cases += [(action,payload,posts,posts.adapter()) for action,payload in post_cases()]
        self.assertEqual(len(cases)+len(DIRECT_CONTROLS),len(CONTROLS))
        self.assertEqual({a for a,_,_,_ in cases}|set(DIRECT_CONTROLS),set(CONTROLS))
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            for action,fields,fixture,a in cases:
                with self.subTest(action=action):
                    before=list(fixture.calls)
                    engine,proposal=self.assistant(action,fields,lambda act,data:write(a,act,data,drafts))
                    self.assertEqual(proposal["state"],"confirmation_required",proposal)
                    self.assertEqual(fixture.calls,before)
                    result=engine.turn(confirm=True,request_id=proposal["request_id"],session_id="fixture")
                    self.assertEqual(result["state"],"completed",result)
                    self.assertEqual(len([x for x in fixture.calls[len(before):] if x[0] in ("change","write")]),1)
                    again=engine.turn(confirm=True,request_id=proposal["request_id"],session_id="fixture")
                    self.assertFalse(again["executed"])
                    self.assertEqual(len([x for x in fixture.calls[len(before):] if x[0] in ("change","write")]),1)

    def test_direct_removals_from_model_json(self):
        from tests.test_engagement_runtime import Reader,Writer,Budget
        from tumblrkit.discovery_store import DiscoveryStore
        from tumblrkit.engagement_runtime import EngagementAdapter
        with TemporaryDirectory() as root:
            store=DiscoveryStore(Path(root)/"discovery.db")
            reader=Reader()
            reader.followed=reader.liked=True
            writer=Writer(reader)
            engagement=EngagementAdapter("owner",store,lambda:"valid-owner-token",reader,Budget(),writer)
            for action,target,path in (("tumblr_api.unfollow","source","/v2/user/unfollow"),("tumblr_api.unlike","source:123","/v2/user/unlike")):
                before=len(writer.calls)
                engine,proposal=self.assistant(action,{"target":target},lambda act,data:write(None,act,data,None,engagement))
                self.assertEqual(proposal["state"],"confirmation_required",proposal)
                self.assertEqual(len(writer.calls),before)
                result=engine.turn(confirm=True,request_id=proposal["request_id"],session_id="fixture")
                self.assertEqual(result["state"],"completed",result)
                self.assertEqual(writer.calls[-1][0],path)
                self.assertEqual(len(writer.calls),before+1)
                self.assertFalse(engine.turn(confirm=True,request_id=proposal["request_id"],session_id="fixture")["executed"])
                self.assertEqual(len(writer.calls),before+1)
            self.assertEqual({item["state"] for item in engagement.history()["items"]},{"undo_only"})
