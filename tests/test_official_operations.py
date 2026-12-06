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
        elif path.startswith("/v2/blog/source.tumblr.com/followers?"):
            result={"total_users":1,"users":[{"name":"other","following":True,"updated":100}]}
        elif path.startswith("/v2/user/following?"):
            result={"total_blogs":1,"blogs":[{"name":"other","title":"other blog","updated":100}]}
        elif path.startswith("/v2/tagged?"):
            result=[{"id_string":"123","blog_name":"source","summary":"fixture","type":"text","state":"published","timestamp":100}]
        elif path.startswith("/v2/blog/source.tumblr.com/following?"):
            result={"total_blogs":1,"blogs":[{"name":"other","title":"other blog"}]}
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
            self.assertEqual(len(OPERATIONS),28)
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
        self.assertEqual(second["state"],"failed",second)
        self.assertTrue(second["plan_partial"])
        self.assertEqual([row["state"] for row in second["execution_steps"]],["FAILED","SUCCEEDED"])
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


class DocumentedReadOptionTests(unittest.TestCase):
    def reader(self):
        t=Transport()
        return t,TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")

    def test_explicit_query_options_and_validation(self):
        from urllib.parse import urlsplit,parse_qs
        t,a=self.reader()
        cases=[
            ("tumblr_api.blog_likes",{"target":"source","before":"1000","limit":"1"},{"before":["1000"],"limit":["1"]}),
            ("tumblr_api.user_likes",{"after":"1000","limit":"2"},{"after":["1000"],"limit":["2"]}),
            ("tumblr_api.dashboard",{"limit":"1","post_type":"photo","since_id":"999","reblog_info":"true","notes_info":"false","post_format":"npf"},{"limit":["1"],"offset":["0"],"type":["photo"],"since_id":["999"],"reblog_info":["true"],"notes_info":["false"],"npf":["true"]}),
            ("tumblr_api.queue",{"offset":"2","limit":"1","post_filter":"text"},{"offset":["2"],"limit":["1"],"filter":["text"]}),
            ("tumblr_api.notifications",{"notification_types":'["like","follow"]',"rollups":"false","omit_post_ids":'["123","456"]'},{"types[0]":["like"],"types[1]":["follow"],"rollups":["false"],"omit_post_ids[0]":["123"],"omit_post_ids[1]":["456"]}),
            ("tumblr_api.notes",{"target":"source:123","notes_mode":"conversation","before":"1595527574000000"},{"id":["123"],"mode":["conversation"],"before_timestamp":["1595527574000000"]}),
        ]
        for action,fields,expected in cases:
            with self.subTest(action=action):
                result=perform(a,action,fields)
                self.assertEqual(parse_qs(urlsplit(t.calls[-1]).query),expected)
                if action=="tumblr_api.queue":
                    self.assertEqual(result["view"]["next_fields"],{**fields,"offset":"3"})
        before=list(t.calls)
        for action,fields in [
            ("tumblr_api.user_likes",{"before":"100","offset":"0"}),
            ("tumblr_api.blog_likes",{"target":"source","after":"100","before":"101"}),
            ("tumblr_api.blocks",{"limit":"21"}),
            ("tumblr_api.notifications",{"notification_types":'["invented"]'}),
            ("tumblr_api.notes",{"target":"source:123","notes_mode":"unknown"}),
        ]:
            with self.assertRaises(ValueError):perform(a,action,fields)
        self.assertEqual(t.calls,before)

    def test_next_cursor_never_uses_remote_url_or_post_publish_time(self):
        class CursorTransport(Transport):
            def get(self,path,bearer):
                if "/user/likes?" not in path:return super().get(path,bearer)
                self.calls.append(path)
                return {"meta":{"status":200},"response":{"liked_posts":[{"id_string":"123","timestamp":999,"summary":"fixture"}],"_links":{"next":{"href":"https://untrusted.invalid/?before=1","query_params":{"before":800}}}}}
        t=CursorTransport()
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        fields={"before":"1000","limit":"1"}
        result=perform(a,"tumblr_api.user_likes",fields)
        self.assertEqual(result["view"]["next_fields"],{**fields,"before":"800"})
        perform(a,"tumblr_api.user_likes",result["view"]["next_fields"])
        self.assertTrue(t.calls[-1].startswith("/v2/user/likes?"))
        self.assertNotIn("untrusted",str(t.calls))
        self.assertIsNone(perform(a,"tumblr_api.user_likes",{"before":"800"})["view"]["next_fields"])

    def test_legacy_post_format_and_note_tags(self):
        class FormatTransport(Transport):
            def get(self,path,bearer):
                if path.endswith("post_format=legacy"):
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"id":"123","blog_name":"source","type":"photo","reblog_key":"private"}}
                if "mode=reblogs_with_tags" in path:
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"notes":[{"type":"reblog","timestamp":100,"blog_name":"source","tags":["tag-a","tag-b"]}]}}
                return super().get(path,bearer)
        t=FormatTransport()
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=perform(a,"tumblr_api.post",{"target":"source:123","post_format":"legacy"})
        self.assertIn("photo",str(result))
        self.assertNotIn("reblog_key",str(result))
        result=perform(a,"tumblr_api.notes",{"target":"source:123","notes_mode":"reblogs_with_tags"})
        self.assertEqual(result["view"]["rows"][0]["title"],"tag-a, tag-b")


