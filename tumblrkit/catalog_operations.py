"""Owner operations for the original catalog actions that had no route.

Each operation reuses the existing draft, engagement, campaign, referral,
attachment, or event ledger. Nothing here publishes to Tumblr except the
explicit engagement undo, and nothing selects a paid model.
"""
import sqlite3
from datetime import datetime, timezone

from tumblrkit.attachments import AttachmentError, IMAGE_TYPES
from tumblrkit.core import create_campaign
from tumblrkit.integration import CoreLinkStore


def _draft_id(value):
    if (not isinstance(value, str) or len(value) != 32
            or any(char not in "0123456789abcdef" for char in value)):
        raise ValueError("INVALID_DRAFT")
    return value


def _ids(value, limit=5):
    if not isinstance(value, list) or len(value) > limit or len(set(value)) != len(value):
        raise ValueError("publisher_attachment_invalid")
    return value


def perform(action, payload, *, drafts, discovery=None, engagement=None,
            campaign_db=None, attachments=None, media=None, telegram=None,
            analytics=None, author=None):
    if not isinstance(action, str) or not isinstance(payload, dict):
        raise ValueError("catalog_operation_invalid")
    keys = set(payload)
    if action.startswith("referral."):
        from tumblrkit.referral_runtime import require_campaign_referral
        require_campaign_referral(campaign_db,payload.get("campaign_id"))
    if action == "publisher.01" and keys == {"text"}:
        saved = drafts.save(payload["text"])
        drafts.set_meta(saved["id"], saved["text"], {"catalog": "publisher.01"})
        return {"verified": True, "draft_id": saved["id"], "text": saved["text"],
                "published": False}
    if action == "publisher.02" and keys == {"draft_id", "text", "expected_text"}:
        updated = drafts.update(payload["draft_id"], payload["text"], payload["expected_text"])
        return {"verified": True, "draft_id": updated["id"], "text": updated["text"],
                "published": False}
    if action == "publisher.03" and keys == {"draft_id"}:
        reused = drafts.reuse(_draft_id(payload["draft_id"]))
        return {"verified": True, **reused, "draft_id": reused["id"]}
    if action == "publisher.04" and keys == {"draft_id", "attachment_ids", "media_job_ids"}:
        return _attach(drafts, attachments, media, payload)
    if action == "publisher.05" and keys in ({"draft_id"}, {"draft_id", "apply"}):
        return _tags(drafts, discovery, payload)
    if action == "engagement.02" and keys == {"candidate_id", "comment"}:
        if engagement is None:
            raise ValueError("engagement_not_connected")
        return engagement.save_reblog_draft(payload["candidate_id"], payload["comment"], drafts)
    if action == "engagement.07" and keys == {"engagement_action", "target"}:
        if engagement is None:
            raise ValueError("engagement_not_connected")
        return engagement.undo(payload["engagement_action"], payload["target"])
    if action == "campaign.02" and keys in ({"campaign_id"}, {"campaign_id","source_draft_id"}):
        return _campaign_copy(campaign_db, drafts, payload["campaign_id"], author=author, telegram=telegram,
                              source_draft_id=payload.get("source_draft_id"))
    if action == "campaign.08" and keys == {"campaign_id", "event_id"}:
        return _notify(campaign_db, telegram, payload["campaign_id"], payload["event_id"])
    if action == "referral.02" and keys == {"campaign_id", "referrer_id"}:
        return _share_text(campaign_db, drafts, payload["campaign_id"], payload["referrer_id"], author=author, telegram=telegram)
    if action == "referral.03" and keys == {"campaign_id", "source_post_id"}:
        return _share_link(campaign_db, payload["campaign_id"], payload["source_post_id"], telegram=telegram)
    if action == "referral.03" and keys == {"campaign_id", "source_post_id", "destination", "confirmed"}:
        return _share_send(campaign_db, telegram, payload)
    if action == "referral.04" and keys in ({"campaign_id","name"},{"campaign_id","name","gate_topic_id"}):
        result=_configure_referral(campaign_db,payload["campaign_id"],payload["name"])
        if payload.get("gate_topic_id"):
            from tumblrkit.gate_entry_runtime import bind_referral_topic
            bind_referral_topic(campaign_db,telegram,payload["campaign_id"],payload["gate_topic_id"])
            result["gate_topic_id"]=payload["gate_topic_id"]
        return result
    if action == "analytics.09" and keys == set():
        return _inflow(analytics, "telegram")
    if action == "analytics.10" and keys == set():
        return _inflow(analytics, "unclassified")
    raise ValueError("catalog_operation_invalid")


