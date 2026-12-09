"""Prepare a campaign from the exact owner-selected saved text.
No AI authoring, automatic provider publication, or duplicate drafts.
"""
import hashlib
import json
import time
from contextlib import closing

from tumblrkit.assistant import redact
from tumblrkit.campaign_participant import public_url
from tumblrkit.gate_entry_runtime import GateEntry

LINK_MARKER = "※応募リンクは公開前に確定します。"

# Exact owner-approved Telegram notice, 2026-12-07.
APPROVED_NEWYEAR_TELEGRAM = """🎍 2027年 お年玉プレゼントキャンペーン 🎍

日頃の感謝を込めて、イエローミニアロマキットをプレゼント！

🎁 Telegram応募枠：抽選で3名様

🎁 Tumblr応募枠：抽選で3名様

──────────

🎊 さらにダブルチャンス！

Telegramだけでなく、Tumblrでも応募できます！

両方の応募条件を達成して当選した場合は、プレゼントをもう1個追加！

合計2個プレゼントします！

Tumblrをお持ちでない方も、新規登録から応募できます。

詳しい追加応募方法は、Telegram応募完了後にご案内します。

片方だけの応募でも有効です。

──────────

📅 応募締切：2026年12月31日 23:59（日本時間）

※18歳以上の方が対象です。

※重複当選はありません。

運営"""

