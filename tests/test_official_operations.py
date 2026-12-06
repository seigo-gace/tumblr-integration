import unittest

from tumblrkit.official_operations import OPERATIONS, perform
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.assistant import Assistant, ScriptedProvider
from tumblrkit.bridge import Bridge
from tests.assistant_acceptance_support import app, request


class Transport:
    def __init__(self,owner="owner"):
        self.owner=owner
        self.calls=[]
        self.budget=self
        self.reservations=[]
    def reserve(self,count):
        self.reservations.append(count)
    def get(self,path,bearer):
        self.calls.append(path)
        if path=="/v2/user/info":
            result={"user":{"blogs":[{"name":self.owner}],"following":12,"likes":9,"default_post_format":"html"}}
        elif path=="/v2/user/limits":
            result={"user":{"follows":{"limit":200,"remaining":7,"reset_at":1800000000}}}
        elif path=="/v2/blog/source.tumblr.com/info":
            result={"blog":{"name":"source","title":"fixture","posts":3,"followed":False}}
        elif path.startswith("/v2/blog/source.tumblr.com/posts?"):
            result={"blog":{"name":"source"},"total_posts":1,"posts":[{"blog_name":"source","id_string":"123","title":"fixture","type":"text","state":"published","tags":["art"],"reblog_key":"secret"}]}
        elif path=="/v2/user/filtered_tags":
            result={"filtered_tags":["foo","bar"]}
        elif path=="/v2/user/filtered_content":
            result={"filtered_content":["foo"]}
        elif path.startswith("/v2/blog/owner.tumblr.com/posts/"):
            result={"posts":[{"id_string":"123","title":"fixture","type":"text","anonymous_email":"private@example.com","reblog_key":"secret"}]}
        elif path.startswith("/v2/blog/owner.tumblr.com/blocks?"):
            result={"blocked_tumblelogs":[{"name":"source","title":"fixture"}]}
        elif path=="/v2/communities":
            result=[{"name":"sample","title":"test","member_count":4}]
        elif path.startswith("/v2/communities/sample/timeline?"):
            result={"timeline":{"elements":[{"object_type":"post","id_string":"123","summary":"fixture","reblog_key":"secret"}]}}
        elif path=="/v2/communities/sample":
            result={"name":"sample","title":"test","member_count":4}
        elif path.startswith("/v2/blog/source.tumblr.com/likes?") or path.startswith("/v2/user/likes?"):
            result={"liked_posts":[{"id_string":"123","summary":"liked","type":"text"}]}
        elif path.startswith("/v2/blog/source.tumblr.com/following?"):
            result={"blogs":[{"name":"other","title":"other blog"}]}
        elif path=="/v2/blog/owner.tumblr.com/followed_by?query=source":
            result={"followed_by":True}
        elif path.startswith("/v2/user/dashboard?"):
            result={"posts":[{"id_string":"123","summary":"dashboard","type":"text"}]}
        elif path.startswith("/v2/blog/owner.tumblr.com/notifications"):
            result={"notifications":[{"id":"10","timestamp":1000,"type":"like","from_tumblelog_name":"source"}]}
        elif path.startswith("/v2/blog/source.tumblr.com/notes?"):
            result={"notes":[{"timestamp":1000,"type":"like","blog_name":"source"}]}
        elif path=="/v2/blog/source.tumblr.com/posts/123?post_format=npf":
            result={"id":"123","content":[{"type":"text","text":"fixture"}],"reblog_key":"secret"}
        elif path.startswith("/v2/communities/sample/members?"):
            result={"members":[{"name":"member","title":"member blog"}]}
        elif path=="/v2/communities/sample/invitations":
            result={"invitations":[{"sender":{"name":"owner"},"recipient":{"name":"other"},"sent_on":1000}]}
        elif path=="/v2/communities/sample/invitations/owner.tumblr.com":
            result={"sender":{"name":"source"}}
        else:raise AssertionError(path)
        return {"meta":{"status":200},"response":result}


