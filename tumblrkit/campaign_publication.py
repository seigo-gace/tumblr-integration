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

def telegram_campaign_copy(row, gate, share, *, intro="", source_text=None):
    """Public Telegram notice; cross-account bonus details are private after entry."""
    from datetime import datetime, timezone, timedelta
    title=row.get("campaign_title",row["prize"]+"プレゼントキャンペーン")
    counts=row["channel_counts"]
    when=datetime.fromtimestamp(row["deadline"]-1,timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")
    age="\n\n※18歳以上の方が対象です。" if source_text and "※18歳以上の方が対象です。" in source_text else ""
    heading=source_text.splitlines()[0] if source_text else f"🎁 {title}"
    body=(heading+"\n\n"+(intro.strip()+"\n\n" if intro.strip() else "")+
          f"{row['prize']}を抽選で{counts['telegram']}名様にプレゼント！\n\n"
          "下のボタンからご応募ください。\n\n"
          f"📅 応募締切：{when}"+age+"\n\n運営")
    if row.get("campaign_id")=="newyear-2027-aroma":
        body=APPROVED_NEWYEAR_TELEGRAM
    buttons=[]
    if gate:buttons.append([{"text":"🎁 Telegramから応募する","url":gate}])
    if share:buttons.append([{"text":"📢 キャンペーンを紹介する","url":share}])
    return body,buttons

def tumblr_campaign_copy(row,apply,*,intro="",source_text=None):
    from datetime import datetime,timezone,timedelta
    from tumblrkit.campaign_channels import tumblr_condition
    counts=row["channel_counts"]
    title=row.get("campaign_title",row["prize"]+"プレゼントキャンペーン")
    heading=source_text.splitlines()[0] if source_text else "🎁 "+title
    age="\n\n※18歳以上の方が対象です。" if source_text and "※18歳以上の方が対象です。" in source_text else ""
    when=datetime.fromtimestamp(row["deadline"]-1,timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")
    return (heading+"\n\n"+(intro.strip()+"\n\n" if intro.strip() else "")+
            f"{row['prize']}を抽選で{counts['tumblr']}名様にプレゼント！\n\n"
            f"応募条件：{tumblr_condition(row,'この告知投稿のリブログ')}\n"
            "Tumblr応募ページ："+apply+"\n\n"
            f"📅 応募締切：{when}"+age+"\n\n運営")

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
    body = text.replace(LINK_MARKER, "Tumblr応募・本人認証："+apply+"\nTelegram新規参加："+gate)
    corrected_tumblr=tumblr_campaign_copy(row,apply,source_text=text)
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
                version={"tumblr":"v1","telegram":"v6","tumblr_revision":"v4"}[destination]
                ident=hashlib.sha256(("campaign-original-"+version+":"+campaign+":"+source+":"+destination).encode()).hexdigest()[:32]
                prepared_body=body if destination=="tumblr" else corrected_tumblr if destination=="tumblr_revision" else telegram_body
                meta={"catalog":"campaign.02","campaign_id":campaign,"source_draft_id":source,
                      "destination":"tumblr" if destination=="tumblr_revision" else destination,"authoring":"owner_original","campaign_original":True}
                if destination=="tumblr_revision":meta["revision_only"]=True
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
    if (not public or ORIGIN+"/participate?link="+public[0] not in text or len(found)!=2
        or not found.get("campaign-member") or not found.get("campaign-entry") or found["campaign-entry"] not in text
        or LINK_MARKER in text):
        raise ValueError("campaign_original_publication_not_ready")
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
