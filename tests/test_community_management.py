import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from tumblrkit.community_management import ACTIONS,prepare,wire
from tumblrkit.official_controls import perform
from tumblrkit.drafts import DraftStore
from tests.test_blog_management import Fixture,reader
from tests.assistant_acceptance_support import app,request

class CommunityManagementTests(unittest.TestCase):
    def test_confirmed_four_actions(self):
        f=Fixture()
        cases={
            "community_mute":{"target":"example"},
            "community_unmute":{"target":"example"},
            "community_reaction_add":{"target":"example","community_post_id":"123","reaction":"👍"},
            "community_reaction_remove":{"target":"example","community_post_id":"123","reaction":"👍"},
        }
        with app(adapters={"tumblr":reader(f)}) as (server,root,oauth):
            for action,payload in cases.items():
                before=len(f.calls)
                proposal=request(server,catalog_action="tumblr_api."+action,catalog_payload=payload)
                self.assertEqual(proposal["state"],"confirmation_required",proposal)
                self.assertEqual(len(f.calls),before)
                result=request(server,confirm=True,request_id=proposal["request_id"])
                self.assertEqual(result["state"],"completed",result)
                self.assertIn("独立した状態読戻しは未確認",result["text"])
                self.assertEqual(result["effect_verification"],"acknowledged")
        writes=[x for x in f.calls if x[0]=="write"]
        self.assertEqual(writes,[
            ("write","/v2/communities/example/mute","PUT",{}),
            ("write","/v2/communities/example/mute","DELETE",{}),
            ("write","/v2/communities/example/posts/123/reactions","PUT",{"grapheme":"👍"}),
            ("write","/v2/communities/example/posts/123/reactions/%F0%9F%91%8D","DELETE",{})])
        self.assertEqual([x for x in f.calls if x[0]=="reserve"],[("reserve",2)]*4)

    def test_unknown_write_never_replays_or_reverses(self):
        f=Fixture();f.unknown=True
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.community_mute",{"target":"EXAMPLE"},drafts)
            for action in ("community_mute","community_unmute"):
                with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                    perform(reader(f),"tumblr_api."+action,{"target":"example"},DraftStore(drafts.path))
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_typed_reaction_and_invalid_targets(self):
        fields,_=prepare("tumblr_api.community_reaction_add",{"target":"EXAMPLE","community_post_id":"9","reaction":":thumbs_up:","reaction_kind":"slug"})
        self.assertEqual(wire("owner","tumblr_api.community_reaction_add",fields)[2],{"slug":":thumbs_up:"})
        for payload in [
            {"target":"https://example.com"},
            {"target":"../other"},
            {"target":"example","url":"https://example.com"},
        ]:
            with self.assertRaises(ValueError):prepare("tumblr_api.community_mute",payload)
        for reaction in ("/","..","%2f","plain",":wrong:"):
            with self.assertRaises(ValueError):prepare("tumblr_api.community_reaction_add",{"target":"example","community_post_id":"9","reaction":reaction})
        for reaction in ("../a","a/b","%2f"):
            with self.assertRaises(ValueError):prepare("tumblr_api.community_reaction_remove",{"target":"example","community_post_id":"9","reaction":reaction})

    def test_no_write_authority_no_api_call(self):
        f=Fixture();a=reader(f);del a.publisher
        with TemporaryDirectory() as root:
            with self.assertRaisesRegex(ValueError,"tumblr_write_not_connected"):
                perform(a,"tumblr_api.community_mute",{"target":"example"},DraftStore(Path(root)/"state.db"))
        self.assertEqual(f.calls,[])


    def test_uuid_alias_shares_legacy_receipt_and_refuses_wrong_identity(self):
        class AliasFixture(Fixture):
            uuid="t:AbC123"
            name="example"
            wrong=False
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                self.calls.append(("GET",path))
                return {"meta":{"status":200},"response":{"name":self.name,"uuid":"t:wrong" if self.wrong else self.uuid}}
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            f=AliasFixture();f.unknown=True
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.community_mute",{"target":"example"},drafts)
            f.unknown=False
            with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                perform(reader(f),"tumblr_api.community_unmute",{"target":f.uuid},drafts)
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
            f.wrong=True
            with self.assertRaisesRegex(ValueError,"management_community_identity_unverified"):
                perform(reader(f),"tumblr_api.community_mute",{"target":f.uuid},drafts)
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)

    def test_uuid_uncertain_survives_handle_rename_and_named_alias(self):
        class AliasFixture(Fixture):
            uuid="t:AbC123"
            name="example"
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                self.calls.append(("GET",path))
                return {"meta":{"status":200},"response":{"name":self.name,"uuid":self.uuid}}
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/"state.db")
            f=AliasFixture();f.unknown=True
            with self.assertRaisesRegex(ValueError,"management_write_uncertain"):
                perform(reader(f),"tumblr_api.community_mute",{"target":f.uuid},drafts)
            self.assertEqual([x for x in f.calls if x[0]=="write"],[("write","/v2/communities/t%3AAbC123/mute","PUT",{})])
            f.unknown=False;f.name="renamed"
            for target in (f.uuid,"renamed"):
                with self.assertRaisesRegex(ValueError,"management_unknown_write_no_replay"):
                    perform(reader(f),"tumblr_api.community_unmute",{"target":target},drafts)
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),1)
            f.uuid="t:Different";f.name="unrelated"
            r=perform(reader(f),"tumblr_api.community_unmute",{"target":"unrelated"},drafts)
            self.assertEqual(r["effect_verification"],"acknowledged")
            self.assertEqual(len([x for x in f.calls if x[0]=="write"]),2)


    def test_unresolved_same_scope_uuid_cannot_skip_identity_check(self):
        from tumblrkit.management_execution import _db,_assert_aliases
        from contextlib import closing
        with TemporaryDirectory() as root:
            drafts=DraftStore(Path(root)/'state.db')
            with closing(_db(drafts)) as db,db:
                db.execute("INSERT INTO tumblr_management_receipts(owner,scope,digest,state,updated,community_uuid) VALUES(?,?,?,?,?,?)",('owner','community:example:mute','fixture','unknown',1,'t:AbC123'))
                for identity in (None,'t:Different'):
                    with self.assertRaisesRegex(ValueError,'management_unknown_write_no_replay'):
                        _assert_aliases(db,'owner','community:example:mute',identity,True)
                _assert_aliases(db,'owner','community:example:mute','t:AbC123',True)
