import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode,urlsplit,parse_qs
from http.client import HTTPConnection
from types import SimpleNamespace
from contextlib import closing

from tumblrkit import campaign_channels as c
from tumblrkit.campaign_runtime import CampaignContest
from tumblrkit.campaign_participant import public_url,submit_shipping
from tumblrkit.core import connect
from tumblrkit.gate_entry_runtime import GateEntry,deliver_notice
from tumblrkit.telegram_bridge_client import LocalTelegramOwner

UUIDS=["t:TestAccount"+str(i).zfill(10) for i in range(8)]
ALLOC={"tumblr":1,"telegram":1,"both":1}

class Provider:
    def __init__(self,subject=UUIDS[0],followed=True,duration=2):
        self.subject,self.followed,self.duration=subject,followed,duration
        self.calls=[]
    def get(self,path,bearer):
        self.calls.append((path,bearer))
        if path=="/v2/user/info":
            return {"meta":{"status":200},"response":{"user":{"blogs":[
                {"name":"example","primary":True,"uuid":self.subject}]}}}
        if path.startswith("/v2/blog/owner.tumblr.com/info?"):
            return {"meta":{"status":200},"response":{"blog":{
                "name":"owner","followed":self.followed,"duration_following_blog":self.duration}}}
        raise AssertionError(path)

class IntegratedChannelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=connect(str(Path(self.tmp.name)/"private.sqlite"));self.addCleanup(self.db.close)
        self.start=int(time.time())-10
        self.now=self.start+8
        self.deadline=self.start+120
        self.owner=CampaignContest(self.db,clock=lambda:self.now)
        self.now=self.start
        self.owner.create("multi","アロマキット",deadline=self.deadline,winners=3,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,
                          channel_quantities={"tumblr":1,"telegram":1,"both":2})
        self.now=self.start+8
        key=Path(self.tmp.name)/"key";key.write_text("x"*40)
        self.events={};self.join={};self.sent={}
        self.tg=LocalTelegramOwner(key,transport=self.transport)
        self.sync=GateEntry(self.db,self.tg)
    def transport(self,p):
        a=p["action"]
        if a=="campaign_capabilities":return {"verified":True,"contract":"tumblr-gate-v1"}
        if a=="entry_link":return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+p["link_id"]}
        if a=="campaign_share":return {"verified":True,"public_url":"https://t.me/GayBBS_bot?start=tc_"+p["link_id"],"share_url":"https://t.me/GayBBS_bot?start=cs_"+"A"*24}
        if a=="entry_events":return {"verified":True,"events":[x for x in self.events.get(p["link_id"],[]) if int(x["seq"])>int(p["after"])]}
        if a=="member":return {"verified":p["user_id"] in self.join}
        if a=="entry_join_status":
            joined=self.join.get(p["user_id"])
            if joined and joined[0]==p["link_id"]:
                return {"verified":True,"join_status":"verified","joined_at":joined[1]}
            return {"verified":False,"join_status":"existing"}
        if a=="winner_dm":
            self.sent[p["operation_key"]]=p
            return {"verified":True,"message_id":"50"}
        if a=="winner_readback":
            return {"verified":p["operation_key"] in self.sent,"message_id":"50"}
        raise AssertionError(a)
    def tumblr(self,subject,duration=2,followed=True):
        provider=Provider(subject,followed,duration)
        evidence=c.read_tumblr_identity(provider,"test-basic-token","owner",clock=lambda:self.now)
        self.assertEqual(len(provider.calls),2)
        return c.record_tumblr(self.db,"multi",evidence,self.now)
    def telegram(self,link,user,seq):
        self.events.setdefault(link,[]).append({"seq":str(seq),"user_id":user,"opened_at":self.now-2,"username":"TestMember"+user})
        self.join[user]=(link,self.now-1)
        cursor=self.db.execute("SELECT cursor FROM gate_entry_links WHERE link_id=?",(link,)).fetchone()[0]
        self.sync._receive(link,"100",cursor)
        self.sync._admit((link,seq,user,"100",None,"multi"),self.now)
    def test_optional_reblog_requires_exact_authenticated_published_post_and_window(self):
        self.owner.create("reblog","賞品",deadline=self.deadline,winners=3,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,
                          reblog_post_id="pending")
        public_url(self.db,"reblog")
        self.owner.configure_entry_terms("reblog",deadline=self.deadline,winners=3,claim_seconds=60,
            gate_topic_id="100",reblog_post_id="123")
        self.now+=3
        now=self.now
        class ReblogProvider(Provider):
            def get(inner,path,bearer):
                if path.startswith("/v2/blog/example.tumblr.com/posts/456?"):
                    inner.calls.append((path,bearer))
                    if getattr(inner,"missing",False):raise ValueError("tumblr_post_unavailable")
                    return {"meta":{"status":200},"response":inner.post}
                response=super(ReblogProvider,inner).get(path,bearer)
                if path.startswith("/v2/blog/owner.tumblr.com/info?"):
                    response["response"]["blog"]["uuid"]=UUIDS[7]
                return response
        provider=ReblogProvider()
        provider.post={"id_string":"456","blog":{"uuid":UUIDS[0]},"state":"published","timestamp":now-1,
                       "trail":[{"blog":{"uuid":UUIDS[7]},"post":{"id":"123"}}]}
        def verify():
            return c.read_tumblr_identity(provider,"test","owner",clock=lambda:now,target_post_id="123",reblog_id="456")
        self.assertFalse(c.record_tumblr(self.db,"reblog",c.read_tumblr_identity(provider,"test","owner",clock=lambda:now),now)["qualified"])
        for key,bad in (("state","draft"),("blog",{"uuid":UUIDS[1]}),("trail",[{"blog":{"uuid":UUIDS[7]},"post":{"id":"124"}}]),("timestamp",self.start-1)):
            good=provider.post[key];provider.post[key]=bad
            self.assertFalse(c.record_tumblr(self.db,"reblog",verify(),now)["qualified"])
            provider.post[key]=good
        provider.missing=True
        missing=verify()
        self.assertEqual(missing["subject"],UUIDS[0])
        self.assertEqual(c.record_tumblr(self.db,"reblog",missing,now)["reason"],"campaign_reblog_not_verified")
        self.assertEqual(self.owner.entries("reblog"),[])
        provider.missing=False
        self.assertTrue(c.record_tumblr(self.db,"reblog",verify(),now)["qualified"])
        self.assertEqual(self.db.execute("SELECT target_post_id,reblog_id FROM campaign_reblog_evidence WHERE campaign_id='reblog'").fetchone(),("123","456"))
        self.assertEqual(c.reblog_input("https://example.tumblr.com/post/456/title"),"456")
        with self.assertRaises(ValueError):c.reblog_input("https://example.com/post/456")
        with self.assertRaises(ValueError):self.owner.configure_entry_terms("reblog",deadline=self.deadline,winners=3,claim_seconds=60,gate_topic_id="100",reblog_post_id="124")

    def test_related_notice_verified_registration_and_union_admission(self):
        from tumblrkit.campaign_publication import register_related_notice
        from tumblrkit.publisher_runtime import PUBLISH_SCHEMA
        from tumblrkit.drafts import DraftStore
        from tumblrkit.campaign_participant import _reblog_field
        self.owner.create("related","賞品",deadline=self.deadline,winners=2,gate_topic_id="100",
            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},
            channel_draw_mode="channel_bonus",result_mode="self_check",reblog_post_id="123")
        url=public_url(self.db,"related")
        # A reblog must occur after this campaign was created, not merely
        # after the separate campaign constructed in setUp.
        self.now+=3
        now=self.now
        drafts=DraftStore(Path(self.tmp.name)/"private.sqlite")
        # Match the real owner app startup: DraftStore initializes its schema
        # when a connection is first opened, not in its constructor.
        with closing(drafts._connect()) as store:
            self.assertIsNotNone(store.execute("SELECT name FROM sqlite_master WHERE name='operation_drafts'").fetchone())
        self.db.executescript(PUBLISH_SCHEMA)
        def receipt(ident,post,body,state="verified"):
            with self.db:
                self.db.execute("INSERT INTO operation_drafts(id,text,updated,meta) VALUES(?,?,?,'')",(ident,body,now))
                self.db.execute("INSERT INTO tumblr_publish_receipts(draft_id,digest,state,post_id,updated_at) VALUES(?,?,?,?,?)",
                    (ident,DraftStore.publication_digest(body,""),state,post,now))
        receipt("apology","124","お詫び\n"+url)
        receipt("update","125","再応募\n"+url)
        receipt("unverified","126","お詫び\n"+url,"sent")
        receipt("wrong-link","127","お詫び\n"+url+"wrong")
        for bad in ("unverified","wrong-link"):
            with self.assertRaises(ValueError):register_related_notice(self.db,"related",bad,"apology","owner",now)
        with self.assertRaises(ValueError):register_related_notice(self.db,"related","apology","apology","other",now)
        self.assertEqual(register_related_notice(self.db,"related","apology","apology","owner",now)["post_id"],"124")
        register_related_notice(self.db,"related","update","application_update","owner",now)
        register_related_notice(self.db,"related","apology","apology","owner",now)
        allocation=c.terms(self.db,"related")
        self.assertEqual(c.eligible_reblog_targets(allocation),("123","124","125"))
        self.assertIn("/post/124",_reblog_field(allocation))
        self.assertIn("/post/125",_reblog_field(allocation))
        class RelatedProvider(Provider):
            def get(inner,path,bearer):
                if "/notes?" in path:
                    inner.calls.append((path,bearer))
                    target=parse_qs(urlsplit(path).query)["id"][0]
                    if target=="123" and getattr(inner,"fail_original",False):raise ValueError("tumblr_post_unavailable")
                    match=getattr(inner,"target","124")
                    return {"meta":{"status":200},"response":{"notes":[{"type":"reblog","blog_uuid":inner.subject,"post_id":str(400+int(target)),"timestamp":now-1}] if target==match else []}}
                if "/posts?" in path:
                    inner.calls.append((path,bearer))
                    return {"meta":{"status":200},"response":{"blog":{"uuid":inner.subject},"posts":[{"id_string":parse_qs(urlsplit(path).query)["id"][0],"state":"published"}]}}
                return super(RelatedProvider,inner).get(path,bearer)
        provider=RelatedProvider()
        def proof():
            return c.read_tumblr_identity(provider,"test","owner",clock=lambda:now,target_post_id="123",
                related_target_post_ids=allocation["related_reblog_post_ids"],starts_at=self.start)
        provider.fail_original=True
        first=proof()
        self.assertEqual(first["reblog_target"],"124")
        self.assertTrue(c.record_tumblr(self.db,"related",first,now)["qualified"])
        provider.fail_original=False
        provider.target="125"
        second=proof()
        self.assertTrue(c.record_tumblr(self.db,"related",second,now)["qualified"])
        self.assertEqual(len(self.owner.entries("related")),1)
        self.assertEqual(self.db.execute("SELECT target_post_id,reblog_id FROM campaign_reblog_evidence WHERE campaign_id='related'").fetchone(),("125","525"))
        self.assertFalse(c.record_tumblr(self.db,"related",dict(second,reblog_target="999"),now)["qualified"])
        provider.target="999"
        self.assertEqual(c.record_tumblr(self.db,"related",proof(),now)["reason"],"campaign_reblog_not_verified")
        provider.target="124";provider.followed=False
        self.assertEqual(c.record_tumblr(self.db,"related",proof(),now)["reason"],"follow_missing")
        self.assertEqual(len(self.owner.entries("related")),1)
        self.assertEqual(c.terms(self.db,"related")["reblog_post_id"],"123")
        self.assertIsNone(self.db.execute("PRAGMA foreign_key_check").fetchone())

    def test_automatic_reblog_lookup_paginates_and_admits_only_verified_subject(self):
        self.owner.create("automatic","賞品",deadline=self.deadline,winners=3,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,
                          reblog_post_id="123")
        self.now+=3
        now=self.now
        class AutoProvider(Provider):
            def get(inner,path,bearer):
                if "/notes?" in path:
                    inner.calls.append((path,bearer))
                    if "before_timestamp=" not in path:
                        return {"meta":{"status":200},"response":{"notes":[
                            {"type":"reblog","blog_uuid":UUIDS[1],"post_id":"999","timestamp":now-1}],
                            "_links":{"next":{"query_params":{"before_timestamp":now-1}}}}}
                    if getattr(inner,"broken",False):
                        return {"meta":{"status":200},"response":{"notes":[],
                            "_links":{"next":{"query_params":{"before_timestamp":now-1}}}}}
                    return {"meta":{"status":200},"response":{"notes":[
                        {"type":"reblog","blog_uuid":UUIDS[0],"post_id":"455","timestamp":self.start-1},
                        {"type":"reblog","blog_uuid":UUIDS[0],"post_id":"456","timestamp":now-2}]}}
                if "/posts?" in path:
                    inner.calls.append((path,bearer))
                    self.assertIn("/v2/blog/"+UUIDS[0]+"/posts?",path)
                    self.assertIn("id=456",path)
                    return {"meta":{"status":200},"response":{"blog":{"uuid":UUIDS[0]},"posts":[{
                        "id_string":"456","state":getattr(inner,"state","published")}]}}
                return super(AutoProvider,inner).get(path,bearer)
        provider=AutoProvider()
        def verify():
            return c.read_tumblr_identity(provider,"test","owner",clock=lambda:now,target_post_id="123",starts_at=self.start)
        provider.broken=True
        self.assertEqual(c.record_tumblr(self.db,"automatic",verify(),now)["reason"],"campaign_reblog_check_unavailable")
        provider.broken=False
        provider.state="draft"
        self.assertEqual(c.record_tumblr(self.db,"automatic",verify(),now)["reason"],"campaign_reblog_not_verified")
        self.assertEqual(self.owner.entries("automatic"),[])
        provider.state="published"
        self.assertTrue(c.record_tumblr(self.db,"automatic",verify(),now)["qualified"])
        self.assertTrue(c.record_tumblr(self.db,"automatic",verify(),now)["qualified"])
        self.assertEqual(len(self.owner.entries("automatic")),1)
        self.assertEqual(self.db.execute("SELECT target_post_id,reblog_id FROM campaign_reblog_evidence WHERE campaign_id='automatic'").fetchone(),("123","456"))
        provider.followed=False
        provider.calls.clear()
        self.assertEqual(c.record_tumblr(self.db,"automatic",verify(),now)["reason"],"follow_missing")
        self.assertEqual(len(provider.calls),2)

    def test_auto_reblog_uses_real_persistent_budget_for_consecutive_applicants(self):
        from tumblrkit.api_safety import TumblrReadBudget
        from tumblrkit.tumblr_read import OfficialTransport
        budget=TumblrReadBudget(Path(self.tmp.name)/"budget.sqlite3",clock=lambda:self.now)
        # A real owner reservation immediately before two actual campaign
        # verification sequences used to prevent the first or later read.
        budget.reserve(2)
        self.owner.create("budget-regression","賞品",deadline=self.deadline,winners=3,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,
                          reblog_post_id="123")
        self.now+=3
        now=self.now
        class RealBudgetProvider(OfficialTransport):
            def __init__(inner,subject,ident):
                super().__init__(budget)
                inner.provider=Provider(subject)
                inner.subject,inner.ident=subject,ident
            def get(inner,path,token):
                if "/notes?" in path:
                    return {"meta":{"status":200},"response":{"notes":[{"type":"reblog","blog_uuid":inner.subject,"post_id":inner.ident,"timestamp":now-1}]}}
                if "/posts?" in path:
                    return {"meta":{"status":200},"response":{"blog":{"uuid":inner.subject},"posts":[{"id_string":inner.ident,"state":"published"}]}}
                return inner.provider.get(path,token)
        for sub,ident in ((UUIDS[0],"456"),(UUIDS[1],"457")):
            provider=RealBudgetProvider(sub,ident)
            evidence=c.read_tumblr_identity(provider,"participant-token","owner",clock=lambda:now,target_post_id="123",starts_at=self.start)
            self.assertTrue(c.record_tumblr(self.db,"budget-regression",evidence,now)["qualified"])
        self.assertEqual(len(self.owner.entries("budget-regression")),2)
        budget.pause_after_limit()
        with self.assertRaisesRegex(ValueError,"tumblr_budget_cooldown"):
            c.read_tumblr_identity(RealBudgetProvider(UUIDS[2],"458"),"participant-token","owner",clock=lambda:now,target_post_id="123")

    def test_current_follower_reblog_admission_and_legacy_isolation(self):
        self.owner.create("current","賞品",deadline=self.deadline,winners=3,gate_topic_id="100",
                          entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,reblog_post_id="123")
        self.assertEqual(c.terms(self.db,"current")["tumblr_follow_policy"],"current")
        # The reblog must occur after this campaign was created, not before.
        self.now+=2
        evidence={"subject":UUIDS[0],"followed":True,"earliest_follow_at":self.start-100,
                  "observed_at":self.now,"reblog_target":"123","reblog_id":"456","reblog_at":self.now-1}
        for change,reason in (
                ({"followed":False},"follow_missing"),
                ({"reblog_target":"124"},"campaign_reblog_not_verified"),
                ({"reblog_at":self.start-1},"campaign_reblog_not_verified"),
                ({"reblog_id":None},"campaign_reblog_not_verified")):
            result=c.record_tumblr(self.db,"current",dict(evidence,**change),self.now)
            self.assertEqual(result,{"qualified":False,"reason":reason})
        self.assertEqual(self.owner.entries("current"),[])
        self.assertEqual(c.record_tumblr(self.db,"current",evidence,self.now),
                         {"qualified":True,"reason":"current_follow_and_reblog_verified"})
        # Provider's optional follow duration may be missing; a verified current
        # follow plus an in-window reblog is sufficient, without inventing time.
        second=dict(evidence,subject=UUIDS[1],earliest_follow_at=None,reblog_id="457")
        self.assertTrue(c.record_tumblr(self.db,"current",second,self.now)["qualified"])
        self.assertEqual(len(self.owner.entries("current")),2)
        self.assertEqual(self.db.execute("SELECT DISTINCT evidence_at FROM campaign_channel_evidence WHERE campaign_id='current'").fetchall(),
                         [(self.now-1,)])
        self.assertTrue(c.record_tumblr(self.db,"current",evidence,self.now)["qualified"])
        self.assertEqual(len(self.owner.entries("current")),2)
        # A historical reblog campaign keeps its original new-follow rule.
        self.owner.create("legacy","賞品",deadline=self.deadline,winners=3,gate_topic_id="100",
                          entry_mode="channels",owner_blog="owner",channel_counts=ALLOC,reblog_post_id="123")
        self.db.execute("UPDATE campaign_reblog_terms SET follow_policy='new' WHERE campaign_id='legacy'")
        self.db.commit()
        self.assertEqual(c.record_tumblr(self.db,"legacy",evidence,self.now)["reason"],"existing_follower")
        self.assertFalse(c.record_tumblr(self.db,"multi",evidence,self.now)["qualified"])

    def test_reblog_migration_preserves_historical_rows_and_copy_matches_rules(self):
        from tumblrkit.catalog_operations import perform
        from tumblrkit.drafts import DraftStore
        from tumblrkit.campaign_participant import _reblog_field
        self.owner.create("copy","賞品",deadline=self.deadline,winners=2,gate_topic_id="100",
                          entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},
                          channel_draw_mode="channel_bonus",reblog_post_id="123")
        self.assertIn("フォロー済み",_reblog_field(c.terms(self.db,"copy")))
        result=perform("campaign.02",{"campaign_id":"copy"},drafts=DraftStore(Path(self.tmp.name)/"copy.sqlite"),
                       campaign_db=self.db,telegram=self.tg)
        self.assertIn("フォロー済み",result["text"])
        self.assertIn("リブログ",result["text"])
        for copy in (result["text"],result["telegram_text"]):
            self.assertIn("ダブルチャンス",copy)
            self.assertNotIn("新規フォロー",copy)
        self.assertIn("フォロー済み",result["text"])
        self.assertNotIn("新規参加",result["telegram_text"])
        # Simulate the old two-column table, with historical rows.
        self.db.execute("ALTER TABLE campaign_reblog_terms DROP COLUMN follow_policy")
        c.migrate_reblog_follow_policy(self.db)
        self.assertEqual(c.terms(self.db,"copy")["tumblr_follow_policy"],"new")
        self.assertIn("新規フォロー",_reblog_field(c.terms(self.db,"copy")))
        c.set_reblog_target(self.db,"copy","123")
        self.assertEqual(c.terms(self.db,"copy")["tumblr_follow_policy"],"new")

    def test_complete_channel_draw_and_claim_without_duplicate_or_old_follower(self):
        self.assertFalse(self.tumblr(UUIDS[7],duration=100)["qualified"])
        self.assertFalse(self.tumblr(UUIDS[6],duration=None)["qualified"])
        self.assertFalse(self.tumblr(UUIDS[5],followed=False)["qualified"])
        for ident in UUIDS[:4]:self.assertTrue(self.tumblr(ident)["qualified"])
        # Two Tumblr identities consent to separate one-time GATE links.
        for i,user in enumerate(("43","44")):
            link=self.sync.prepare("multi","consent:"+str(i))["link_id"]
            c.bind_link(self.db,"multi",link,UUIDS[i],self.now+60,self.now-3)
            self.telegram(link,user,i+1)
        general=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(general,"45",3);self.telegram(general,"46",4)
        self.assertEqual(len(self.owner.entries("multi")),6)
        from tumblrkit.conversation_ops import perform
        services = {"campaign_db": self.db, "telegram": self.tg}
        view = perform("campaign.04", {"campaign_id": "multi"}, services)["view"]
        self.assertEqual(view["total"], 6)
        self.assertEqual({r["cohort"] for r in view["rows"]}, {"Tumblrのみ", "Telegramのみ", "両方"})
        self.assertEqual(sorted(r["quantity"] for r in view["rows"]), [1, 1, 1, 1, 2, 2])
        self.assertEqual(c.applicant_for_tumblr(self.db,"multi",UUIDS[0]),"43")
        self.assertEqual(c.cohort(self.db,"multi","43"),"both")
        linked=next(e for e in self.owner.entries("multi") if e["applicant_id"]=="43")
        self.assertEqual(linked["telegram_username"],"TestMember43")
        self.assertEqual(linked["tumblr_blog"],"example")
        linked_view=next(r for r in view["rows"] if r["name"]=="43")
        self.assertEqual(linked_view["account_names"],"TG @TestMember43 / Tumblr example")
        with self.assertRaises(PermissionError):self.owner.enter("multi","999")
        self.now=self.deadline+1
        draw=self.owner.draw("multi")
        self.assertEqual(len(draw.winners),3)
        self.assertEqual({c.award(self.db,"multi",u)["cohort"] for u in draw.winners},set(c.COHORTS))
        self.assertEqual(sum(c.award(self.db,"multi",u)["quantity"] for u in draw.winners),4)
        view = perform("campaign.07", {"campaign_id": "multi"}, services)["view"]
        self.assertEqual({r["name"] for r in view["rows"]}, set(draw.winners))
        self.assertEqual(sum(r["quantity"] for r in view["rows"]), 4)
        result = perform("campaign.12", {"campaign_id": "multi"}, services)["view"]
        self.assertEqual({r["cohort"] for r in result["rows"]}, {"Tumblrのみ", "Telegramのみ", "両方"})
        self.assertEqual(sum(r["quantity"] for r in result["rows"]), 4)
        self.assertEqual(result["shipping_campaign"], "multi")
        self.assertTrue(all("address" not in r for r in result["rows"]))
        self.assertEqual(self.owner.draw("multi"),draw)
        both=next(u for u in draw.winners if c.award(self.db,"multi",u)["cohort"]=="both")
        event=next(x["event_id"] for x in self.owner.pending_notifications("multi") if x["applicant_id"]==both)
        self.assertTrue(deliver_notice(self.db,self.tg,"multi",event)["verified"])
        self.assertEqual(len(self.sent),1)
        message=self.sent[event]["text"]
        self.assertIn("2点",message)
        ticket=parse_qs(urlsplit(message.split("受取フォーム：")[1]).query)["ticket"][0]
        fields={"recipient":"Test recipient","postal_code":"000-0000","address":"Test address","consent":"yes"}
        with self.assertRaises(ValueError):submit_shipping(self.db,"multi","999",fields,self.now,ticket=ticket)
        submit_shipping(self.db,"multi",both,fields,self.now,ticket=ticket)
        with self.assertRaises(ValueError):submit_shipping(self.db,"multi",both,fields,self.now,ticket=ticket)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_shipping_claims").fetchone()[0],1)
        self.now+=61
        promoted=self.owner.promote_expired("multi")
        self.assertEqual({c.award(self.db,"multi",u)["cohort"] for u in promoted},{"tumblr","telegram"})
        self.assertEqual(self.owner.draw("multi"),draw)
    def test_confirmed_flow_candidate_is_not_an_entry_and_confirmation_is_session_bound(self):
        self.owner.create("confirm-flow","賞品",deadline=self.deadline,winners=2,gate_topic_id="100",
            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},
            channel_draw_mode="channel_bonus",result_mode="self_check",reblog_post_id="123")
        now=self.now+1
        with self.db:
            self.db.execute("INSERT INTO campaign_participant_sessions VALUES(?,?,?,?)",("session-a","confirm-flow",UUIDS[0],now+60))
            self.db.execute("INSERT INTO campaign_participant_sessions VALUES(?,?,?,?)",("session-b","confirm-flow",UUIDS[1],now+60))
        evidence={"subject":UUIDS[0],"blog_name":"example","followed":True,"earliest_follow_at":None,
                  "observed_at":now,"reblog_target":"123","reblog_id":"456","reblog_at":now}
        self.assertFalse(c.stage_tumblr(self.db,"confirm-flow","session-a",dict(evidence,followed=False),now)["qualified"])
        self.assertIsNone(c.pending_tumblr(self.db,"session-a"))
        self.assertTrue(c.stage_tumblr(self.db,"confirm-flow","session-a",evidence,now)["qualified"])
        self.assertEqual(self.owner.entries("confirm-flow"),[])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_reblog_evidence WHERE campaign_id='confirm-flow'").fetchone()[0],0)
        with self.assertRaises(ValueError):c.complete_tumblr(self.db,"confirm-flow","session-b",UUIDS[0],now)
        with self.assertRaises(ValueError):c.complete_tumblr(self.db,"confirm-flow","session-b",UUIDS[1],now)
        self.assertEqual(c.complete_tumblr(self.db,"confirm-flow","session-a",UUIDS[0],now),"tumblr:"+UUIDS[0])
        self.assertEqual(c.complete_tumblr(self.db,"confirm-flow","session-a",UUIDS[0],now),"tumblr:"+UUIDS[0])
        self.assertEqual(len(self.owner.entries("confirm-flow")),1)
        self.assertIsNone(c.pending_tumblr(self.db,"session-a"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM campaign_notice_contacts WHERE campaign_id='confirm-flow'").fetchone()[0],0)
        evidence=dict(evidence,subject=UUIDS[1],reblog_id="457")
        self.assertTrue(c.stage_tumblr(self.db,"confirm-flow","session-b",evidence,now)["qualified"])
        with self.assertRaises(ValueError):c.complete_tumblr(self.db,"confirm-flow","session-b",UUIDS[1],self.deadline)
        self.now=self.deadline+1
        self.assertEqual(self.owner.draw("confirm-flow").participants,1)

    def test_reverse_confirmation_without_evidence_cannot_return_solo_entry(self):
        self.owner.create("retry-flow","賞品",deadline=self.deadline,winners=2,gate_topic_id="100",
            entry_mode="channels",owner_blog="owner",channel_counts={"tumblr":1,"telegram":1,"both":0},
            channel_draw_mode="channel_bonus",result_mode="self_check",reblog_post_id="123")
        now=self.now+1
        evidence={"subject":UUIDS[0],"blog_name":"example","followed":True,"earliest_follow_at":None,
                  "observed_at":now,"reblog_target":"123","reblog_id":"456","reblog_at":now}
        self.assertTrue(c.record_tumblr(self.db,"retry-flow",evidence,now)["qualified"])
        key=c.digest("retry-reverse-test-token-0123456789")
        with self.db:
            self.db.execute("INSERT INTO campaign_entries(campaign_id,applicant_id,entered_at,status) VALUES(?,?,?,'entered')",("retry-flow","45",now))
            self.db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES(?,'telegram',?,?,?,?)",("retry-flow","45","45",now,now))
            self.db.execute("INSERT INTO campaign_reverse_links(token_digest,campaign_id,telegram_user,expires_at,used_subject,delivery_state) VALUES(?,?,?,?,NULL,'sent')",(key,"retry-flow","45",self.deadline))
            self.db.execute("INSERT INTO campaign_participant_sessions VALUES(?,?,?,?)",("retry-session","retry-flow",UUIDS[0],now+60))
            c.bind_reverse_session(self.db,"retry-session",key,now)
        with self.assertRaisesRegex(ValueError,"campaign_entry_confirmation_required"):
            c.complete_tumblr(self.db,"retry-flow","retry-session",UUIDS[0],now)
        self.assertEqual(c.cohort(self.db,"retry-flow","45"),"telegram")
        self.assertEqual(c.cohort(self.db,"retry-flow","tumblr:"+UUIDS[0]),"tumblr")
        self.assertTrue(c.stage_accepted_tumblr(self.db,"retry-flow","retry-session",UUIDS[0],now)["qualified"])
        self.assertEqual(c.pending_tumblr(self.db,"retry-session")["reblog_id"],"456")
        self.assertEqual(len(self.owner.entries("retry-flow")),2)
        self.assertEqual(c.complete_tumblr(self.db,"retry-flow","retry-session",UUIDS[0],now),"45")
        self.assertEqual(c.complete_tumblr(self.db,"retry-flow","retry-session",UUIDS[0],now),"45")
        self.assertEqual(c.cohort(self.db,"retry-flow","45"),"both")
        self.assertEqual(len(self.owner.entries("retry-flow")),1)

    def test_channel_bonus_matching_and_legacy_unchanged(self):
        ranked=[("a","both"),("b","tumblr"),("c","telegram"),("d","both")]
        self.assertEqual(c.allocate_slots(ranked,{"tumblr":1,"telegram":1}),{"a":"telegram","b":"tumblr"})
        self.assertEqual(len(c.allocate_slots([(str(i),"both") for i in range(8)],{"tumblr":3,"telegram":3})),6)
        self.owner.create("bonus","別の賞品",deadline=self.deadline,winners=6,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":3,"telegram":3,"both":0},
                          channel_quantities={"tumblr":2,"telegram":2,"both":4},channel_draw_mode="channel_bonus")
        with self.db:
            for i in range(8):
                user=str(100+i)
                c._entry(self.db,"bonus",user,self.now)
                for channel,subject in (("tumblr",UUIDS[i]),("telegram",user)):
                    self.db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES(?,?,?,?,?,?)",("bonus",channel,subject,user,self.now,self.now))
        self.assertNotIn("draw_mode",c.terms(self.db,"multi"))
        self.assertEqual(c.terms(self.db,"bonus")["draw_mode"],"channel_bonus")
        self.now=self.deadline+1
        draw=self.owner.draw("bonus")
        self.assertEqual(len(set(draw.winners)),6)
        slots=[c.slot_for(self.db,"bonus",u) for u in draw.winners]
        self.assertEqual((slots.count("tumblr"),slots.count("telegram")),(3,3))
        self.assertTrue(all(c.award(self.db,"bonus",u)["quantity"]==4 for u in draw.winners))
        self.now+=61
        promoted=self.owner.promote_expired("bonus")
        self.assertEqual(len(promoted),2)
        self.assertEqual(self.owner.draw("bonus"),draw)

    def test_confirmed_newyear_notice_is_verbatim(self):
        from tumblrkit.campaign_publication import telegram_campaign_copy
        expected="🎍 2027年 お年玉プレゼントキャンペーン 🎍\n\n日頃の感謝を込めて、イエローミニアロマキットをプレゼント！\n\n🎁 Telegram応募枠：抽選で3名様\n\n🎁 Tumblr応募枠：抽選で3名様\n\n──────────\n\n🎊 さらにダブルチャンス！\n\nTelegramだけでなく、Tumblrでも応募できます！\n\n両方の応募条件を達成して当選した場合は、プレゼントをもう1個追加！\n\n合計2個プレゼントします！\n\nTumblrをお持ちでない方も、新規登録から応募できます。\n\n詳しい追加応募方法は、Telegram応募完了後にご案内します。\n\n片方だけの応募でも有効です。\n\n──────────\n\n📅 応募締切：2026年12月31日 23:59（日本時間）\n\n※18歳以上の方が対象です。\n\n※重複当選はありません。\n\n運営"
        row={"campaign_id":"newyear-2027-aroma","prize":"イエローミニアロマキット",
             "channel_counts":{"telegram":3,"tumblr":3,"both":0},"deadline":1798729200}
        body,buttons=telegram_campaign_copy(row,"https://t.me/GayBBS_bot?start=tc_"+"A"*24,
            "https://t.me/GayBBS_bot?start=cs_"+"B"*24,source_text="旧原稿",intro="変更しない")
        self.assertEqual(body,expected)
        self.assertEqual(len(buttons),2)

    def test_owner_original_preparation_is_exact_and_idempotent(self):
        from tumblrkit.catalog_operations import perform
        from tumblrkit.drafts import DraftStore
        from tumblrkit.campaign_publication import LINK_MARKER, validate_original_publication, bind_original_post
        from tumblrkit.publisher_runtime import PublisherAdapter
        self.owner.create("original","賞品",deadline=self.deadline,winners=2,gate_topic_id="100",
                          entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},
                          channel_draw_mode="channel_bonus",reblog_post_id="pending")
        drafts=DraftStore(Path(self.tmp.name)/"private.sqlite")
        original=drafts.save("承認済みの原稿\n"+LINK_MARKER+"\n運営")
        drafts.set_meta(original["id"],original["text"],{"attachment_ids":["1"*32],"tags":["募集"]})
        fields={"campaign_id":"original","source_draft_id":original["id"]}
        def no_ai(*args):
            raise AssertionError("original must not be rewritten")
        with self.assertRaisesRegex(ValueError,"campaign_gate_not_connected"):
            perform("campaign.02",fields,drafts=drafts,campaign_db=self.db,telegram=None,author=no_ai)
        self.assertEqual(drafts.count(),1)
        result=perform("campaign.02",fields,drafts=drafts,campaign_db=self.db,telegram=self.tg,author=no_ai)
        self.assertEqual(drafts.get(original["id"])["text"],original["text"])
        self.assertNotEqual(result["text"],result["telegram_text"])
        notice=result["telegram_text"]
        self.assertIn("Telegram応募枠：抽選で1名様",notice)
        self.assertIn("Tumblr応募枠：抽選で1名様",notice)
        self.assertIn("🎊 さらにダブルチャンス！",notice)
        self.assertIn("詳しい追加応募方法は、Telegram応募完了後にご案内します。",notice)
        self.assertNotIn("本人認証",notice)
        self.assertNotIn("本人確認",notice)
        self.assertNotIn("https://",notice)
        self.assertEqual([row[0]["text"] for row in result["telegram_buttons"]],["🎁 Telegramから応募する","📢 キャンペーンを紹介する"])
        self.assertTrue(result["text"].startswith("承認済みの原稿\n\n"))
        self.assertIn("Tumblr応募ページ：https://",result["text"])
        self.assertIn("詳しい追加応募方法は、Tumblr応募完了後にご案内します。",result["text"])
        self.assertNotIn("https://t.me/",result["text"])
        self.assertTrue(result["text"].endswith("\n運営"))
        self.assertNotIn(LINK_MARKER,result["text"])
        self.assertEqual(drafts.count(),4)
        self.assertEqual(drafts.preview(result["draft_id"])["attachment_ids"],["1"*32])
        self.assertEqual(drafts.preview(result["draft_id"])["tags"],["募集"])
        revision=drafts.preview(result["tumblr_revision_draft_id"])
        self.assertEqual(revision["attachment_ids"],[])
        self.assertEqual(revision["media_job_ids"],[])
        self.assertEqual(revision["tags"],[])
        self.assertTrue(drafts.meta_of(result["tumblr_revision_draft_id"])["revision_only"])
        self.assertNotIn("本人認証",result["tumblr_revision_text"])
        self.assertNotIn("https://t.me/",result["tumblr_revision_text"])
        self.assertIn("ダブルチャンス",result["tumblr_revision_text"])
        self.assertEqual(result,perform("campaign.02",fields,drafts=drafts,campaign_db=self.db,telegram=self.tg,author=no_ai))
        ident=result["draft_id"]
        PublisherAdapter.ensure_schema(self.db)
        text,raw=self.db.execute("SELECT text,meta FROM operation_drafts WHERE id=?",(ident,)).fetchone()
        validate_original_publication(self.db,ident,text,raw,"owner")
        with self.assertRaisesRegex(ValueError,"campaign_original_publication_not_ready"):
            validate_original_publication(self.db,ident,"リンクなし",raw,"owner")
        with self.assertRaisesRegex(ValueError,"campaign_original_post_conflict"):
            bind_original_post(self.db,ident,"123","different")
        with self.db:
            bind_original_post(self.db,ident,"123","owner")
        self.assertEqual(c.terms(self.db,"original")["reblog_post_id"],"123")
        self.assertEqual(c.terms(self.db,"original")["tumblr_follow_policy"],"current")
        with self.assertRaisesRegex(ValueError,"campaign_original_post_conflict"):
            bind_original_post(self.db,ident,"456","owner")
        self.assertEqual(result,perform("campaign.02",fields,drafts=drafts,campaign_db=self.db,telegram=self.tg,author=no_ai))

    def test_reusable_entry_status_and_separate_notices(self):
        from tumblrkit.catalog_operations import perform
        from tumblrkit.drafts import DraftStore
        from tumblrkit.campaign_participant import _view, _public_link
        import secrets
        self.now=self.start
        self.owner.create("portable","別の景品",campaign_title="春の企画",deadline=self.deadline,winners=4,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":2,"telegram":2,"both":0},
                          channel_quantities={"tumblr":1,"telegram":2,"both":3},channel_draw_mode="channel_bonus")
        self.now=self.start+8
        original=self.transport
        sent={}
        def transport(p):
            if p["action"]=="campaign_capabilities":
                return {"verified":True,"contract":"tumblr-gate-v1","account_link":True,"campaign_status":True}
            if p["action"] in ("campaign_status_dm","campaign_link_dm"):
                sent[p["operation_key"]]=p
                return {"verified":True,"message_id":"90"}
            return original(p)
        self.tg.transport=transport
        drafts=DraftStore(Path(self.tmp.name)/"drafts.sqlite")
        result=perform("campaign.02",{"campaign_id":"portable"},drafts=drafts,campaign_db=self.db,telegram=self.tg)
        self.assertTrue(result["ready_for_release"])
        self.assertIn("春の企画",result["text"])
        self.assertIn("Tumblr応募ページ",result["text"])
        for source,body in (("Tumblr",result["text"]),("Telegram",result["telegram_text"])):
            self.assertIn("🎊 さらにダブルチャンス！",body)
            self.assertIn("合計3個プレゼントします！",body)
            self.assertIn("詳しい追加応募方法は、"+source+"応募完了後にご案内します。",body)
            self.assertIn("単独応募で当選した場合：Telegram 2個、Tumblr 1個。",body)
        self.assertNotIn("https://t.me/",result["text"])
        self.assertNotEqual(result["draft_id"],result["telegram_draft_id"])
        self.assertEqual(drafts.meta_of(result["telegram_draft_id"])["destination"],"telegram")
        gate=self.db.execute("SELECT link_id FROM campaign_links WHERE campaign_id='portable' AND source_post_id='campaign-apply'").fetchone()[0]
        self.assertTrue(result["telegram_buttons"][0][0]["url"].endswith("tc_"+gate))
        self.assertIn("start=cs_",result["telegram_buttons"][1][0]["url"])
        self.events[gate]=[{"seq":"1","user_id":"55","opened_at":self.now-2,"username":"Member55"},{"seq":"2","user_id":"56","opened_at":self.now-2,"username":"Member56"}]
        self.join["55"]=("unrelated",self.start-20)
        self.sync._receive(gate,"100",0)
        self.sync._admit((gate,1,"55","100",None,"portable"),self.now)
        self.assertEqual(c.cohort(self.db,"portable","55"),"telegram")
        self.sync._offer_reverse_link(self.now)
        dm=next(p for p in sent.values() if p["action"]=="campaign_link_dm")
        self.assertEqual(dm["user_id"],"55")
        self.assertIn("ダブルチャンス",dm["notice"])
        self.assertIn("合計3個",dm["notice"])
        self.assertTrue(dm["text"].startswith("https://tumblr.hentaigay.org/participate?reverse="))
        self.sync._admit((gate,2,"56","100",None,"portable"),self.now)
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=? AND user_id='56'",(gate,)).fetchone(),("pending",))
        self.join["56"]=("unrelated",self.now)
        self.sync._admit((gate,2,"56","100",None,"portable"),self.now)
        self.assertEqual(c.cohort(self.db,"portable","56"),"telegram")
        # Tumblr-first existing member links only after the Tumblr evidence exists.
        evidence=c.read_tumblr_identity(Provider(UUIDS[0]),"test","owner",clock=lambda:self.now)
        self.assertTrue(c.record_tumblr(self.db,"portable",evidence,self.now)["qualified"])
        consent=self.sync.prepare("portable","consent:"+"a"*32)["link_id"]
        c.bind_link(self.db,"portable",consent,UUIDS[0],self.deadline,self.now-3)
        self.events[consent]=[{"seq":"1","user_id":"57","opened_at":self.now-2,"username":"Member57"}]
        self.join["57"]=("old",self.start-20)
        self.sync._receive(consent,"100",0)
        self.sync._admit((consent,1,"57","100",None,"portable"),self.now)
        self.assertEqual(c.cohort(self.db,"portable","57"),"both")
        # Current follow state and missing provider time are distinct, never fabricated.
        for followed,duration,reason in ((False,2,"follow_missing"),(True,None,"follow_time_unknown"),(True,100,"existing_follower")):
            evidence=c.read_tumblr_identity(Provider(UUIDS[7],followed,duration),"test","owner",clock=lambda:self.now)
            self.assertEqual(c.record_tumblr(self.db,"portable",evidence,self.now)["reason"],reason)
        # Fresh visitor gets both optional account guides and standalone route.
        class Handler:
            headers={}
            def _send(inner,status,body,*args,**kwargs):inner.body=body
        handler=Handler()
        _view(handler,self.db,_public_link(self.db,"portable"),self.now)
        self.assertIn("春の企画",handler.body)
        self.assertIn("Tumblrを初めて利用する方",handler.body)
        self.assertNotIn("Telegramから応募する",handler.body)
        self.assertNotIn("ダブルチャンスに応募する",handler.body)

    def test_generic_quantities_and_assistant_campaign_fixture(self):
        from tumblrkit.assistant import Assistant
        from tumblrkit.conversation_ops import perform
        assistant=Assistant(providers=[])
        services={"campaign_db":self.db,"telegram":self.tg,
                  "tumblr":SimpleNamespace(blog="owner")}
        assistant.catalog_perform=lambda action,payload:perform(action,payload,services)
        command=("新規企画を作る\n企画ID: aroma-test\n景品: イエローミニアロマキット"
                 +"\n締切: "+str(self.deadline)+"\n受取秒数: 60\nGATE話題: 100"
                 +"\n応募条件: Tumblr・Telegramの条件別\n条件別当選人数: 3,3,3"
                 +"\n条件別賞品個数: 1,1,2")
        # Natural-language field extraction and same existing action executor.
        from tumblrkit.conversation import extract
        from tumblrkit.conversation_ops import normalize
        fields=normalize("campaign.01",extract(command))
        self.assertEqual(fields["channel_quantities"],{"tumblr":1,"telegram":1,"both":2})
        self.assertEqual(fields["winners"],9)
        result=assistant.turn(command)
        # Creating an unpublished local campaign is intentionally non-confirming.
        self.assertEqual(result["state"],"completed")
        self.assertEqual(c.terms(self.db,"aroma-test")["quantities"],fields["channel_quantities"])
        # Separate campaign with different prize quantities; no aroma-specific default.
        self.owner.create("generic","別の賞品",deadline=self.deadline,winners=3,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts=ALLOC,channel_quantities={"tumblr":4,"telegram":3,"both":5})
        self.assertEqual(c.terms(self.db,"generic")["quantities"],{"tumblr":4,"telegram":3,"both":5})
        c.record_tumblr(self.db,"generic",{"subject":UUIDS[0],"followed":True,
             "earliest_follow_at":self.now,"observed_at":self.now},self.now)
        self.now=self.deadline+1
        draw=self.owner.draw("generic")
        self.assertEqual(len(draw.winners),1)
        self.assertEqual(c.award(self.db,"generic",draw.winners[0])["quantity"],4)
        self.assertEqual(self.owner.entries("generic")[0]["quantity"],4)
        self.assertEqual(c.terms(self.db,"aroma-test")["quantities"],{"tumblr":1,"telegram":1,"both":2})

    def test_reverse_link_uncertain_delivery_recovers_receipt_without_resend(self):
        general=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(general,"45",1)
        sent=[]
        self.tg.supports_account_link=lambda topic:True
        def uncertain(topic,user,event,url):
            sent.append((topic,user,event))
            raise OSError("response lost")
        self.tg.offer_account_link=uncertain
        reads=[]
        self.tg.winner_readback=lambda topic,user,event: reads.append((topic,user,event)) or {"verified":True,"message_id":"17"}
        self.sync._offer_reverse_link(self.now)
        self.assertEqual(self.db.execute("SELECT delivery_state FROM campaign_reverse_links").fetchone()[0],"needs_reconcile")
        self.sync._reconcile_reverse_link(self.now)
        self.assertEqual(reads,[])
        self.sync._reconcile_reverse_link(self.now+61)
        self.assertEqual(reads,sent)
        self.assertEqual(self.db.execute("SELECT delivery_state FROM campaign_reverse_links").fetchone()[0],"sent")
        self.sync._offer_reverse_link(self.now+61)
        self.sync._reconcile_reverse_link(self.now+62)
        self.assertEqual(len(sent),1)
        self.assertEqual(len(reads),1)

    def test_reverse_bonus_completion_delivers_dual_status_once_and_recovers(self):
        self.owner.create("dual-status","賞品",deadline=self.deadline+120,winners=2,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},
                          channel_draw_mode="channel_bonus",
                          channel_quantities={"tumblr":1,"telegram":1,"both":2})
        self.now+=3
        from urllib.parse import parse_qs,urlsplit
        link=self.sync.prepare("dual-status","campaign-entry")["link_id"]
        self.events[link]=[{"seq":"1","user_id":"45","opened_at":self.now-2}]
        self.join["45"]=(link,self.now-1)
        self.sync._receive(link,"100",0)
        self.sync._admit((link,1,"45","100",None,"dual-status"),self.now)
        offered=[]
        self.tg.supports_account_link=lambda topic:True
        self.tg.offer_account_link=lambda topic,user,event,url:offered.append(url) or {"verified":True}
        self.sync._offer_reverse_link(self.now)
        key=c.digest(parse_qs(urlsplit(offered[0]).query)["reverse"][0])
        status=[]
        self.tg.supports_campaign_status=lambda topic:True
        def send(topic,user,event,message,url):
            status.append((topic,user,event,message,url))
            if len(status)==1:
                raise OSError("receipt unavailable")
            return {"verified":True,"message_id":"50"}
        self.tg.campaign_status_dm=send
        self.sync._notify_reverse_completion(self.now+61)
        self.assertEqual(status,[])
        cutoff=self.deadline+120
        evidence={"subject":UUIDS[0],"followed":True,"earliest_follow_at":self.now,"observed_at":cutoff-1}
        self.assertTrue(c.record_tumblr(self.db,"dual-status",evidence,cutoff-1,reverse_key=key)["qualified"])
        self.sync._notify_reverse_completion(cutoff-1)
        self.assertEqual(len(status),1)
        self.assertEqual(status[0][:2],("100","45"))
        self.assertIn("合計2点",status[0][3])
        self.sync._notify_reverse_completion(cutoff)
        self.assertEqual(len(status),1)
        # Existing qualification is frozen before the deadline; receipt recovery
        # is still allowed after cutoff, until the draw changes the state.
        self.sync._notify_reverse_completion(cutoff+60)
        self.assertEqual(status[0],status[1])
        self.assertEqual(self.db.execute("SELECT dual_status_sent FROM campaign_reverse_links WHERE token_digest=?",(key,)).fetchone(),(1,))
        self.sync._notify_reverse_completion(cutoff+61)
        self.assertEqual(len(status),2)

    def test_forward_dual_status_recovers_after_entry_cutoff_without_new_entry(self):
        cutoff=self.deadline
        self.owner.create("forward-cutoff","賞品",deadline=cutoff,winners=2,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},channel_draw_mode="channel_bonus")
        self.now+=3
        self.assertTrue(c.record_tumblr(self.db,"forward-cutoff",{"subject":UUIDS[0],"followed":True,
            "earliest_follow_at":self.now,"observed_at":self.now},self.now)["qualified"])
        public_url(self.db,"forward-cutoff")
        link=self.sync.prepare("forward-cutoff","consent:cutoff")["link_id"]
        c.bind_link(self.db,"forward-cutoff",link,UUIDS[0],cutoff,self.now)
        self.events[link]=[{"seq":"1","user_id":"45","opened_at":cutoff-2}]
        self.join["45"]=(link,cutoff-1)
        self.sync._receive(link,"100",0)
        sent=[]
        self.tg.supports_campaign_status=lambda topic:True
        def deliver(topic,user,event,text,url):
            sent.append((topic,user,event,text,url))
            return {"verified":len(sent)>1}
        self.tg.campaign_status_dm=deliver
        pending=(link,1,"45","100",None,"forward-cutoff")
        self.sync._admit(pending,cutoff-1)
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone(),("pending",))
        self.assertEqual(c.cohort(self.db,"forward-cutoff","45"),"both")
        self.sync._admit(pending,cutoff+31)
        self.assertEqual(sent[0],sent[1])
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone(),("verified",))
        self.assertEqual(len(self.owner.entries("forward-cutoff")),1)
        # A different person opening the same link after cutoff is never admitted.
        self.events[link].append({"seq":"2","user_id":"46","opened_at":cutoff+32})
        self.join["46"]=(link,cutoff+33)
        self.sync._receive(link,"100",1)
        self.sync._admit((link,2,"46","100",None,"forward-cutoff"),cutoff+34)
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=? AND user_id='46'",(link,)).fetchone(),("rejected",))
        self.assertEqual(len(self.owner.entries("forward-cutoff")),1)
        self.assertEqual(len(sent),2)

    def test_member_route_does_not_send_stale_entry_status_after_draw(self):
        self.owner.create("late-member","賞品",deadline=self.deadline,winners=2,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},
                          channel_draw_mode="channel_bonus")
        self.tg.supports_campaign_status=lambda topic:True
        sent=[]
        self.tg.campaign_status_dm=lambda *args:sent.append(args) or {"verified":True}
        public_url(self.db,"late-member")
        entry=self.sync.prepare("late-member","campaign-entry")["link_id"]
        member=self.sync.prepare("late-member","campaign-member")["link_id"]
        self.now += 3
        self.events[entry]=[{"seq":"1","user_id":"45","opened_at":self.now-2}]
        self.join["45"]=(entry,self.now-1)
        self.sync._receive(entry,"100",0)
        self.sync._admit((entry,1,"45","100",None,"late-member"),self.now)
        self.assertEqual(c.cohort(self.db,"late-member","45"),"telegram")
        self.now=self.deadline+1
        self.owner.draw("late-member")
        before=self.owner.entries("late-member")
        self.events[member]=[{"seq":"1","user_id":"45","opened_at":self.now}]
        self.sync._receive(member,"100",0)
        self.sync._admit((member,1,"45","100",None,"late-member"),self.now)
        self.assertEqual(sent,[])
        self.assertEqual(self.owner.entries("late-member"),before)
        self.assertEqual(self.db.execute("SELECT state,reason FROM gate_entry_inbox WHERE link_id=?",(member,)).fetchone(),
                         ("rejected","campaign_not_accepting_entries"))

    def test_revisit_recovers_old_member_rejection_only_after_current_gate_proof(self):
        self.owner.create("recover-member","賞品",deadline=self.deadline,winners=2,claim_seconds=60,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                          channel_counts={"tumblr":1,"telegram":1,"both":0},channel_draw_mode="channel_bonus")
        public_url(self.db,"recover-member")
        link=self.sync.prepare("recover-member","campaign-entry")["link_id"]
        self.tg.supports_campaign_status=lambda topic:True
        self.tg.campaign_status_dm=lambda *args:{"verified":True}
        self.now+=1
        self.events[link]=[{"seq":"1","user_id":"45","opened_at":self.now}]
        self.join["45"]=("old",self.start-20)
        self.sync._receive(link,"100",0)
        self.sync._admit((link,1,"45","100",None,"recover-member"),self.now)
        self.assertEqual(self.db.execute("SELECT state,reason FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone(),("rejected","campaign_existing_member"))
        self.sync.prepare("recover-member","campaign-apply",local_only=False)
        self.events[link].append({"seq":"2","user_id":"45","opened_at":self.now,"revisit":True})
        self.sync._receive(link,"100",1)
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone(),("pending",))
        self.join.pop("45")
        self.sync._admit((link,1,"45","100",None,"recover-member"),self.now)
        self.assertEqual(self.owner.entries("recover-member"),[])
        self.join["45"]=("old",self.start-20)
        self.sync._admit((link,1,"45","100",None,"recover-member"),self.now)
        self.assertEqual(c.cohort(self.db,"recover-member","45"),"telegram")
        self.assertEqual(len(self.owner.entries("recover-member")),1)

    def test_authenticated_revisit_rotates_reverse_without_new_entry(self):
        from urllib.parse import parse_qs,urlsplit
        link=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(link,"45",1)
        offered=[]
        self.tg.supports_account_link=lambda topic:True
        self.tg.offer_account_link=lambda topic,user,event,url:offered.append((user,event,url)) or {"verified":True}
        self.sync._offer_reverse_link(self.now)
        old=c.digest(parse_qs(urlsplit(offered[0][2]).query)["reverse"][0])
        self.events[link].append({"seq":"2","user_id":"45","opened_at":self.now+61,"revisit":True})
        self.sync._receive(link,"100",1)
        self.sync._process_reverse_revisit(self.now+61)
        self.assertEqual(len(offered),2)
        self.assertNotEqual(offered[0][1],offered[1][1])
        with self.assertRaises(ValueError):c.reverse_target(self.db,old,self.now+61)
        new=c.digest(parse_qs(urlsplit(offered[1][2]).query)["reverse"][0])
        self.assertEqual(c.reverse_target(self.db,new,self.now+61),("multi","45"))
        self.sync._process_reverse_revisit(self.now+62)
        self.assertEqual(len(offered),2)
        self.assertEqual(len(self.owner.entries("multi")),1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM gate_entry_inbox WHERE link_id=?",(link,)).fetchone(),(1,))

    def test_revisit_after_original_deadline_uses_extended_open_window(self):
        from urllib.parse import parse_qs,urlsplit
        link=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(link,"45",1)
        offered=[]
        self.tg.supports_account_link=lambda topic:True
        self.tg.offer_account_link=lambda topic,user,event,url:offered.append(url) or {"verified":True}
        self.sync._offer_reverse_link(self.now)
        old=c.digest(parse_qs(urlsplit(offered[0]).query)["reverse"][0])
        # Owner extends before the original deadline. The old capability is
        # not silently extended, but the admitted user can request a new one.
        self.owner.change_deadline("multi",self.deadline+180)
        moment=self.deadline+1
        with self.assertRaises(ValueError):c.reverse_target(self.db,old,moment)
        self.events[link].append({"seq":"2","user_id":"45","opened_at":moment,"revisit":True})
        self.sync._receive(link,"100",1)
        self.sync._process_reverse_revisit(moment)
        self.assertEqual(len(offered),2)
        new=c.digest(parse_qs(urlsplit(offered[1]).query)["reverse"][0])
        self.assertEqual(c.reverse_target(self.db,new,moment),("multi","45"))
        self.assertEqual(self.db.execute("SELECT expires_at FROM campaign_reverse_links WHERE campaign_id='multi'").fetchone(),(self.deadline+180,))
        with self.assertRaises(ValueError):c.reverse_target(self.db,old,moment)
        self.assertEqual(len(self.owner.entries("multi")),1)

    def test_reverse_account_link_merges_existing_entry_and_rejects_replay(self):
        from urllib.parse import parse_qs,urlsplit
        general=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(general,"45",1)
        self.tumblr(UUIDS[0])
        offered=[]
        self.tg.supports_account_link=lambda topic:True
        self.tg.offer_account_link=lambda topic,user,event,url:offered.append((user,url)) or {"verified":True}
        self.sync._offer_reverse_link(self.now)
        self.assertEqual(len(offered),1)
        self.assertEqual(offered[0][0],"45")
        self.sync._offer_reverse_link(self.now)
        self.assertEqual(len(offered),1)
        key=c.digest(parse_qs(urlsplit(offered[0][1]).query)["reverse"][0])
        self.assertEqual(c.reverse_target(self.db,key,self.now),("multi","45"))
        evidence={"subject":UUIDS[0],"followed":True,"earliest_follow_at":self.now,"observed_at":self.now}
        self.assertTrue(c.record_tumblr(self.db,"multi",evidence,self.now,reverse_key=key)["qualified"])
        self.assertEqual(c.cohort(self.db,"multi","45"),"both")
        self.assertEqual(len(self.owner.entries("multi")),1)
        with self.assertRaises(ValueError):
            c.record_tumblr(self.db,"multi",dict(evidence,subject=UUIDS[1]),self.now,reverse_key=key)

    def test_channel_audit_preserves_tumblr_receipts_when_gate_unavailable(self):
        self.tumblr(UUIDS[0])
        general=self.sync.prepare("multi","campaign-entry")["link_id"]
        self.telegram(general,"45",1)
        before=self.owner.entries("multi")
        disconnected=CampaignContest(self.db,clock=lambda:self.now)
        audit=disconnected.audit_entries("multi")
        self.assertEqual(audit["total_entries"],2)
        states={x["applicant_id"]:x["gate_state"] for x in audit["entries"]}
        self.assertEqual(states,{"tumblr:"+UUIDS[0]:"tumblr_entry_receipt","45":"check_unavailable"})
        self.assertFalse(audit["mutated"])
        self.assertEqual(self.owner.entries("multi"),before)
        from tumblrkit.conversation_ops import perform
        view=perform("campaign.05",{"campaign_id":"multi"},{"campaign_db":self.db})["view"]
        self.assertEqual({r["status"] for r in view["rows"]},{"tumblr_entry_receipt","check_unavailable"})

    def test_link_only_admits_first_user_and_cannot_reassign_subject(self):
        self.tumblr(UUIDS[0])
        link=self.sync.prepare("multi","consent:once")["link_id"]
        c.bind_link(self.db,"multi",link,UUIDS[0],self.now+60,self.now-3)
        self.telegram(link,"43",1)
        self.telegram(link,"44",2)
        self.assertEqual([x["applicant_id"] for x in self.owner.entries("multi")],["43"])
        self.assertEqual(self.db.execute("SELECT state FROM gate_entry_inbox WHERE user_id='44'").fetchone()[0],"rejected")

    def test_cross_campaign_gate_visit_cannot_qualify_another_contest(self):
        self.owner.create("other","別の賞品",deadline=self.deadline,winners=3,
                          gate_topic_id="100",entry_mode="channels",owner_blog="owner",channel_counts=ALLOC)
        a=self.sync.prepare("multi","campaign-entry")["link_id"]
        b=self.sync.prepare("other","campaign-entry")["link_id"]
        self.events[a]=[{"seq":"1","user_id":"45","opened_at":self.now-2}]
        self.events[b]=[{"seq":"1","user_id":"45","opened_at":self.now-2}]
        self.sync._receive(a,"100",0)
        self.sync._receive(b,"100",0)
        with self.assertRaisesRegex(ValueError,"campaign_gate_visit_invalid"):
            c.record_telegram(self.db,"multi",b,1,"45",{"mode":"new_join","link_id":a,"joined_at":self.now-1},self.now)
        self.assertIsNone(self.db.execute("SELECT 1 FROM campaign_entries WHERE campaign_id='multi' AND applicant_id='45'").fetchone())


class ParticipantHttpTests(unittest.TestCase):
    def test_oauth_and_shipping_use_existing_app_without_owner_credentials(self):
        from tumblrkit.appserve import AppServer,build_release
        from tumblrkit.assistant import Assistant
        from tumblrkit.bridge import Bridge
        from tumblrkit.oauth import AuthorizationStart
        with tempfile.TemporaryDirectory() as folder:
            root=Path(__file__).resolve().parents[1]
            release=build_release(root/"app",Path(folder),"a"*40)
            provider=Provider()
            reader=SimpleNamespace(blog="owner",transport=provider,publisher=None)
            assistant=Assistant(bridge=Bridge({"tumblr":reader}))
            class Client:
                def begin(self,scopes):
                    if scopes!=("basic",):raise AssertionError(scopes)
                    return AuthorizationStart("https://www.tumblr.com/oauth2/authorize?state="+"s"*43,"s"*43)
                def exchange(self,query,state):
                    if state!="s"*43:raise AssertionError(state)
                    return SimpleNamespace(access_token="participant-test-token")
            class Owner:
                def _client(self):return Client()
                def callback(self,query):raise ValueError("owner_state_mismatch")
            token="test-operation-access-token"
            with AppServer(release,token,assistant=assistant) as server:
                server.httpd.owner_oauth=Owner()
                dbpath=str(server.httpd.draft_store.path)
                self.assertEqual(Path(dbpath).stat().st_mode & 0o777,0o600)
                now=int(time.time())
                with closing(connect(dbpath)) as db:
                    contest=CampaignContest(db,clock=lambda:now-10)
                    contest.create("multi","賞品",deadline=now+60,winners=1,claim_seconds=60,
                                   gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                                   channel_counts={"tumblr":1,"telegram":0,"both":0})
                    link=parse_qs(urlsplit(public_url(db,"multi")).query)["link"][0]
                base="http://127.0.0.1:"+str(server.port)
                def req(method,path,data=None,cookie=None,bearer=None,origin=True):
                    conn=HTTPConnection("127.0.0.1",server.port,timeout=6)
                    headers={}
                    if data is not None:headers["Content-Type"]="application/x-www-form-urlencoded"
                    if origin:headers["Origin"]=base
                    if cookie:headers["Cookie"]=cookie
                    if bearer:headers["Authorization"]="Bearer "+bearer
                    conn.request(method,path,urlencode(data).encode() if data is not None else None,headers)
                    resp=conn.getresponse();result=(resp.status,resp.read().decode(),dict(resp.getheaders()));conn.close()
                    return result
                self.assertEqual(req("GET","/")[0],401)
                status,_,page_headers=req("GET","/participate?link="+link)
                self.assertEqual(status,200)
                self.assertEqual(page_headers["Referrer-Policy"],"same-origin")
                self.assertIn("form-action 'self' https://www.tumblr.com/oauth2/authorize;",page_headers["Content-Security-Policy"])
                self.assertEqual(req("GET","/")[2]["Referrer-Policy"],"no-referrer")
                self.assertEqual(req("POST","/participate/start",{"link":link,"consent":"yes"},origin=False)[0],403)
                # Expired OAuth state must not accumulate or displace active sessions.
                with closing(connect(dbpath)) as db:
                    with db:
                        db.execute("INSERT INTO campaign_participant_sessions VALUES(?,?,NULL,?)",("old-session","multi",now+120))
                        db.execute("INSERT INTO campaign_participant_oauth VALUES(?,?,?)",("expired-state","old-session",now-1))
                status,_,headers=req("POST","/participate/start",{"link":link,"consent":"yes"})
                self.assertEqual(status,303)
                self.assertIn("Secure",headers["Set-Cookie"])
                self.assertTrue(headers["Location"].startswith("https://www.tumblr.com/oauth2/authorize?"))
                self.assertIn("HttpOnly",headers["Set-Cookie"])
                with closing(connect(dbpath)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM campaign_participant_oauth WHERE state_digest='expired-state'").fetchone()[0],0)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM campaign_participant_sessions WHERE session_digest='old-session'").fetchone()[0],1)
                cookie=headers["Set-Cookie"].split(";",1)[0]
                query="/oauth/callback?state="+"s"*43+"&code=ci-test"
                self.assertEqual(req("GET",query,cookie=cookie)[0],303)
                self.assertEqual(req("GET",query,cookie=cookie)[0],400)
                self.assertTrue(all(b=="participant-test-token" for _,b in provider.calls))
                self.assertIn("応募済み",req("GET","/participate?link="+link,cookie=cookie)[1])
                with closing(connect(dbpath)) as db:
                    contest=CampaignContest(db,clock=lambda:now+61)
                    self.assertEqual(len(contest.draw("multi").winners),1)
                self.assertIn("当選",req("GET","/participate?link="+link,cookie=cookie)[1])
                # The returning winner may no longer follow the blog. After
                # the draw, authenticate the same saved identity without
                # querying the follow-duration endpoint or granting a new entry.
                provider.followed=False
                provider.duration=None
                provider.calls.clear()
                status,_,headers=req("POST","/participate/start",{"link":link,"consent":"yes"})
                self.assertEqual(status,303)
                cookie=headers["Set-Cookie"].split(";",1)[0]
                self.assertEqual(req("GET",query,cookie=cookie)[0],303)
                self.assertEqual(provider.calls,[("/v2/user/info","participant-test-token")])
                self.assertIn("当選",req("GET","/participate?link="+link,cookie=cookie)[1])
                provider.followed=True
                provider.duration=2
                fields={"link":link,"recipient":"Test Recipient","postal_code":"000-0000","address":"Example","consent":"yes"}
                self.assertEqual(req("POST","/participate/claim",fields)[0],400)
                self.assertEqual(req("POST","/participate/claim",fields,cookie=cookie)[0],200)
                self.assertEqual(req("POST","/participate/claim",fields,cookie=cookie)[0],400)
                self.assertEqual(req("GET","/campaigns/shipping?campaign=multi",cookie=cookie)[0],401)
                self.assertIn("Test Recipient",req("GET","/campaigns/shipping?campaign=multi",bearer=token)[1])
                self.assertEqual(req("GET","/",cookie=cookie)[0],401)
                # A second campaign exercises the actual Telegram-first browser
                # route, OAuth state/cookie, consent and one-time merge.
                import secrets
                reverse=secrets.token_urlsafe(32)
                key=c.digest(reverse)
                with closing(connect(dbpath)) as db:
                    contest=CampaignContest(db,clock=lambda:now-10)
                    contest.create("reverse","別の賞品",deadline=now+120,winners=1,claim_seconds=60,
                                   gate_topic_id="100",entry_mode="channels",owner_blog="owner",
                                   channel_counts={"tumblr":0,"telegram":0,"both":1},
                                   channel_quantities={"tumblr":1,"telegram":1,"both":4})
                    public_url(db,"reverse")
                    with db:
                        db.execute("INSERT INTO campaign_entries(campaign_id,applicant_id,entered_at,status) VALUES(?,?,?,'entered')",("reverse","45",now))
                        db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES(?,'telegram',?,?,?,?)",("reverse","45","45",now,now))
                        db.execute("INSERT INTO campaign_reverse_links(token_digest,campaign_id,telegram_user,expires_at,used_subject,delivery_state) VALUES(?,?,?,?,NULL,'sent')",(key,"reverse","45",now+120))
                self.assertIn("Tumblrで応募する",req("GET","/participate?reverse="+reverse)[1])
                self.assertEqual(req("POST","/participate/start",{"consent":"no","reverse":reverse})[0],400)
                status,_,headers=req("POST","/participate/start",{"consent":"yes","reverse":reverse})
                self.assertEqual(status,303)
                cookie=headers["Set-Cookie"].split(";",1)[0]
                status,_,headers=req("GET",query,cookie=cookie)
                self.assertEqual(status,303)
                self.assertIn("応募条件：両方",req("GET",headers["Location"],cookie=cookie)[1])
                self.assertEqual(req("GET","/participate?reverse="+reverse)[0],400)
                self.assertEqual(req("GET",query,cookie=cookie)[0],400)
                with closing(connect(dbpath)) as db:
                    rows=CampaignContest(db).entries("reverse")
                    self.assertEqual([(e["applicant_id"],e["cohort"],e["quantity"]) for e in rows],[("45","both",4)])
                    contest=CampaignContest(db,clock=lambda:now+121)
                    self.assertEqual(list(contest.draw("reverse").winners), ["45"])
                    ticket=contest.issue_claim_ticket("reverse","45")["claim_ticket"]
                status,body,_=req("GET","/participate/claim?ticket="+ticket)
                self.assertEqual(status,200)
                self.assertIn("賞品：4点",body)
                self.assertNotIn("participant-test-token",body)