class ExplicitRelationshipAndTagTests(unittest.TestCase):
    def reader(self,t):
        return TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")

    def test_relationship_exact_offset_and_provider_total(self):
        from urllib.parse import urlsplit,parse_qs
        class Pages(Transport):
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                self.calls.append(path)
                key="users" if "/followers?" in path else "blogs"
                return {"meta":{"status":200},"response":{"total_"+key:5,key:[{"name":"other","updated":100}]}}
        t=Pages();a=self.reader(t)
        for action,args in (("tumblr_api.blog_followers",{"target":"source"}),("tumblr_api.user_following",{})):
            fields={**args,"offset":"2","limit":"1"}
            v=perform(a,action,fields)["view"]
            self.assertEqual(parse_qs(urlsplit(t.calls[-1]).query),{"offset":["2"],"limit":["1"]})
            self.assertEqual(v["next_fields"],{**fields,"offset":"3"})
            self.assertTrue(v["partial"])
            self.assertEqual(v["provider_total"],5)
            self.assertEqual(v["rows"][0]["name"],"other")
        before=list(t.calls)
        with self.assertRaises(ValueError):perform(a,"tumblr_api.user_following",{"limit":"21"})
        self.assertEqual(t.calls,before)

    def test_tag_conditions_candidate_scope_and_featured_boundary(self):
        from urllib.parse import urlsplit,parse_qs
        class Tags(Transport):
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                self.calls.append(path)
                return {"meta":{"status":200},"response":[
                    {"id_string":"123","blog_name":"source","state":"published","type":"text","timestamp":100,"featured_timestamp":800,"summary":"public","reblog_key":"never-show"},
                    {"id_string":"124","blog_name":"source","state":"private","type":"text","timestamp":90,"featured_timestamp":700,"summary":"private"}]}
        t=Tags();a=self.reader(t)
        with app(adapters={"tumblr":a}) as (server,root,oauth):
            fields={"target":"art","before":"1000","limit":"2","post_filter":"raw"}
            v=perform(a,"tumblr_api.tagged",fields,server.httpd.discovery_store)["view"]
            self.assertEqual(parse_qs(urlsplit(t.calls[-1]).query),{"tag":["art"],"before":["1000"],"limit":["2"],"filter":["raw"]})
            self.assertEqual(v["next_fields"],{**fields,"before":"700"})
            self.assertTrue(v["partial"])
            self.assertEqual(v["rows"][0]["candidate_id"],"source:123")
            self.assertNotIn("candidate_id",v["rows"][1])
            self.assertNotIn("never-show",str(v))
            self.assertEqual(server.httpd.discovery_store.candidate("source:123")["state"],"visible")
        before=list(t.calls)
        for fields in ({"target":"a\nb"},{"target":"art","limit":"21"},{"target":"art","post_filter":"html"}):
            with self.assertRaises(ValueError):perform(a,"tumblr_api.tagged",fields)
        self.assertEqual(t.calls,before)

    def test_invite_recipient_must_belong_to_current_user(self):
        class Multi(Transport):
            def get(self,path,bearer):
                if path=="/v2/user/info":
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"user":{"blogs":[{"name":"owner"},{"name":"secondary"}]}}}
                if path=="/v2/communities/sample/invitations/secondary.tumblr.com":
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"sender":{"name":"source"}}}
                return super().get(path,bearer)
        t=Multi();a=self.reader(t)
        r=perform(a,"tumblr_api.community_invite_status",{"target":"sample","member_blog":"secondary"})
        self.assertIn("secondary",str(r))
        self.assertEqual(t.calls[-1],"/v2/communities/sample/invitations/secondary.tumblr.com")
        with self.assertRaisesRegex(ValueError,"oauth_owner_not_verified"):
            perform(a,"tumblr_api.community_invite_status",{"target":"sample","member_blog":"stranger"})
        self.assertEqual(t.calls[-1],"/v2/user/info")


