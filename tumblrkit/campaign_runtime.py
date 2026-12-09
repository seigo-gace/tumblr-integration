"""Owner-private campaign contest lifecycle on the existing core SQLite ledger.

This module does not send Telegram messages, request Tumblr API calls, or store
shipping addresses. The caller must inject *trusted* eligibility checks. A draw
is committed once; its seed and ranking never change on repeated requests.
"""
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from tumblrkit import campaign_channels as channels


SCHEMA = """
CREATE TABLE IF NOT EXISTS campaign_contests(
 campaign_id TEXT PRIMARY KEY REFERENCES campaigns(id),
 prize TEXT NOT NULL,
 deadline INTEGER NOT NULL,
 winner_count INTEGER NOT NULL CHECK(winner_count>0),
 claim_seconds INTEGER NOT NULL CHECK(claim_seconds>0),
 seed TEXT NOT NULL,
 seed_commitment TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('open','drawn','closed')),
 drawn_at INTEGER
);
CREATE TABLE IF NOT EXISTS campaign_result_modes(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 mode TEXT NOT NULL CHECK(mode IN ('notify','self_check')),
 result_secret TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_result_access(
 campaign_id TEXT NOT NULL, applicant_id TEXT NOT NULL,
 token_digest TEXT UNIQUE, revealed_at INTEGER,
 PRIMARY KEY(campaign_id,applicant_id),
 FOREIGN KEY(campaign_id,applicant_id) REFERENCES campaign_entries(campaign_id,applicant_id)
);
CREATE TABLE IF NOT EXISTS campaign_gate_topics(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 posting_topic_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_entry_modes(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 mode TEXT NOT NULL CHECK(mode IN ('member','new_join')),
 starts_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_entries(
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 applicant_id TEXT NOT NULL,
 entered_at INTEGER NOT NULL,
 rank INTEGER,
 status TEXT NOT NULL CHECK(status IN
 ('entered','winner','waitlisted','claimed','expired')),
 claim_deadline INTEGER,
 PRIMARY KEY(campaign_id,applicant_id),
 UNIQUE(campaign_id,rank)
);
CREATE TABLE IF NOT EXISTS campaign_outcomes(
 campaign_id TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 state TEXT NOT NULL,
 event_id TEXT NOT NULL UNIQUE,
 created_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,applicant_id,state),
 FOREIGN KEY(campaign_id,applicant_id)
 REFERENCES campaign_entries(campaign_id,applicant_id)
);
CREATE TABLE IF NOT EXISTS campaign_claim_tickets(
 campaign_id TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 ticket_digest TEXT NOT NULL,
 issued_at INTEGER NOT NULL,
 expires_at INTEGER NOT NULL,
 redeemed_at INTEGER,
 PRIMARY KEY(campaign_id,applicant_id),
 FOREIGN KEY(campaign_id,applicant_id)
 REFERENCES campaign_entries(campaign_id,applicant_id)
);
CREATE TABLE IF NOT EXISTS campaign_notifications(
 event_id TEXT PRIMARY KEY REFERENCES campaign_outcomes(event_id),
 state TEXT NOT NULL CHECK(state IN
 ('pending','sending','verified','needs_reconcile')),
 message_ref TEXT,
 updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_notification_authorizations(
 event_id TEXT PRIMARY KEY REFERENCES campaign_notifications(event_id),
 authorized_at INTEGER NOT NULL,
 checked_at INTEGER NOT NULL DEFAULT 0
);
"""


def result_mode(db,campaign):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_result_modes'").fetchone():
        return "notify"
    row=db.execute("SELECT mode FROM campaign_result_modes WHERE campaign_id=?",(campaign,)).fetchone()
    return row[0] if row else "notify"


def _result_token(secret,campaign,applicant):
    return hmac.new(bytes.fromhex(secret),json.dumps(["campaign-result-v1",campaign,applicant],ensure_ascii=False).encode(),hashlib.sha256).hexdigest()


def result_token(db,campaign,applicant):
    row=db.execute("SELECT result_secret FROM campaign_result_modes WHERE campaign_id=?",(campaign,)).fetchone()
    if not row or result_mode(db,campaign)!="self_check":raise ValueError("campaign_result_unavailable")
    token=_result_token(row[0],campaign,applicant)
    if not db.execute("SELECT 1 FROM campaign_result_access WHERE campaign_id=? AND applicant_id=? AND token_digest=?",(campaign,applicant,channels.digest(token))).fetchone():
        raise ValueError("campaign_result_unavailable")
    return token


@dataclass(frozen=True)
class CampaignDrawResult:
    campaign_id: str
    commitment: str
    winner_count: int
    participants: int
    winners: tuple[str, ...]


class GateEligibility:
    """Use the existing MPB/GATE member contract; never trust browser booleans."""
    def __init__(self, db, telegram_owner):
        self.db=db
        self.telegram_owner=telegram_owner

    def __call__(self,campaign_id,telegram_user_id):
        return self.verified_evidence(campaign_id,telegram_user_id) is not None

    def verified_evidence(self,campaign_id,telegram_user_id):
        if self.telegram_owner is None:
            return None
        if (not isinstance(telegram_user_id,str)
                or not telegram_user_id.isascii()
                or not telegram_user_id.isdecimal()
                or not 1<=len(telegram_user_id)<=13
                or telegram_user_id[0]=="0"):
            return None
        from tumblrkit.gate_entry_runtime import campaign_topic
        topic=campaign_topic(self.db,campaign_id)
        if not topic:
            return None
        try:
            result=self.telegram_owner.perform(
                "telegram.check_membership",
                topic+":"+telegram_user_id,{})
        except (OSError,ValueError,TypeError,PermissionError):
            return None
        if not isinstance(result,dict) or result.get("verified") is not True:
            return None
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_entry_modes'").fetchone():
            return {"mode":"member"}
        terms=self.db.execute(
            "SELECT m.mode,m.starts_at,c.deadline FROM campaign_entry_modes m "
            "JOIN campaign_contests c ON c.campaign_id=m.campaign_id WHERE m.campaign_id=?",
            (campaign_id,)).fetchone()
        if not terms or terms[0]=="member" or (channels.current_member_application(self.db,campaign_id) and self.db.execute("SELECT 1 FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=? AND channel='telegram'",(campaign_id,telegram_user_id)).fetchone()):
            return {"mode":"member"}
        check=getattr(self.telegram_owner,"entry_join_status",None)
        if not callable(check):
            return None
        visits=self.db.execute(
            "SELECT i.link_id,i.opened_at FROM gate_entry_inbox i "
            "JOIN campaign_links l ON l.link_id=i.link_id "
            "JOIN gate_entry_links g ON g.link_id=i.link_id "
            "WHERE l.campaign_id=? AND i.user_id=? AND g.posting_topic_id=? "
            "AND i.opened_at>=? AND i.opened_at<? AND i.state!='rejected'",
            (campaign_id,telegram_user_id,topic,terms[1],terms[2])).fetchall()
        for link,opened in visits:
            try:
                evidence=check(topic,link,telegram_user_id)
            except (OSError,ValueError,TypeError,PermissionError):
                continue
            if (isinstance(evidence,dict) and evidence.get("verified") is True
                    and evidence.get("join_status")=="verified"
                    and type(evidence.get("joined_at")) is int
                    and opened<=evidence["joined_at"]<terms[2]):
                return {"mode":"new_join","link_id":link,"joined_at":evidence["joined_at"]}
        return None


