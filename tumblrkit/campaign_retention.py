"""Campaign-only retention. No mailing, AI calls, or other campaign mutation."""
import hashlib
import re
import time

DAYS=14*86400
SCHEMA="""
CREATE TABLE IF NOT EXISTS campaign_retention(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 completed_at INTEGER, expires_at INTEGER, purged_at INTEGER,
 shipped_count INTEGER NOT NULL DEFAULT 0,
 entrants_count INTEGER, winners_count INTEGER, claims_count INTEGER
);
CREATE TABLE IF NOT EXISTS campaign_result_announcements(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 draft_id TEXT NOT NULL,
 post_id TEXT NOT NULL,
 verified_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_bridge_retirements(
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 topic_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('link','operation')),
 identifier TEXT NOT NULL, ready INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(campaign_id,topic_id,kind,identifier)
);
"""

def tracked(db,campaign):
    return db.execute("SELECT completed_at,expires_at,purged_at FROM campaign_retention WHERE campaign_id=?",(campaign,)).fetchone()

def prepare(db,campaign):
    # Only channel-based, self-check campaigns use the new lifecycle.
    db.execute("INSERT OR IGNORE INTO campaign_retention(campaign_id) SELECT c.campaign_id FROM campaign_contests c JOIN campaign_result_modes m ON m.campaign_id=c.campaign_id JOIN campaign_channel_terms t ON t.campaign_id=c.campaign_id WHERE c.campaign_id=? AND c.state='drawn' AND m.mode='self_check'",(campaign,))

def awaiting_completion(db,campaign):
    row=tracked(db,campaign)
    return row is not None and row[0] is None

def closed_for_contacts(db,campaign):
    row=tracked(db,campaign)
    return row is not None and row[0] is not None

def expired(db,campaign,now):
    row=tracked(db,campaign)
    return bool(row and row[1] is not None and now>=row[1])

def _completion(db,campaign,now,manual=False):
    # Existing owner-authorized result messages are never abandoned to start
    # retention. Unregistered recipients can self-check; a verified new contact
    # must be included in the final batch before the clock starts.
    row=tracked(db,campaign)
    if row is None or row[0] is not None:return False
    state=db.execute("SELECT c.state FROM campaign_contests c JOIN campaign_result_modes m ON m.campaign_id=c.campaign_id JOIN campaign_channel_terms t ON t.campaign_id=c.campaign_id WHERE c.campaign_id=? AND m.mode='self_check'",(campaign,)).fetchone()
    if not state or state[0]!="drawn":return False
    from tumblrkit.campaign_contacts import uses_contact_choice,for_applicant
    pending=db.execute("SELECT o.applicant_id,a.event_id FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id LEFT JOIN campaign_notification_authorizations a ON a.event_id=n.event_id WHERE o.campaign_id=? AND o.state='result' AND n.state!='verified'",(campaign,)).fetchall()
    for applicant,authorized in pending:
        if authorized is not None or not uses_contact_choice(db,campaign,applicant):return False
        contact=for_applicant(db,campaign,applicant)
        if contact and contact["verified_at"] is not None:return False
        if contact and (contact["expires_at"] is not None and contact["expires_at"]>now or db.execute("SELECT 1 FROM campaign_email_wait w JOIN campaign_channel_evidence v ON v.campaign_id=w.campaign_id AND v.subject=w.subject WHERE w.campaign_id=? AND v.applicant_id=? AND v.channel='tumblr'",(campaign,applicant)).fetchone()):return False
    last=db.execute("SELECT MAX(n.updated_at) FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id WHERE o.campaign_id=? AND o.state='result' AND n.state='verified'",(campaign,)).fetchone()[0]
    from tumblrkit.campaign_channels import confirmed_flow
    if confirmed_flow(db,campaign):
        public=db.execute("SELECT verified_at FROM campaign_result_announcements WHERE campaign_id=?",(campaign,)).fetchone()
        if not public:return False
        last=max(last or 0,public[0])
    if last is None and not manual:return False
    # A late timer/restart cannot extend retention beyond the final actual
    # recorded submission. For a no-recipient contest use the owner action.
    completed=min(now,last) if last is not None else now
    end=completed+DAYS
    db.execute("UPDATE campaign_retention SET completed_at=?,expires_at=? WHERE campaign_id=? AND completed_at IS NULL",(completed,end,campaign))
    db.execute("UPDATE campaign_entries SET claim_deadline=? WHERE campaign_id=? AND status='winner'",(end,campaign))
    return True