def _dual_notice(row, source, *, source_text=None):
    """One channel-symmetric notice contract; no AI rewriting of the terms."""
    from datetime import datetime, timezone, timedelta
    counts=row["channel_counts"]
    qty=row.get("channel_quantities",{"tumblr":1,"telegram":1,"both":2})
    when=datetime.fromtimestamp(row["deadline"]-1,timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")
    other="Tumblr" if source=="Telegram" else "Telegram"
    key=source.lower()
    title=row.get("campaign_title",row["prize"]+"プレゼントキャンペーン")
    heading=source_text.splitlines()[0] if source_text else "🎁 "+title+" 🎁"
    if row.get("campaign_id")=="newyear-2027-aroma":
        heading=APPROVED_NEWYEAR_TELEGRAM.splitlines()[0]
    extra=qty["both"]-qty[key]
    if extra>0:
        bonus=f"両方の応募条件を達成して当選した場合は、プレゼントをもう{extra}個追加！"
    else:
        bonus="両方の応募条件を達成した方も、当選は1回のみです。"
    guide=("Tumblrをお持ちでない方も、新規登録から応募できます。" if source=="Telegram"
           else "Telegramをお持ちでない方も、新規登録から応募できます。未参加の方は承認質問を通過してから応募できます。")
    parts=[heading,
           f"日頃の感謝を込めて、{row['prize']}をプレゼント！",
           f"🎁 {source}応募枠：抽選で{counts[key]}名様",
           f"🎁 {other}応募枠：抽選で{counts[other.lower()]}名様",
           "──────────","🎊 さらにダブルチャンス！",
           f"{source}だけでなく、{other}でも応募できます！",bonus,
           f"合計{qty['both']}個プレゼントします！"]
    if qty["telegram"]!=1 or qty["tumblr"]!=1:
        parts.append(f"単独応募で当選した場合：Telegram {qty['telegram']}個、Tumblr {qty['tumblr']}個。")
    parts.extend([guide,f"詳しい追加応募方法は、{source}応募完了後にご案内します。",
                  "片方だけの応募でも有効です。","──────────",
                  f"📅 応募締切：{when}","※18歳以上の方が対象です。","※重複当選はありません。","運営"])
    return "\n\n".join(parts)


def telegram_campaign_copy(row, gate, share, *, intro="", source_text=None):
    body=_dual_notice(row,"Telegram",source_text=source_text)
    buttons=[]
    if gate:buttons.append([{"text":"🎁 Telegramから応募する","url":gate}])
    if share:buttons.append([{"text":"📢 キャンペーンを紹介する","url":share}])
    return body,buttons


def tumblr_campaign_copy(row,apply,*,intro="",source_text=None):
    from tumblrkit.campaign_channels import tumblr_condition
    body=_dual_notice(row,"Tumblr",source_text=source_text)
    conditions="応募条件："+tumblr_condition(row,"この告知投稿のリブログ")+"\nTumblr応募ページ："+apply
    return body.replace("\n\n運営","\n\n"+conditions+"\n\n運営")


def prepare_telegram_notice(db,row,telegram,*,intro="",source_text=None):
    campaign=row["campaign_id"]
    entry=GateEntry(db,telegram).prepare(campaign,"campaign-apply",local_only=False)
    gate=entry["public_url"]
    body,_=telegram_campaign_copy(row,gate,None,intro=intro,source_text=source_text)
    if not gate:return body,[],None
    from tumblrkit.gate_entry_runtime import campaign_topic
    reply=telegram.transport({"action":"campaign_share","destination":campaign_topic(db,campaign),"link_id":entry["link_id"],"text":body})
    import re
    share=reply.get("share_url") if isinstance(reply,dict) else None
    if not isinstance(reply,dict) or not reply.get("verified") or reply.get("public_url")!=gate or not isinstance(share,str) or not re.fullmatch(r"https://t\.me/GayBBS_bot\?start=cs_[A-Za-z0-9_-]{24}",share,re.I):
        raise ValueError("campaign_share_unverified")
    body,buttons=telegram_campaign_copy(row,gate,share,intro=intro,source_text=source_text)
    return body,buttons,gate

def prepare_original(db, drafts, row, source, telegram):
    if row.get("channel_draw_mode") != "channel_bonus" or row.get("entry_mode") != "channels":
        raise ValueError("campaign_original_channel_mode_required")
    campaign = row["campaign_id"]
    original = drafts.preview(source)
    if original["locked"] or drafts.meta_of(source).get("destination") == "telegram":
        raise ValueError("campaign_original_draft_locked")
    if not row.get("reblog_post_id"):
        raise ValueError("campaign_original_reblog_required")
    text = original["text"]
    if text.count(LINK_MARKER) != 1:
        raise ValueError("campaign_original_link_marker_required")
    # Prepare the actual owner-bound links first. Never output a public
    # draft containing an unissued link or substitute guessed destinations.
    entry = GateEntry(db, telegram)
    gate = entry.prepare(campaign, "campaign-entry", local_only=False)["public_url"]
    member = entry.prepare(campaign, "campaign-member", local_only=False)["public_url"]
    if not gate or not member:
        raise ValueError("campaign_gate_not_connected")
    apply = public_url(db, campaign)
    corrected_tumblr=tumblr_campaign_copy(row,apply,source_text=text)
    body=corrected_tumblr
    if len(body)>2000 or redact(body)!=body:
        raise ValueError("campaign_original_body_invalid")
    telegram_body,buttons,application = prepare_telegram_notice(db,row,telegram,source_text=text)
    if not application:raise ValueError("campaign_gate_not_connected")
    if len(telegram_body)>2000 or redact(telegram_body)!=telegram_body:
        raise ValueError("campaign_original_body_invalid")
    source_meta = drafts.meta_of(source)
    results = {}
    with closing(drafts._connect()) as store:
        with store:
            store.execute("BEGIN IMMEDIATE")
            current = store.execute("SELECT text,meta FROM operation_drafts WHERE id=?",(source,)).fetchone()
            if not current or current[0]!=text or drafts.publication_digest(*current)!=original["publish_digest"]:
                raise ValueError("DRAFT_EDIT_CONFLICT")
            if drafts._has_publish_receipt(store,source):
                raise ValueError("campaign_original_draft_locked")
            for destination in ("tumblr","telegram","tumblr_revision"):
                version={"tumblr":"v7","telegram":"v7","tumblr_revision":"v7"}[destination]
                def identity(v):return hashlib.sha256(("campaign-original-"+v+":"+campaign+":"+source+":"+destination).encode()).hexdigest()[:32]
                if destination=="tumblr":
                    historical=store.execute("SELECT text FROM operation_drafts WHERE id=?",(identity("v1"),)).fetchone()
                    if historical:
                        version="v1"
                        body=historical[0]
                elif destination=="telegram" and campaign=="newyear-2027-aroma" and telegram_body==APPROVED_NEWYEAR_TELEGRAM:
                    version="v6"
                ident=identity(version)
                prepared_body=body if destination=="tumblr" else corrected_tumblr if destination=="tumblr_revision" else telegram_body
                meta={"catalog":"campaign.02","campaign_id":campaign,"source_draft_id":source,
                      "destination":"tumblr" if destination=="tumblr_revision" else destination,"authoring":"owner_original","campaign_original":True}
                if destination=="tumblr_revision":meta["revision_only"]=True
                if destination=="tumblr" and version!="v1":meta["notice_format"]="dual_v1"
                if destination=="tumblr":
                    meta.update({k:source_meta[k] for k in ("attachment_ids","media_job_ids","tags") if k in source_meta})
                elif destination=="telegram":
                    meta["buttons"]=buttons
                raw=json.dumps(meta,ensure_ascii=False,sort_keys=True,separators=(",",":"))
                prior=store.execute("SELECT text,meta FROM operation_drafts WHERE id=?",(ident,)).fetchone()
                if prior and prior!=(prepared_body,raw):
                    raise ValueError("campaign_original_revision_conflict")
                if not prior:
                    store.execute("INSERT INTO operation_drafts(id,text,updated,meta) VALUES(?,?,?,?)",
                                  (ident,prepared_body,int(time.time()),raw))
                results[destination]=ident
    return {"verified":True,"draft_id":results["tumblr"],"text":body,
            "telegram_draft_id":results["telegram"],"telegram_text":telegram_body,
            "telegram_buttons":buttons,"authoring":"owner_original",
            "published":False,"notified":False,"public_url":gate,
            "ready_for_release":True,"application_url":application,"tumblr_revision_draft_id":results["tumblr_revision"],"tumblr_revision_text":corrected_tumblr}


def _original_meta(raw):
    try:
        value=json.loads(raw or "{}")
    except (TypeError,ValueError):
        return {}
    return value if isinstance(value,dict) and value.get("campaign_original") is True else {}

def validate_original_publication(db, draft_id, text, raw_meta, owner_blog):
    meta=_original_meta(raw_meta)
    if not meta:
        return
    from tumblrkit.campaign_channels import terms
    campaign=meta.get("campaign_id")
    allocation=terms(db,campaign)
    contest=db.execute("SELECT state,deadline FROM campaign_contests WHERE campaign_id=?",(campaign,)).fetchone()
    if (meta.get("revision_only") is True or meta.get("destination")!="tumblr" or not allocation or allocation["owner_blog"]!=owner_blog
        or not contest or contest[0]!="open" or contest[1]<=int(time.time())):
        raise ValueError("campaign_original_publication_not_ready")
    from tumblrkit.campaign_participant import ORIGIN
    public=db.execute("SELECT link_id FROM campaign_links WHERE campaign_id=? AND source_post_id='campaign-tumblr-entry'",(campaign,)).fetchone()
    links=db.execute("SELECT c.source_post_id,g.public_url FROM campaign_links c JOIN gate_entry_links g ON g.link_id=c.link_id WHERE c.campaign_id=? AND c.source_post_id IN ('campaign-entry','campaign-member')",(campaign,)).fetchall()
    found=dict(links)
    standard=meta.get("notice_format")=="dual_v1"
    if (not public or ORIGIN+"/participate?link="+public[0] not in text or len(found)!=2
        or not found.get("campaign-member") or not found.get("campaign-entry")
        or (not standard and found["campaign-entry"] not in text)
        or (standard and ("https://t.me/" in text or "詳しい追加応募方法は、Tumblr応募完了後にご案内します。" not in text))
        or LINK_MARKER in text):
        raise ValueError("campaign_original_publication_not_ready")
    # The existing publication reservation transaction must own the one original
    # post per campaign, including unknown/in-flight receipts. Never repost.
    for (other_meta,) in db.execute("SELECT d.meta FROM tumblr_publish_receipts r JOIN operation_drafts d ON d.id=r.draft_id WHERE r.draft_id<>?",(draft_id,)):
        other=_original_meta(other_meta)
        if other.get("campaign_id")==campaign and other.get("destination")=="tumblr" and other.get("revision_only") is not True:
            raise ValueError("campaign_original_post_conflict")
    receipt=db.execute("SELECT post_id FROM tumblr_publish_receipts WHERE draft_id=?",(draft_id,)).fetchone()
    target=allocation.get("reblog_post_id")
    if target!="pending" and (not receipt or receipt[0]!=target):
        raise ValueError("campaign_original_post_conflict")

def bind_original_post(db,draft_id,post_id,owner_blog):
    row=db.execute("SELECT meta FROM operation_drafts WHERE id=?",(draft_id,)).fetchone()
    meta=_original_meta(row[0]) if row else {}
    if not meta:
        return
    from tumblrkit.campaign_channels import terms, reblog_target
    campaign=meta["campaign_id"]
    allocation=terms(db,campaign)
    if (not allocation or allocation["owner_blog"]!=owner_blog or not post_id
        or reblog_target(post_id)!=post_id):
        raise ValueError("campaign_original_post_conflict")
    target=allocation.get("reblog_post_id")
    if target==post_id:
        return
    if target!="pending":
        raise ValueError("campaign_original_post_conflict")
    changed=db.execute("UPDATE campaign_reblog_terms SET target_post_id=? WHERE campaign_id=? AND target_post_id='pending'",(post_id,campaign)).rowcount
    if changed!=1:
        raise ValueError("campaign_original_post_conflict")


RESULT_LINK_LABEL="🎁 抽選結果を確認する"


def result_announcement_meta(campaign,url):
    return json.dumps({"campaign_result_announcement":{"campaign_id":campaign,"url":url}},ensure_ascii=False,sort_keys=True,separators=(",",":"))


def result_announcement_formatting(text,meta):
    """Only the fixed public result draft gains a native NPF hyperlink."""
    data=meta.get("campaign_result_announcement")
    if data is None:return []
    from tumblrkit.campaign_participant import ORIGIN
    import re
    url=data.get("url") if isinstance(data,dict) else None
    if not isinstance(url,str) or not re.fullmatch(re.escape(ORIGIN)+r"/participate\?link=[A-Za-z0-9_-]{24}",url) or text.count(RESULT_LINK_LABEL)!=1 or ("\n"+RESULT_LINK_LABEL+"\n"+url+"\n") not in text:
        raise ValueError("campaign_result_announcement_invalid")
    start=text.index(RESULT_LINK_LABEL)
    return [{"type":"link","start":start,"end":start+len(RESULT_LINK_LABEL),"url":url}]


def validate_result_publication(db,draft_id,text,raw_meta,owner_blog):
    meta=json.loads(raw_meta or "{}")
    if not isinstance(meta,dict) or "campaign_result_announcement" not in meta:return
    data=meta["campaign_result_announcement"]
    campaign=data.get("campaign_id") if isinstance(data,dict) else None
    from tumblrkit.campaign_channels import terms
    allocation=terms(db,campaign)
    preview=result_announcement_preview(db,campaign)
    if not allocation or allocation["owner_blog"]!=owner_blog or not preview or preview["text"]!=text or preview["meta"]!=raw_meta or draft_id!=hashlib.sha256(("campaign-result-announcement-v1:"+campaign).encode()).hexdigest()[:32]:
        raise ValueError("campaign_result_announcement_changed")
    result_announcement_formatting(text,meta)


def result_announcement_preview(db,campaign):
    """Public notice is a fixed drawn-campaign link, never individual outcomes."""
    from tumblrkit.campaign_channels import confirmed_flow
    from tumblrkit.campaign_participant import ORIGIN,_public_link
    from urllib.parse import urlencode
    if not confirmed_flow(db,campaign):return None
    row=db.execute("SELECT a.name,c.state FROM campaigns a JOIN campaign_contests c ON c.campaign_id=a.id WHERE a.id=?",(campaign,)).fetchone()
    if not row or row[1]!="drawn":return None
    receipt=db.execute("SELECT post_id FROM campaign_result_announcements WHERE campaign_id=?",(campaign,)).fetchone()
    if receipt:return None
    url=ORIGIN+"/participate?"+urlencode({"link":_public_link(db,campaign)})
    text=("🎁 "+row[0]+"｜抽選結果発表！\n\nたくさんのご応募ありがとうございました！\n抽選結果が確定しました。\n\n下のリンクから、ご自身の抽選結果をご確認ください。\n"+RESULT_LINK_LABEL+"\n"+url+"\n\n応募したTumblrアカウントで確認できます。\n運営")
    if len(text)>2000 or redact(text)!=text:raise ValueError("campaign_result_announcement_invalid")
    from tumblrkit.drafts import DraftStore
    meta=result_announcement_meta(campaign,url)
    return {"text":text,"digest":DraftStore.publication_digest(text,meta),"meta":meta}


def publish_result_announcement(db,drafts,adapter,campaign,expected_digest):
    """Explicit owner authorization, same draft receipt on every retry.
    No new announcement if already verified; an uncertain POST is not resent.
    """
    from tumblrkit.campaign_channels import terms,confirmed_flow
    prior=db.execute("SELECT post_id FROM campaign_result_announcements WHERE campaign_id=?",(campaign,)).fetchone()
    if prior:return {"verified":True,"post_id":prior[0],"already_published":True}
    preview=result_announcement_preview(db,campaign)
    if not preview or preview["digest"]!=expected_digest:
        raise ValueError("campaign_result_announcement_changed")
    allocation=terms(db,campaign)
    publisher=getattr(adapter,"publisher",None)
    if not publisher or getattr(adapter,"blog",None)!=allocation["owner_blog"] or drafts is None:
        raise ValueError("campaign_result_announcement_not_connected")
    ident=hashlib.sha256(("campaign-result-announcement-v1:"+campaign).encode()).hexdigest()[:32]
    with closing(drafts._connect()) as store:
        with store:
            store.execute("BEGIN IMMEDIATE")
            store.execute("INSERT OR IGNORE INTO operation_drafts(id,text,updated,meta) VALUES(?,?,?,?)",(ident,preview["text"],int(time.time()),preview["meta"]))
            if store.execute("SELECT text,meta FROM operation_drafts WHERE id=?",(ident,)).fetchone()!=(preview["text"],preview["meta"]):
                raise ValueError("campaign_result_announcement_changed")
    outcome=publisher.perform("tumblr.publish_draft",ident,{"expected_digest":expected_digest})
    post=outcome.get("provider_post_id")
    from tumblrkit.campaign_channels import reblog_target
    if outcome.get("verified") is not True or not isinstance(post,str) or reblog_target(post)!=post or post==allocation.get("reblog_post_id"):
        raise ValueError("campaign_result_announcement_unverified")
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        # Persist only a successful provider readback, not a draft or queue.
        db.execute("INSERT OR IGNORE INTO campaign_result_announcements VALUES(?,?,?,?)",(campaign,ident,post,int(time.time())))
        if db.execute("SELECT draft_id,post_id FROM campaign_result_announcements WHERE campaign_id=?",(campaign,)).fetchone()!=(ident,post):
            raise ValueError("campaign_result_announcement_conflict")
    return {"verified":True,"post_id":post,"already_published":False}


def register_related_notice(db,campaign,draft_id,kind,owner_blog,now=None):
    """Explicit owner operation: only a verified publication receipt that
    contains this campaign's exact public application URL can extend admission.
    Never infer a relationship from title, tags, or participant-submitted URLs.
    """
    from tumblrkit.campaign_channels import terms,open_window,eligible_reblog_targets,POST_ID
    from tumblrkit.campaign_participant import ORIGIN
    from tumblrkit.drafts import DraftStore
    from urllib.parse import urlencode
    if not isinstance(draft_id,str) or not draft_id or len(draft_id)>100 or kind not in ("apology","application_update","campaign_notice"):
        raise ValueError("campaign_related_notice_invalid")
    now=int(time.time()) if now is None else int(now)
    with db:
        if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
        open_window(db,campaign,now)
        allocation=terms(db,campaign)
        if allocation["owner_blog"]!=owner_blog or not eligible_reblog_targets(allocation):
            raise ValueError("campaign_related_notice_invalid")
        link=db.execute("SELECT link_id FROM campaign_links WHERE campaign_id=? AND source_post_id='campaign-tumblr-entry'",(campaign,)).fetchone()
        if not link:raise ValueError("campaign_related_notice_invalid")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tumblr_publish_receipts'").fetchone():
            raise ValueError("campaign_related_notice_unverified")
        receipt=db.execute("SELECT d.text,d.meta,r.digest,r.post_id FROM operation_drafts d JOIN tumblr_publish_receipts r ON r.draft_id=d.id WHERE d.id=? AND r.state='verified'",(draft_id,)).fetchone()
        if not receipt:raise ValueError("campaign_related_notice_unverified")
        body,raw,digest,post=receipt
        try:meta=json.loads(raw or "{}")
        except (TypeError,ValueError):raise ValueError("campaign_related_notice_invalid")
        if (not isinstance(meta,dict) or meta.get("campaign_id",campaign)!=campaign
                or meta.get("destination","tumblr")!="tumblr" or meta.get("campaign_original")
                or meta.get("campaign_result_announcement") or meta.get("revision_only")
                or not isinstance(post,str) or not POST_ID.fullmatch(post)
                or DraftStore.publication_digest(body,raw)!=digest):
            raise ValueError("campaign_related_notice_invalid")
        apply=ORIGIN+"/participate?"+urlencode({"link":link[0]})
        # Match the whole URL token, not an attacker-controlled prefix.
        import re
        if apply not in re.findall(r'https://[^\s<>"\']+',body):
            raise ValueError("campaign_related_notice_link_mismatch")
        if db.execute("SELECT 1 FROM campaign_reblog_terms WHERE target_post_id=?",(post,)).fetchone():
            raise ValueError("campaign_related_notice_original_conflict")
        prior=db.execute("SELECT campaign_id,draft_id,kind FROM campaign_reblog_related_posts WHERE post_id=? OR draft_id=?",(post,draft_id)).fetchall()
        if prior and prior!=[(campaign,draft_id,kind)]:
            raise ValueError("campaign_related_notice_conflict")
        db.execute("INSERT OR IGNORE INTO campaign_reblog_related_posts VALUES(?,?,?,?,?)",(campaign,post,draft_id,kind,now))
        return {"verified":True,"campaign_id":campaign,"post_id":post,"kind":kind,
                "related_reblog_post_ids":terms(db,campaign)["related_reblog_post_ids"]}