class FullDetailProjectionTests(unittest.TestCase):
    def test_post_content_and_safe_community_details(self):
        class Details(Transport):
            def get(self,path,bearer):
                if path=="/v2/user/info":return super().get(path,bearer)
                self.calls.append(path)
                if path.startswith("/v2/blog/source.tumblr.com/posts/123"):
                    data={"id":"123","blog_name":"source","state":"draft","tags":["first","second"],
                          "reblog_key":"DO_NOT_EXPOSE","anonymous_email":"private@example.com",
                          "content":[{"type":"text","text":"a"*650},{"type":"image","alt_text":"alt",
                                      "media":[{"type":"image/png","url":"https://example.org/a.png?token=private-token","width":10,"height":20}]}]}
                else:
                    data={"name":"sample","title":"title","uuid":"t:abc","about":"b"*700,
                          "guidelines":["one","two"],"can_edit":True,"member_count":12,
                          "settings":{"invite_links_enabled":True},"invite_link":"https://www.tumblr.com/join/private-invite",
                          "handle_next_change_ts":1800000000}
                return {"meta":{"status":200},"response":data}
        t=Details();a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        post=perform(a,"tumblr_api.post",{"target":"source:123"})["view"]
        parts=[r["value"] for r in post["rows"] if r["label"].startswith("ブロック 1 本文")]
        self.assertEqual("".join(parts),"a"*650)
        self.assertIn("alt",str(post))
        for secret in ("DO_NOT_EXPOSE","private@example.com","private-token"):
            self.assertNotIn(secret,str(post))
        community=perform(a,"tumblr_api.community_info",{"target":"sample"})["view"]
        self.assertEqual(community["rows"][0]["uuid"],"t:abc")
        self.assertEqual("".join(r["value"] for r in community["rows"] if r["name"].startswith("概要")),"b"*700)
        self.assertIn("two",str(community))
        edit=perform(a,"tumblr_api.community_info",{"target":"sample","community_context":"edit"})["view"]
        self.assertIn("1800000000",str(edit))
        self.assertNotIn("private-invite",str(edit))