def complete_manually(db,campaign,now):
    with db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db,campaign)
        row=tracked(db,campaign)
        if row and row[0] is not None:return status(db,campaign)
        if not _completion(db,campaign,now,manual=True):raise ValueError("campaign_notifications_not_complete")
    return status(db,campaign)

def status(db,campaign):
    row=db.execute("SELECT completed_at,expires_at,purged_at,shipped_count,entrants_count,winners_count,claims_count FROM campaign_retention WHERE campaign_id=?",(campaign,)).fetchone()
    result=dict(zip(("completed_at","expires_at","purged_at","shipped_count","entrants_count","winners_count","claims_count"),row)) if row else {}
    result["supported"]=bool(db.execute("SELECT 1 FROM campaign_contests c JOIN campaign_result_modes m ON m.campaign_id=c.campaign_id JOIN campaign_channel_terms t ON t.campaign_id=c.campaign_id WHERE c.campaign_id=? AND m.mode='self_check'",(campaign,)).fetchone())
    result["claims"]=[{"applicant_id":r[0],"submitted_at":r[1],"quantity":r[2]} for r in db.execute("SELECT s.applicant_id,s.submitted_at,COALESCE(a.quantity,1) FROM campaign_shipping_claims s LEFT JOIN campaign_channel_awards a ON a.campaign_id=s.campaign_id AND a.applicant_id=s.applicant_id WHERE s.campaign_id=? ORDER BY s.submitted_at,s.applicant_id",(campaign,))]
    result["pending_units"]=sum(r["quantity"] for r in result["claims"])
    from tumblrkit.campaign_channels import confirmed_flow
    result["public_result_required"]=confirmed_flow(db,campaign)
    public=db.execute("SELECT post_id,verified_at FROM campaign_result_announcements WHERE campaign_id=?",(campaign,)).fetchone()
    result["public_result_post_id"]=public[0] if public else None
    result["public_result_verified_at"]=public[1] if public else None
    result["bridge_cleanup_pending"]=db.execute("SELECT COUNT(*) FROM campaign_bridge_retirements WHERE campaign_id=? AND ready=1",(campaign,)).fetchone()[0]
    if result.get("purged_at") is not None:
        result["unshipped_count_at_purge"]=max(0,(result["claims_count"] or 0)-result["shipped_count"])
    return result

