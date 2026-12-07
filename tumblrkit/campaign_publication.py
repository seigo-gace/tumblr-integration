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