class OfficialPageCompletenessTests(unittest.TestCase):
    def test_member_roles_and_nonempty_page_are_not_reported_complete(self):
        class Pages(Transport):
            def get(self,path,bearer):
                if path.startswith("/v2/communities/sample/members?"):
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"members":[
                        {"name":"member","joined_ts":100,"is_admin":True,"is_moderator":False,
                         "is_following_you":True,"followed":False,"is_mutual":False}
                    ] if "page=1" in path else []}}
                return super().get(path,bearer)
        t=Pages()
        a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture")
        first=perform(a,"tumblr_api.community_members",{"target":"sample","member_filter":"admin"})["view"]
        self.assertTrue(first["partial"])
        self.assertEqual(first["rows"][0]["is_admin"],"はい")
        self.assertEqual(first["rows"][0]["is_moderator"],"いいえ")
        self.assertEqual(first["rows"][0]["date"],"100")
        self.assertEqual(first["next_fields"],{"target":"sample","member_filter":"admin","page":"2"})
        last=perform(a,"tumblr_api.community_members",first["next_fields"])["view"]
        self.assertFalse(last["partial"])
        self.assertIsNone(last["next_fields"])

    def test_blog_following_and_likes_respect_documented_totals_on_short_page(self):
        class Pages(Transport):
            def get(self,path,bearer):
                if "/following?" in path or "/likes?" in path:
                    self.calls.append(path)
                    payload={"total_blogs":5,"blogs":[{"name":"other"}]} if "/following?" in path else {"liked_count":5,"liked_posts":[{"id_string":"123"}]}
                    return {"meta":{"status":200},"response":payload}
                return super().get(path,bearer)
        t=Pages();a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture")
        for action in ("tumblr_api.blog_following","tumblr_api.blog_likes"):
            fields={"target":"source","limit":"3","offset":"1"}
            view=perform(a,action,fields)["view"]
            self.assertTrue(view["partial"])
            self.assertEqual(view["next_fields"],{**fields,"offset":"2"})
    def test_draft_continuation_is_partial_until_cursor_exhausted(self):
        t=Transport();a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture")
        v=perform(a,"tumblr_api.drafts",{})["view"]
        self.assertTrue(v["partial"])
        self.assertEqual(v["next_fields"],{"before_id":"123"})


class OfficialFeedCompositionTests(unittest.TestCase):
    def test_feed_candidates_exact_scope_and_no_private_reuse(self):
        class Feed(Transport):
            def get(self,path,bearer):
                if "/likes?" in path or "/dashboard?" in path:
                    self.calls.append(path)
                    items=[{"id_string":"123","blog_name":"source","state":"published","type":"video","summary":"new","reblog_key":"secret"},
                           {"id_string":"124","blog_name":"source","state":"private","type":"video","summary":"private"},
                           {"id_string":"125","type":"video","summary":"unknown"}]
                    return {"meta":{"status":200},"response":{"liked_posts":items,"posts":items,"liked_count":3}}
                return super().get(path,bearer)
        t=Feed();a=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture")
        with app(adapters={"tumblr":a}) as (server,root,oauth):
            from tests.assistant_acceptance_support import candidate
            candidate(server.httpd.discovery_store,blog="source",post="124")
            for action in ("tumblr_api.dashboard","tumblr_api.user_likes","tumblr_api.blog_likes"):
                fields={"target":"source"} if action=="tumblr_api.blog_likes" else {}
                view=perform(a,action,fields,server.httpd.discovery_store)["view"]
                self.assertEqual(view["rows"][0]["candidate_id"],"source:123")
                self.assertNotIn("candidate_id",view["rows"][1])
                self.assertNotIn("candidate_id",view["rows"][2])
                self.assertNotIn("secret",str(view))
            self.assertEqual(server.httpd.discovery_store.candidate("source:124")["state"],"unavailable")
            first=request(server,message="Tumblrダッシュボードの投稿を見る")
            self.assertEqual(first["state"],"completed",first)
            result=request(server,message="その中からリブログ候補を見せて",request_id=first["context_id"])
            self.assertEqual([r["candidate_id"] for r in result["views"][-1]["rows"]],["source:123"])
            self.assertFalse(result["executed"])

    def test_blog_posts_short_page_keeps_explicit_total_continuation(self):
        class Posts(Transport):
            def get(self,path,bearer):
                if "/posts?" in path:
                    self.calls.append(path)
                    return {"meta":{"status":200},"response":{"blog":{"name":"source"},"total_posts":5,"posts":[{"id_string":"123","state":"published"}]}}
                return super().get(path,bearer)
        a=TumblrReadAdapter("owner","unused",transport=Posts(),token_provider=lambda:"fixture")
        view=perform(a,"tumblr_api.blog_posts",{"target":"source","limit":"3","offset":"1"})["view"]
        self.assertTrue(view["partial"])
        self.assertEqual(view["next_fields"],{"target":"source","limit":"3","offset":"2"})
