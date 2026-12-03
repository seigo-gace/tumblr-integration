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
            self.assertEqual(execute(self,server,"library.06")["view"]["index"],0)
            self.assertEqual(execute(self,server,"library.07",query="art fixture")["view"]["data"]["total"],1)
            execute(self,server,"library.08",candidate_id="source:123")
            item=library.selected(["source:123"])["items"][0]
            self.assertTrue(item["seen"])
            self.assertFalse(item["favorite"] or item["watch_later"])
            failed=operation(server,"library.04",candidate_id="missing:1")
            self.assertEqual(failed["state"],"failed")
            for action in ("analytics.01","analytics.02","analytics.03"):
                result=execute(self,server,action)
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
