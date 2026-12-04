"""Campaign and referral module functional acceptance, synthetic ledger only.
No actual campaign, public post, recipient or participant is used.
"""
import time
import unittest
from contextlib import closing
from tests.assistant_acceptance_support import app,execute,operation,request
from tumblrkit.assistant import ScriptedProvider
from tumblrkit.campaign_runtime import CampaignContest,GateEligibility
from tumblrkit.core import connect
from tumblrkit.gate_entry_runtime import GateEntry,deliver_authorized_notice
from tumblrkit.referral_runtime import ReferralManager
from tumblrkit.telegram_bridge_client import LocalTelegramOwner

class CampaignReferralAcceptance(unittest.TestCase):
    def test_campaign_referral_and_remaining_analytics_through_actual_owners(self):
        provider=ScriptedProvider("openrouter",{"action":"publisher.01","fields":{"text":"架空の検証用案内"}},paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            notices={}
            links={}
            key=root/"fixture-key";key.write_text("x"*40)
            def transport(p):
                a=p["action"]
                if a=="campaign_capabilities":return {"verified":True,"contract":"tumblr-gate-v1"}
                if a=="member":return {"verified":p["user_id"] in ("41","42","43")}
                if a=="entry_link":
                    links[p["link_id"]]=p["destination"]
                    return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+p["link_id"]}
                if a=="winner_dm":
                    self.assertNotIn(p["operation_key"],notices)
                    notices[p["operation_key"]]=p
                    return {"verified":True,"message_id":"91"}
                if a=="winner_readback":return {"verified":p["operation_key"] in notices,"message_id":"91"}
                raise AssertionError(a)
            tg=LocalTelegramOwner(key,transport=transport)
            server.assistant.bridge.adapters["telegram"]=tg
            dbpath=str(server.httpd.draft_store.path)
            now=int(time.time())
            terms={"campaign_id":"fixture","deadline":now+3600,"winners":1,
                   "claim_seconds":60,"gate_topic_id":"100","entry_mode":"既存会員も対象"}
            created=execute(self,server,"campaign.01",prize="検証用賞品",**terms)
            self.assertEqual(created["view"]["metrics"][1]["value"],1)
            self.assertEqual(created["next_context"]["campaign_id"],"fixture")
            copy=execute(self,server,"campaign.02",campaign_id="fixture")
            self.assertEqual(copy["view"]["kind"],"draft_cards")
            card=copy["view"]["cards"][0]["data"]
            self.assertEqual(card["text"],server.httpd.draft_store.get(card["draft_id"])["text"])
            self.assertTrue(any("架空の検証用案内" in d["text"] for d in server.httpd.draft_store.list()))
            terms["deadline"]=now+7200
            execute(self,server,"campaign.03",**terms)
            execute(self,server,"campaign.06",campaign_id="fixture",deadline=now+3600)
            with closing(connect(dbpath)) as db:
                owner=CampaignContest(db,eligibility=GateEligibility(db,tg))
                self.assertEqual(owner.list_campaigns()[0]["deadline"],now+3600)
                for user in ("41","42"):
                    owner.enter("fixture",user)
            self.assertEqual(execute(self,server,"campaign.04",campaign_id="fixture")["view"]["total"],2)
            audit=execute(self,server,"campaign.05",campaign_id="fixture")
            self.assertEqual([x["status"] for x in audit["view"]["rows"]],["verified","verified"])
            premature=operation(server,"campaign.07",campaign_id="fixture")
            self.assertEqual(premature["state"],"confirmation_required")
            self.assertEqual(request(server,confirm=True,request_id=premature["request_id"])["state"],"failed")
            # Only synthetic clock data is adjusted, never a production deadline.
            with closing(connect(dbpath)) as db:
                with db:db.execute("UPDATE campaign_contests SET deadline=? WHERE campaign_id='fixture'",(now-1,))
            draw=execute(self,server,"campaign.07",campaign_id="fixture")
            self.assertEqual(draw["view"]["total"],1)
            winner=draw["view"]["rows"][0]["name"]
            queued=execute(self,server,"campaign.08",campaign_id="fixture")
            self.assertFalse(queued["executed"])
            self.assertEqual(notices,{})
            with closing(connect(dbpath)) as db:
                result=deliver_authorized_notice(db,tg)
                self.assertTrue(result["verified"])
                self.assertEqual(next(iter(notices.values()))["user_id"],winner)
                self.assertIsNone(deliver_authorized_notice(db,tg))
            self.assertEqual(len(notices),1)
            self.assertEqual(execute(self,server,"campaign.09",campaign_id="fixture")["view"]["total"],1)
            with closing(connect(dbpath)) as db:
                with db:db.execute("UPDATE campaign_entries SET claim_deadline=? WHERE campaign_id='fixture' AND status='winner'",(now-1,))
            expiry=execute(self,server,"campaign.09",campaign_id="fixture")
            self.assertIn("受取期限切れ",[x["status"] for x in expiry["view"]["rows"]])
            promoted=execute(self,server,"campaign.10",campaign_id="fixture")
            self.assertEqual(promoted["view"]["total"],1)
            self.assertNotEqual(promoted["view"]["rows"][0]["name"],winner)
            for action in ("campaign.12","analytics.07"):
                self.assertGreaterEqual(execute(self,server,action,campaign_id="fixture")["view"]["total"],3)
            execute(self,server,"campaign.11",campaign_id="fixture")
            with closing(connect(dbpath)) as db:
                self.assertEqual(db.execute("SELECT state FROM campaign_contests WHERE campaign_id='fixture'").fetchone(),("closed",))
            execute(self,server,"campaign.01",campaign_id="refer",prize="検証用紹介",deadline=now+3600,winners=1,claim_seconds=60,gate_topic_id="100",entry_mode="既存会員も対象")
            execute(self,server,"referral.04",campaign_id="refer",name="検証用紹介",gate_topic_id="100")
            execute(self,server,"referral.06",campaign_id="refer",threshold=1,reward="検証用特典")
            execute(self,server,"referral.01",campaign_id="refer",referrer_id="41")
            execute(self,server,"referral.02",campaign_id="refer",referrer_id="41")
            execute(self,server,"referral.03",campaign_id="refer",source_post_id="fixture-source",destination="なし")
            self.assertGreaterEqual(len(links),2)
            with closing(connect(dbpath)) as db:
                manager=ReferralManager(db,gate=GateEligibility(db,tg))
                code=manager.report("refer")["referrers"][0]["referral_code"]
                manager.confirm("refer","43",code)
            self.assertIn("紹介成立記録",execute(self,server,"referral.05",campaign_id="refer",member_id="43")["text"])
            self.assertEqual(execute(self,server,"referral.07",campaign_id="refer")["view"]["rows"][0]["status"],"付与済み")
            self.assertEqual(execute(self,server,"referral.08",campaign_id="refer")["view"]["rows"][0]["value"],1)
            self.assertEqual(execute(self,server,"analytics.08",campaign_id="refer")["view"]["rows"][0]["value"],1)
            execute(self,server,"referral.09",campaign_id="refer",referrer_id="41")
            with closing(connect(dbpath)) as db:
                self.assertEqual(ReferralManager(db).report("refer")["referrers"][0]["status"],"revoked")