def _attach(drafts, attachments, media, payload):
    ident = _draft_id(payload["draft_id"])
    attachment_ids = _ids(payload["attachment_ids"])
    job_ids = _ids(payload["media_job_ids"])
    if not attachment_ids and not job_ids:
        raise ValueError("publisher_attachment_invalid")
    if len(attachment_ids) + len(job_ids) > 5:
        raise ValueError("publisher_attachment_invalid")
    current = drafts.get(ident)
    described = []
    if attachment_ids:
        if attachments is None:
            raise ValueError("publisher_attachment_store_missing")
        try:
            described = attachments.describe(attachment_ids)
        except AttachmentError as exc:
            raise ValueError("publisher_attachment_invalid") from exc
        if any(item["media_type"] not in IMAGE_TYPES | {"audio/mpeg","video/mp4"} for item in described):
            raise ValueError("publisher_attachment_invalid")
    jobs = []
    if job_ids:
        if media is None:
            raise ValueError("publisher_media_store_missing")
        by_id = {}
        offset = 0
        while offset <= 10000:
            listed = media.list(offset=offset, limit=100)
            for item in listed["jobs"]:
                if item["id"] in job_ids:
                    by_id[item["id"]] = item
            if len(by_id) == len(job_ids) or not listed["has_next"]:
                break
            offset += 100
        for job_id in job_ids:
            job = by_id.get(job_id)
            if not job or job["state"] != "completed":
                raise ValueError("publisher_attachment_invalid")
            jobs.append({"id": job["id"], "candidate_id": job["candidate_id"],
                         "output_name": job["output_name"]})
    meta = drafts.meta_of(ident)
    meta.update({"catalog": "publisher.04",
                 "attachment_ids": [item["id"] for item in described],
                 "media_job_ids": [item["id"] for item in jobs]})
    drafts.set_meta(ident, current["text"], meta)
    return {"verified": True, "draft_id": ident, "attachments": described,
            "media_jobs": jobs, "tumblr_upload": False, "published": False}


def _tags(drafts, discovery, payload):
    if discovery is None:
        raise ValueError("publisher_tags_not_connected")
    ident = _draft_id(payload["draft_id"])
    current = drafts.get(ident)
    suggestions = discovery.suggest_tags(current["text"])
    applied = payload.get("apply")
    if applied is None:
        return {"verified": True, "draft_id": ident, "suggestions": suggestions,
                "applied": [], "published": False}
    if (not isinstance(applied, list) or len(applied) > 8 or len(set(applied)) != len(applied)
            or any(tag not in suggestions for tag in applied)):
        raise ValueError("publisher_tags_invalid")
    meta = drafts.meta_of(ident)
    meta.update({"catalog": "publisher.05", "tags": applied})
    drafts.set_meta(ident, current["text"], meta)
    return {"verified": True, "draft_id": ident, "suggestions": suggestions,
            "applied": applied, "published": False}


def _author_intro(author, kind, context):
    """Use the existing assistant authoring dependency, not a new AI provider."""
    if author is None:
        return "", "template"
    result = author(kind, context)
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise ValueError("ai_copy_unverified")
    text = result["text"].strip()
    if not text or len(text) > 600 or not isinstance(result.get("provider"), str):
        raise ValueError("ai_copy_unverified")
    return text + "\n\n", "ai"