class CampaignContest:
    def __init__(self, db, *, clock=None, eligibility=None):
        self.db = db
        self.clock = clock or time.time
        self.eligibility = eligibility
        self.db.execute("PRAGMA foreign_keys=ON")
        with self.db:
            from tumblrkit.campaign_contacts import SCHEMA as CONTACT_SCHEMA
            from tumblrkit.campaign_retention import SCHEMA as RETENTION_SCHEMA
            self.db.executescript(SCHEMA + channels.SCHEMA + CONTACT_SCHEMA + RETENTION_SCHEMA)
        from tumblrkit.core import ensure_optional_column
        ensure_optional_column(self.db, "campaign_channel_evidence", "blog_name")
        channels.migrate_award_quantities(self.db)
        channels.migrate_reverse_readback(self.db)
        channels.migrate_reblog_follow_policy(self.db)

    @staticmethod
    def _ident(value):
        if (not isinstance(value, str) or not 1 <= len(value) <= 100
                or any(ord(c) < 33 for c in value)):
            raise ValueError("campaign_identifier_invalid")
        return value

    def create(self, campaign_id, prize, *, deadline, winners, claim_seconds=86400, gate_topic_id=None, entry_mode="member", channel_counts=None, owner_blog=None, channel_quantities=None, reblog_post_id=None, channel_draw_mode=None, campaign_title=None, result_mode=None):
        self._ident(campaign_id)
        if result_mode is not None and result_mode not in ("notify","self_check"):raise ValueError("campaign_result_mode_invalid")
        if not isinstance(prize, str) or not 1 <= len(prize.strip()) <= 200:
            raise ValueError("campaign_prize_invalid")
        if campaign_title is not None and (not isinstance(campaign_title,str) or not 1<=len(campaign_title.strip())<=120):
            raise ValueError("campaign_title_invalid")
        now = int(self.clock())
        if (type(deadline) is not int or deadline <= now or
                type(winners) is not int or not 1 <= winners <= 10000 or
                type(claim_seconds) is not int or not 60 <= claim_seconds <= 2592000):
            raise ValueError("campaign_terms_invalid")
        if gate_topic_id is not None and (
                not isinstance(gate_topic_id,str) or
                not gate_topic_id.isascii() or
                not gate_topic_id.isdecimal() or
                not 1<=len(gate_topic_id)<=13 or gate_topic_id[0]=="0"):
            raise ValueError("campaign_gate_topic_invalid")
        allocation=None
        if (channel_quantities is not None or reblog_post_id is not None or channel_draw_mode is not None) and channel_counts is None:
            raise ValueError("campaign_channel_terms_invalid")
        if channel_counts is not None:
            allocation=channels.counts(channel_counts)
            channel_draw_mode=channels.draw_mode(channel_draw_mode or "exclusive",allocation)
            channel_quantities=channel_quantities if channel_quantities is not None else dict.fromkeys(channels.COHORTS,1)
            channels.quantities(channel_quantities)
            if reblog_post_id is not None:channels.reblog_target(reblog_post_id)
            if entry_mode!="channels" or not gate_topic_id or sum(allocation)!=winners:
                raise ValueError("campaign_channel_terms_invalid")
            from tumblrkit.tumblr_read import normalize_blog
            owner_blog=normalize_blog(owner_blog)
            entry_mode="new_join"
        if entry_mode not in ("member","new_join") or (entry_mode=="new_join" and gate_topic_id is None):
            raise ValueError("campaign_entry_mode_invalid")
        seed = secrets.token_hex(32)
        commitment = hashlib.sha256(bytes.fromhex(seed)).hexdigest()
        with self.db:
            self.db.execute("INSERT INTO campaigns(id,name,active) VALUES(?,?,1)",
                            (campaign_id,campaign_title.strip() if campaign_title is not None else prize.strip()))
            self.db.execute(
                "INSERT INTO campaign_contests VALUES(?,?,?,?,?,?,?,?,?)",
                (campaign_id,prize.strip(),deadline,winners,claim_seconds,
                 seed,commitment,"open",None))
            if result_mode is not None:
                self.db.execute("INSERT INTO campaign_result_modes VALUES(?,?,?)",(campaign_id,result_mode,secrets.token_hex(32)))
            self.db.execute("INSERT INTO campaign_entry_modes VALUES(?,?,?)",
                            (campaign_id,entry_mode,now))
            if allocation is not None:
                self.db.execute("INSERT INTO campaign_channel_terms VALUES(?,?,?,?,?)",
                                (campaign_id,owner_blog,*allocation))
                channels.save_quantities(self.db,campaign_id,channel_quantities)
                channels.save_draw_mode(self.db,campaign_id,channel_draw_mode)
                if reblog_post_id is not None:channels.set_reblog_target(self.db,campaign_id,reblog_post_id)
            if gate_topic_id is not None:
                self.db.execute(
                    "INSERT INTO campaign_gate_topics VALUES(?,?)",
                    (campaign_id,gate_topic_id))
        return {"campaign_id":campaign_id,"seed_commitment":commitment,
                "deadline":deadline,"winners":winners}

    def configure_entry_terms(self,campaign_id,*,deadline,winners,claim_seconds,gate_topic_id,entry_mode=None,channel_counts=None,channel_quantities=None,reblog_post_id=None, channel_draw_mode=None, campaign_title=None, result_mode=None):
        """Edit only the original adopted terms, before the first entry.

        Preserve the draw seed and commitment. After an entrant appears the
        contest terms are frozen; never silently change eligibility/rank.
        """
        self._ident(campaign_id)
        if campaign_title is not None and (not isinstance(campaign_title,str) or not 1<=len(campaign_title.strip())<=120):
            raise ValueError("campaign_title_invalid")
        now=int(self.clock())
        if (type(deadline) is not int or deadline<=now or
            type(winners) is not int or not 1<=winners<=10000 or
            type(claim_seconds) is not int or not 60<=claim_seconds<=2592000):
            raise ValueError("campaign_terms_invalid")
        if (not isinstance(gate_topic_id,str) or not gate_topic_id.isascii()
            or not gate_topic_id.isdecimal() or not 1<=len(gate_topic_id)<=13
            or gate_topic_id[0]=="0"):
            raise ValueError("campaign_gate_topic_invalid")
        if entry_mode is not None and entry_mode not in ("member","new_join","channels"):
            raise ValueError("campaign_entry_mode_invalid")
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            current=self.db.execute("SELECT mode FROM campaign_entry_modes WHERE campaign_id=?",(campaign_id,)).fetchone()
            previous=current[0] if current else "member"
            channel_terms=channels.terms(self.db,campaign_id)
            if channel_terms:
                existing_topic=self.db.execute("SELECT posting_topic_id FROM campaign_gate_topics WHERE campaign_id=?",(campaign_id,)).fetchone()
                if existing_topic!=(gate_topic_id,) and self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone():
                    raise ValueError("campaign_entry_mode_locked")
                if entry_mode not in (None,"channels"):
                    raise ValueError("campaign_entry_mode_locked")
                allocation=channels.counts(channel_counts if channel_counts is not None else channel_terms["counts"])
                mode=channels.draw_mode(channel_draw_mode if channel_draw_mode is not None else channel_terms.get("draw_mode","exclusive"),allocation)
                if mode!=channel_terms.get("draw_mode","exclusive"):
                    if (self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone()
                        or self.db.execute("SELECT 1 FROM campaign_participant_sessions WHERE campaign_id=?",(campaign_id,)).fetchone()):
                        raise ValueError("campaign_entry_mode_locked")
                    channels.save_draw_mode(self.db,campaign_id,mode)
                if sum(allocation)!=winners:
                    raise ValueError("campaign_channel_counts_invalid")
                if channel_counts is not None and channel_counts!=channel_terms["counts"]:
                    if (self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone()
                        or self.db.execute("SELECT 1 FROM campaign_participant_sessions WHERE campaign_id=?",(campaign_id,)).fetchone()):
                        raise ValueError("campaign_entry_mode_locked")
                    self.db.execute("UPDATE campaign_channel_terms SET tumblr_winners=?,telegram_winners=?,both_winners=? WHERE campaign_id=?",
                                    (*allocation,campaign_id))
                if channel_quantities is not None:
                    channels.quantities(channel_quantities)
                    if channel_quantities!=channel_terms["quantities"]:
                        if (self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone()
                            or self.db.execute("SELECT 1 FROM campaign_participant_sessions WHERE campaign_id=?",(campaign_id,)).fetchone()):
                            raise ValueError("campaign_entry_mode_locked")
                        channels.save_quantities(self.db,campaign_id,channel_quantities)
                if reblog_post_id is not None:
                    target=channels.reblog_target(reblog_post_id)
                    previous_target=channel_terms.get("reblog_post_id")
                    if target!=previous_target:
                        if previous_target!="pending" and (self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone()
                            or self.db.execute("SELECT 1 FROM campaign_participant_sessions WHERE campaign_id=?",(campaign_id,)).fetchone()):
                            raise ValueError("campaign_entry_mode_locked")
                        channels.set_reblog_target(self.db,campaign_id,target)
                entry_mode=None
            elif entry_mode=="channels" or channel_counts is not None or channel_quantities is not None or reblog_post_id is not None or channel_draw_mode is not None:
                raise ValueError("campaign_channel_mode_requires_new_campaign")
            if entry_mode is not None and entry_mode!=previous:
                if self.db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=?",(campaign_id,)).fetchone():
                    raise ValueError("campaign_entry_mode_locked")
                self.db.execute("INSERT INTO campaign_entry_modes VALUES(?,?,?) "
                                "ON CONFLICT(campaign_id) DO UPDATE SET mode=excluded.mode,starts_at=excluded.starts_at",
                                (campaign_id,entry_mode,now))
            changed=self.db.execute(
                "UPDATE campaign_contests SET deadline=?,winner_count=?,claim_seconds=? "
                "WHERE campaign_id=? AND state='open' AND deadline>? "
                "AND NOT EXISTS (SELECT 1 FROM campaign_entries e "
                "WHERE e.campaign_id=campaign_contests.campaign_id)",
                (deadline,winners,claim_seconds,campaign_id,now)).rowcount
            if changed!=1:
                raise ValueError("campaign_terms_locked")
            if result_mode is not None:
                if result_mode not in ("notify","self_check"):raise ValueError("campaign_result_mode_invalid")
                self.db.execute("INSERT INTO campaign_result_modes VALUES(?,?,?) ON CONFLICT(campaign_id) DO UPDATE SET mode=excluded.mode",(campaign_id,result_mode,secrets.token_hex(32)))
            if campaign_title is not None:
                self.db.execute("UPDATE campaigns SET name=? WHERE id=?",(campaign_title.strip(),campaign_id))
            self.db.execute(
                "INSERT INTO campaign_gate_topics(campaign_id,posting_topic_id) "
                "VALUES(?,?) ON CONFLICT(campaign_id) DO UPDATE SET "
                "posting_topic_id=excluded.posting_topic_id",
                (campaign_id,gate_topic_id))
        return {"campaign_id":campaign_id,"deadline":deadline,
                "winners":winners,"claim_seconds":claim_seconds,
                "gate_topic_id":gate_topic_id,"state":"open"}

    def change_deadline(self, campaign_id, deadline):
        """Owner can amend an open campaign, not rewrite a completed draw."""
        self._ident(campaign_id)
        now=int(self.clock())
        if type(deadline) is not int or deadline <= now:
            raise ValueError("campaign_deadline_invalid")
        with self.db:
            changed=self.db.execute(
                "UPDATE campaign_contests SET deadline=? "
                "WHERE campaign_id=? AND state='open' AND deadline>?",
                (deadline,campaign_id,now)).rowcount
        if changed!=1:
            raise ValueError("campaign_deadline_locked")
        return {"campaign_id":campaign_id,"deadline":deadline}

    def entries(self, campaign_id):
        self._ident(campaign_id)
        result = [{"applicant_id":r[0],"status":r[1],
                 "entered_at":r[2],"rank":r[3],
                 "claim_deadline":r[4]}
                for r in self.db.execute(
                    "SELECT applicant_id,status,entered_at,rank,claim_deadline "
                    "FROM campaign_entries WHERE campaign_id=? "
                    "ORDER BY entered_at,applicant_id",(campaign_id,))]
        for item in result:
            name = self.db.execute(
                "SELECT i.username FROM gate_entry_inbox i JOIN campaign_links l ON l.link_id=i.link_id "
                "WHERE l.campaign_id=? AND i.user_id=? AND i.state='verified' AND i.username IS NOT NULL "
                "ORDER BY i.opened_at DESC,i.event_seq DESC LIMIT 1",
                (campaign_id,item["applicant_id"])).fetchone()
            blog = self.db.execute(
                "SELECT blog_name FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=? AND channel='tumblr'",
                (campaign_id,item["applicant_id"])).fetchone()
            if name:
                item["telegram_username"]=name[0]
            if blog and blog[0]:
                item["tumblr_blog"]=blog[0]
        if result_mode(self.db,campaign_id)=="self_check":
            for item in result:
                access=self.db.execute("SELECT revealed_at FROM campaign_result_access WHERE campaign_id=? AND applicant_id=?",(campaign_id,item["applicant_id"])).fetchone()
                item["result_checked"]=bool(access and access[0] is not None)
                if item["status"]=="waitlisted":item["status"]="not_selected"
                if item["status"]=="winner" and item["claim_deadline"] is not None and item["claim_deadline"]<=int(self.clock()):item["status"]="expired"
        allocation=channels.terms(self.db,campaign_id)
        if allocation:
            for item in result:
                item["cohort"]=channels.cohort(self.db,campaign_id,item["applicant_id"])
                award=channels.award(self.db,campaign_id,item["applicant_id"])
                item["quantity"]=award["quantity"] if award else allocation["quantities"][item["cohort"]]
                if allocation.get("draw_mode")=="channel_bonus":
                    item["draw_slot"]=channels.slot_for(self.db,campaign_id,item["applicant_id"])
        return result

    def audit_entries(self, campaign_id, limit=20):
        """Recheck a bounded set of entries against the existing trusted GATE.

        Duplicate entries are prevented by the (campaign_id, applicant_id)
        primary key; no historic rejected attempts were persisted, so their
        counts must never be invented. This audit only reports and never
        deletes entrants or changes draw eligibility automatically.
        """
        self._ident(campaign_id)
        if type(limit) is not int or not 1<=limit<=20:
            raise ValueError("campaign_audit_limit_invalid")
        exists=self.db.execute(
            "SELECT 1 FROM campaign_contests WHERE campaign_id=?",
            (campaign_id,)).fetchone()
        if not exists:
            raise ValueError("campaign_missing")
        allocation=channels.terms(self.db,campaign_id)
        if self.eligibility is None and allocation is None:
            raise PermissionError("campaign_eligibility_not_connected")
        total=self.db.execute(
            "SELECT COUNT(*) FROM campaign_entries WHERE campaign_id=?",
            (campaign_id,)).fetchone()[0]
        rows=self.db.execute(
            "SELECT applicant_id FROM campaign_entries WHERE campaign_id=? "
            "ORDER BY entered_at,applicant_id LIMIT ?",
            (campaign_id,limit)).fetchall()
        results=[]
        for (applicant,) in rows:
            try:
                if allocation and channels.cohort(self.db,campaign_id,applicant)=="tumblr":
                    state="tumblr_entry_receipt"
                elif self.eligibility is None:
                    state="check_unavailable"
                else:
                    verified=self.eligibility(campaign_id,applicant) is True
                    state="verified" if verified else "not_verified"
            except Exception:
                state="check_unavailable"
            results.append({"applicant_id":applicant,"gate_state":state})
        return {"campaign_id":campaign_id,"total_entries":total,
                "checked":len(results),"remaining":max(0,total-len(results)),
                "duplicate_current_rows":0,
                "duplicate_attempts":"not_recorded",
                "mutated":False,"entries":results}

    def enter(self, campaign_id, applicant_id):
        """Only trusted eligibility adapters may accept entries."""
        self._ident(campaign_id)
        self._ident(applicant_id)
        if channels.terms(self.db,campaign_id):
            if not self.db.execute("SELECT 1 FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=?",
                                   (campaign_id,applicant_id)).fetchone():
                raise PermissionError("campaign_eligibility_not_verified")
            # Channel admission is owned by the evidence transaction, never by
            # a manual applicant ID supplied through the owner API.
            if self.db.execute("SELECT 1 FROM campaign_entries WHERE campaign_id=? AND applicant_id=?",
                               (campaign_id,applicant_id)).fetchone():
                return "already_entered"
            raise PermissionError("campaign_eligibility_not_verified")
        if self.eligibility is None:
            raise PermissionError("campaign_eligibility_not_connected")
        # No untrusted boolean parameter is accepted from the web client.
        if self.eligibility(campaign_id, applicant_id) is not True:
            raise PermissionError("campaign_eligibility_not_verified")
        now = int(self.clock())
        with self.db:
            row = self.db.execute(
                "SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",
                (campaign_id,)).fetchone()
            if not row or row[0] != "open" or now >= row[1]:
                raise ValueError("campaign_not_accepting_entries")
            created = self.db.execute(
                "INSERT OR IGNORE INTO campaign_entries"
                "(campaign_id,applicant_id,entered_at,status) VALUES(?,?,?,'entered')",
                (campaign_id,applicant_id,now)).rowcount
        return "entered" if created else "already_entered"

    @staticmethod
    def _order(seed, applicant_id):
        # The private seed was committed at campaign creation, so the owner
        # cannot adjust the winner order at draw time.
        return hashlib.sha256(bytes.fromhex(seed)+applicant_id.encode("utf-8")).digest()

    def draw(self, campaign_id):
        self._ident(campaign_id)
        now = int(self.clock())
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT deadline,winner_count,claim_seconds,seed,seed_commitment,state "
                "FROM campaign_contests WHERE campaign_id=?", (campaign_id,)).fetchone()
            if not row:
                raise ValueError("campaign_missing")
            deadline,count,claim_seconds,seed,commitment,state = row
            if state == "closed":
                raise ValueError("campaign_closed")
            if state == "open":
                if now < deadline:
                    raise ValueError("campaign_draw_too_early")
                applicants = [r[0] for r in self.db.execute(
                    "SELECT applicant_id FROM campaign_entries WHERE campaign_id=?",
                    (campaign_id,))]
                ranked = sorted(applicants,key=lambda x:(self._order(seed,x),x))
                allocation=channels.terms(self.db,campaign_id)
                remaining=allocation["counts"].copy() if allocation else None
                slots=None
                if allocation and allocation.get("draw_mode")=="channel_bonus":
                    slots=channels.allocate_slots(((a,channels.cohort(self.db,campaign_id,a)) for a in ranked),remaining)
                access_secret=self.db.execute("SELECT result_secret FROM campaign_result_modes WHERE campaign_id=? AND mode=\'self_check\'",(campaign_id,)).fetchone()
                for rank,applicant in enumerate(ranked):
                    winner = rank < count
                    if remaining is not None:
                        group=channels.cohort(self.db,campaign_id,applicant)
                        if slots is not None:
                            winner=applicant in slots
                            if winner:channels.save_slot(self.db,campaign_id,applicant,slots[applicant])
                        else:
                            winner=remaining[group]>0
                            if winner:remaining[group]-=1
                        self.db.execute("INSERT INTO campaign_channel_awards VALUES(?,?,?,?,?)",
                                        (campaign_id,applicant,group,allocation["quantities"][group],int(winner)))
                    self.db.execute(
                        "UPDATE campaign_entries SET rank=?,status=?,claim_deadline=? "
                        "WHERE campaign_id=? AND applicant_id=?",
                        (rank,"winner" if winner else "waitlisted",
                         now+claim_seconds if winner and not (allocation and access_secret) else None,campaign_id,applicant))
                    if winner:
                        self._outcome(campaign_id,applicant,"winner",now)
                    if access_secret:
                        token=None if applicant.startswith("tumblr:") else channels.digest(_result_token(access_secret[0],campaign_id,applicant))
                        self.db.execute("INSERT INTO campaign_result_access VALUES(?,?,?,NULL)",(campaign_id,applicant,token))
                        self._outcome(campaign_id,applicant,"result",now)
                self.db.execute(
                    "UPDATE campaign_contests SET state='drawn',drawn_at=? WHERE campaign_id=?",
                    (now,campaign_id))
                if allocation and access_secret:
                    from tumblrkit.campaign_retention import prepare
                    prepare(self.db,campaign_id)
            rows = self.db.execute(
                "SELECT applicant_id,rank FROM campaign_entries "
                "WHERE campaign_id=? ORDER BY rank",(campaign_id,)).fetchall()
        # The original random draw never changes after claims, expiry or
        # waitlist promotions. Promotions are tracked as separate outcomes.
        if channels.terms(self.db,campaign_id):
            winners=tuple(item for item,_rank in rows if channels.award(self.db,campaign_id,item)["initial_winner"])
        else:
            winners = tuple(item for item,rank in rows if rank < count)
        return CampaignDrawResult(campaign_id,commitment,count,len(rows),winners)

    def _outcome(self,campaign_id,applicant_id,state,now):
        event_id = hashlib.sha256(
            json.dumps([campaign_id,applicant_id,state],ensure_ascii=False).encode()
        ).hexdigest()
        self.db.execute(
            "INSERT OR IGNORE INTO campaign_outcomes VALUES(?,?,?,?,?)",
            (campaign_id,applicant_id,state,event_id,now))
        if result_mode(self.db,campaign_id)=="self_check" and state!="result":
            return
        self.db.execute(
            "INSERT OR IGNORE INTO campaign_notifications"
            "(event_id,state,updated_at) VALUES(?,'pending',?)",
            (event_id,now))

    def claim(self,campaign_id,applicant_id):
        if channels.terms(self.db,campaign_id):raise ValueError("campaign_shipping_form_required")
        self._ident(campaign_id)
        self._ident(applicant_id)
        now=int(self.clock())
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute(
                "SELECT e.status,e.claim_deadline,c.state FROM campaign_entries e "
                "JOIN campaign_contests c ON c.campaign_id=e.campaign_id "
                "WHERE e.campaign_id=? AND e.applicant_id=?",
                (campaign_id,applicant_id)).fetchone()
            if not row:
                raise ValueError("campaign_entry_missing")
            if row[0]=="claimed":
                return "already_claimed"
            if row[0]!="winner" or row[1] is None or now >= row[1] or row[2]!="drawn":
                raise ValueError("campaign_claim_not_available")
            self.db.execute(
                "UPDATE campaign_entries SET status='claimed' "
                "WHERE campaign_id=? AND applicant_id=?",
                (campaign_id,applicant_id))
            self._outcome(campaign_id,applicant_id,"claimed",now)
        return "claimed"

    def issue_claim_ticket(self,campaign_id,applicant_id):
        """Owner-private, one-time claim capability; never store plaintext token."""
        self._ident(campaign_id)
        self._ident(applicant_id)
        now=int(self.clock())
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute(
                "SELECT e.status,e.claim_deadline,c.state FROM campaign_entries e "
                "JOIN campaign_contests c ON c.campaign_id=e.campaign_id "
                "WHERE e.campaign_id=? AND e.applicant_id=?",
                (campaign_id,applicant_id)).fetchone()
            if not row or row[0]!="winner" or row[1] is None or now>=row[1] or row[2]!="drawn":
                raise ValueError("campaign_claim_not_available")
            present=self.db.execute(
                "SELECT 1 FROM campaign_claim_tickets "
                "WHERE campaign_id=? AND applicant_id=?",(campaign_id,applicant_id)).fetchone()
            if present:
                raise ValueError("campaign_ticket_already_issued")
            ticket=secrets.token_urlsafe(32)
            digest=hashlib.sha256(ticket.encode("ascii")).hexdigest()
            self.db.execute(
                "INSERT INTO campaign_claim_tickets VALUES(?,?,?,?,?,NULL)",
                (campaign_id,applicant_id,digest,now,row[1]))
        return {"claim_ticket":ticket,"expires_at":row[1],
                "disclosed_once":True,"sent":False}

    def redeem_claim_ticket(self,campaign_id,applicant_id,ticket):
        """Exact one-time credential proves possession, not Telegram identity."""
        if channels.terms(self.db,campaign_id):raise ValueError("campaign_shipping_form_required")
        self._ident(campaign_id)
        self._ident(applicant_id)
        if (not isinstance(ticket,str) or not 30<=len(ticket)<=100
                or not ticket.isascii()):
            raise ValueError("campaign_claim_ticket_invalid")
        now=int(self.clock())
        digest=hashlib.sha256(ticket.encode("ascii")).hexdigest()
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            row=self.db.execute(
                "SELECT t.ticket_digest,t.expires_at,t.redeemed_at,e.status,c.state "
                "FROM campaign_claim_tickets t JOIN campaign_entries e "
                "ON e.campaign_id=t.campaign_id AND e.applicant_id=t.applicant_id "
                "JOIN campaign_contests c ON c.campaign_id=e.campaign_id "
                "WHERE t.campaign_id=? AND t.applicant_id=?",
                (campaign_id,applicant_id)).fetchone()
            if not row or not hmac.compare_digest(row[0],digest):
                raise ValueError("campaign_claim_ticket_invalid")
            if row[2] is not None:
                raise ValueError("campaign_claim_ticket_consumed")
            if now>=row[1] or row[3]!="winner" or row[4]!="drawn":
                raise ValueError("campaign_claim_not_available")
            changed=self.db.execute(
                "UPDATE campaign_entries SET status='claimed' "
                "WHERE campaign_id=? AND applicant_id=? AND status='winner'",
                (campaign_id,applicant_id)).rowcount
            if changed!=1:
                raise ValueError("campaign_claim_not_available")
            self.db.execute(
                "UPDATE campaign_claim_tickets SET redeemed_at=? "
                "WHERE campaign_id=? AND applicant_id=?",
                (now,campaign_id,applicant_id))
            self._outcome(campaign_id,applicant_id,"claimed",now)
        return {"status":"claimed","campaign_id":campaign_id,
                "applicant_id":applicant_id,"at":now}

    def expiry_preview(self,campaign_id):
        """Read-only expiry/waitlist view; no promotion or prize mutation."""
        self._ident(campaign_id)
        contest=self.db.execute(
            "SELECT state,claim_seconds FROM campaign_contests WHERE campaign_id=?",
            (campaign_id,)).fetchone()
        if contest is None:
            raise ValueError("campaign_missing")
        now=int(self.clock())
        rows=self.db.execute(
            "SELECT applicant_id,status,claim_deadline,rank "
            "FROM campaign_entries WHERE campaign_id=? "
            "AND status IN ('winner','waitlisted','expired') ORDER BY rank",
            (campaign_id,)).fetchall()
        due=[{"applicant_id":r[0],"claim_deadline":r[2],"rank":r[3]}
             for r in rows if r[1]=="winner"
             and r[2] is not None and now>=r[2]]
        waiting=[{"applicant_id":r[0],"rank":r[3]} for r in rows
                 if r[1]=="waitlisted"]
        expired=[{"applicant_id":r[0],"rank":r[3]} for r in rows
                 if r[1]=="expired"]
        return {"campaign_id":campaign_id,"state":contest[0],
                "due_unclaimed":due,"waitlisted":waiting if result_mode(self.db,campaign_id)=="notify" else [],
                "promotion_enabled":result_mode(self.db,campaign_id)=="notify",
                "already_expired":expired,"now":now,
                "promotion_executed":False}

    def promote_expired(self,campaign_id):
        """Expire unclaimed winners and promote the next ranked entry once."""
        self._ident(campaign_id)
        now=int(self.clock())
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            contest=self.db.execute(
                "SELECT state,claim_seconds FROM campaign_contests WHERE campaign_id=?",
                (campaign_id,)).fetchone()
            if not contest or contest[0]!="drawn":
                raise ValueError("campaign_not_drawn")
            expired=self.db.execute(
                "SELECT applicant_id FROM campaign_entries WHERE campaign_id=? "
                "AND status='winner' AND claim_deadline<=? ORDER BY rank",
                (campaign_id,now)).fetchall()
            promoted=[]
            if result_mode(self.db,campaign_id)=="self_check":
                for (applicant,) in expired:
                    self.db.execute("UPDATE campaign_entries SET status='expired' WHERE campaign_id=? AND applicant_id=?",(campaign_id,applicant))
                    self._outcome(campaign_id,applicant,"expired",now)
                return promoted
            allocation=channels.terms(self.db,campaign_id)
            by_slot=None
            if allocation and allocation.get("draw_mode")=="channel_bonus":
                vacancies=dict.fromkeys(channels.COHORTS[:2],0)
                for (applicant,) in expired:
                    vacancies[channels.slot_for(self.db,campaign_id,applicant)]+=1
                waiting=self.db.execute("SELECT e.applicant_id,a.cohort FROM campaign_entries e JOIN campaign_channel_awards a ON a.campaign_id=e.campaign_id AND a.applicant_id=e.applicant_id WHERE e.campaign_id=? AND e.status='waitlisted' ORDER BY e.rank",(campaign_id,)).fetchall()
                assigned=channels.allocate_slots(waiting,vacancies)
                by_slot={k:[a for a,_ in waiting if assigned.get(a)==k] for k in vacancies}
            for (applicant,) in expired:
                self.db.execute(
                    "UPDATE campaign_entries SET status='expired' "
                    "WHERE campaign_id=? AND applicant_id=?",
                    (campaign_id,applicant))
                self._outcome(campaign_id,applicant,"expired",now)
                allocation=channels.terms(self.db,campaign_id)
                if by_slot is not None:
                    slot=channels.slot_for(self.db,campaign_id,applicant)
                    candidate=(by_slot[slot].pop(0),) if by_slot[slot] else None
                    if candidate:channels.save_slot(self.db,campaign_id,candidate[0],slot)
                elif allocation:
                    group=channels.award(self.db,campaign_id,applicant)["cohort"]
                    candidate=self.db.execute(
                        "SELECT e.applicant_id FROM campaign_entries e JOIN campaign_channel_awards a "
                        "ON a.campaign_id=e.campaign_id AND a.applicant_id=e.applicant_id "
                        "WHERE e.campaign_id=? AND e.status='waitlisted' AND a.cohort=? "
                        "ORDER BY e.rank LIMIT 1",(campaign_id,group)).fetchone()
                else:
                    candidate=self.db.execute(
                        "SELECT applicant_id FROM campaign_entries "
                        "WHERE campaign_id=? AND status='waitlisted' "
                        "ORDER BY rank LIMIT 1",(campaign_id,)).fetchone()
                if candidate:
                    next_id=candidate[0]
                    self.db.execute(
                        "UPDATE campaign_entries SET status='winner',claim_deadline=? "
                        "WHERE campaign_id=? AND applicant_id=?",
                        (now+contest[1],campaign_id,next_id))
                    self._outcome(campaign_id,next_id,"winner",now)
                    promoted.append(next_id)
        return promoted

    def close(self,campaign_id):
        self._ident(campaign_id)
        from tumblrkit import campaign_retention as retention
        self.db.execute("PRAGMA secure_delete=ON")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            retention.prepare(self.db,campaign_id)
            lifecycle=retention.tracked(self.db,campaign_id)
            if lifecycle is not None and lifecycle[2] is None:
                now=int(self.clock())
                if lifecycle[1] is None or now<lifecycle[1]:
                    raise ValueError("campaign_retention_pending")
                retention._purge(self.db,campaign_id,now)
                return "closed"
            row=self.db.execute(
                "UPDATE campaign_contests SET state='closed' "
                "WHERE campaign_id=? AND state='drawn' RETURNING campaign_id",
                (campaign_id,)).fetchone()
        if row:
            return "closed"
        state=self.db.execute(
            "SELECT state FROM campaign_contests WHERE campaign_id=?",
            (campaign_id,)).fetchone()
        if state and state[0]=="closed":
            return "already_closed"
        raise ValueError("campaign_not_drawn")

    def notification_history(self,campaign_id):
        """Return owner-only existing notification ledger, not proof of DM delivery."""
        self._ident(campaign_id)
        return [
            {"event_id":r[0],"applicant_id":r[1],
             "outcome":r[2],"state":r[3],"message_ref":r[4]}
            for r in self.db.execute(
                "SELECT n.event_id,o.applicant_id,o.state,n.state,n.message_ref "
                "FROM campaign_notifications n JOIN campaign_outcomes o "
                "ON o.event_id=n.event_id "
                "WHERE o.campaign_id=? ORDER BY o.created_at,n.event_id",
                (campaign_id,)).fetchall()
        ]

    def winner_notice_preview(self,campaign_id,*,mail=None):
        """Actual current winners and delivery state, without sending anything."""
        self._ident(campaign_id)
        if not self.db.execute("SELECT 1 FROM campaign_contests WHERE campaign_id=?",
                               (campaign_id,)).fetchone():
            raise ValueError("campaign_missing")
        now=int(self.clock())
        rows=self.db.execute(
            "SELECT n.event_id,o.applicant_id,n.state,a.authorized_at,a.checked_at,"
            "e.status,e.claim_deadline,c.state "
            "FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id "
            "JOIN campaign_entries e ON e.campaign_id=o.campaign_id AND e.applicant_id=o.applicant_id "
            "JOIN campaign_contests c ON c.campaign_id=o.campaign_id "
            "LEFT JOIN campaign_notification_authorizations a ON a.event_id=n.event_id "
            "WHERE o.campaign_id=? AND o.state=? ORDER BY o.created_at,n.event_id",
            (campaign_id,"result" if result_mode(self.db,campaign_id)=="self_check" else "winner")).fetchall()
        selectable=[]
        progress=[]
        from tumblrkit.campaign_contacts import for_applicant,SMTPMail,quota_available_at,uses_contact_choice
        mail=mail if mail is not None else SMTPMail()
        mail_ready=None
        mail_retry_at=quota_available_at(self.db,now)
        for event,user,state,approved,checked,status,deadline,contest_state in rows:
            contact=None
            if channels.terms(self.db,campaign_id) and uses_contact_choice(self.db,campaign_id,user):
                contact=for_applicant(self.db,campaign_id,user)
                if state!="verified" and contact and contact["method"]=="email" and mail_ready is None:
                    mail_ready=mail.ready()
                if state!="verified" and (not contact or contact["verified_at"] is None or (contact["method"]=="email" and not mail_ready) or result_mode(self.db,campaign_id)!="self_check"):
                    label=("メール送信基盤未接続" if contact and contact["method"]=="email" and not mail_ready else "通知先未登録・未確認（Tumblrから結果確認可能）")
                    progress.append({"event_id":event,"applicant_id":user,"state":state,"label":label,"selectable":False})
                    continue
            active=(contest_state=="drawn" if result_mode(self.db,campaign_id)=="self_check" else
                    status=="winner" and deadline is not None and deadline>now and contest_state=="drawn")
            select=active and state!="verified" and (
                approved is None or (state=="needs_reconcile" and checked!=0))
            if select:
                selectable.append(event)
            label=(("メールサーバー受付済み（到達未確認）" if contact and contact["method"]=="email" else "送信確認済み") if state=="verified" else
                   "送信対象外・受取終了" if not active else
                   "結果不明・再照合可能" if state in ("sending","needs_reconcile") and select else
                   "翌日以降の送信待ち（無料枠）" if approved is not None and state=="pending" and contact and contact["method"]=="email" and mail_retry_at>now else
                   "送信待ち" if approved is not None else "未送信")
            item={"event_id":event,"applicant_id":user,"state":state,"label":label,"selectable":select}
            if label=="翌日以降の送信待ち（無料枠）":item["retry_at"]=mail_retry_at
            progress.append(item)
        return {"campaign_id":campaign_id,"notice_ids":selectable,"items":progress,
                "queued":sum(x["label"] in ("送信待ち","翌日以降の送信待ち（無料枠）") for x in progress),
                "verified":sum(x["state"]=="verified" for x in progress)}

    def authorize_winner_notices(self,campaign_id,notice_ids,*,mail=None):
        """Persist only the owner-confirmed exact snapshot."""
        if (not isinstance(notice_ids,list) or not notice_ids or len(notice_ids)>10000
                or any(not isinstance(x,str) or len(x)!=64
                       or any(c not in "0123456789abcdef" for c in x) for x in notice_ids)
                or len(set(notice_ids))!=len(notice_ids)):
            raise ValueError("campaign_notice_selection_invalid")
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            if self.winner_notice_preview(campaign_id,mail=mail)["notice_ids"]!=notice_ids:
                raise ValueError("campaign_notice_selection_changed")
            now=int(self.clock())
            from tumblrkit.campaign_retention import prepare,closed_for_contacts
            prepare(self.db,campaign_id)
            if closed_for_contacts(self.db,campaign_id):raise ValueError("campaign_notifications_complete")
            self.db.executemany(
                "INSERT INTO campaign_notification_authorizations(event_id,authorized_at,checked_at) "
                "VALUES(?,?,0) ON CONFLICT(event_id) DO UPDATE SET authorized_at=excluded.authorized_at,checked_at=0",
                [(event,now) for event in notice_ids])
        return len(notice_ids)

    def next_authorized_notice(self):
        """One bounded attempt, with durable authorization and no blind replay."""
        now=int(self.clock())
        with self.db:
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            from tumblrkit.campaign_contacts import quota_available_at
            mail_available=quota_available_at(self.db,now)<=now
            row=self.db.execute(
                "SELECT n.event_id,o.campaign_id FROM campaign_notification_authorizations a "
                "JOIN campaign_notifications n ON n.event_id=a.event_id "
                "JOIN campaign_outcomes o ON o.event_id=n.event_id "
                "JOIN campaign_entries e ON e.campaign_id=o.campaign_id AND e.applicant_id=o.applicant_id "
                "JOIN campaign_contests c ON c.campaign_id=o.campaign_id "
                "WHERE c.state='drawn' AND (o.state='result' OR (o.state='winner' AND e.status='winner' AND e.claim_deadline>?)) "
                "AND (a.checked_at=0 OR a.checked_at<=?) "
                "AND (n.state IN ('pending','sending') OR (n.state='needs_reconcile' AND a.checked_at=0)) "
                "AND (? OR n.state!='pending' OR (o.applicant_id NOT LIKE 'tumblr:%' AND NOT EXISTS(SELECT 1 FROM campaign_channel_draw_modes m JOIN campaign_result_modes rm ON rm.campaign_id=m.campaign_id WHERE m.campaign_id=o.campaign_id AND m.mode='channel_bonus' AND rm.mode='self_check')) OR NOT EXISTS (SELECT 1 FROM campaign_channel_evidence v "
                "JOIN campaign_notice_contacts k ON k.campaign_id=v.campaign_id AND k.subject=v.subject "
                "WHERE v.campaign_id=o.campaign_id AND v.applicant_id=o.applicant_id AND v.channel='tumblr' AND k.method='email')) "
                "ORDER BY a.checked_at,a.authorized_at,n.event_id LIMIT 1",(now,now-60,mail_available)).fetchone()
            if row:
                self.db.execute("UPDATE campaign_notification_authorizations SET checked_at=? WHERE event_id=?",
                                (now,row[0]))
        return {"event_id":row[0],"campaign_id":row[1]} if row else None

    def pending_notifications(self,campaign_id):
        """Read-only delivery work for existing MPB; never invent a Bot DM."""
        self._ident(campaign_id)
        return [{"event_id":r[0],"applicant_id":r[1],"outcome":r[2]}
                for r in self.db.execute(
                    "SELECT n.event_id,o.applicant_id,o.state "
                    "FROM campaign_notifications n JOIN campaign_outcomes o "
                    "ON o.event_id=n.event_id "
                    "WHERE o.campaign_id=? AND n.state='pending' "
                    "ORDER BY o.created_at,n.event_id",(campaign_id,))]

    def dispatch_notification(self, event_id, messenger):
        """Existing owner transport must deliver + readback. No blind replay."""
        if not isinstance(event_id,str) or len(event_id)!=64:
            raise ValueError("campaign_event_invalid")
        if messenger is None:
            raise ValueError("campaign_messenger_not_connected")
        now=int(self.clock())
        with self.db:
            if not self.db.in_transaction:self.db.execute("BEGIN IMMEDIATE")
            selected=self.db.execute(
                "SELECT o.campaign_id,o.applicant_id,o.state "
                "FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id "
                "JOIN campaign_entries e ON e.campaign_id=o.campaign_id AND e.applicant_id=o.applicant_id "
                "JOIN campaign_contests c ON c.campaign_id=o.campaign_id "
                "WHERE n.event_id=? AND n.state='pending' AND "
                "((o.state='result' AND c.state='drawn') OR (o.state NOT IN ('winner','result')) OR (o.state='winner' AND c.state='drawn' AND e.status='winner' AND e.claim_deadline>?))",
                (event_id,now)).fetchone()
            if not selected:
                raise ValueError("campaign_notification_not_pending")
            changed=self.db.execute(
                "UPDATE campaign_notifications SET state='sending',updated_at=? "
                "WHERE event_id=? AND state='pending'",(now,event_id)).rowcount
            if changed!=1:
                raise ValueError("campaign_notification_not_pending")
        campaign_id,applicant_id,outcome=selected
        reference=None
        verified=False
        from tumblrkit.campaign_contacts import MailQuotaDeferred,EmailResultNotice,hold_mail_quota
        try:
            response=messenger.publish(event_id,campaign_id,applicant_id,outcome)
            reference=response.get("message_ref") if isinstance(response,dict) else None
            if isinstance(reference,str) and reference:
                verified=messenger.readback(event_id,reference) is True
        except MailQuotaDeferred as exc:
            if isinstance(messenger,EmailResultNotice):
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    if exc.provider_rejected:
                        hold_mail_quota(self.db,exc.retry_at)
                        self.db.execute("DELETE FROM campaign_mail_receipts WHERE event_id=? AND address_digest=? AND accepted_at IS NULL",(event_id,messenger.digest))
                    self.db.execute("UPDATE campaign_notifications SET state='pending',updated_at=? WHERE event_id=? AND state='sending'",(now,event_id))
                return {"event_id":event_id,"state":"pending","message_ref":None,"retry_at":exc.retry_at}
        except Exception:
            verified=False
        with self.db:
            self.db.execute(
                "UPDATE campaign_notifications SET state=?,message_ref=?,updated_at=? "
                "WHERE event_id=? AND state='sending'",
                ("verified" if verified else "needs_reconcile",reference,now,event_id))
        return {"event_id":event_id,
                "state":"verified" if verified else "needs_reconcile",
                "message_ref":reference}

    def reconcile_notification(self,event_id,messenger):
        """Read back the previously stored provider reference; never publish again."""
        if not isinstance(event_id,str) or len(event_id)!=64 or any(
                c not in "0123456789abcdef" for c in event_id):
            raise ValueError("campaign_event_invalid")
        if messenger is None:
            raise ValueError("campaign_messenger_not_connected")
        row=self.db.execute(
            "SELECT state,message_ref FROM campaign_notifications WHERE event_id=?",
            (event_id,)).fetchone()
        if row is None:
            raise ValueError("campaign_notification_missing")
        state,reference=row
        if state=="verified":
            return {"event_id":event_id,"state":"verified","message_ref":reference}
        if state not in ("sending","needs_reconcile"):
            raise ValueError("campaign_notification_not_reconcilable")
        if not isinstance(reference,str) or not reference:
            lookup=getattr(messenger,"lookup",None)
            try:
                reference=lookup(event_id) if callable(lookup) else None
            except Exception:
                reference=None
            if not isinstance(reference,str) or not reference:
                return {"event_id":event_id,"state":"needs_reconcile","message_ref":None}
            with self.db:
                self.db.execute("UPDATE campaign_notifications SET message_ref=? WHERE event_id=? "
                    "AND state IN ('sending','needs_reconcile') AND message_ref IS NULL",(reference,event_id))
        try:
            confirmed=messenger.readback(event_id,reference) is True
        except Exception:
            confirmed=False
        if not confirmed:
            return {"event_id":event_id,"state":"needs_reconcile",
                    "message_ref":reference}
        with self.db:
            changed=self.db.execute(
                "UPDATE campaign_notifications SET state='verified',updated_at=? "
                "WHERE event_id=? AND state IN ('sending','needs_reconcile') "
                "AND message_ref=?",
                (int(self.clock()),event_id,reference)).rowcount
        return {"event_id":event_id,
                "state":"verified" if changed else "needs_reconcile",
                "message_ref":reference}

    def list_campaigns(self):
        """Owner-only management data; never expose the private draw seed."""
        rows = self.db.execute(
            "SELECT c.campaign_id,c.prize,c.deadline,c.winner_count,"
            "c.claim_seconds,c.seed_commitment,c.state,"
            "(SELECT COUNT(*) FROM campaign_entries e "
            "WHERE e.campaign_id=c.campaign_id),COALESCE(m.mode,'member') "
            "FROM campaign_contests c LEFT JOIN campaign_entry_modes m ON m.campaign_id=c.campaign_id "
            "ORDER BY c.deadline,c.campaign_id"
        ).fetchall()
        result = [
            {"campaign_id":r[0],"prize":r[1],"deadline":r[2],
             "winner_count":r[3],"claim_seconds":r[4],
             "commitment":r[5],"state":r[6],"entries":r[7],"entry_mode":r[8]}
            for r in rows
        ]
        for item in result:
            item["result_mode"]=result_mode(self.db,item["campaign_id"])
            title=self.db.execute("SELECT name FROM campaigns WHERE id=?",(item["campaign_id"],)).fetchone()
            if title and title[0]!=item["prize"]:item["campaign_title"]=title[0]
            allocation=channels.terms(self.db,item["campaign_id"])
            if allocation:
                item["entry_mode"]="channels"
                item["channel_counts"]=allocation["counts"]
                item["channel_quantities"]=allocation["quantities"]
                item["owner_blog"]=allocation["owner_blog"]
                if "reblog_post_id" in allocation:
                    item["reblog_post_id"]=allocation["reblog_post_id"]
                    item["tumblr_follow_policy"]=allocation["tumblr_follow_policy"]
                    if allocation.get("related_reblog_post_ids"):
                        item["related_reblog_post_ids"]=allocation["related_reblog_post_ids"]
                if "draw_mode" in allocation:item["channel_draw_mode"]=allocation["draw_mode"]
        return result

    def dashboard_summary(self):
        """Owner-facing aggregate and recent entries, no contacts or provider calls."""
        now=int(self.clock())
        campaigns=[]
        for row in self.list_campaigns():
            ident=row["campaign_id"]
            retention=self.db.execute(
                "SELECT shipped_count,purged_at,entrants_count,winners_count,expires_at FROM campaign_retention WHERE campaign_id=?",
                (ident,)).fetchone()
            counts=self.db.execute(
                "SELECT COUNT(*),COALESCE(SUM(status IN ('winner','claimed','expired')),0) "
                "FROM campaign_entries WHERE campaign_id=?",(ident,)).fetchone()
            shipping=self.db.execute(
                "SELECT COUNT(*) FROM campaign_shipping_claims WHERE campaign_id=?",(ident,)).fetchone()[0]
            recent=[dict(applicant_id=r[0],status=r[1],entered_at=r[2])
                    for r in self.db.execute("SELECT applicant_id,status,entered_at FROM campaign_entries "
                         "WHERE campaign_id=? ORDER BY entered_at DESC,applicant_id LIMIT 5",(ident,))]
            link=self.db.execute("SELECT link_id FROM campaign_links WHERE campaign_id=? AND source_post_id='campaign-tumblr-entry'",(ident,)).fetchone()
            notices=self.db.execute("SELECT COUNT(*),COALESCE(SUM(n.state='verified'),0) FROM campaign_notifications n "
                 "JOIN campaign_outcomes o ON o.event_id=n.event_id WHERE o.campaign_id=?",(ident,)).fetchone()
            starts=self.db.execute("SELECT starts_at FROM campaign_entry_modes WHERE campaign_id=?",(ident,)).fetchone()
            purged=bool(retention and retention[1] is not None)
            activity=[]
            awaiting_claim=[]
            telegram_notice_pending=None
            if not purged:
                activity=[{"kind":"entry","applicant_id":item["applicant_id"],"label":"応募受付","at":item["entered_at"]} for item in recent]
                activity.extend({"kind":"notice","applicant_id":r[0],"label":"通知記録確認済み" if r[1]=="verified" else "通知："+r[1],"at":r[2]} for r in self.db.execute(
                    "SELECT o.applicant_id,n.state,n.updated_at FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id WHERE o.campaign_id=? ORDER BY n.updated_at DESC LIMIT 5",(ident,)))
                activity.extend({"kind":"shipping","applicant_id":r[0],"label":"受取手続き完了","at":r[1]} for r in self.db.execute(
                    "SELECT applicant_id,submitted_at FROM campaign_shipping_claims WHERE campaign_id=? ORDER BY submitted_at DESC LIMIT 5",(ident,)))
                activity=sorted(activity,key=lambda e:(e["at"],e["applicant_id"]),reverse=True)[:5]
                awaiting_claim=[{"applicant_id":r[0],"notice_verified":bool(r[1])} for r in self.db.execute(
                    "SELECT e.applicant_id,EXISTS(SELECT 1 FROM campaign_outcomes o JOIN campaign_notifications n ON n.event_id=o.event_id WHERE o.campaign_id=e.campaign_id AND o.applicant_id=e.applicant_id AND n.state='verified') FROM campaign_entries e WHERE e.campaign_id=? AND e.status='winner' AND NOT EXISTS(SELECT 1 FROM campaign_shipping_claims s WHERE s.campaign_id=e.campaign_id AND s.applicant_id=e.applicant_id) ORDER BY e.entered_at,e.applicant_id",(ident,))]
                from tumblrkit.campaign_contacts import for_applicant
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_notice_contacts'").fetchone():
                    telegram_notice_pending=0
                    for (applicant,) in self.db.execute("SELECT DISTINCT o.applicant_id FROM campaign_outcomes o JOIN campaign_notifications n ON n.event_id=o.event_id WHERE o.campaign_id=? AND n.state='pending'",(ident,)):
                        contact=for_applicant(self.db,ident,applicant)
                        if isinstance(contact,dict) and contact.get("method")=="telegram":
                            telegram_notice_pending+=1
            campaigns.append({"campaign_id":ident,"title":row.get("campaign_title",row["prize"]),
                 "prize":row["prize"],"starts_at":starts[0] if starts else None,"deadline":row["deadline"],"state":row["state"],
                 "accepting":row["state"]=="open" and row["deadline"]>now,
                 "planned_winners":row["winner_count"],"result_mode":row["result_mode"],
                 "entries":retention[2] if purged else counts[0],
                 "winners":retention[3] if purged else counts[1],
                 "shipped":retention[0] if retention else None,
                 "shipping_pending":shipping,"recent":recent,"purged":purged,
                 "activity":activity,"awaiting_claim":awaiting_claim,"telegram_notice_pending":telegram_notice_pending,
                 "awaiting_shipping_ids":[r[0] for r in self.db.execute("SELECT applicant_id FROM campaign_shipping_claims WHERE campaign_id=? ORDER BY applicant_id",(ident,))] if not purged else [],
                 "retention_due":int(bool(retention and retention[4] is not None and retention[4]<=now and not purged)),
                 "public_link":link[0] if link and row["entry_mode"]=="channels" else None,
                 "notices":notices[0],"notices_verified":notices[1]})
        privacy=self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='privacy_rights_requests'").fetchone()
        outstanding=self.db.execute("SELECT COUNT(*) FROM privacy_rights_requests WHERE response IS NULL").fetchone()[0] if privacy else 0
        return {"campaigns":campaigns,"privacy_pending":outstanding,"as_of":now}

    def outcomes(self,campaign_id):
        self._ident(campaign_id)
        return [dict(applicant_id=r[0],state=r[1],event_id=r[2])
                for r in self.db.execute(
                    "SELECT applicant_id,state,event_id FROM campaign_outcomes "
                    "WHERE campaign_id=? ORDER BY created_at,event_id",
                    (campaign_id,))]
