import time
import unittest
from tests.assistant_acceptance_support import app,execute,operation,request,candidate
from tests.test_engagement_runtime import Reader,Writer,Budget
from tumblrkit.engagement_runtime import EngagementAdapter
from tumblrkit.tumblr_read import TumblrReadAdapter

class DiscoveryEngagementAcceptance(unittest.TestCase):
    def test_discovery_01_to_07_actual_store_and_reader(self):
        class Transport:
            def __init__(self):self.calls=[]
            def get(self,path,bearer):
                self.calls.append(path)
                if "/followers?" in path:
                    payload={"total_users":1,"users":[{"name":"source","url":"https://source.tumblr.com"}]}
                elif "/following?" in path:
                    payload={"total_blogs":1,"blogs":[{"name":"source","url":"https://source.tumblr.com"}]}
                elif "/tagged?" in path:
                    payload=[{"blog_name":"source","id_string":"123","post_url":"https://source.tumblr.com/post/123",
                              "summary":"art fixture","type":"text","timestamp":int(time.time()),"tags":["art","night"],"note_count":7}]
                else:raise AssertionError(path)
                return {"meta":{"status":200},"response":payload}
        with app() as (server,root,oauth):
            transport=Transport()
            reader=TumblrReadAdapter("owner",oauth/"token",transport=transport,token_provider=lambda:"fixture-token")
            server.assistant.bridge.adapters["tumblr"]=reader
            store=server.httpd.discovery_store
            for action,fields in (("discovery.01",{"target":"art"}),("discovery.02",{}),("discovery.03",{}),
                                  ("discovery.04",{"target":"art"}),("discovery.05",{"target":"night"})):
                result=execute(self,server,action,**fields)
                self.assertTrue(result["view"]["rows"],result)
                if action!="discovery.01":
                    self.assertEqual(result["next_action_id"],action)
                    self.assertEqual(result["next_context"]["target"],{"discovery.02":"followers","discovery.03":"following","discovery.04":"related:art","discovery.05":"tag:night"}[action])
            self.assertEqual(len(transport.calls),5)
            self.assertEqual(store.count_candidates("tag:art"),1)
            self.assertEqual(store.count_blogs("following:following"),1)
            self.assertEqual(store.count_blogs("followers:followers"),1)
            self.assertEqual(store.count_candidates("related:art"),1)
            self.assertEqual(store.count_candidates("tag:night"),1)
            bad=operation(server,"discovery.06",target="source",mode="不明")
            self.assertEqual(bad["state"],"failed")
            self.assertNotIn("source",store.excluded_blogs())
            execute(self,server,"discovery.06",target="source",mode="登録")
            self.assertIn("source",store.excluded_blogs())
            execute(self,server,"discovery.06",target="source",mode="解除")
            self.assertNotIn("source",store.excluded_blogs())
            execute(self,server,"discovery.07",target="art")
            self.assertEqual(len(transport.calls),5)

    def test_engagement_01_to_07_real_adapter_receipts(self):
        with app() as (server,root,oauth):
            store=server.httpd.discovery_store
            candidate(store)
            reader=Reader()
            writer=Writer(reader)
            engagement=EngagementAdapter("owner",store,lambda:"valid-owner-token",reader,Budget(),writer)
            server.assistant.bridge.adapters["engagement"]=engagement
            execute(self,server,"engagement.02",candidate_id="source:123",comment="fixture comment")
            self.assertEqual(server.httpd.draft_store.list()[0]["text"],"fixture comment")
            self.assertEqual(writer.calls,[])
            self.assertEqual(execute(self,server,"engagement.04")["view"]["total"],1)
            for action,target in (("engagement.01","source:123"),("engagement.03","source:123"),("engagement.05","source")):
                result=execute(self,server,action,target=target)
                self.assertTrue(result["executed"])
            self.assertEqual(len(writer.calls),3)
            self.assertTrue(reader.liked and reader.followed)
            history=execute(self,server,"engagement.06")
            self.assertEqual(history["view"]["total"],3)
            execute(self,server,"engagement.07",engagement_action="like",target="source:123")
            self.assertFalse(reader.liked)
            self.assertEqual(len(writer.calls),4)
            self.assertTrue(any(x["undone"] for x in engagement.history()["items"] if x["action"]=="engagement.like"))