class OfficialOperationTests(unittest.TestCase):
    def test_all_extended_actions_authenticated_http_and_existing_owners(self):
        transport=Transport()
        reader=TumblrReadAdapter("owner","unused",transport=transport,token_provider=lambda:"fixture-token")
        from types import SimpleNamespace
        reader.avatar_transport=SimpleNamespace(get=lambda blog,size:"https://64.media.tumblr.com/avatar.png")
        with app(adapters={"tumblr":reader}) as (server,root,oauth):
            for ident,op in OPERATIONS.items():
                target="sample" if ident.startswith("tumblr_api.community_") else "source:123" if ident in ("tumblr_api.post","tumblr_api.notes") else "source"
                fields={"target":target} if "target" in op.fields else {}
                msg=op.name+("\n対象: "+fields["target"] if fields else "")
                with self.subTest(ident=ident):
                    response=request(server,message=msg)
                    self.assertEqual(response["state"],"completed",response)
                    self.assertEqual(response["action"],ident)
                    self.assertTrue(response["view"]["rows"])
                    self.assertNotIn("private@example.com",str(response))
                    self.assertNotIn("reblog_key",str(response))
            self.assertEqual(len(OPERATIONS),25)
            self.assertEqual(len(transport.calls),2*(len(OPERATIONS)-1)-1)
            self.assertEqual(transport.reservations,[1])

    def test_owner_mismatch_and_unknown_fields_stop_before_requested_read(self):
        t=Transport("different")
        adapter=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
            perform(adapter,"tumblr_api.limits",{})
        self.assertEqual(t.calls,["/v2/user/info"])
        with self.assertRaises(ValueError):
            perform(adapter,"tumblr_api.blog_info",{"target":"../other"})
        with self.assertRaises(ValueError):
            perform(adapter,"tumblr_api.queue",{"offset":True})
        with self.assertRaises(ValueError):
            perform(adapter,"tumblr_api.limits",{"url":"https://example.com"})
        self.assertEqual(t.calls,["/v2/user/info"])

    def test_api_pagination_explicit_not_inferred(self):
        t=Transport()
        adapter=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=perform(adapter,"tumblr_api.drafts",{})
        self.assertEqual(result["view"]["next_fields"],{"before_id":"123"})
        perform(adapter,"tumblr_api.drafts",{"before_id":"123"})
        self.assertTrue(t.calls[-1].endswith("before_id=123"))

    def test_model_can_use_extended_action_through_same_operation_parser(self):
        t=Transport()
        reader=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        model=ScriptedProvider("openrouter",{"action":"tumblr_api.limits","fields":{}},paid=False)
        with app(adapters={"tumblr":reader},providers=[model]) as (server,root,oauth):
            result=request(server,message="今日はあと何回利用可能かな")
            self.assertEqual(result["state"],"completed",result)
            self.assertEqual(result["action"],"tumblr_api.limits")
            self.assertIn("tumblr_api.limits()",model.prompts[-1])
            self.assertEqual(t.calls,["/v2/user/info","/v2/user/limits"])


