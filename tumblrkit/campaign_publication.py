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

def prepare_original(db, drafts, row, source, telegram):
    if row.get("channel_draw_mode") != "channel_bonus" or row.get("entry_mode") != "channels":
        raise ValueError("campaign_original_channel_mode_required")
    campaign = row["campaign_id"]
    original = drafts.preview(source)
    if original["locked"] or drafts.meta_of(source).get("destination") == "telegram":
        raise ValueError("campaign_original_draft_locked")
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
    if len(body)>2000 or redact(body)!=body:
        raise ValueError("campaign_original_body_invalid")
    buttons = [[{"text":"Tumblrから応募する","url":member}],
               [{"text":"新規参加キャンペーンを紹介する","url":gate}]]
    target = row.get("reblog_post_id")
    if target and target!="pending":
        buttons.insert(1,[{"text":"キャンペーン投稿を開く",
                           "url":"https://"+row["owner_blog"]+".tumblr.com/post/"+target}])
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
            for destination in ("tumblr","telegram"):
                ident=hashlib.sha256(("campaign-original-v1:"+campaign+":"+source+":"+destination).encode()).hexdigest()[:32]
                meta={"catalog":"campaign.02","campaign_id":campaign,"source_draft_id":source,
                      "destination":destination,"authoring":"owner_original","campaign_original":True}
                if destination=="tumblr":
                    meta.update({k:source_meta[k] for k in ("attachment_ids","media_job_ids","tags") if k in source_meta})
                else:
                    meta["buttons"]=buttons
                raw=json.dumps(meta,ensure_ascii=False,sort_keys=True,separators=(",",":"))
                prior=store.execute("SELECT text,meta FROM operation_drafts WHERE id=?",(ident,)).fetchone()
                if prior and prior!=(body,raw):
                    raise ValueError("campaign_original_revision_conflict")
                if not prior:
                    store.execute("INSERT INTO operation_drafts(id,text,updated,meta) VALUES(?,?,?,?)",
                                  (ident,body,int(time.time()),raw))
                results[destination]=ident
    return {"verified":True,"draft_id":results["tumblr"],"text":body,
            "telegram_draft_id":results["telegram"],"telegram_text":body,
            "telegram_buttons":buttons,"authoring":"owner_original",
            "published":False,"notified":False,"public_url":gate,
            "ready_for_release":True}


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
    if (meta.get("destination")!="tumblr" or not allocation or allocation["owner_blog"]!=owner_blog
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