def delete_shipping(db,campaign,applicant,submitted_at):
    # Exact owner action, no addresses in the response or AI prompt.
    if type(submitted_at) is not int:raise ValueError("campaign_shipping_invalid")
    db.execute("PRAGMA secure_delete=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        deleted=db.execute("DELETE FROM campaign_shipping_claims WHERE campaign_id=? AND applicant_id=? AND submitted_at=?",(campaign,applicant,submitted_at)).rowcount
        if deleted:
            prepare(db,campaign)
            db.execute("UPDATE campaign_retention SET shipped_count=shipped_count+1 WHERE campaign_id=?",(campaign,))
    return {"deleted":deleted==1}

def remember_bridge_link(db,campaign,topic,link):
    if isinstance(topic,str) and re.fullmatch(r"[1-9][0-9]{0,12}",topic) and isinstance(link,str) and re.fullmatch(r"[A-Za-z0-9_-]{24}",link):
        db.execute("INSERT OR IGNORE INTO campaign_bridge_retirements(campaign_id,topic_id,kind,identifier) VALUES(?,?,'link',?)",(campaign,topic,link))

def _queue_bridge_retirement(db,campaign):
    from tumblrkit.gate_entry_runtime import campaign_topic
    topic=campaign_topic(db,campaign)
    if not isinstance(topic,str) or not re.fullmatch(r"[1-9][0-9]{0,12}",topic):return
    links=[r[0] for r in db.execute("SELECT g.link_id FROM gate_entry_links g JOIN campaign_links l ON l.link_id=g.link_id WHERE l.campaign_id=?",(campaign,))]
    links.extend(r[0] for r in db.execute("SELECT telegram_link FROM campaign_notice_contacts WHERE campaign_id=? AND telegram_link IS NOT NULL",(campaign,)))
    for link in links:remember_bridge_link(db,campaign,topic,link)
    operations={r[0] for r in db.execute("SELECT n.event_id FROM campaign_notifications n JOIN campaign_outcomes o ON o.event_id=n.event_id WHERE o.campaign_id=?",(campaign,))}
    digest=lambda s:hashlib.sha256(s.encode()).hexdigest()
    for user,operation in db.execute("SELECT telegram_user,delivery_operation FROM campaign_reverse_links WHERE campaign_id=?",(campaign,)):
        operations.add(digest("campaign-account-link:"+campaign+":"+user))
        if operation:operations.add(operation)
    for link,seq in db.execute("SELECT r.link_id,r.event_seq FROM gate_entry_revisits r JOIN campaign_links l ON l.link_id=r.link_id WHERE l.campaign_id=?",(campaign,)):
        operations.add(digest(f"campaign-account-link-reissue:{link}:{seq}"))
    for link,seq in db.execute("SELECT i.link_id,i.event_seq FROM gate_entry_inbox i JOIN campaign_links l ON l.link_id=i.link_id WHERE l.campaign_id=?",(campaign,)):
        for kind in ("both","telegram","existing"):operations.add(digest(f"campaign-status:{link}:{seq}:{kind}"))
    db.executemany("INSERT OR IGNORE INTO campaign_bridge_retirements(campaign_id,topic_id,kind,identifier) VALUES(?,?,'operation',?)",[(campaign,topic,op) for op in operations if isinstance(op,str) and re.fullmatch(r"[0-9a-f]{64}",op)])
    db.execute("UPDATE campaign_bridge_retirements SET ready=1 WHERE campaign_id=?",(campaign,))

def deliver_bridge_retirement(db,telegram):
    """Local erasure never waits on Telegram. Retry opaque cleanup IDs, not DMs."""
    send=getattr(telegram,"retire_campaign",None)
    if not callable(send):return False
    scope=db.execute("SELECT campaign_id,topic_id FROM campaign_bridge_retirements WHERE ready=1 ORDER BY campaign_id,topic_id LIMIT 1").fetchone()
    if not scope:return False
    rows=db.execute("SELECT kind,identifier FROM campaign_bridge_retirements WHERE campaign_id=? AND topic_id=? AND ready=1 ORDER BY kind,identifier LIMIT 50",scope).fetchall()
    links=[value for kind,value in rows if kind=="link"]
    operations=[value for kind,value in rows if kind=="operation"]
    try:receipt=send(scope[1],links,operations)
    except (OSError,ValueError,TypeError):return False
    if not isinstance(receipt,dict) or receipt.get("verified") is not True or receipt.get("retired_links")!=len(links) or receipt.get("retired_operations")!=len(operations):return False
    with db:
        db.executemany("DELETE FROM campaign_bridge_retirements WHERE campaign_id=? AND topic_id=? AND kind=? AND identifier=? AND ready=1",[(*scope,kind,value) for kind,value in rows])
    return True

def _purge(db,campaign,now):
    # Deletion order respects the existing foreign keys; scope every statement
    # to this contest. Retain only non-personal campaign configuration/counts.
    _queue_bridge_retirement(db,campaign)
    counts=db.execute("SELECT COUNT(*),COALESCE(SUM(status IN ('winner','claimed','expired')),0),COALESCE(SUM(status='claimed'),0) FROM campaign_entries WHERE campaign_id=?",(campaign,)).fetchone()
    addresses={hashlib.sha256(r[0].casefold().encode()).hexdigest() for r in db.execute("SELECT email FROM campaign_notice_contacts WHERE campaign_id=? AND email IS NOT NULL",(campaign,))}
    db.execute("UPDATE campaign_contests SET state='closed' WHERE campaign_id=?",(campaign,))
    db.execute("UPDATE campaigns SET active=0 WHERE id=?",(campaign,))
    for table in ("campaign_email_wait","campaign_notice_contacts","campaign_shipping_claims","campaign_claim_tickets","campaign_result_access","campaign_draw_slots","campaign_channel_awards","campaign_reblog_evidence","campaign_channel_evidence","campaign_reverse_sessions","campaign_participant_oauth","campaign_session_reblog","campaign_pending_tumblr","campaign_participant_status","campaign_participant_sessions","campaign_reverse_links","campaign_channel_links"):
        if table in ("campaign_reverse_sessions","campaign_participant_oauth","campaign_session_reblog","campaign_pending_tumblr","campaign_participant_status"):
            db.execute("DELETE FROM "+table+" WHERE session_digest IN (SELECT session_digest FROM campaign_participant_sessions WHERE campaign_id=?)",(campaign,))
        else:db.execute("DELETE FROM "+table+" WHERE campaign_id=?",(campaign,))
    for table in ("campaign_mail_receipts","campaign_notification_authorizations","campaign_notifications"):
        db.execute("DELETE FROM "+table+" WHERE event_id IN (SELECT event_id FROM campaign_outcomes WHERE campaign_id=?)",(campaign,))
    db.execute("DELETE FROM campaign_outcomes WHERE campaign_id=?",(campaign,))
    db.execute("DELETE FROM campaign_entries WHERE campaign_id=?",(campaign,))
    for table in ("referral_revocations","memberships","grants","referrals"):
        db.execute("DELETE FROM "+table+" WHERE campaign_id=?",(campaign,))
    db.execute("DELETE FROM events WHERE source IN (SELECT link_id FROM campaign_links WHERE campaign_id=?)",(campaign,))
    for table in ("gate_entry_inbox","gate_entry_revisits","gate_entry_links"):
        db.execute("DELETE FROM "+table+" WHERE link_id IN (SELECT link_id FROM campaign_links WHERE campaign_id=?)",(campaign,))
    db.execute("DELETE FROM campaign_links WHERE campaign_id=? AND source_post_id!='campaign-tumblr-entry'",(campaign,))
    remaining={hashlib.sha256(r[0].casefold().encode()).hexdigest() for r in db.execute("SELECT DISTINCT email FROM campaign_notice_contacts WHERE email IS NOT NULL")}
    db.executemany("DELETE FROM campaign_email_challenge_limits WHERE email_digest=?",[(digest,) for digest in addresses-remaining])
    # Old address hashes are only used for the 120s abuse-prevention window.
    db.execute("DELETE FROM campaign_email_challenge_limits WHERE requested_at<=?",(now-120,))
    db.execute("UPDATE campaign_retention SET purged_at=?,entrants_count=?,winners_count=?,claims_count=? WHERE campaign_id=? AND purged_at IS NULL",(now,*counts,campaign))

def tick(db,now=None):
    now=int(time.time()) if now is None else int(now)
    db.execute("PRAGMA secure_delete=ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        candidates=db.execute("SELECT campaign_id FROM campaign_retention WHERE completed_at IS NULL ORDER BY campaign_id").fetchall()
        for (campaign,) in candidates:_completion(db,campaign,now)
        due=db.execute("SELECT campaign_id FROM campaign_retention WHERE expires_at<=? AND purged_at IS NULL ORDER BY expires_at LIMIT 1",(now,)).fetchone()
        if due:_purge(db,due[0],now)
    return bool(due)
