import tempfile
import unittest
from pathlib import Path
from tumblrkit.core import connect,create_campaign
from tumblrkit.campaign_runtime import CampaignContest
from tumblrkit.referral_runtime import ReferralManager
from tumblrkit.gate_entry_runtime import GateEntry,bind_referral_topic,deliver_notice
from tumblrkit.telegram_bridge_client import LocalTelegramOwner

class GateEntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=connect(str(Path(self.tmp.name)/"ledger.sqlite"))
        self.addCleanup(self.db.close)
        self.key=Path(self.tmp.name)/"key";self.key.write_text("x"*40)
        self.calls=[];self.allowed=False;self.events=[];self.messages={}
        self.owner=LocalTelegramOwner(self.key,transport=self.transport)
    def transport(self,p):
        self.calls.append(p)
        a=p["action"]
        if a=="campaign_capabilities":return {"verified":True,"contract":"tumblr-gate-v1"}
        if a=="entry_link":return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+p["link_id"]}
        if a=="entry_events":return {"verified":True,"events":[e for e in self.events if int(e["seq"])>int(p["after"])]}
        if a=="member":return {"verified":self.allowed}
        if a=="winner_dm":
            self.messages[p["operation_key"]]=(p["user_id"],"27")
            return {"verified":True,"message_id":"27"}
        if a=="winner_readback":
            saved=self.messages.get(p["operation_key"])
            return {"verified":True,"message_id":saved[1]} if saved and saved[0]==p["user_id"] else {"verified":False}
        raise AssertionError(a)
    def test_entry_receipt_is_not_membership_then_actual_gate_result_credits_once(self):
        create_campaign(self.db,"ref","紹介",{1:"特典"})
        bind_referral_topic(self.db,self.owner,"ref","100")
        code=ReferralManager(self.db).issue("ref","42")["referral_code"]
        sync=GateEntry(self.db,self.owner)
        link=sync.prepare("ref","referral:"+code,code)
        self.assertTrue(link["public_url"].startswith("https://t.me/"))
        self.events=[{"seq":"1","user_id":"43","opened_at":1000}]
        sync.sync_once()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM memberships").fetchone()[0],0)
        self.allowed=True
        self.db.execute("UPDATE gate_entry_inbox SET checked_at=0")
        self.db.commit()
        sync.sync_once();sync.sync_once()
        self.assertEqual(self.db.execute("SELECT member_id,referrer_id FROM memberships").fetchall(),[("43","42")])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM grants").fetchone()[0],1)
    def test_contest_accepts_gate_entry_and_private_notice_only(self):
        import time
        now=int(time.time())
        contest=CampaignContest(self.db,clock=lambda:now)
        contest.create("contest","賞品",deadline=now+60,winners=1,gate_topic_id="100")
        self.allowed=True
        sync=GateEntry(self.db,self.owner);sync.prepare("contest","campaign-entry")
        self.events=[{"seq":"2","user_id":"43","opened_at":now}]
        sync.sync_once()
        self.assertEqual(len(contest.entries("contest")),1)
        contest.clock=lambda:now+61
        contest.draw("contest")
        event=contest.pending_notifications("contest")[0]["event_id"]
        self.assertTrue(deliver_notice(self.db,self.owner,"contest",event)["verified"])
        self.assertTrue(deliver_notice(self.db,self.owner,"contest",event)["verified"])
        self.assertEqual(len([p for p in self.calls if p["action"]=="winner_dm"]),1)
        self.assertFalse(any(p["action"]=="publish" for p in self.calls))
    def test_conflicting_visit_does_not_create_phantom_event_or_advance_cursor(self):
        create_campaign(self.db,"ref","紹介",{})
        bind_referral_topic(self.db,self.owner,"ref","100")
        sync=GateEntry(self.db,self.owner)
        link=sync.prepare("ref","post")["link_id"]
        self.events=[{"seq":"1","user_id":"43","opened_at":1000}]
        sync._receive(link,"100",0)
        self.events.append({"seq":"2","user_id":"43","opened_at":1001})
        with self.assertRaisesRegex(ValueError,"campaign_event_conflict"):
            sync._receive(link,"100",1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE kind='entry'").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_entry_inbox").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT cursor FROM gate_entry_links WHERE link_id=?",(link,)).fetchone()[0],1)
        self.events[-1]={"seq":"2","user_id":"44","opened_at":1001}
        sync._receive(link,"100",1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events WHERE kind='entry'").fetchone()[0],2)
        self.assertEqual(self.db.execute("SELECT cursor FROM gate_entry_links WHERE link_id=?",(link,)).fetchone()[0],2)

    def test_conversation_winner_notifications_bind_preview_and_use_real_outbox(self):
        import time
        from tumblrkit.assistant import Assistant
        from tumblrkit.conversation_ops import perform
        from tumblrkit.gate_entry_runtime import deliver_authorized_notice
        now=int(time.time())
        contest=CampaignContest(self.db,clock=lambda:now,eligibility=lambda *_:True)
        contest.create("contest","賞品",deadline=now+60,winners=2,gate_topic_id="100")
        contest.enter("contest","43")
        contest.enter("contest","44")
        contest.clock=lambda:now+61
        contest.draw("contest")
        self.allowed=True
        assistant=Assistant()
        assistant.catalog_perform=lambda action,payload:perform(action,payload,{"campaign_db":self.db,"telegram":self.owner})
        turn=assistant.turn("当選者へ通知\n企画ID: contest")
        self.assertEqual(turn["state"],"confirmation_required")
        self.assertIn("2件",turn["text"])
        self.assertEqual(len(turn["view"]["rows"]),2)
        self.assertIsNone(deliver_authorized_notice(self.db,self.owner))
        self.assertFalse(any(p["action"]=="winner_dm" for p in self.calls))
        confirmed=assistant.turn(confirm=True,request_id=turn["request_id"])
        self.assertEqual(confirmed["state"],"completed")
        self.assertFalse(confirmed["executed"])
        self.assertIn("送信完了ではありません",confirmed["text"])
        self.assertTrue(deliver_authorized_notice(self.db,self.owner)["verified"])
        self.assertTrue(deliver_authorized_notice(self.db,self.owner)["verified"])
        self.assertIsNone(deliver_authorized_notice(self.db,self.owner))
        sent=[p for p in self.calls if p["action"]=="winner_dm"]
        self.assertEqual({p["user_id"] for p in sent},{"43","44"})
        self.assertEqual(len(sent),2)
        self.assertEqual(CampaignContest(self.db).winner_notice_preview("contest")["verified"],2)
        self.assertFalse(any(p["action"]=="publish" for p in self.calls))

    def test_confirmed_winner_snapshot_refuses_changed_ledger(self):
        import time
        now=int(time.time())
        contest=CampaignContest(self.db,clock=lambda:now,eligibility=lambda *_:True)
        contest.create("contest","賞品",deadline=now+60,winners=2,gate_topic_id="100")
        contest.enter("contest","43");contest.enter("contest","44")
        contest.clock=lambda:now+61;contest.draw("contest")
        ids=contest.winner_notice_preview("contest")["notice_ids"]
        self.assertEqual(len(ids),2)
        self.allowed=True
        self.assertTrue(deliver_notice(self.db,self.owner,"contest",ids[0])["verified"])
        with self.assertRaisesRegex(ValueError,"campaign_notice_selection_changed"):
            contest.authorize_winner_notices("contest",ids)
        self.assertIsNone(contest.next_authorized_notice())
        self.assertEqual(len([p for p in self.calls if p["action"]=="winner_dm"]),1)

if __name__=="__main__":unittest.main()
