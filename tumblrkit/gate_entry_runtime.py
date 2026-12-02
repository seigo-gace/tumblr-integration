"""Actual existing Telegram GATE bridge to the Tumblr campaign ledger.
The Bot owns source visits, identity and DM receipts. Tumblr owns all terms,
attribution and entries. No new HTTP service or second database.
"""
import hashlib
import re
import time
from tumblrkit.integration import CoreLinkStore
from tumblrkit.campaign_runtime import CampaignContest, GateEligibility
from tumblrkit.referral_runtime import ReferralManager
from tumblrkit.core import record_event, utc_now

def campaign_topic(db,campaign):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_gate_topics'").fetchone():
        row=db.execute("SELECT posting_topic_id FROM campaign_gate_topics WHERE campaign_id=?",(campaign,)).fetchone()
        if row:return row[0]
    row=db.execute("SELECT posting_topic_id FROM referral_gate_topics WHERE campaign_id=?",(campaign,)).fetchone()
    return row[0] if row else None

def capable(telegram,topic):
    method=getattr(telegram,"campaign_capabilities",None)
    if not callable(method) or not topic:return False
    try:return method(topic) is True
    except (OSError,ValueError,TypeError):return False

def bind_referral_topic(db,telegram,campaign,topic):
    if not isinstance(topic,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",topic):
        raise ValueError("referral_gate_topic_invalid")
    existing=campaign_topic(db,campaign)
    if existing:
        if existing!=topic:raise ValueError("referral_gate_topic_locked")
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_contests'").fetchone():
        if db.execute("SELECT 1 FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone():
            raise ValueError("campaign_gate_topic_required")
    if not capable(telegram,topic):raise ValueError("referral_gate_not_connected")
    with db:
        db.execute("INSERT INTO referral_gate_topics VALUES(?,?) ON CONFLICT(campaign_id) DO NOTHING",(campaign,topic))
        if campaign_topic(db,campaign)!=topic:raise ValueError("referral_gate_topic_locked")

class GateEntry:
    def __init__(self,db,telegram):
        self.db,self.telegram=db,telegram

    def prepare(self,campaign,source,referral_code=None,*,local_only=True):
        topic=campaign_topic(self.db,campaign)
        if not local_only and not capable(self.telegram,topic):
            return {"link_id":None,"public_url":None}
        link=CoreLinkStore(self.db).create(campaign,source)
        previous=self.db.execute("SELECT posting_topic_id,referral_code,public_url FROM gate_entry_links WHERE link_id=?",(link,)).fetchone()
        if previous:
            if previous[0]!=topic or previous[1]!=referral_code:
                raise ValueError("campaign_link_binding_conflict")
            return {"link_id":link,"public_url":previous[2]}
        if not capable(self.telegram,topic):
            return {"link_id":link,"public_url":None}
        reply=self.telegram.prepare_entry(topic,link)
        url=reply.get("public_url") if isinstance(reply,dict) else None
        if (not isinstance(reply,dict) or reply.get("verified") is not True
                or not isinstance(url,str)
                or url.lower()!="https://t.me/gaybbs_bot?start=tc_".lower()+link.lower()
                or not url.endswith("tc_"+link)):
            raise ValueError("campaign_link_unverified")
        with self.db:
            self.db.execute("INSERT INTO gate_entry_links(link_id,posting_topic_id,referral_code,public_url) VALUES(?,?,?,?) ON CONFLICT(link_id) DO NOTHING",(link,topic,referral_code,url))
            row=self.db.execute("SELECT posting_topic_id,referral_code,public_url FROM gate_entry_links WHERE link_id=?",(link,)).fetchone()
            if row!=(topic,referral_code,url):raise ValueError("campaign_link_binding_conflict")
        return {"link_id":link,"public_url":url}

    def sync_once(self):
        """One page and one pending identity per timer tick. No blind write retries."""
        now=int(time.time())
        row=self.db.execute("SELECT g.link_id,g.posting_topic_id,g.cursor,c.campaign_id FROM gate_entry_links g JOIN campaign_links c ON c.link_id=g.link_id JOIN campaigns a ON a.id=c.campaign_id WHERE a.active=1 ORDER BY g.last_polled,g.link_id LIMIT 1").fetchone()
        if row:
            link,topic,cursor,campaign=row
            with self.db:self.db.execute("UPDATE gate_entry_links SET last_polled=? WHERE link_id=?",(now,link))
            if campaign_topic(self.db,campaign)==topic:
                try:self._receive(link,topic,cursor)
                except (OSError,ValueError,TypeError):pass
        pending=self.db.execute("SELECT i.link_id,i.event_seq,i.user_id,g.posting_topic_id,g.referral_code,c.campaign_id FROM gate_entry_inbox i JOIN gate_entry_links g ON g.link_id=i.link_id JOIN campaign_links c ON c.link_id=g.link_id WHERE i.state='pending' AND i.checked_at<=? ORDER BY i.checked_at,i.event_seq LIMIT 1",(now-30,)).fetchone()
        if pending:self._admit(pending,now)

    def _receive(self,link,topic,cursor):
        reply=self.telegram.entry_events(topic,link,cursor)
        events=reply.get("events") if isinstance(reply,dict) and reply.get("verified") is True else None
        if not isinstance(events,list) or len(events)>10:raise ValueError("campaign_event_unverified")
        batch=[]
        for event in events:
            if not isinstance(event,dict):raise ValueError("campaign_event_unverified")
            seq,user,opened=event.get("seq"),event.get("user_id"),event.get("opened_at")
            if (not isinstance(seq,str) or not re.fullmatch(r"[1-9][0-9]{0,17}",seq)
                    or int(seq)<=cursor or (batch and int(seq)<=batch[-1][0])
                    or not isinstance(user,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",user)
                    or type(opened) is not int or opened<=0):raise ValueError("campaign_event_unverified")
            username=event.get("username")
            if username is not None and (not isinstance(username,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,32}",username)):
                raise ValueError("campaign_event_unverified")
            batch.append((int(seq),user,opened,username))
        for seq,user,opened,username in batch:
            event_id=hashlib.sha256(f"gate-entry:{link}:{seq}".encode()).hexdigest()
            # A source visit, inbox identity and cursor are one durable fact.
            # Do not count a click when its identity conflicts with the inbox.
            with self.db:
                if not self.db.in_transaction:
                    self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("INSERT OR IGNORE INTO gate_entry_inbox(link_id,event_seq,user_id,opened_at,username) VALUES(?,?,?,?,?)",(link,seq,user,opened,username))
                row=self.db.execute("SELECT user_id,opened_at FROM gate_entry_inbox WHERE link_id=? AND event_seq=?",(link,seq)).fetchone()
                if row!=(user,opened):raise ValueError("campaign_event_conflict")
                self.db.execute("INSERT OR IGNORE INTO events(id,kind,source,at) VALUES(?,?,?,?)",(event_id,"entry",link,utc_now()))
                event=self.db.execute("SELECT kind,source FROM events WHERE id=?",(event_id,)).fetchone()
                if event!=("entry",link):raise ValueError("campaign_event_id_conflict")
                self.db.execute("UPDATE gate_entry_links SET cursor=MAX(cursor,?) WHERE link_id=?",(seq,link))

    def _admit(self,pending,now):
        link,seq,user,topic,code,campaign=pending
        with self.db:self.db.execute("UPDATE gate_entry_inbox SET checked_at=? WHERE link_id=? AND event_seq=?",(now,link,seq))
        owner=CampaignContest(self.db)
        contest=self.db.execute("SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
        active=self.db.execute("SELECT active FROM campaigns WHERE id=?",(campaign,)).fetchone()
        def finish(state,reason):
            with self.db:self.db.execute("UPDATE gate_entry_inbox SET state=?,reason=? WHERE link_id=? AND event_seq=? AND state='pending'",(state,reason,link,seq))
        if not active or active[0]!=1 or campaign_topic(self.db,campaign)!=topic:
            finish("rejected","campaign_binding_inactive");return
        if contest and (contest[0]!="open" or now>=contest[1]):
            # Already admitted records survive a restart between ledger write and inbox completion.
            if not self.db.execute("SELECT 1 FROM campaign_entries WHERE campaign_id=? AND applicant_id=?",(campaign,user)).fetchone():
                finish("rejected","campaign_not_accepting_entries");return
        evidence=GateEligibility(self.db,self.telegram).verified_evidence(campaign,user)
        if evidence is None:return
        proof=lambda c,u:c==campaign and u==user
        try:
            if code:
                ReferralManager(self.db,gate=proof).confirm(campaign,user,code)
            if contest:
                if contest[0]=="open" and now<contest[1]:
                    from tumblrkit import campaign_channels as channels
                    if channels.terms(self.db,campaign):
                        channels.record_telegram(self.db,campaign,link,seq,user,evidence,now)
                    else:
                        CampaignContest(self.db,eligibility=proof).enter(campaign,user)
            event_id=hashlib.sha256(f"gate-verified:{link}:{seq}".encode()).hexdigest()
            record_event(self.db,event_id,"member_verified",link)
            finish("verified","gate_member_verified")
        except (ValueError,PermissionError) as exc:
            finish("rejected",str(exc)[:100])

class WinnerNotice:
    def __init__(self,telegram,topic,user,db=None):
        self.telegram,self.topic,self.user,self.db=telegram,topic,user,db
    def publish(self,event,campaign,user,outcome):
        if user!=self.user:raise ValueError("campaign_recipient_mismatch")
        labels={"winner":"当選","waitlisted":"補欠","claimed":"受取済み","expired":"受取期限切れ"}
        text="企画「"+campaign+"」の結果："+labels.get(outcome,outcome)
        if self.db is not None and outcome=="winner":
            from tumblrkit.campaign_participant import ORIGIN
            from tumblrkit import campaign_channels as channels
            from urllib.parse import urlencode
            row=self.db.execute("SELECT prize FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
            info=channels.award(self.db,campaign,user)
            if row:text+="\n賞品："+row[0]+("（"+str(info["quantity"])+"点）" if info else "")
            existing=self.db.execute("SELECT 1 FROM campaign_claim_tickets WHERE campaign_id=? AND applicant_id=?",(campaign,user)).fetchone()
            if not existing:
                ticket=CampaignContest(self.db).issue_claim_ticket(campaign,user)
                text+="\n受取フォーム："+ORIGIN+"/participate/claim?"+urlencode({"ticket":ticket["claim_ticket"]})
            else:
                text+="\n受取用リンクは発行済みです。運営にお問い合わせください。"
        reply=self.telegram.winner_dm(self.topic,user,event,text)
        return {"message_ref":self._reference(reply)}
    @staticmethod
    def _reference(reply):
        ident=reply.get("message_id") if isinstance(reply,dict) and reply.get("verified") is True else None
        return ident if isinstance(ident,str) and re.fullmatch(r"[1-9][0-9]{0,15}",ident) else None
    def readback(self,event,reference):
        return self._reference(self.telegram.winner_readback(self.topic,self.user,event,reference))==reference
    def lookup(self,event):
        return self._reference(self.telegram.winner_readback(self.topic,self.user,event))

def deliver_notice(db,telegram,campaign,event):
    owner=CampaignContest(db)
    item=next((i for i in owner.notification_history(campaign) if i["event_id"]==event),None)
    if item is None:raise ValueError("campaign_notification_not_pending")
    if item["state"]=="verified":
        return {"verified":True,"state":"verified","event_id":event,"message_ref":item["message_ref"]}
    topic=campaign_topic(db,campaign)
    if not capable(telegram,topic):raise ValueError("campaign_messenger_not_connected")
    if item["applicant_id"].startswith("tumblr:"):
        raise ValueError("campaign_tumblr_dm_not_connected")
    messenger=WinnerNotice(telegram,topic,item["applicant_id"],db)
    if item["state"]=="pending":
        result=owner.dispatch_notification(event,messenger)
    else:
        result=owner.reconcile_notification(event,messenger)
    return {**result,"verified":result["state"]=="verified"}


def deliver_authorized_notice(db,telegram):
    """Use the existing owner timer and recipient-bound delivery receipt."""
    task=CampaignContest(db).next_authorized_notice()
    if task is None:
        return None
    return deliver_notice(db,telegram,task["campaign_id"],task["event_id"])