def _campaign_copy(db, drafts, campaign_id, *, author=None, telegram=None, source_draft_id=None):
    from tumblrkit.campaign_runtime import CampaignContest
    owner = CampaignContest(db)
    match = [row for row in owner.list_campaigns() if row["campaign_id"] == campaign_id]
    if len(match) != 1:
        raise ValueError("campaign_not_found")
    row = match[0]
    if source_draft_id is not None:
        from tumblrkit.campaign_publication import prepare_original
        return prepare_original(db,drafts,row,source_draft_id,telegram)
    when = datetime.fromtimestamp(row["deadline"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    intro, authoring = _author_intro(author, "campaign", {"prize":row["prize"]})
    if row.get("channel_draw_mode")=="channel_bonus":
        return _channel_campaign_copy(db,drafts,row,intro,authoring,telegram)
    text = (intro + f"{row['prize']}\n応募締切: {when}\n当選人数: {row['winner_count']}\n"
            f"受取期限: {row['claim_seconds']}秒\n"
            "この文面は保存済みの企画条件から作成した下書きです。"
            "公開と当選通知は別の操作です。")
    if row.get("result_mode")=="self_check":
        text+="\n抽選結果は本人が確認。抽選後"+str(row["claim_seconds"])+"秒以内に受取手続きを完了しない場合は失効し、繰り上げはありません。"
    if row["entry_mode"]=="channels":
        from tumblrkit.campaign_participant import public_url
        counts=row["channel_counts"]
        from tumblrkit.campaign_channels import tumblr_condition
        text+="\n応募条件：Tumblr "+tumblr_condition(row,"この告知投稿のリブログ")+"、Telegram新規参加、または両方。"
        quantities=row["channel_quantities"]
        labels={"tumblr":"Tumblrのみ","telegram":"Telegramのみ","both":"両方"}
        if row.get("channel_draw_mode")=="channel_bonus":
            text+="\n"+f"Tumblr応募枠：{counts['tumblr']}名／Telegram応募枠：{counts['telegram']}名"
            text+=f"\n単独応募で当選：Tumblr {quantities['tumblr']}点／Telegram {quantities['telegram']}点。両方応募で当選：{quantities['both']}点。重複当選なし。"
        else:
            text+="\n"+"／".join(f"{labels[k]}：{counts[k]}名（{quantities[k]}点）" for k in labels if counts[k]>0)
        text+="\nTumblr応募・両方の本人確認・結果確認："+public_url(db,campaign_id)
    elif row["entry_mode"]=="new_join":
        text+="\n応募条件：この応募リンクから新規にGATE参加を完了すること（既存会員は対象外）。"
    from tumblrkit.gate_entry_runtime import GateEntry
    public=GateEntry(db,telegram).prepare(campaign_id,"campaign-entry",local_only=False)
    if public["public_url"]:
        text+=("\nTelegram応募はこちら：" if row["entry_mode"]=="channels" else "\n応募はこちら：")+public["public_url"]
    else:
        text+="\n応募URLはGATE未接続のため未発行です。"
    saved = drafts.save(text)
    drafts.set_meta(saved["id"], saved["text"],
                    {"catalog": "campaign.02", "campaign_id": campaign_id, "authoring":authoring})
    return {"verified": True, "draft_id": saved["id"], "text": saved["text"],
            "authoring":authoring,"published": False, "notified": False,
            "public_url":public["public_url"]}


def _channel_campaign_copy(db,drafts,row,intro,authoring,telegram):
    """Two distinct audience-specific drafts, never a publication."""
    from datetime import timedelta
    from tumblrkit.campaign_participant import public_url
    from tumblrkit.gate_entry_runtime import GateEntry
    campaign=row["campaign_id"]
    title=row.get("campaign_title",row["prize"]+"プレゼントキャンペーン")
    qty=row["channel_quantities"];counts=row["channel_counts"]
    when=datetime.fromtimestamp(row["deadline"]-1,timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M（日本時間）")
    apply=public_url(db,campaign)
    gate=GateEntry(db,telegram).prepare(campaign,"campaign-entry",local_only=False)["public_url"]
    member=GateEntry(db,telegram).prepare(campaign,"campaign-member",local_only=False)["public_url"]
    from tumblrkit.campaign_channels import current_follow_allowed, tumblr_condition
    condition=tumblr_condition(row,"この告知投稿のリブログ")
    existing=("既存フォロワーの方は期間内のリブログでTumblr枠に応募できます。Telegramへの新規参加でダブルチャンス！"
              if current_follow_allowed(row) else "既存フォロワーの方もTelegramへの新規参加で応募できます。")
    bonus=f"両方の応募条件を達成して当選すると、賞品は合計{qty['both']}点！ 重複当選はありません。"
    tumblr=(f"🎁 {title}\n\n{intro}\n賞品：{row['prize']}\n"
            f"Tumblr枠：抽選で{counts['tumblr']}名（単独応募当選：{qty['tumblr']}点）\n"
            f"応募条件：{condition}。本人認証・応募へ。\n{apply}\n"
            f"──────────\n🎁 ダブルチャンス！\nTelegram新規参加枠も{counts['telegram']}名（単独応募当選：{qty['telegram']}点）。\n{bonus}\n"
            +existing+"アカウントをお持ちでない方は登録からご案内します。片方だけでも応募できます。\n"
            +("Telegramから応募："+gate if gate else "Telegram応募リンク：未発行")+
            f"\n締切：{when}\n運営")
    target=row.get("reblog_post_id")
    post_url=("https://"+row["owner_blog"]+".tumblr.com/post/"+target) if target and target!="pending" else None
    tg_condition=tumblr_condition(row,"対象キャンペーン投稿のリブログ")
    tg=(f"🎁 {title}\n\nTumblrでもプレゼントキャンペーンを開催中！\n賞品：{row['prize']}\n"
        f"Tumblr枠：抽選で{counts['tumblr']}名（単独応募当選：{qty['tumblr']}点）。\n"
        f"応募条件：Tumblrの{tg_condition}。本人認証・応募へ。\n"
        "アカウントをお持ちでない方も無料登録から応募できます。\n"
        f"──────────\nキャンペーン対象のTelegram新規参加者はダブルチャンス！\n{bonus}\n"
        "既存グループ会員の方も、Tumblrの応募条件を満たせばTumblr枠へ応募できます。片方だけでも応募できます。\n"
        f"締切：{when}\n運営")
    if row.get("result_mode")=="self_check":
        rule="\n抽選結果は本人が確認。抽選後"+str(row["claim_seconds"])+"秒以内に受取手続きを完了しない場合は失効し、繰り上げはありません。"
        tumblr=tumblr.removesuffix("\n運営")+rule+"\n運営"
        tg=tg.removesuffix("\n運営")+rule+"\n運営"
    buttons=[[{"text":"Tumblrから応募する","url":member}]] if member else []
    if not member:tg+="\n応募リンク：GATE未接続のため未発行"
    if post_url:buttons.append([{"text":"キャンペーン投稿を開く","url":post_url}])
    if gate:buttons.append([{"text":"新規参加キャンペーンを紹介する","url":gate}])
    # Save two separate drafts. The Telegram draft cannot be published to Tumblr.
    saved=drafts.save(tumblr)
    drafts.set_meta(saved["id"],saved["text"],{"catalog":"campaign.02","campaign_id":campaign,"authoring":authoring,"destination":"tumblr"})
    other=drafts.save(tg)
    drafts.set_meta(other["id"],other["text"],{"catalog":"campaign.02","campaign_id":campaign,"destination":"telegram","buttons":buttons})
    return {"verified":True,"draft_id":saved["id"],"text":saved["text"],"telegram_draft_id":other["id"],
            "telegram_text":other["text"],"telegram_buttons":buttons,"authoring":authoring,
            "published":False,"notified":False,"public_url":gate,
            "ready_for_release":bool(gate and member and (not target or post_url))}

def _notify(db, telegram, campaign_id, event_id):
    from tumblrkit.gate_entry_runtime import deliver_notice
    return deliver_notice(db,telegram,campaign_id,event_id)


def _share_text(db, drafts, campaign_id, referrer_id, *, author=None, telegram=None):
    from tumblrkit.referral_runtime import ReferralManager
    # Do not send referral identifiers or codes to the AI. If generation fails,
    # do not create a code or draft as a side effect.
    intro, authoring = _author_intro(author, "referral", {})
    issued = ReferralManager(db).issue(campaign_id, referrer_id)
    text = (intro + f"紹介コード: {issued['referral_code']}\n"
            f"キャンペーン: {issued['campaign_id']}\n"
            "このコードは紹介台帳に保存済みです。")
    from tumblrkit.gate_entry_runtime import GateEntry
    public=GateEntry(db,telegram).prepare(campaign_id,"referral:"+issued["referral_code"],
                                        referral_code=issued["referral_code"],local_only=False)
    text+=("\n紹介はこちら："+public["public_url"] if public["public_url"] else "\n公開URLは未発行です。")
    saved = drafts.save(text)
    drafts.set_meta(saved["id"], saved["text"],
                    {"catalog": "referral.02", "campaign_id": campaign_id,
                     "referrer_id": referrer_id, "authoring":authoring})
    return {"verified": True, "draft_id": saved["id"], "text": saved["text"],
            "authoring":authoring,"referral_code": issued["referral_code"], "public_url": public["public_url"],
            "published": False}


def _share_link(db, campaign_id, source_post_id, *, telegram=None):
    from tumblrkit.gate_entry_runtime import GateEntry
    prepared=GateEntry(db,telegram).prepare(campaign_id,source_post_id)
    url=prepared["public_url"]
    return {"verified":True,"link_id":prepared["link_id"],
            "text":("紹介・参加リンク："+url if url else "紹介リンク参照: "+prepared["link_id"]+"。公開URLは未発行です。"),
            "shared":False,"public_url":url}


def _share_send(db, telegram, payload):
    if payload.get("confirmed") is not True:
        raise ValueError("referral_share_confirmation_required")
    if telegram is None or not hasattr(telegram,"perform"):
        raise ValueError("referral_share_not_connected")
    prepared=_share_link(db,payload["campaign_id"],payload["source_post_id"],telegram=telegram)
    if not prepared["public_url"]:
        raise ValueError("referral_share_not_connected")
    destination=payload["destination"]
    result=telegram.perform("telegram.publish_announcement",destination,
        {"text":prepared["text"],"operation_key":prepared["link_id"]})
    verified=isinstance(result,dict) and result.get("verified") is True
    return {**prepared,"verified":verified,"shared":verified,
            "reference":result.get("reference") if isinstance(result,dict) else None}


def _configure_referral(db, campaign_id, name):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 150:
        raise ValueError("referral_campaign_invalid")
    from tumblrkit.referral_runtime import require_campaign_referral
    row=require_campaign_referral(db,campaign_id)
    # Compatibility ID: resolve existing contest, never create/rename a separate program.
    return {"verified":True,**row,"state":"already_configured"}


def _inflow(analytics, kind):
    if analytics is None:
        raise ValueError("analytics_not_connected")
    return analytics.inflow(kind)
