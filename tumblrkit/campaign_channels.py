"""Campaign-specific consent, channel evidence and prize allocation.
Uses the existing contest/entry ledger. No user OAuth token is retained.
Only the authenticated participant and the existing GATE owner supply evidence.
"""
import hashlib
import json
import re
import time
from urllib.parse import urlencode
from tumblrkit.tumblr_read import normalize_blog, OfficialTransport

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaign_channel_terms(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_contests(campaign_id),
 owner_blog TEXT NOT NULL,
 tumblr_winners INTEGER NOT NULL CHECK(tumblr_winners>=0),
 telegram_winners INTEGER NOT NULL CHECK(telegram_winners>=0),
 both_winners INTEGER NOT NULL CHECK(both_winners>=0)
);
CREATE TABLE IF NOT EXISTS campaign_channel_draw_modes(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_channel_terms(campaign_id),
 mode TEXT NOT NULL CHECK(mode='channel_bonus')
);
CREATE TABLE IF NOT EXISTS campaign_draw_slots(
 campaign_id TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 slot TEXT NOT NULL CHECK(slot IN ('tumblr','telegram')),
 PRIMARY KEY(campaign_id,applicant_id),
 FOREIGN KEY(campaign_id,applicant_id) REFERENCES campaign_entries(campaign_id,applicant_id)
);
CREATE TABLE IF NOT EXISTS campaign_reblog_terms(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_channel_terms(campaign_id),
 target_post_id TEXT NOT NULL,
 follow_policy TEXT NOT NULL DEFAULT 'new' CHECK(follow_policy IN ('new','current'))
);
CREATE TABLE IF NOT EXISTS campaign_reblog_related_posts(
 campaign_id TEXT NOT NULL REFERENCES campaign_reblog_terms(campaign_id),
 post_id TEXT NOT NULL UNIQUE,
 draft_id TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL CHECK(kind IN ('apology','application_update','campaign_notice')),
 verified_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,post_id)
);
CREATE TABLE IF NOT EXISTS campaign_reblog_evidence(
 campaign_id TEXT NOT NULL REFERENCES campaign_channel_terms(campaign_id),
 subject TEXT NOT NULL,
 target_post_id TEXT NOT NULL,
 reblog_id TEXT NOT NULL,
 reblog_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,subject),
 UNIQUE(campaign_id,reblog_id)
);
CREATE TABLE IF NOT EXISTS campaign_session_reblog(
 session_digest TEXT PRIMARY KEY REFERENCES campaign_participant_sessions(session_digest) ON DELETE CASCADE,
 reblog_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_channel_quantities(
 campaign_id TEXT PRIMARY KEY REFERENCES campaign_channel_terms(campaign_id),
 tumblr_quantity INTEGER NOT NULL CHECK(tumblr_quantity BETWEEN 1 AND 10000),
 telegram_quantity INTEGER NOT NULL CHECK(telegram_quantity BETWEEN 1 AND 10000),
 both_quantity INTEGER NOT NULL CHECK(both_quantity BETWEEN 1 AND 10000)
);
CREATE TABLE IF NOT EXISTS campaign_channel_evidence(
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 channel TEXT NOT NULL CHECK(channel IN ('tumblr','telegram')),
 subject TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 observed_at INTEGER NOT NULL,
 evidence_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,channel,subject),
 UNIQUE(campaign_id,applicant_id,channel)
);
CREATE TABLE IF NOT EXISTS campaign_channel_links(
 link_id TEXT PRIMARY KEY REFERENCES campaign_links(link_id),
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 tumblr_subject TEXT NOT NULL,
 expires_at INTEGER NOT NULL,
 used_by TEXT
);
CREATE TABLE IF NOT EXISTS campaign_channel_awards(
 campaign_id TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 cohort TEXT NOT NULL CHECK(cohort IN ('tumblr','telegram','both')),
 quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 10000),
 initial_winner INTEGER NOT NULL CHECK(initial_winner IN (0,1)),
 PRIMARY KEY(campaign_id,applicant_id),
 FOREIGN KEY(campaign_id,applicant_id) REFERENCES campaign_entries(campaign_id,applicant_id)
);
CREATE TABLE IF NOT EXISTS campaign_participant_sessions(
 session_digest TEXT PRIMARY KEY,
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 tumblr_subject TEXT,
 expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_pending_tumblr(
 session_digest TEXT PRIMARY KEY REFERENCES campaign_participant_sessions(session_digest) ON DELETE CASCADE,
 evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_participant_status(
 session_digest TEXT PRIMARY KEY REFERENCES campaign_participant_sessions(session_digest) ON DELETE CASCADE,
 reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_reverse_links(
 token_digest TEXT PRIMARY KEY,
 campaign_id TEXT NOT NULL REFERENCES campaign_contests(campaign_id),
 telegram_user TEXT NOT NULL,
 expires_at INTEGER NOT NULL,
 used_subject TEXT,
 delivery_state TEXT NOT NULL CHECK(delivery_state IN ('sending','sent','needs_reconcile')),
 checked_at INTEGER NOT NULL DEFAULT 0,
 dual_status_sent INTEGER NOT NULL DEFAULT 0 CHECK(dual_status_sent IN (0,1)),
 active_digest TEXT,
 delivery_operation TEXT,
 issued_at INTEGER NOT NULL DEFAULT 0,
 UNIQUE(campaign_id,telegram_user)
);
CREATE TABLE IF NOT EXISTS campaign_reverse_sessions(
 session_digest TEXT PRIMARY KEY REFERENCES campaign_participant_sessions(session_digest) ON DELETE CASCADE,
 token_digest TEXT NOT NULL REFERENCES campaign_reverse_links(token_digest),
 generation_digest TEXT
);
CREATE TABLE IF NOT EXISTS campaign_participant_oauth(
 state_digest TEXT PRIMARY KEY,
 session_digest TEXT NOT NULL REFERENCES campaign_participant_sessions(session_digest) ON DELETE CASCADE,
 expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS campaign_shipping_claims(
 campaign_id TEXT NOT NULL,
 applicant_id TEXT NOT NULL,
 recipient TEXT NOT NULL,
 postal_code TEXT NOT NULL,
 address TEXT NOT NULL,
 submitted_at INTEGER NOT NULL,
 PRIMARY KEY(campaign_id,applicant_id),
 FOREIGN KEY(campaign_id,applicant_id) REFERENCES campaign_entries(campaign_id,applicant_id)
);
"""
UUID=re.compile(r"t:[A-Za-z0-9_-]{10,100}\Z")
USER=re.compile(r"[1-9][0-9]{0,12}\Z")
COHORTS=("tumblr","telegram","both")

def digest(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]{30,100}",value):
        raise ValueError("campaign_capability_invalid")
    return hashlib.sha256(value.encode("ascii")).hexdigest()

def counts(value):
    if not isinstance(value,dict) or set(value)!=set(COHORTS):
        raise ValueError("campaign_channel_counts_required")
    if any(type(value[k]) is not int or not 0<=value[k]<=10000 for k in COHORTS):
        raise ValueError("campaign_channel_counts_invalid")
    result=tuple(value[k] for k in COHORTS)
    if not 1<=sum(result)<=10000:
        raise ValueError("campaign_channel_counts_invalid")
    return result

def quantities(value):
    if not isinstance(value,dict) or set(value)!=set(COHORTS):
        raise ValueError("campaign_channel_quantities_required")
    if any(type(value[k]) is not int or not 1<=value[k]<=10000 for k in COHORTS):
        raise ValueError("campaign_channel_quantities_invalid")
    return tuple(value[k] for k in COHORTS)


def draw_mode(value, allocation):
    if value not in ("exclusive","channel_bonus"):
        raise ValueError("campaign_draw_mode_invalid")
    if value=="channel_bonus" and (allocation[2]!=0 or min(allocation[:2])<=0):
        raise ValueError("campaign_draw_mode_counts_invalid")
    return value

def save_draw_mode(db,campaign,mode):
    if mode=="exclusive":
        db.execute("DELETE FROM campaign_channel_draw_modes WHERE campaign_id=?",(campaign,))
    else:
        db.execute("INSERT OR REPLACE INTO campaign_channel_draw_modes VALUES(?,?)",(campaign,mode))

def allocate_slots(ranked, limits):
    """Rank-ordered maximum matching of distinct applicants to eligible slots."""
    remaining={k:limits[k] for k in COHORTS[:2]}
    assigned={}
    flexible={k:[] for k in remaining}
    for applicant,group in ranked:
        options=COHORTS[:2] if group=="both" else (group,)
        for slot in options:
            if remaining[slot]>0:
                assigned[applicant]=slot
                remaining[slot]-=1
                if group=="both":flexible[slot].append(applicant)
                break
        else:
            for slot in options:
                other="telegram" if slot=="tumblr" else "tumblr"
                if remaining[other]>0 and flexible[slot]:
                    moved=flexible[slot].pop()
                    assigned[moved]=other
                    flexible[other].append(moved)
                    remaining[other]-=1
                    assigned[applicant]=slot
                    if group=="both":flexible[slot].append(applicant)
                    break
    return assigned

def save_slot(db,campaign,applicant,slot):
    db.execute("INSERT INTO campaign_draw_slots VALUES(?,?,?)",(campaign,applicant,slot))

def slot_for(db,campaign,applicant):
    row=db.execute("SELECT slot FROM campaign_draw_slots WHERE campaign_id=? AND applicant_id=?",(campaign,applicant)).fetchone()
    return row[0] if row else None

def save_quantities(db,campaign,value):
    db.execute("INSERT INTO campaign_channel_quantities VALUES(?,?,?,?) "
               "ON CONFLICT(campaign_id) DO UPDATE SET tumblr_quantity=excluded.tumblr_quantity,"
               "telegram_quantity=excluded.telegram_quantity,both_quantity=excluded.both_quantity",
               (campaign,*quantities(value)))


def migrate_reverse_readback(db):
    """Add bounded receipt polling and a durable dual-status acknowledgement."""
    def columns():
        return {row[1] for row in db.execute("PRAGMA table_info(campaign_reverse_links)")}
    fields={"checked_at":"INTEGER NOT NULL DEFAULT 0",
            "dual_status_sent":"INTEGER NOT NULL DEFAULT 0 CHECK(dual_status_sent IN (0,1))",
            "active_digest":"TEXT","delivery_operation":"TEXT","issued_at":"INTEGER NOT NULL DEFAULT 0"}
    sessions=lambda: {row[1] for row in db.execute("PRAGMA table_info(campaign_reverse_sessions)")}
    if set(fields)<=columns() and "generation_digest" in sessions():
        return
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        names=columns()
        for name,definition in fields.items():
            if name not in names:
                db.execute("ALTER TABLE campaign_reverse_links ADD COLUMN "+name+" "+definition)
        if "generation_digest" not in sessions():
            db.execute("ALTER TABLE campaign_reverse_sessions ADD COLUMN generation_digest TEXT")


def migrate_award_quantities(db):
    """Preserve frozen awards while widening only the old 1/2 quantity constraint."""
    def old():
        row=db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='campaign_channel_awards'").fetchone()
        return row and "quantity IN (1,2)" in row[0]
    if not old():
        return
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if not old():
            return
        db.execute("ALTER TABLE campaign_channel_awards RENAME TO campaign_channel_awards_legacy")
        db.execute("""CREATE TABLE campaign_channel_awards(
             campaign_id TEXT NOT NULL,
             applicant_id TEXT NOT NULL,
             cohort TEXT NOT NULL CHECK(cohort IN ('tumblr','telegram','both')),
             quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 10000),
             initial_winner INTEGER NOT NULL CHECK(initial_winner IN (0,1)),
             PRIMARY KEY(campaign_id,applicant_id),
             FOREIGN KEY(campaign_id,applicant_id) REFERENCES campaign_entries(campaign_id,applicant_id)
            )""")
        db.execute("INSERT INTO campaign_channel_awards SELECT * FROM campaign_channel_awards_legacy")
        db.execute("DROP TABLE campaign_channel_awards_legacy")


POST_ID=re.compile(r"[1-9][0-9]{0,24}\Z")

def reblog_target(value):
    if not isinstance(value,str) or (value!="pending" and not POST_ID.fullmatch(value)):
        raise ValueError("campaign_reblog_target_invalid")
    return value

def reblog_input(value):
    from urllib.parse import urlsplit
    if not isinstance(value,str) or len(value)>500:
        raise ValueError("campaign_reblog_input_invalid")
    value=value.strip()
    if POST_ID.fullmatch(value):return value
    u=urlsplit(value)
    if u.scheme!="https" or u.username or u.password or u.port is not None:
        raise ValueError("campaign_reblog_input_invalid")
    host=u.hostname or ""
    if host.endswith(".tumblr.com") and host!="www.tumblr.com":
        match=re.fullmatch(r"/post/([1-9][0-9]{0,24})(?:/[^/]*)?/?",u.path)
    elif host in ("tumblr.com","www.tumblr.com"):
        match=re.fullmatch(r"/[A-Za-z0-9-]+/([1-9][0-9]{0,24})(?:/[^/]*)?/?",u.path)
    else:match=None
    if not match:raise ValueError("campaign_reblog_input_invalid")
    return match[1]

def migrate_reblog_follow_policy(db):
    """Preserve historical campaign terms; new reblog campaigns accept current followers."""
    def exists():
        return any(row[1]=="follow_policy" for row in db.execute("PRAGMA table_info(campaign_reblog_terms)"))
    if not exists():
        with db:
            if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
            if not exists():
                db.execute("ALTER TABLE campaign_reblog_terms ADD COLUMN follow_policy TEXT NOT NULL DEFAULT 'new' CHECK(follow_policy IN ('new','current'))")


def set_reblog_target(db,campaign,target):
    # The initial rule is frozen when a reblog condition is established.
    # Resolving a pending target never changes an existing campaign's eligibility.
    db.execute("INSERT INTO campaign_reblog_terms(campaign_id,target_post_id,follow_policy) VALUES(?,?,'current') "
               "ON CONFLICT(campaign_id) DO UPDATE SET target_post_id=excluded.target_post_id",
               (campaign,reblog_target(target)))


def eligible_reblog_targets(allocation):
    """Keep the original target immutable; related posts are alternative evidence."""
    primary=allocation.get("reblog_post_id")
    if not primary or primary=="pending":return ()
    return tuple(dict.fromkeys((primary,*allocation.get("related_reblog_post_ids",()))))


def current_follow_allowed(allocation):
    return bool(allocation.get("reblog_post_id") and allocation.get("tumblr_follow_policy")=="current")


def tumblr_condition(allocation, reblog_label="対象投稿のリブログ"):
    if current_follow_allowed(allocation):
        return "対象ブログをフォロー済み（未フォローの方はフォロー）＋期間内の"+reblog_label
    return "期間内の新規フォロー"+("＋"+reblog_label if allocation.get("reblog_post_id") else "")

def terms(db,campaign):
    # Older referral-only connections may not have initialized the contest schema.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_channel_terms'").fetchone():
        return None
    row=db.execute("SELECT owner_blog,tumblr_winners,telegram_winners,both_winners "
                   "FROM campaign_channel_terms WHERE campaign_id=?",(campaign,)).fetchone()
    if not row:
        return None
    configured=db.execute("SELECT tumblr_quantity,telegram_quantity,both_quantity FROM campaign_channel_quantities WHERE campaign_id=?",(campaign,)).fetchone()
    # Only historical campaigns without an explicit quantity retain the former rule.
    result={"owner_blog":row[0],"counts":dict(zip(COHORTS,row[1:])),
            "quantities":dict(zip(COHORTS,configured or (1,1,2)))}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_channel_draw_modes'").fetchone():
        mode=db.execute("SELECT mode FROM campaign_channel_draw_modes WHERE campaign_id=?",(campaign,)).fetchone()
        if mode:result["draw_mode"]=mode[0]
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reblog_terms'").fetchone():
        target=db.execute("SELECT target_post_id FROM campaign_reblog_terms WHERE campaign_id=?",(campaign,)).fetchone()
        if target:
            result["reblog_post_id"]=target[0]
            if any(col[1]=="follow_policy" for col in db.execute("PRAGMA table_info(campaign_reblog_terms)")):
                policy=db.execute("SELECT follow_policy FROM campaign_reblog_terms WHERE campaign_id=?",(campaign,)).fetchone()
                result["tumblr_follow_policy"]=policy[0]
            else:
                result["tumblr_follow_policy"]="new"
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_reblog_related_posts'").fetchone():
                related=[r[0] for r in db.execute("SELECT post_id FROM campaign_reblog_related_posts WHERE campaign_id=? ORDER BY verified_at,post_id",(campaign,))]
                if related:result["related_reblog_post_ids"]=related
    return result

def open_window(db,campaign,now):
    row=db.execute("SELECT m.starts_at,c.deadline,c.state,a.active FROM campaign_contests c "
                   "JOIN campaign_entry_modes m ON m.campaign_id=c.campaign_id "
                   "JOIN campaigns a ON a.id=c.campaign_id WHERE c.campaign_id=?",(campaign,)).fetchone()
    if not row or row[2]!="open" or row[3]!=1 or not row[0]<=now<row[1] or not terms(db,campaign):
        raise ValueError("campaign_not_accepting_entries")
    return row[:2]

def _response(value):
    if (not isinstance(value,dict) or not isinstance(value.get("meta"),dict)
            or value["meta"].get("status")!=200 or not isinstance(value.get("response"),dict)):
        raise ValueError("campaign_tumblr_response_unverified")
    return value["response"]

def _read_primary(transport,token):
    identity=_response(transport.get("/v2/user/info",token)).get("user")
    blogs=identity.get("blogs") if isinstance(identity,dict) else None
    primary=[x for x in blogs if isinstance(x,dict) and x.get("primary") is True] if isinstance(blogs,list) else []
    if len(primary)!=1 or not isinstance(primary[0].get("uuid"),str) or not UUID.fullmatch(primary[0]["uuid"]):
        raise ValueError("campaign_tumblr_identity_unverified")
    return primary[0]

def read_tumblr_primary(transport,token):
    """Read identity once, independently of campaign qualification."""
    if isinstance(transport,OfficialTransport):
        transport.budget.reserve_participant(1)
    return _read_primary(transport,token)


def read_tumblr_subject(transport,token):
    """Result/claim authentication after admission needs identity, not a new follow."""
    return read_tumblr_primary(transport,token)["uuid"]

def _auto_reblog(transport,token,owner,target,subject,starts_at):
    """Discover the applicant's reblog from the official target-specific notes.
    UUID and post ID are provider evidence, not user-supplied values.
    Check the actual published post before recording a qualifying reblog.
    """
    before=None
    while True:
        params={"id":target,"mode":"reblogs_with_tags"}
        if before is not None:params["before_timestamp"]=before
        if isinstance(transport,OfficialTransport):transport.budget.reserve_participant(1)
        reply=_response(transport.get("/v2/blog/"+owner+".tumblr.com/notes?"+urlencode(params),token))
        notes=reply.get("notes")
        if not isinstance(notes,list) or any(not isinstance(n,dict) for n in notes):
            raise ValueError("campaign_reblog_notes_unverified")
        for note in notes:
            if note.get("type")!="reblog" or note.get("blog_uuid")!=subject:continue
            at=note.get("timestamp")
            rid=str(note.get("post_id") or "")
            if type(at) is not int or not POST_ID.fullmatch(rid) or rid==target:
                raise ValueError("campaign_reblog_notes_unverified")
            if at<starts_at:continue
            if isinstance(transport,OfficialTransport):transport.budget.reserve_participant(1)
            try:
                data=_response(transport.get("/v2/blog/"+subject+"/posts?"+urlencode({"id":rid,"npf":"true"}),token))
            except ValueError as exc:
                if str(exc)=="tumblr_post_unavailable":continue
                raise
            posts=data.get("posts")
            if not isinstance(posts,list) or len(posts)>1:
                raise ValueError("campaign_reblog_post_unverified")
            if not posts:continue
            post=posts[0]
            if not isinstance(post,dict) or str(post.get("id_string") or post.get("id") or "")!=rid:
                raise ValueError("campaign_reblog_post_unverified")
            # The request uses the immutable authenticated blog UUID. Reject a
            # conflicting UUID if returned; not all legacy responses repeat it.
            blog=data.get("blog")
            posting_blog=post.get("blog")
            for identity in (blog,posting_blog):
                if isinstance(identity,dict) and identity.get("uuid") is not None and identity["uuid"]!=subject:
                    raise ValueError("campaign_reblog_post_unverified")
            if post.get("tumblelog_uuid",subject)!=subject:
                raise ValueError("campaign_reblog_post_unverified")
            # /posts returns published posts; reject any explicit non-public state.
            if post.get("state","published")!="published":continue
            return rid,at
        links=reply.get("_links",{})
        if not isinstance(links,dict):raise ValueError("campaign_reblog_notes_unverified")
        nxt=links.get("next")
        if nxt is None:return None
        query=nxt.get("query_params") if isinstance(nxt,dict) else None
        cursor=str(query.get("before_timestamp") or "") if isinstance(query,dict) else ""
        if not re.fullmatch(r"[1-9][0-9]{0,19}",cursor) or (before is not None and int(cursor)>=int(before)):
            raise ValueError("campaign_reblog_notes_unverified")
        before=cursor


def read_tumblr_identity(transport,token,owner_blog,clock=time.time,*,target_post_id=None,reblog_id=None,starts_at=0,primary=None,related_target_post_ids=()):
    """Official authenticated primary blog UUID and documented follow duration.
    The username/UUID are never accepted from a form. An absent optional duration
    is UNKNOWN, not proof of a new follow. No automatic follow or token retention.
    """
    owner=normalize_blog(owner_blog)
    verify_reblog=bool(target_post_id and target_post_id!="pending")
    targets=()
    if verify_reblog:
        reblog_target(target_post_id)
        targets=tuple(dict.fromkeys((target_post_id,*related_target_post_ids)))
        if any(not isinstance(t,str) or not POST_ID.fullmatch(t) for t in targets):
            raise ValueError("campaign_reblog_target_invalid")
        if reblog_id:reblog_id=reblog_input(reblog_id)
    elif related_target_post_ids:
        raise ValueError("campaign_reblog_target_invalid")
    if isinstance(transport,OfficialTransport):
        transport.budget.reserve_participant((3 if verify_reblog and reblog_id else 2)-(1 if primary is not None else 0))
    primary=[primary if primary is not None else _read_primary(transport,token)]
    # Request start time gives a conservative lower bound on follow time.
    began=int(clock())
    result=_response(transport.get("/v2/blog/"+owner+".tumblr.com/info?"+
        urlencode({"fields[blogs]":"name,followed,?duration_following_blog"+(",uuid" if verify_reblog else "")}),token)).get("blog")
    ended=int(clock())
    if not isinstance(result,dict) or normalize_blog(result.get("name"))!=owner:
        raise ValueError("campaign_tumblr_blog_unverified")
    duration=result.get("duration_following_blog")
    earliest=began-duration if result.get("followed") is True and type(duration) is int and duration>=0 else None
    try:
        blog_name=normalize_blog(primary[0].get("name"))
    except (TypeError,ValueError):
        blog_name=None
    evidence={"subject":primary[0]["uuid"],"blog_name":blog_name,"followed":result.get("followed") is True,
            "earliest_follow_at":earliest,"observed_at":ended}
    if verify_reblog and result.get("followed") is True and not reblog_id:
        unavailable=False
        for target in targets:
            try:
                match=_auto_reblog(transport,token,owner,target,evidence["subject"],starts_at)
                if match:
                    evidence.update(reblog_target=target,reblog_id=match[0],reblog_at=match[1])
                    break
            except (OSError,ValueError,TypeError) as exc:
                unavailable=True
                # Never evade the shared provider budget/cooldown by trying
                # another target. Other target-specific failures may recover.
                if str(exc) in ("tumblr_budget_cooldown","tumblr_rate_limited","tumblr_budget_exhausted","tumblr_auth_expired","tumblr_permission_denied"):
                    break
        if unavailable and "reblog_target" not in evidence:
            evidence["reblog_check_unavailable"]=True
        evidence["observed_at"]=int(clock())
    elif verify_reblog and blog_name and result.get("followed") is True:
        owner_uuid=result.get("uuid")
        if not isinstance(owner_uuid,str) or not UUID.fullmatch(owner_uuid):
            raise ValueError("campaign_tumblr_blog_unverified")
        try:
            post=_response(transport.get("/v2/blog/"+blog_name+".tumblr.com/posts/"+reblog_id+"?post_format=npf",token))
        except ValueError as exc:
            if str(exc)!="tumblr_post_unavailable":raise
            # A deleted or unavailable reblog is not proof of admission.
            # Preserve authenticated identity so the existing participant
            # page can explain the missing condition and allow retry.
            evidence["observed_at"]=int(clock())
            return evidence
        blog=post.get("blog")
        trail=post.get("trail")
        identity_ok=(isinstance(blog,dict) and blog.get("uuid")==evidence["subject"])
        verified_targets={str(x["post"].get("id","")) for x in trail
            if isinstance(x,dict) and isinstance(x.get("blog"),dict) and x["blog"].get("uuid")==owner_uuid
            and isinstance(x.get("post"),dict)} if isinstance(trail,list) else set()
        matched=next((t for t in targets if t in verified_targets),None)
        if (identity_ok and matched and str(post.get("id_string") or post.get("id") or "")==reblog_id
                and post.get("state")=="published" and type(post.get("timestamp")) is int):
            evidence.update(reblog_target=matched,reblog_id=reblog_id,reblog_at=post["timestamp"])
        evidence["observed_at"]=int(clock())
    return evidence

def _entry(db,campaign,applicant,now):
    db.execute("INSERT OR IGNORE INTO campaign_entries(campaign_id,applicant_id,entered_at,status) "
               "VALUES(?,?,?,'entered')",(campaign,applicant,now))

def reverse_target(db,key,now):
    row=db.execute("SELECT campaign_id,telegram_user,expires_at,used_subject FROM campaign_reverse_links WHERE COALESCE(active_digest,token_digest)=?",(key,)).fetchone()
    if not row or row[2]<=now or row[3] is not None:
        raise ValueError("campaign_identity_link_invalid")
    open_window(db,row[0],now)
    if not db.execute("SELECT 1 FROM campaign_channel_evidence WHERE campaign_id=? AND channel='telegram' AND subject=? AND applicant_id=?",(row[0],row[1],row[1])).fetchone():
        raise ValueError("campaign_telegram_not_qualified")
    return row[:2]


def bind_reverse_session(db,session,key,now):
    reverse_target(db,key,now)
    stable=db.execute("SELECT token_digest FROM campaign_reverse_links WHERE COALESCE(active_digest,token_digest)=?",(key,)).fetchone()[0]
    db.execute("INSERT INTO campaign_reverse_sessions(session_digest,token_digest,generation_digest) VALUES(?,?,?)",(session,stable,key))


def confirmed_flow(db,campaign):
    """The adopted dual-channel self-check campaign; legacy notify rules stay intact."""
    allocation=terms(db,campaign)
    if not allocation or allocation.get("draw_mode")!="channel_bonus":return False
    from tumblrkit.campaign_runtime import result_mode
    return result_mode(db,campaign)=="self_check"


def pending_tumblr(db,session):
    row=db.execute("SELECT evidence FROM campaign_pending_tumblr WHERE session_digest=?",(session,)).fetchone()
    return json.loads(row[0]) if row else None


def stage_tumblr(db,campaign,session,evidence,now):
    result=record_tumblr(db,campaign,evidence,now,preview=True)
    with db:
        if result["qualified"]:
            db.execute("INSERT OR REPLACE INTO campaign_pending_tumblr VALUES(?,?)",(session,json.dumps(evidence,separators=(",",":"))))
        else:
            db.execute("DELETE FROM campaign_pending_tumblr WHERE session_digest=?",(session,))
    return result


def stage_accepted_tumblr(db,campaign,session,subject,now):
    """Reuse an actual accepted receipt, never a guessed or browser-supplied proof.

    The participant has authenticated the Tumblr subject again and presented
    the recipient-bound Telegram reverse capability. Completion still requires
    the explicit confirmation action and the ordinary atomic link operation.
    """
    if not confirmed_flow(db,campaign):return None
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        stored=db.execute("SELECT campaign_id,tumblr_subject,expires_at FROM campaign_participant_sessions WHERE session_digest=?",(session,)).fetchone()
        if not stored or stored[:2]!=(campaign,subject) or stored[2]<=now:
            raise ValueError("campaign_identity_unverified")
        reverse=db.execute("SELECT COALESCE(generation_digest,token_digest) FROM campaign_reverse_sessions WHERE session_digest=?",(session,)).fetchone()
        if not reverse:return None
        bound,user=reverse_target(db,reverse[0],now)
        if bound!=campaign:raise ValueError("campaign_identity_link_invalid")
        row=db.execute("SELECT v.applicant_id,v.observed_at,v.evidence_at,v.blog_name FROM campaign_channel_evidence v JOIN campaign_entries e ON e.campaign_id=v.campaign_id AND e.applicant_id=v.applicant_id WHERE v.campaign_id=? AND v.channel='tumblr' AND v.subject=? AND e.status='entered'",(campaign,subject)).fetchone()
        if not row:return None
        applicant,observed,evidence_at,blog=row
        if applicant not in (user,"tumblr:"+subject):raise ValueError("campaign_identity_already_linked")
        proof={"subject":subject,"blog_name":blog,"followed":True,"earliest_follow_at":evidence_at,"observed_at":observed}
        allocation=terms(db,campaign)
        if allocation.get("reblog_post_id"):
            original=db.execute("SELECT target_post_id,reblog_id,reblog_at FROM campaign_reblog_evidence WHERE campaign_id=? AND subject=?",(campaign,subject)).fetchone()
            if not original or original[0] not in eligible_reblog_targets(allocation):return None
            proof.update(reblog_target=original[0],reblog_id=original[1],reblog_at=original[2])
        result=stage_tumblr(db,campaign,session,proof,now)
        return result if result["qualified"] else None


def complete_tumblr(db,campaign,session,subject,now):
    """Explicit browser action, session-bound proof, atomically consume candidate.
    A failed additional-channel link never erases a completed solo entry.
    """
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        stored=db.execute("SELECT campaign_id,tumblr_subject,expires_at FROM campaign_participant_sessions WHERE session_digest=?",(session,)).fetchone()
        if not stored or stored[:2]!=(campaign,subject) or stored[2]<=now:
            raise ValueError("campaign_identity_unverified")
        open_window(db,campaign,now)
        reverse=db.execute("SELECT COALESCE(generation_digest,token_digest) FROM campaign_reverse_sessions WHERE session_digest=?",(session,)).fetchone()
        evidence=pending_tumblr(db,session)
        if evidence is None:
            applicant=applicant_for_tumblr(db,campaign,subject)
            if applicant and not reverse:return applicant
            if applicant and reverse:
                bound=db.execute("SELECT telegram_user,used_subject FROM campaign_reverse_links "
                    "WHERE campaign_id=? AND COALESCE(active_digest,token_digest)=?",(campaign,reverse[0])).fetchone()
                if bound==(applicant,subject) and cohort(db,campaign,applicant)=="both":return applicant
            raise ValueError("campaign_entry_confirmation_required")
        if evidence.get("subject")!=subject:raise ValueError("campaign_identity_unverified")
        db.execute("DELETE FROM campaign_pending_tumblr WHERE session_digest=?",(session,))
        result=record_tumblr(db,campaign,evidence,now,reverse_key=reverse[0] if reverse else None)
        if not result["qualified"]:raise ValueError("campaign_entry_confirmation_required")
        return applicant_for_tumblr(db,campaign,subject)


def record_tumblr(db,campaign,evidence,now,*,reverse_key=None,preview=False):
    subject=evidence.get("subject") if isinstance(evidence,dict) else None
    if not isinstance(subject,str) or not UUID.fullmatch(subject):
        raise ValueError("campaign_tumblr_identity_unverified")
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        starts,deadline=open_window(db,campaign,now)
        observed=evidence.get("observed_at"); earliest=evidence.get("earliest_follow_at")
        if evidence.get("followed") is not True:
            return {"qualified":False,"reason":"follow_missing"}
        allocation=terms(db,campaign)
        target=allocation.get("reblog_post_id")
        current_follow=current_follow_allowed(allocation)
        if type(observed) is not int or not starts<=observed<=now<deadline:
            return {"qualified":False,"reason":"follow_time_unknown"}
        if not current_follow:
            if type(earliest) is not int or not earliest<=observed:
                return {"qualified":False,"reason":"follow_time_unknown"}
            if earliest<starts:
                return {"qualified":False,"reason":"existing_follower"}
        evidence_at=earliest
        if target:
            if evidence.get("reblog_check_unavailable"):
                return {"qualified":False,"reason":"campaign_reblog_check_unavailable"}
            rid=evidence.get("reblog_id"); at=evidence.get("reblog_at")
            actual_target=evidence.get("reblog_target")
            allowed=eligible_reblog_targets(allocation)
            if (actual_target not in allowed or not isinstance(rid,str)
                    or not POST_ID.fullmatch(rid) or rid in allowed or type(at) is not int or not starts<=at<=observed):
                return {"qualified":False,"reason":"campaign_reblog_not_verified"}
            # The verified in-window reblog time is the admission evidence
            # for current-follow campaigns, not a fabricated follow start.
            if current_follow:evidence_at=at
            if not preview:db.execute("INSERT INTO campaign_reblog_evidence VALUES(?,?,?,?,?) "
                       "ON CONFLICT(campaign_id,subject) DO UPDATE SET target_post_id=excluded.target_post_id,reblog_id=excluded.reblog_id,reblog_at=excluded.reblog_at",
                       (campaign,subject,actual_target,rid,at))
        if preview:
            return {"qualified":True,"reason":"current_follow_and_reblog_verified" if current_follow else ("new_follow_and_reblog_verified" if target else "new_follow_verified")}
        row=db.execute("SELECT applicant_id FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND subject=?",
                       (campaign,subject)).fetchone()
        applicant=row[0] if row else "tumblr:"+subject
        if reverse_key is not None:
            bound_campaign,user=reverse_target(db,reverse_key,now)
            if bound_campaign!=campaign or applicant not in (user,"tumblr:"+subject):
                raise ValueError("campaign_identity_already_linked")
            other=db.execute("SELECT subject FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND applicant_id=?",(campaign,user)).fetchone()
            if other and other[0]!=subject:
                raise ValueError("campaign_identity_already_linked")
            _entry(db,campaign,user,now)
            if row and applicant!=user:
                db.execute("UPDATE campaign_channel_evidence SET applicant_id=? WHERE campaign_id=? AND channel='tumblr' AND subject=?",(user,campaign,subject))
                db.execute("DELETE FROM campaign_entries WHERE campaign_id=? AND applicant_id=? AND status='entered'",(campaign,applicant))
            applicant=user
            if db.execute("UPDATE campaign_reverse_links SET used_subject=?,checked_at=0 WHERE COALESCE(active_digest,token_digest)=? AND used_subject IS NULL",(subject,reverse_key)).rowcount!=1:
                raise ValueError("campaign_identity_link_invalid")
        blog=evidence.get("blog_name")
        if blog is not None:
            blog=normalize_blog(blog)
        db.execute("INSERT INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at,blog_name) VALUES(?,'tumblr',?,?,?,?,?) "
                   "ON CONFLICT(campaign_id,channel,subject) DO UPDATE SET observed_at=excluded.observed_at,evidence_at=excluded.evidence_at,blog_name=COALESCE(excluded.blog_name,blog_name)",
                   (campaign,subject,applicant,observed,evidence_at,blog))
        _entry(db,campaign,applicant,now)
        return {"qualified":True,"reason":"current_follow_and_reblog_verified" if current_follow else ("new_follow_and_reblog_verified" if target else "new_follow_verified")}

def bind_link(db,campaign,link,subject,expires,now):
    # Only a verified participant session may call this after explicit consent.
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        _,deadline=open_window(db,campaign,now)
        if not isinstance(subject,str) or not UUID.fullmatch(subject) or not now<expires<=min(now+600,deadline):
            raise ValueError("campaign_link_invalid")
        if not db.execute("SELECT 1 FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND subject=?",(campaign,subject)).fetchone():
            raise ValueError("campaign_tumblr_not_qualified")
        if not db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=? AND link_id=?",(campaign,link)).fetchone():
            raise ValueError("campaign_link_invalid")
        db.execute("INSERT INTO campaign_channel_links VALUES(?,?,?,?,NULL)",(link,campaign,subject,expires))

def current_member_application(db,campaign):
    return bool(db.execute("SELECT 1 FROM campaign_links c JOIN gate_entry_links g ON g.link_id=c.link_id WHERE c.campaign_id=? AND c.source_post_id='campaign-apply' AND g.public_url IS NOT NULL",(campaign,)).fetchone())

def record_telegram(db,campaign,link,seq,user,evidence,now):
    """Called only after actual GATE new-join proof; not a browser input."""
    if not isinstance(user,str) or not USER.fullmatch(user):
        raise ValueError("campaign_telegram_identity_invalid")
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        starts,deadline=open_window(db,campaign,now)
        # Explicit application links use live existing GATE membership proof.
        # Legacy new-join links and campaigns retain their original rule.
        approved_member=(isinstance(evidence,dict) and evidence.get("mode")=="member"
            and current_member_application(db,campaign)
            and db.execute("SELECT 1 FROM campaign_links WHERE campaign_id=? AND link_id=? AND (source_post_id IN ('campaign-apply','campaign-entry','campaign-member') OR source_post_id LIKE 'consent:%')",(campaign,link)).fetchone())
        if not approved_member and (not isinstance(evidence,dict) or evidence.get("mode")!="new_join"
                or type(evidence.get("joined_at")) is not int or not starts<=evidence["joined_at"]<deadline
                or not db.execute("SELECT 1 FROM gate_entry_inbox i JOIN campaign_links l ON l.link_id=i.link_id "
                                  "WHERE i.link_id=? AND l.campaign_id=? AND i.user_id=? AND i.opened_at<=?",
                                  (evidence.get("link_id"),campaign,user,evidence["joined_at"])).fetchone()):
            raise ValueError("campaign_gate_join_unverified")
        visit=db.execute("SELECT i.opened_at FROM gate_entry_inbox i JOIN campaign_links l ON l.link_id=i.link_id WHERE i.link_id=? AND i.event_seq=? AND i.user_id=? AND l.campaign_id=?",
                         (link,seq,user,campaign)).fetchone()
        if not visit or not starts<=visit[0]<deadline:
            raise ValueError("campaign_gate_visit_invalid")
        binding=db.execute("SELECT tumblr_subject,expires_at,used_by FROM campaign_channel_links WHERE campaign_id=? AND link_id=?",
                           (campaign,link)).fetchone()
        if binding:
            subject,expires,used=binding
            first=db.execute("SELECT user_id FROM gate_entry_inbox WHERE link_id=? ORDER BY event_seq LIMIT 1",(link,)).fetchone()
            if visit[0]>=expires or first!=(user,) or used not in (None,user):
                raise ValueError("campaign_identity_link_invalid")
            existing=db.execute("SELECT applicant_id FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND subject=?",
                                (campaign,subject)).fetchone()
            if not existing or existing[0] not in (user,"tumblr:"+subject):
                raise ValueError("campaign_identity_already_linked")
            other=db.execute("SELECT subject FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND applicant_id=?",
                             (campaign,user)).fetchone()
            if other and other[0]!=subject:
                raise ValueError("campaign_identity_already_linked")
            _entry(db,campaign,user,now)
            db.execute("UPDATE campaign_channel_evidence SET applicant_id=? WHERE campaign_id=? AND channel='tumblr' AND subject=?",
                       (user,campaign,subject))
            if existing[0]!=user:
                db.execute("DELETE FROM campaign_entries WHERE campaign_id=? AND applicant_id=? AND status='entered'",(campaign,existing[0]))
            db.execute("UPDATE campaign_channel_links SET used_by=? WHERE link_id=?",(user,link))
        db.execute("INSERT OR IGNORE INTO campaign_channel_evidence(campaign_id,channel,subject,applicant_id,observed_at,evidence_at) VALUES(?,'telegram',?,?,?,?)",
                   (campaign,user,user,now,visit[0] if approved_member else evidence["joined_at"]))
        _entry(db,campaign,user,now)

def cohort(db,campaign,applicant):
    found={r[0] for r in db.execute("SELECT channel FROM campaign_channel_evidence WHERE campaign_id=? AND applicant_id=?",(campaign,applicant))}
    if found=={"tumblr","telegram"}:return "both"
    if len(found)==1:return next(iter(found))
    raise ValueError("campaign_entry_channel_missing")

def applicant_for_tumblr(db,campaign,subject):
    row=db.execute("SELECT applicant_id FROM campaign_channel_evidence WHERE campaign_id=? AND channel='tumblr' AND subject=?",(campaign,subject)).fetchone()
    return row[0] if row else None

def award(db,campaign,applicant):
    row=db.execute("SELECT cohort,quantity,initial_winner FROM campaign_channel_awards WHERE campaign_id=? AND applicant_id=?",(campaign,applicant)).fetchone()
    return {"cohort":row[0],"quantity":row[1],"initial_winner":bool(row[2])} if row else None