class ContinuationTests(unittest.TestCase):
    def test_model_question_and_reply_context(self):
        model=ScriptedProvider("openrouter",{"action":"","question":"どの期間ですか？"},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=lambda a,p:{"verified":True,"summary":"集計済み"})
        first=assistant.turn("活動状況を調べたい",session_id="owner")
        self.assertEqual(first["state"],"guidance")
        self.assertIn("context_id",first)
        model.payload={"action":"","reply":"期間の回答を受け取りました"}
        second=assistant.turn("先週",session_id="owner",request_id=first["context_id"])
        self.assertEqual(second["state"],"guidance",second)
        self.assertIn("活動状況を調べたい",model.prompts[-1])
        self.assertIn("どの期間ですか？",model.prompts[-1])
        self.assertIn("先週",model.prompts[-1])
        self.assertFalse(second["executed"])

    def test_failed_independent_step_does_not_discard_remaining(self):
        seen=[]
        def owner(action,payload):
            seen.append(action)
            if action=="library.01":raise ValueError("fixture_failure")
            return {"verified":True,"summary":"完了"}
        model=ScriptedProvider("openrouter",{"operations":[{"action":"library.01","fields":{}},
            {"action":"media.07","fields":{}}]},paid=False)
        assistant=Assistant(providers=[model],catalog_perform=owner)
        first=assistant.turn("二つの管理項目を順番に処理して",session_id="owner")
        self.assertEqual(first["state"],"input_required",first)
        self.assertEqual(first["operation_state"],"failed")
        self.assertEqual(first["remaining_operations"],1)
        self.assertEqual(seen,["library.01"])
        second=assistant.turn("続ける",request_id=first["request_id"],session_id="owner")
        self.assertEqual(second["state"],"completed",second)
        self.assertEqual(seen,["library.01","media.07"])

    def test_every_shortcut_requests_a_choice_without_executing(self):
        for goal in ("巡回","投稿","キャンペーン","集計","メディア"):
            assistant=Assistant(providers=[])
            with self.subTest(goal=goal):
                out=assistant.turn(goal,goals=[goal],session_id="owner")
                self.assertEqual(out["state"],"input_required",out)
                self.assertGreaterEqual(len(out["choices"]),3)
                self.assertFalse(out["executed"])


class CommunityReadParameterTests(unittest.TestCase):
    def test_member_filter_continues_without_losing_scope(self):
        t=Transport()
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=perform(a,"tumblr_api.community_members",{"target":"SAMPLE","member_filter":"admin","page":"2"})
        self.assertEqual(t.calls[-1],"/v2/communities/sample/members?filter=admin&page=2")
        self.assertEqual(result["view"]["next_fields"],{"target":"sample","page":"3","member_filter":"admin"})
        before=list(t.calls)
        for invalid in ("unknown",{},True):
            with self.assertRaises(ValueError):
                perform(a,"tumblr_api.community_members",{"target":"sample","member_filter":invalid})
        self.assertEqual(t.calls,before)

    def test_edit_context_returns_only_safe_settings(self):
        t=Transport()
        original=t.get
        def get(path,bearer):
            if path!="/v2/communities/sample?context=edit":return original(path,bearer)
            t.calls.append(path)
            return {"meta":{"status":200},"response":{"name":"sample","title":"test","visibility":"private","join_type":"invite","settings":{"invite_links_enabled":True},"invite_link":"https://www.tumblr.com/join/privatefixture"}}
        t.get=get
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=perform(a,"tumblr_api.community_info",{"target":"sample","community_context":"edit"})
        self.assertEqual(t.calls[-1],"/v2/communities/sample?context=edit")
        self.assertIn("private",str(result))
        self.assertNotIn("privatefixture",str(result))
        with self.assertRaises(ValueError):perform(a,"tumblr_api.community_info",{"target":"sample","community_context":"arbitrary"})


    def test_uuid_read_uses_exact_case_and_checks_returned_identity(self):
        t=Transport()
        original=t.get
        uuid="t:AbCd_123-x"
        def get(path,bearer):
            if path=="/v2/user/info":return original(path,bearer)
            t.calls.append(path)
            if path=="/v2/communities/t%3AAbCd_123-x":
                return {"meta":{"status":200},"response":{"name":"sample","uuid":uuid,"title":"test"}}
            if path.startswith("/v2/communities/t%3AAbCd_123-x/members?"):
                return {"meta":{"status":200},"response":{"members":[{"name":"member"}]}}
            raise AssertionError(path)
        t.get=get
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=perform(a,"tumblr_api.community_info",{"target":uuid})
        self.assertEqual(result["view"]["rows"][0]["uuid"],uuid)
        result=perform(a,"tumblr_api.community_members",{"target":uuid,"member_filter":"admin"})
        self.assertEqual(result["view"]["next_fields"],{"target":uuid,"page":"2","member_filter":"admin"})
        before=list(t.calls)
        for bad in ("t:","t:../x","t:a%2fb","t:a/b","https://tumblr.com","@@sample"):
            with self.assertRaises(ValueError):perform(a,"tumblr_api.community_info",{"target":bad})
        self.assertEqual(t.calls,before)
        t.get=lambda path,bearer: original(path,bearer) if path=="/v2/user/info" else {"meta":{"status":200},"response":{"name":"sample","uuid":"t:wrong"}}
        with self.assertRaisesRegex(ValueError,"response_unverified"):
            perform(a,"tumblr_api.community_info",{"target":uuid})


