"""Actual existing Telegram GATE bridge to the Tumblr campaign ledger.
The Bot owns source visits, identity and DM receipts. Tumblr owns all terms,
attribution and entries. No new HTTP service or second database.
"""
import hashlib
import secrets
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
        self._reconcile_reverse_link(now)
        self._offer_reverse_link(now)
        self._process_reverse_revisit(now)
        self._notify_reverse_completion(now)

    def _notify_reverse_completion(self,now):
        """After participant OAuth, deliver the same recipient-bound dual status.
        The browser callback never sends a DM. Reuse the original GATE visit
        and operation key, so receipt recovery cannot create another message.
        """
        from tumblrkit import campaign_channels as c
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reverse_links'").fetchone():
            return
        c.migrate_reverse_readback(self.db)
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute(
                "SELECT r.token_digest,r.campaign_id,r.telegram_user,g.posting_topic_id,i.link_id,i.event_seq "
                "FROM campaign_reverse_links r JOIN campaign_gate_topics g ON g.campaign_id=r.campaign_id "
                "JOIN campaign_channel_draw_modes m ON m.campaign_id=r.campaign_id AND m.mode='channel_bonus' "
                "JOIN campaign_contests c ON c.campaign_id=r.campaign_id "
                "JOIN campaigns a ON a.id=r.campaign_id "
                "JOIN gate_entry_links l ON l.posting_topic_id=g.posting_topic_id "
                "JOIN campaign_links cl ON cl.link_id=l.link_id AND cl.campaign_id=r.campaign_id "
                "JOIN gate_entry_inbox i ON i.link_id=l.link_id AND i.user_id=r.telegram_user "
                "WHERE r.used_subject IS NOT NULL AND r.dual_status_sent=0 AND r.checked_at<=? "
                "AND c.state='open' AND a.active=1 "
                "AND i.state='verified' AND i.reason='gate_member_verified' "
                "AND EXISTS(SELECT 1 FROM campaign_channel_evidence e WHERE e.campaign_id=r.campaign_id "
                "AND e.applicant_id=r.telegram_user AND e.channel='tumblr' AND e.subject=r.used_subject) "
                "ORDER BY r.checked_at,r.token_digest,i.event_seq,i.link_id LIMIT 1",(now-60,)).fetchone()
            if not row:
                return
            key,campaign,user,topic,link,seq=row
            self.db.execute("UPDATE campaign_reverse_links SET checked_at=? WHERE token_digest=?",(now,key))
        if self._entry_status_dm(campaign,topic,link,seq,user,"both",now):
            with self.db:
                self.db.execute("UPDATE campaign_reverse_links SET dual_status_sent=1 WHERE token_digest=? AND used_subject IS NOT NULL",(key,))

    def _reconcile_reverse_link(self,now):
        """Recover one existing GATE delivery receipt, never send again."""
        from tumblrkit import campaign_channels as c
        lookup=getattr(self.telegram,"winner_readback",None)
        if not callable(lookup):
            return
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reverse_links'").fetchone():
            return
        c.migrate_reverse_readback(self.db)
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute(
                "SELECT r.token_digest,r.campaign_id,r.telegram_user,g.posting_topic_id,r.delivery_operation,r.active_digest "
                "FROM campaign_reverse_links r JOIN campaign_gate_topics g ON g.campaign_id=r.campaign_id "
                "JOIN campaign_contests c ON c.campaign_id=r.campaign_id "
                "JOIN campaigns a ON a.id=r.campaign_id "
                "WHERE r.delivery_state IN ('sending','needs_reconcile') "
                "AND r.used_subject IS NULL AND r.expires_at>? AND c.state='open' "
                "AND c.deadline>? AND a.active=1 AND r.checked_at<=? "
                "ORDER BY r.checked_at,r.token_digest LIMIT 1",(now,now,now-60)).fetchone()
            if not row:
                return
            key,campaign,user,topic,operation,generation=row
            self.db.execute("UPDATE campaign_reverse_links SET checked_at=? WHERE token_digest=?",(now,key))
        event=operation or hashlib.sha256(("campaign-account-link:"+campaign+":"+user).encode()).hexdigest()
        try:
            receipt=lookup(topic,user,event)
        except (OSError,ValueError,TypeError):
            return
        message=receipt.get("message_id") if isinstance(receipt,dict) and receipt.get("verified") is True else None
        if not isinstance(message,str) or not re.fullmatch(r"[1-9][0-9]{0,15}",message):
            return
        with self.db:
            self.db.execute("UPDATE campaign_reverse_links SET delivery_state='sent' "
                            "WHERE token_digest=? AND active_digest IS ? AND delivery_state IN ('sending','needs_reconcile')",(key,generation))

    def _offer_bonus_dm(self,campaign,topic,user,event,url):
        from tumblrkit import campaign_channels as c
        send=getattr(self.telegram,"offer_campaign_bonus",None)
        if c.current_member_application(self.db,campaign) and callable(send):
            allocation=c.terms(self.db,campaign)
            qty=allocation["quantities"]
            condition=c.tumblr_condition(allocation,"対象キャンペーン投稿のリブログ")
            notice=("🎉 応募が完了しました！\n\nTelegramキャンペーンへの応募を受け付けました。\n\n──────────\n\n"
                    "🎁 ダブルチャンス！\n\nTumblrでも応募すると、当選時の賞品が増えるチャンス！\n\n"
                    "応募条件\n・"+condition+"\n\n両方の応募条件を達成して当選すると、合計"+str(qty["both"])+"個プレゼント！\n\n"
                    "Tumblrをお持ちでない方も新規登録から応募できます。\nTelegramだけの応募でも有効です。")
            return send(topic,user,event,url,notice)
        return self.telegram.offer_account_link(topic,user,event,url)

    def _offer_reverse_link(self,now):
        """One private link offer for a qualified Telegram-only applicant; never blind resend."""
        from tumblrkit import campaign_channels as c
        from tumblrkit.campaign_participant import ORIGIN,public_url
        from urllib.parse import urlencode
        method=getattr(self.telegram,"offer_account_link",None)
        support=getattr(self.telegram,"supports_account_link",None)
        if not callable(method) or not callable(support):
            return
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reverse_links'").fetchone():
            return
        c.migrate_reverse_readback(self.db)
        row=self.db.execute("SELECT e.campaign_id,e.applicant_id,c.deadline,g.posting_topic_id "
            "FROM campaign_entries e JOIN campaign_contests c ON c.campaign_id=e.campaign_id "
            "JOIN campaign_channel_terms t ON t.campaign_id=e.campaign_id "
            "JOIN campaign_gate_topics g ON g.campaign_id=e.campaign_id "
            "JOIN campaigns a ON a.id=e.campaign_id "
            "WHERE c.state='open' AND a.active=1 AND c.deadline>? AND (t.both_winners>0 OR EXISTS(SELECT 1 FROM campaign_channel_draw_modes m WHERE m.campaign_id=e.campaign_id AND m.mode='channel_bonus')) AND e.status='entered' "
            "AND EXISTS(SELECT 1 FROM campaign_channel_evidence x WHERE x.campaign_id=e.campaign_id AND x.applicant_id=e.applicant_id AND x.channel='telegram') "
            "AND NOT EXISTS(SELECT 1 FROM campaign_channel_evidence x WHERE x.campaign_id=e.campaign_id AND x.applicant_id=e.applicant_id AND x.channel='tumblr') "
            "AND NOT EXISTS(SELECT 1 FROM campaign_reverse_links x WHERE x.campaign_id=e.campaign_id AND x.telegram_user=e.applicant_id) "
            "ORDER BY e.entered_at,e.applicant_id LIMIT 1",(now,)).fetchone()
        if not row:return
        campaign,user,deadline,topic=row
        try:
            if not support(topic):return
        except (OSError,ValueError,TypeError):return
        # Result redirect uses the same existing public campaign route.
        public_url(self.db,campaign)
        token=secrets.token_urlsafe(32);key=c.digest(token)
        with self.db:
            inserted=self.db.execute("INSERT OR IGNORE INTO campaign_reverse_links(token_digest,campaign_id,telegram_user,expires_at,used_subject,delivery_state,checked_at,issued_at) VALUES(?,?,?,?,NULL,'sending',?,?)",
                                     (key,campaign,user,deadline,now,now)).rowcount
        if inserted!=1:return
        event=hashlib.sha256(("campaign-account-link:"+campaign+":"+user).encode()).hexdigest()
        url=ORIGIN+"/participate?"+urlencode({"reverse":token})
        verified=False
        try:
            result=self._offer_bonus_dm(campaign,topic,user,event,url)
            verified=isinstance(result,dict) and result.get("verified") is True
        except (OSError,ValueError,TypeError):pass
        with self.db:
            self.db.execute("UPDATE campaign_reverse_links SET delivery_state=? WHERE token_digest=? AND active_digest IS NULL",
                            ("sent" if verified else "needs_reconcile",key))

    def _process_reverse_revisit(self,now):
        """Rotate only after an authenticated repeat visit by an admitted recipient."""
        from tumblrkit import campaign_channels as c
        from tumblrkit.campaign_participant import ORIGIN
        from urllib.parse import urlencode
        method=getattr(self.telegram,"offer_account_link",None)
        support=getattr(self.telegram,"supports_account_link",None)
        if not callable(method) or not callable(support):return
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reverse_links'").fetchone():return
        c.migrate_reverse_readback(self.db)
        row=self.db.execute("SELECT v.link_id,v.event_seq,v.user_id,v.opened_at,l.posting_topic_id,cl.campaign_id,cl.source_post_id "
            "FROM gate_entry_revisits v JOIN gate_entry_links l ON l.link_id=v.link_id "
            "JOIN campaign_links cl ON cl.link_id=v.link_id WHERE v.state='pending' ORDER BY v.opened_at,v.event_seq LIMIT 1").fetchone()
        if not row:return
        link,seq,user,opened,topic,campaign,source=row
        try:
            if not support(topic):return
        except (OSError,ValueError,TypeError):return
        token=secrets.token_urlsafe(32);generation=c.digest(token)
        operation=hashlib.sha256(f"campaign-account-link-reissue:{link}:{seq}".encode()).hexdigest()
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            if not self.db.execute("SELECT 1 FROM gate_entry_revisits WHERE link_id=? AND event_seq=? AND state='pending'",(link,seq)).fetchone():return
            existing=self.db.execute("SELECT r.token_digest,r.issued_at,ct.deadline FROM campaign_reverse_links r "
                "JOIN campaign_contests ct ON ct.campaign_id=r.campaign_id JOIN campaigns a ON a.id=r.campaign_id "
                "JOIN campaign_entries e ON e.campaign_id=r.campaign_id AND e.applicant_id=r.telegram_user "
                "WHERE r.campaign_id=? AND r.telegram_user=? AND r.used_subject IS NULL "
                "AND ct.state='open' AND ct.deadline>? AND a.active=1 AND e.status='entered' "
                "AND EXISTS(SELECT 1 FROM campaign_channel_evidence x WHERE x.campaign_id=r.campaign_id AND x.applicant_id=r.telegram_user AND x.channel='telegram') "
                "AND NOT EXISTS(SELECT 1 FROM campaign_channel_evidence x WHERE x.campaign_id=r.campaign_id AND x.applicant_id=r.telegram_user AND x.channel='tumblr')",(campaign,user,now)).fetchone()
            eligible=(source in ("campaign-entry","campaign-member","campaign-apply") and campaign_topic(self.db,campaign)==topic and existing and existing[1]+60<=opened<=now)
            if not eligible:
                self.db.execute("UPDATE gate_entry_revisits SET state='rejected' WHERE link_id=? AND event_seq=?",(link,seq));return
            stable,_,deadline=existing
            self.db.execute("UPDATE campaign_reverse_links SET active_digest=?,delivery_operation=?,issued_at=?,checked_at=?,expires_at=?,delivery_state='sending' WHERE token_digest=?",(generation,operation,now,now,deadline,stable))
            self.db.execute("UPDATE gate_entry_revisits SET state='processed' WHERE link_id=? AND event_seq=?",(link,seq))
        verified=False
        try:
            reply=self._offer_bonus_dm(campaign,topic,user,operation,ORIGIN+"/participate?"+urlencode({"reverse":token}))
            verified=isinstance(reply,dict) and reply.get("verified") is True
        except (OSError,ValueError,TypeError):pass
        with self.db:
            self.db.execute("UPDATE campaign_reverse_links SET delivery_state=? WHERE token_digest=? AND active_digest=?",
                ("sent" if verified else "needs_reconcile",stable,generation))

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
            revisit=event.get("revisit",False)
            if type(revisit) is not bool:raise ValueError("campaign_event_unverified")
            batch.append((int(seq),user,opened,username,revisit))
        for seq,user,opened,username,revisit in batch:
            event_id=hashlib.sha256(f"gate-entry:{link}:{seq}".encode()).hexdigest()
            # A source visit, inbox identity and cursor are one durable fact.
            # Do not count a click when its identity conflicts with the inbox.
            with self.db:
                if not self.db.in_transaction:
                    self.db.execute("BEGIN IMMEDIATE")
                if revisit:
                    original=self.db.execute("SELECT opened_at,state,reason,event_seq FROM gate_entry_inbox WHERE link_id=? AND user_id=?",(link,user)).fetchone()
                    if not original or opened<original[0]:raise ValueError("campaign_revisit_unverified")
                    self.db.execute("INSERT OR IGNORE INTO gate_entry_revisits(link_id,event_seq,user_id,opened_at) VALUES(?,?,?,?)",(link,seq,user,opened))
                    if self.db.execute("SELECT user_id,opened_at FROM gate_entry_revisits WHERE link_id=? AND event_seq=?",(link,seq)).fetchone()!=(user,opened):
                        raise ValueError("campaign_event_conflict")
                    # A genuine new visit can recover the historical refusal
                    # caused by the former new-member-only policy. Preserve the
                    # original visit and require the normal fresh membership
                    # check; never reinterpret an identity/consent refusal.
                    if original[1:3]==("rejected","campaign_existing_member"):
                        from tumblrkit import campaign_channels as channels
                        route=self.db.execute("SELECT campaign_id,source_post_id FROM campaign_links WHERE link_id=?",(link,)).fetchone()
                        if route and route[1] in ("campaign-apply","campaign-entry","campaign-member") and campaign_topic(self.db,route[0])==topic and channels.current_member_application(self.db,route[0]):
                            moment=int(time.time())
                            try:starts,deadline=channels.open_window(self.db,route[0],moment)
                            except ValueError:pass
                            else:
                                allocation=channels.terms(self.db,route[0])
                                if allocation.get("draw_mode")=="channel_bonus" and starts<=original[0]<=opened<=moment<deadline:
                                    changed=self.db.execute("UPDATE gate_entry_inbox SET state='pending',checked_at=0 WHERE link_id=? AND event_seq=? AND state='rejected' AND reason='campaign_existing_member'",(link,original[3])).rowcount
                                    if changed:self.db.execute("UPDATE gate_entry_revisits SET state='processed' WHERE link_id=? AND event_seq=?",(link,seq))
                    self.db.execute("UPDATE gate_entry_links SET cursor=MAX(cursor,?) WHERE link_id=?",(seq,link))
                    continue
                self.db.execute("INSERT OR IGNORE INTO gate_entry_inbox(link_id,event_seq,user_id,opened_at,username) VALUES(?,?,?,?,?)",(link,seq,user,opened,username))
                row=self.db.execute("SELECT user_id,opened_at FROM gate_entry_inbox WHERE link_id=? AND event_seq=?",(link,seq)).fetchone()
                if row!=(user,opened):raise ValueError("campaign_event_conflict")
                self.db.execute("INSERT OR IGNORE INTO events(id,kind,source,at) VALUES(?,?,?,?)",(event_id,"entry",link,utc_now()))
                event=self.db.execute("SELECT kind,source FROM events WHERE id=?",(event_id,)).fetchone()
                if event!=("entry",link):raise ValueError("campaign_event_id_conflict")
                self.db.execute("UPDATE gate_entry_links SET cursor=MAX(cursor,?) WHERE link_id=?",(seq,link))

    def _entry_status_dm(self,campaign,topic,link,seq,user,kind,now):
        """Recipient-bound status delivery; no new admission from a status request."""
        from tumblrkit import campaign_channels as c
        from tumblrkit.campaign_participant import _public_link
        allocation=c.terms(self.db,campaign)
        if not allocation or allocation.get("draw_mode")!="channel_bonus":return False
        support=getattr(self.telegram,"supports_campaign_status",None)
        send=getattr(self.telegram,"campaign_status_dm",None)
        if not callable(support) or not callable(send):return False
        event=hashlib.sha256(f"campaign-status:{link}:{seq}:{kind}".encode()).hexdigest()
        if self.db.execute("SELECT 1 FROM events WHERE id=? AND kind='campaign_status_dm_verified'",(event,)).fetchone():return True
        title=self.db.execute("SELECT name FROM campaigns WHERE id=?",(campaign,)).fetchone()[0]
        url_link=None
        if kind=="both":
            text=f"🎊 {title}：ダブルチャンス応募完了！\n✓ Tumblr応募済み\n✓ Telegram応募済み\n当選時の賞品：合計{allocation['quantities']['both']}点。"
            if c.confirmed_flow(self.db,campaign):text+="\n応募ページで抽選結果の通知方法（メール・Telegram）を選択してください。"
            url_link=_public_link(self.db,campaign)
        elif kind=="telegram":
            text=f"🎉 {title}：Telegram応募済みです。\nTumblrでも応募する場合は、あなた専用の応募案内DMから進んでください。紛失時は元のTelegram応募リンクを開き直してください。Telegram単独応募も有効です。"
        else:
            text=f"{title}\nすでにグループに参加されているため、今回のTelegram新規参加枠は対象外です。成立済みのTumblr応募はこの操作で変更されません。"
            contest=self.db.execute("SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
            if contest and contest[0]=="open" and now<contest[1]:
                text+="\nTumblrの応募条件を満たせばTumblr枠に応募できます。アカウントをお持ちでない方も登録からご案内します。"
                url_link=_public_link(self.db,campaign)
        try:
            if not support(topic):return False
            reply=send(topic,user,event,text,url_link)
        except (OSError,ValueError,TypeError,PermissionError):
            return False
        if not isinstance(reply,dict) or reply.get("verified") is not True:return False
        record_event(self.db,event,"campaign_status_dm_verified",link)
        return True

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
        from tumblrkit import campaign_channels as channels
        allocation=channels.terms(self.db,campaign) if contest else None
        bonus=bool(allocation and allocation.get("draw_mode")=="channel_bonus")
        source=self.db.execute("SELECT source_post_id FROM campaign_links WHERE link_id=?",(link,)).fetchone()
        is_member_route=bool(source and source[0]=="campaign-member")
        # Member-only guidance is an entry-stage message, never a result notice.
        # After drawing/closure, retain the existing ledger and reject this visit.
        if bonus and is_member_route and contest[0]!="open":
            finish("rejected","campaign_not_accepting_entries");return
        if bonus and is_member_route and self.db.execute("SELECT 1 FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=? AND channel='telegram'",(campaign,user)).fetchone():
            group=channels.cohort(self.db,campaign,user)
            if self._entry_status_dm(campaign,topic,link,seq,user,group,now):finish("verified","campaign_status_delivered")
            return
        if bonus and channels.current_member_application(self.db,campaign) and source and (source[0] in ("campaign-apply","campaign-entry","campaign-member") or source[0].startswith("consent:")):
            try:
                proof=self.telegram.perform("telegram.check_membership",topic+":"+user,{})
            except (OSError,ValueError,TypeError,PermissionError):return
            evidence={"mode":"member"} if isinstance(proof,dict) and proof.get("verified") is True else None
            if evidence is None:return  # wait for the existing approval questions and actual membership
        else:
            evidence=GateEligibility(self.db,self.telegram).verified_evidence(campaign,user)
        if evidence is None:
            if bonus:
                check=getattr(self.telegram,"entry_join_status",None)
                try:status=check(topic,link,user) if callable(check) else None
                except (OSError,ValueError,TypeError,PermissionError):return
                if isinstance(status,dict) and status.get("join_status")=="existing":
                    if self._entry_status_dm(campaign,topic,link,seq,user,"existing",now):
                        finish("rejected","campaign_existing_member")
            return
        proof=lambda c,u:c==campaign and u==user
        try:
            if code:
                if contest and (contest[0]!="open" or now>=contest[1]):
                    # Recover only previously committed exact attribution.
                    prior=self.db.execute("SELECT 1 FROM memberships m JOIN referrals r "
                        "ON r.campaign_id=m.campaign_id AND r.referrer_id=m.referrer_id "
                        "WHERE m.campaign_id=? AND m.member_id=? AND r.code=?",
                        (campaign,user,code)).fetchone()
                    if not prior:
                        finish("rejected","campaign_referral_cutoff");return
                else:
                    ReferralManager(self.db,gate=proof).confirm(campaign,user,code)
            if contest:
                if contest[0]=="open" and now<contest[1]:
                    from tumblrkit import campaign_channels as channels
                    if channels.terms(self.db,campaign):
                        channels.record_telegram(self.db,campaign,link,seq,user,evidence,now)
                        if bonus and channels.cohort(self.db,campaign,user)=="both":
                            if not self._entry_status_dm(campaign,topic,link,seq,user,"both",now):return
                    else:
                        CampaignContest(self.db,eligibility=proof).enter(campaign,user)
                elif (bonus and contest[0]=="open"
                      and channels.cohort(self.db,campaign,user)=="both"
                      and self.db.execute("SELECT 1 FROM campaign_channel_links WHERE campaign_id=? AND link_id=? AND used_by=?",(campaign,link,user)).fetchone()):
                    # Admission already committed while the window was open.
                    # Recover only its idempotent status DM before drawing,
                    # never qualify a new entrant after the cutoff.
                    if not self._entry_status_dm(campaign,topic,link,seq,user,"both",now):return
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
        title=campaign
        if self.db is not None:
            named=self.db.execute("SELECT name FROM campaigns WHERE id=?",(campaign,)).fetchone()
            if named and isinstance(named[0],str) and named[0].strip():title=named[0]
        if self.db is not None and outcome=="result":
            from tumblrkit.campaign_runtime import result_token
            from tumblrkit.campaign_participant import ORIGIN
            from urllib.parse import urlencode
            url=ORIGIN+"/participate/result?"+urlencode({"result":result_token(self.db,campaign,user)})
            text="企画「"+title+"」の抽選結果を確認できます。\n本人専用リンク（共有しないでください）："+url
            reply=self.telegram.winner_dm(self.topic,user,event,text)
            return {"message_ref":self._reference(reply)}
        text="企画「"+title+"」の結果："+labels.get(outcome,outcome)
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

class TelegramContactNotice(WinnerNotice):
    def __init__(self,telegram,topic,contact,db,applicant):
        super().__init__(telegram,topic,contact["telegram_user"],db)
        self.link,self.applicant=contact["telegram_link"],applicant
    def publish(self,event,campaign,user,outcome):
        from tumblrkit.campaign_contacts import neutral_message
        if user!=self.applicant or outcome!="result":raise ValueError("campaign_recipient_mismatch")
        return {"message_ref":self._reference(self.telegram.notification_dm(self.topic,self.user,self.link,event,neutral_message(self.db,campaign)))}

def deliver_notice(db,telegram,campaign,event,*,mail=None):
    owner=CampaignContest(db)
    item=next((i for i in owner.notification_history(campaign) if i["event_id"]==event),None)
    if item is None:raise ValueError("campaign_notification_not_pending")
    if item["state"]=="verified":
        return {"verified":True,"state":"verified","event_id":event,"message_ref":item["message_ref"]}
    from tumblrkit.campaign_contacts import for_applicant,SMTPMail,EmailResultNotice,uses_contact_choice
    if uses_contact_choice(db,campaign,item["applicant_id"]):
        contact=for_applicant(db,campaign,item["applicant_id"])
        if not contact or contact["verified_at"] is None or item["outcome"]!="result":raise ValueError("campaign_contact_not_connected")
        if contact["method"]=="email":
            mail=mail if mail is not None else SMTPMail()
            if not mail.ready():raise ValueError("campaign_mail_not_connected")
            messenger=EmailResultNotice(db,mail,contact["email"])
        else:
            topic=campaign_topic(db,campaign)
            if not contact["telegram_link"] and contact["telegram_user"]==item["applicant_id"] and not item["applicant_id"].startswith("tumblr:"):
                if not capable(telegram,topic):raise ValueError("campaign_messenger_not_connected")
                messenger=WinnerNotice(telegram,topic,item["applicant_id"],db)
            else:
                if not callable(getattr(telegram,"supports_notification_contact",None)) or not telegram.supports_notification_contact(topic):raise ValueError("campaign_messenger_not_connected")
                messenger=TelegramContactNotice(telegram,topic,contact,db,item["applicant_id"])
    else:
        topic=campaign_topic(db,campaign)
        if not capable(telegram,topic):raise ValueError("campaign_messenger_not_connected")
        messenger=WinnerNotice(telegram,topic,item["applicant_id"],db)
    if item["state"]=="pending":
        result=owner.dispatch_notification(event,messenger)
    else:
        result=owner.reconcile_notification(event,messenger)
    return {**result,"verified":result["state"]=="verified"}


def deliver_authorized_notice(db,telegram,*,mail=None):
    """Use the existing owner timer and recipient-bound delivery receipt."""
    task=CampaignContest(db).next_authorized_notice()
    if task is None:
        return None
    return deliver_notice(db,telegram,task["campaign_id"],task["event_id"],mail=mail)
