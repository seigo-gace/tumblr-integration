import json
import os
import unittest
from urllib.parse import parse_qs,urlsplit
from tests.assistant_acceptance_support import app,execute,operation,request,candidate
from tests.test_account_runtime import FakeTransport
from tests.test_app_serve import fetch,TOKEN
from tumblrkit.account_runtime import OwnerOAuth
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.follower_analytics import FollowerAnalytics

class AccountLibraryAnalyticsAcceptance(unittest.TestCase):
    def test_account_01_to_06_through_authenticated_assistant(self):
        with app() as (server,root,oauth):
            for name,value in (("consumer-key","fixture-consumer-key"),("client-secret","fixture-client-secret")):
                path=oauth/name
                path.write_text(value)
                os.chmod(path,0o600)
            transport=FakeTransport(("owner",))
            owner=OwnerOAuth(oauth,"owner",transport)
            server.httpd.owner_oauth=owner
            self.assertIn("未連携",execute(self,server,"account.01")["text"])
            for action in ("account.02","account.03"):
                result=operation(server,action)
                self.assertEqual(result["state"],"confirmation_required",result)
                done=request(server,confirm=True,request_id=result["request_id"])
                self.assertEqual(done["state"],"completed",done)
                url=done["text"].splitlines()[-1]
                state=parse_qs(urlsplit(url).query)["state"][0]
                self.assertFalse(owner.status()["provider_verified"])
                owner.callback("state="+state+"&code=fixture-code")
                self.assertTrue(owner.status()["connected"])
            self.assertIn("保存済み",execute(self,server,"account.01")["text"])
            self.assertIn("承諾あり",execute(self,server,"account.04")["text"])
            self.assertIn("確認済み",execute(self,server,"account.05")["text"])
            before=operation(server,"account.06")
            self.assertEqual(before["state"],"confirmation_required")
            self.assertTrue(owner.status()["connected"])
            self.assertEqual(request(server,confirm=True,request_id=before["request_id"])["state"],"completed")
            self.assertFalse(owner.status()["connected"])
            self.assertEqual(len(transport.posts),2)

    def test_library_01_to_08_and_analytics_local_results(self):
        class Reader:
            def get(self,path,bearer):
                assert path=="/v2/user/info"
                return {"meta":{"status":200},"response":{"user":{"blogs":[{"name":"owner","followers":23}]}}}
        with app() as (server,root,oauth):
            store=server.httpd.discovery_store
            library=server.httpd.library
            reader=TumblrReadAdapter("owner",oauth/"token",transport=Reader(),token_provider=lambda:"fixture-token")
            server.assistant.bridge.adapters["tumblr"]=reader
            server.assistant.bridge.adapters["analytics"].owner_blog="owner"
            candidate(store,media=[{"type":"image","url":"https://64.media.tumblr.com/a.png"}])
            self.assertEqual(execute(self,server,"library.01")["view"]["data"]["total"],1)
            self.assertEqual(execute(self,server,"library.02",candidate_id="source:123")["view"]["item"]["candidate_id"],"source:123")
            for action,field in (("library.03","seen"),("library.04","favorite"),("library.05","watch_later")):
                execute(self,server,action,candidate_id="source:123")
                self.assertTrue(library.selected(["source:123"])["items"][0][field])
            library.progress("source:123",0)
            resumed=execute(self,server,"library.06")
            self.assertEqual(resumed["view"]["index"],0)
            self.assertEqual(resumed["next_context"]["candidate_id"],"source:123")
            self.assertEqual(execute(self,server,"library.07",query="art fixture")["view"]["data"]["total"],1)
            execute(self,server,"library.08",candidate_id="source:123")
            item=library.selected(["source:123"])["items"][0]
            self.assertTrue(item["seen"])
            self.assertFalse(item["favorite"] or item["watch_later"])
            failed=operation(server,"library.04",candidate_id="missing:1")
            self.assertEqual(failed["state"],"failed")
            for action in ("analytics.01","analytics.02","analytics.03"):
                result=execute(self,server,action)
                self.assertEqual(result["next_action_id"],action)
                self.assertEqual(result["next_context"],{"period":{"analytics.01":"today","analytics.02":"week","analytics.03":"month"}[action]})
                self.assertTrue(result["view"]["rows"])
                self.assertEqual(result["view"]["rows"][0]["value"],"1")
            compare=execute(self,server,"analytics.04",period="week")
            self.assertEqual(compare["view"]["rows"][0]["value"],1)
            FollowerAnalytics(reader,store).snapshot()
            self.assertEqual(execute(self,server,"analytics.05")["view"]["rows"][0]["value"],23)
            self.assertEqual(execute(self,server,"analytics.06",candidate_id="source:123")["view"]["rows"][1]["value"],7)
            for action in ("analytics.09","analytics.10"):
                self.assertEqual(execute(self,server,action)["view"]["kind"],"records")
            report=execute(self,server,"analytics.11",period="week")
            self.assertEqual(report["view"]["kind"],"analytics_download")
            status,raw,_=fetch("http://127.0.0.1:"+str(server.port)+"/analytics/report?period=week",TOKEN)
            self.assertEqual(status,200)
            self.assertGreater(len(raw),20)

    def test_five_goal_shortcuts_and_campaign_bound_referral(self):
        from contextlib import closing
        from tumblrkit.core import connect,create_campaign
        from tumblrkit.campaign_runtime import CampaignContest
        import time
        class Read:
            def get(self,path,bearer):
                assert "/followers?" in path
                return {"meta":{"status":200},"response":{"total_users":1,"users":[{"name":"source","url":"https://source.tumblr.com"}]}}
        with app() as (server,root,oauth):
            server.assistant.bridge.adapters["tumblr"]=TumblrReadAdapter("owner",oauth/"token",transport=Read(),token_provider=lambda:"fixture-token")
            store=server.httpd.discovery_store
            candidate(store,media=[{"type":"image","url":"https://64.media.tumblr.com/a.png"}])
            with closing(connect(str(server.httpd.draft_store.path))) as db:
                CampaignContest(db).create("shortcut-campaign","検証",deadline=int(time.time())+3600,winners=1)
                create_campaign(db,"shortcut-referral","検証",{})
            for goal,answer,action in (("巡回","フォロワー","tumblr.discover"),
                ("投稿","ショートカット下書き","publisher.01"),
                ("キャンペーン","shortcut-campaign","campaign.04"),
                ("集計",None,"analytics.get_summary"),("メディア",None,"media.01")):
                first=request(server,goals=[goal])
                if answer is not None:
                    self.assertEqual(first["state"],"input_required",(goal,first))
                    first=request(server,message=answer,request_id=first["request_id"])
                self.assertEqual(first["state"],"completed",(goal,first))
                self.assertEqual(first["action"],action)
            self.assertEqual(request(server,goals=["紹介"])["state"],"invalid_goals")
            scoped=execute(self,server,"referral.08",campaign_id="shortcut-campaign")
            self.assertEqual(scoped["next_context"]["campaign_id"],"shortcut-campaign")
            rejected=request(server,message="付与履歴を見る\n企画ID: shortcut-referral")
            self.assertEqual(rejected["state"],"failed",rejected)
            self.assertIn("referral_campaign_required",rejected["text"])
            self.assertEqual(server.httpd.draft_store.list()[0]["text"],"ショートカット下書き")
            self.assertEqual(store.count_blogs("followers:followers"),1)
            pending=request(server,goals=["投稿"])
            self.assertEqual(pending["state"],"input_required")
            aborted=request(server,abort=True,request_id=pending["request_id"])
            self.assertEqual(aborted["state"],"aborted")
            self.assertEqual(len(server.httpd.draft_store.list()),1)

    def test_ordered_composite_operations_and_failure_stops_following_mutation(self):
        from tumblrkit.action_catalog import BY_ID
        with app() as (server,root,oauth):
            candidate(server.httpd.discovery_store)
            candidate(server.httpd.discovery_store,post="124")
            lib=server.httpd.library
            first=request(server,message="\n".join((BY_ID["library.03"].name,"候補ID: source:123",
                BY_ID["library.04"].name,"候補ID: source:124",BY_ID["library.01"].name)))
            self.assertEqual(first["state"],"completed",first)
            rows={r["candidate_id"]:r for r in lib.selected(["source:123","source:124"])["items"]}
            self.assertTrue(rows["source:123"]["seen"])
            self.assertFalse(rows["source:123"]["favorite"])
            self.assertTrue(rows["source:124"]["favorite"])
            self.assertEqual(first["view"]["data"]["total"],2)
            bad=request(server,message="\n".join((BY_ID["library.03"].name,"候補ID: missing:1",
                BY_ID["library.05"].name,"候補ID: source:123")))
            self.assertEqual(bad["state"],"input_required",bad)
            self.assertEqual(bad["operation_state"],"failed")
            self.assertEqual(bad["remaining_operations"],1)
            self.assertFalse(lib.selected(["source:123"])["items"][0]["watch_later"])
            stopped=request(server,abort=True,request_id=bad["request_id"])
            self.assertEqual(stopped["state"],"aborted")
            self.assertFalse(lib.selected(["source:123"])["items"][0]["watch_later"])