class BlogPostQueryTests(unittest.TestCase):
    def test_filtered_query_and_exact_continuation(self):
        from urllib.parse import urlsplit,parse_qs
        t=Transport();original=t.get
        def get(path,bearer):
            if path=="/v2/user/info":return original(path,bearer)
            t.calls.append(path)
            return {"meta":{"status":200},"response":{"blog":{"name":"source"},"total_posts":2,"posts":[{"id_string":"123","blog_name":"source","state":"published","type":"photo","summary":"fixture","reblog_key":"never-expose"}]}}
        t.get=get
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        fields={"target":"source","post_type":"photo","post_tags":'["art","night"]',"limit":"1","after":"100","sort":"asc","post_format":"npf","notes_info":"true"}
        r=perform(a,"tumblr_api.blog_posts",fields)
        q=parse_qs(urlsplit(t.calls[-1]).query)
        self.assertEqual(q,{"type":["photo"],"tag[0]":["art"],"tag[1]":["night"],"limit":["1"],"after":["100"],"sort":["asc"],"npf":["true"],"notes_info":["true"],"offset":["0"]})
        self.assertEqual(r["view"]["next_fields"],{**fields,"offset":"1"})
        self.assertNotIn("never-expose",str(r))
        before=list(t.calls)
        for invalid in ({"before":"10","offset":"0"},{"post_id":"1","post_type":"photo"},{"limit":"21"},{"post_tags":'["a","b","c","d","e"]'},{"sort":"bad"},{"post_format":"raw"}):
            with self.assertRaises(ValueError):perform(a,"tumblr_api.blog_posts",{"target":"source",**invalid})
        self.assertEqual(t.calls,before)

    def test_public_candidates_only_and_next_conversation_uses_current_page(self):
        from urllib.parse import urlsplit
        t=Transport();original=t.get
        def get(path,bearer):
            if path=="/v2/user/info":return original(path,bearer)
            t.calls.append(path)
            if urlsplit(path).path!="/v2/blog/source.tumblr.com/posts":raise AssertionError(path)
            return {"meta":{"status":200},"response":{"blog":{"name":"source"},"total_posts":2,"posts":[
                {"id_string":"123","blog_name":"source","state":"published","type":"text","summary":"公開原稿"},
                {"id_string":"124","blog_name":"source","state":"private","type":"text","summary":"非公開原稿","reblog_key":"secret"}]}}
        t.get=get
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        with app(adapters={"tumblr":a}) as (server,root,oauth):
            from tests.assistant_acceptance_support import candidate
            candidate(server.httpd.discovery_store,blog="source",post="124")
            r=request(server,message="指定ブログの投稿を条件指定して取得する\n対象: source")
            self.assertEqual(r["state"],"completed",r)
            self.assertEqual(r["view"]["rows"][0]["candidate_id"],"source:123")
            self.assertNotIn("candidate_id",r["view"]["rows"][1])
            self.assertEqual(server.httpd.discovery_store.candidate("source:123")["state"],"visible")
            self.assertEqual(server.httpd.discovery_store.candidate("source:124")["state"],"unavailable")
            follow=request(server,message="その中からリブログ候補を見せて",request_id=r["context_id"])
            views=follow.get("views",[])
            self.assertEqual([x["candidate_id"] for x in views[-1]["rows"]],["source:123"])
            self.assertNotIn("secret",str(r))
