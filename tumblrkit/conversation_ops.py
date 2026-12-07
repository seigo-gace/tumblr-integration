"""Run a catalog operation through the stores and adapters that already exist.

Bridge preview and confirmation stay in the assistant. This module performs
the local operations and the discovery scan that has no separate Bridge id.
"""
import hashlib
import re
import sqlite3

from tumblrkit.conversation import FIELDS, operation_timestamp
from tumblrkit.official_operations import OPERATIONS as OFFICIAL_OPERATIONS, perform as perform_official
from tumblrkit.official_controls import CONTROLS, perform as perform_control

_BLANK = frozenset({"なし", "なし。", "ない", "-"})
_INTS = frozenset({"deadline", "winners", "claim_seconds", "publish_at", "media_index", "threshold"})
_LISTS = frozenset({"attachment_ids", "media_job_ids", "apply"})
_OPTIONAL = frozenset({"source_draft_id", "apply", "destination", "gate_topic_id", "entry_mode", "channel_counts", "channel_quantities", "reblog_post_id", "channel_draw_mode", "campaign_title", "result_mode"})


def _need(services, name):
    value = services.get(name)
    if value is None:
        raise ValueError("operation_not_connected")
    return value


def _blank(value):
    return isinstance(value, str) and value.strip() in _BLANK


def _integer(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("operation_number_invalid")
    if isinstance(value, int):
        return value
    if not re.fullmatch(r"[0-9]{1,12}", value.strip()):
        raise ValueError("operation_number_invalid")
    return int(value.strip())


def _strings(value):
    if isinstance(value, list):
        return value
    if _blank(value):
        return []
    parts = [part.strip() for part in value.replace("、", ",").split(",")]
    return [part for part in parts if part and part not in _BLANK]


def normalize(action, payload):
    if not isinstance(payload, dict):
        raise ValueError("catalog_operation_invalid")
    clean = {}
    for key in FIELDS[action]:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, str):
            value = value.strip()
        if key in _OPTIONAL and _blank(value):
            continue
        if key in ("deadline", "publish_at"):
            value = operation_timestamp(value)
        elif key in _INTS:
            value = _integer(value)
        elif key in _LISTS:
            value = _strings(value)
        elif key == "entry_mode":
            value={"新規参加":"new_join","既存会員も対象":"member","Tumblr・Telegramの条件別":"channels"}.get(value,value)
            if value not in ("member","new_join","channels"):
                raise ValueError("campaign_entry_mode_invalid")
        elif key in ("channel_counts","channel_quantities"):
            from tumblrkit.campaign_channels import counts,quantities,COHORTS
            if isinstance(value,str):
                parts=value.replace("、",",").split(",")
                if len(parts)!=3:raise ValueError("campaign_channel_counts_invalid")
                value=dict(zip(COHORTS,(_integer(x) for x in parts)))
            (counts if key=="channel_counts" else quantities)(value)
        elif key == "result_mode":
            value={"本人確認":"self_check","従来通知":"notify"}.get(value,value)
            if value not in ("notify","self_check"):raise ValueError("campaign_result_mode_invalid")
        elif key == "channel_draw_mode":
            value={"独立3区分":"exclusive","2枠＋両方応募特典":"channel_bonus"}.get(value,value)
            if value not in ("exclusive","channel_bonus"):raise ValueError("campaign_draw_mode_invalid")
        elif key == "reblog_post_id":
            from tumblrkit.campaign_channels import reblog_target
            value=reblog_target(value)
        elif key == "engagement_action":
            value={"like":"engagement.like","reblog":"engagement.reblog","follow":"engagement.follow",
                   "スキ":"engagement.like","好き":"engagement.like","すき":"engagement.like","いいね":"engagement.like","リブログ":"engagement.reblog","フォロー":"engagement.follow"}.get(value,value)
            if value not in ("engagement.like","engagement.reblog","engagement.follow"):
                raise ValueError("engagement_target_invalid")
        elif key == "rights":
            if value != "承諾":
                raise ValueError("media_rights_required")
        elif (action=="discovery.06" and key=="target" and isinstance(value,str)
              and value.startswith(("#","tag:"))):
            if len(value)>16000:
                raise ValueError("operation_input_invalid")
        elif not isinstance(value, str) or not value or len(value) > 2000:
            raise ValueError("operation_input_invalid")
        clean[key] = value
    if clean.get("entry_mode")=="channels":
        if "channel_counts" not in clean:
            raise ValueError("campaign_channel_counts_required")
        total=sum(clean["channel_counts"].values())
        if "winners" in clean and clean["winners"]!=total:
            raise ValueError("campaign_channel_counts_invalid")
        clean["winners"]=total
    missing = [key for key in FIELDS[action] if key not in clean and key not in _OPTIONAL]
    if missing:
        raise ValueError("operation_input_invalid")
    return clean


def _done(summary, **extra):
    body = {"verified": True, "summary": summary[:500]}
    body.update(extra)
    return body


def _count(value):
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        for key in ("items", "jobs", "rows", "total"):
            if isinstance(value.get(key), list):
                return len(value[key])
            if key == "total" and isinstance(value.get(key), int):
                return value[key]
    return 0


def _catalog(services, action, payload):
    from tumblrkit.catalog_operations import perform
    prepared = dict(payload)
    if action == "publisher.05" and not prepared.get("apply"):
        prepared.pop("apply", None)
    if action == "referral.03" and prepared.get("destination"):
        prepared["confirmed"] = True
    result = perform(
        action, prepared,
        drafts=_need(services, "drafts"),
        discovery=services.get("discovery"),
        engagement=services.get("engagement"),
        campaign_db=services.get("campaign_db"),
        attachments=services.get("attachments"),
        media=services.get("media"),
        telegram=services.get("telegram"),
        analytics=services.get("analytics"), author=services.get("author"))
    if not isinstance(result, dict):
        raise ValueError("catalog_operation_invalid")
    result = dict(result)
    result["summary"] = _catalog_summary(action, result)
    if action in ("publisher.01","publisher.02","publisher.03","publisher.04","publisher.05","engagement.02","campaign.02","referral.02") and result.get("verified") is True:
        drafts=_need(services,"drafts")
        cards=[]
        for key,label in (("draft_id","Tumblr用告知" if action=="campaign.02" else "保存済み下書き"),("telegram_draft_id","Telegram用告知")):
            if isinstance(result.get(key),str):
                preview=drafts.preview(result[key])
                card={"label":label,"data":preview}
                if key=="telegram_draft_id":card["buttons"]=result.get("telegram_buttons",[])
                cards.append(card)
        if cards:
            result["view"]={"kind":"draft_cards","status":"connected","cards":cards}
    if action in ("analytics.09", "analytics.10") and result.get("verified") is True:
        if result.get("basis") == "campaign_ledger_not_connected":
            raise ValueError("analytics_ledger_not_connected")
        result["view"] = _records_view("記録済み流入", ["name", "label", "value"], [
            {"name": row["source"], "label": row["kind"], "value": row["count"]}
            for row in result.get("items", [])])
        result["summary"] += "。未計測: " + "、".join(result.get("not_measured", []))
    return result


def _catalog_summary(action, result):
    if result.get("published") is False or result.get("tumblr_upload") is False:
        text = "既存の保存先で実行しました。Tumblrへは公開していません。"
    elif action in ("analytics.09", "analytics.10"):
        text = "記録済みの流入です。新しい計測はしていません。件数: " + str(result.get("total", 0)) + "。"
    else:
        text = "操作を実行しました。"
    if isinstance(result.get("draft_id"), str):
        text += "下書きID: " + result["draft_id"] + "。"
    if action == "publisher.05":
        suggestions = result.get("suggestions", [])
        applied = result.get("applied", [])
        text += "\nタグ候補: " + ("、".join(suggestions) if suggestions else "なし")
        text += "\n今回適用したタグ: " + ("、".join(applied) if applied else "なし")
    if isinstance(result.get("text"), str):
        if action in ("campaign.02", "referral.02"):
            text += ("AI生成文と確定条件を保存しました。" if result.get("authoring") == "ai"
                     else "固定文面であり、AI生成ではありません。")
            text += "\n" + result["text"]
        else:
            text += "\n" + result["text"]
    if action=="campaign.02" and isinstance(result.get("telegram_draft_id"),str):
        text+="\n\nTelegramグループ内告知（下書きID: "+result["telegram_draft_id"]+"）\n"+result["telegram_text"]
    return text


def _account_view(services, payload, kind):
    status = _need(services, "account").status()
    connected = status.get("connected") is True
    configured = status.get("configured")
    if kind == "permission":
        text = "保存済み投稿権限: " + ("承諾あり。" if status.get("can_publish") is True else "未確認／未承諾。")
    else:
        text = "Tumblr認可情報: " + ("保存済み。" if connected else "未連携。")
    if kind == "settings":
        text += " OAuthクライアント設定: " + ("確認済み。" if configured is True else
            "不足または無効。" if configured is False else "未確認。")
    text += " 公式APIの現在の接続・権限は未検証です。"
    return _done(text, connected=connected, configured=configured, provider_verified=False,
                 view=_metric_view("アカウント状態",[("Tumblr認可情報","保存済み" if connected else "未連携"),
                     ("OAuth設定","確認済み" if configured is True else "未確認・無効"),
                     ("保存済み投稿権限","承諾あり" if status.get("can_publish") is True else "未確認・未承諾"),
                     ("公式APIの現在状態","未検証")]))


def _account_start(services, payload):
    url = _need(services, "account").start()
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("oauth_start_invalid")
    return _done("接続を開始しました。次のTumblr認可画面を開いてください。\n" + url[:500], external=True)


def _account_disconnect(services, payload):
    result = _need(services, "account").disconnect("disconnect_local_tumblr")
    return _done("この端末のTumblr接続情報を削除しました。Tumblr側の遠隔解除はしていません。", **result)


def _scan_target(value):
    text = value.strip()
    tagged = re.fullmatch(r"タグ\s*[:：]?\s*(\S+)", text)
    if tagged:
        return "tag:" + tagged.group(1)
    named = re.fullmatch(r"ブログ\s*[:：]?\s*(\S+)", text)
    if named:
        return "blog:" + named.group(1)
    if text in ("followers", "following") or re.fullmatch(r"(tag|blog|related):[^\s:]{1,64}", text):
        return text
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", text):
        return "tag:" + text
    return text


def _discovery_scan(services, payload):
    target = _scan_target(payload["target"])
    # An explicit new-arrivals request must not silently return an old completed cache.
    # Initial scans and the existing explicit continuation buttons keep their contracts.
    store = services.get("discovery")
    if store is not None and not target.startswith("refresh:"):
        from tumblrkit.discovery import DiscoveryEngine
        mode, term = DiscoveryEngine.source_spec(target)
        if store.saved_checkpoint(mode + ":" + term) is not None:
            target = "refresh:" + target
    result = _need(services, "tumblr").perform("tumblr.discover", target, {})
    if not isinstance(result, dict) or result.get("verified") is not True:
        return {"verified": False, "summary": "巡回結果を確認できません。完了扱いしません。"}
    result = dict(result)
    cached = result.get("from_cache") is True
    result["summary"] = ("保存済みの巡回結果です。新着は取得していません。" if cached
                         else "新着を先頭から取得しました。今回確認した範囲の結果です。")
    result["external"] = not cached
    return result


def _discovery_membership(services, payload):
    store = _need(services, "discovery")
    mode=payload["mode"]
    if mode not in ("登録","登録する","解除","解除する"):
        raise ValueError("discovery_mode_invalid")
    target=payload["target"]
    if isinstance(target,str) and target.startswith(("#","tag:")):
        # Tag registration is not a blog exclusion. Preserve existing blog behavior.
        parts=[part.strip() for part in re.split(r"[,、\n]",target) if part.strip()]
        tags=[part[4:].strip() if part.startswith("tag:") else part[1:].strip() if part.startswith("#") else part for part in parts]
        registered=store.set_registered_tags(tags,mode in ("登録","登録する"))
        return _done("巡回タグの登録を更新しました。現在 "+str(len(registered))+"件。Tumblr側の登録は変更していません。",
                     tags=registered,view={"kind":"records","status":"connected",
                       "title":"登録タグ一覧（先頭100件。全件は「登録タグ一覧」）",
                       "columns":["name"],"rows":[{"name":"#"+tag} for tag in registered[:100]],
                       "total":len(registered),"truncated":len(registered)>100})
    if mode in ("解除","解除する"):
        result = store.include_blog(payload["target"])
        return _done("対象の登録を解除しました。再取得するまで古い投稿は戻しません。", **result)
    store.exclude_blog(payload["target"])
    return _done("対象を巡回対象外として登録しました。Tumblr側のフォローは変更していません。")


def _discovery_checkpoint(services, payload):
    from tumblrkit.discovery import DiscoveryEngine

    mode, term = DiscoveryEngine.source_spec(_scan_target(payload["target"]))
    source = mode + ":" + term
    store = _need(services, "discovery")
    point = store.saved_checkpoint(source)
    if point is None:
        return _done("この対象には保存済みの巡回記録がありません。外部へは取りに行っていません。",
                     source=source, has_checkpoint=False)
    total = (store.count_blogs(source) if mode in ("followers", "following")
             else store.count_candidates(source))
    delta = store.last_delta(source)
    common = {"source":source, "has_checkpoint":True, "stored_total":total, **point}
    if delta is None:
        return _done("巡回記録はありますが、旧記録の差分は未取得です。外部へは取りに行っていません。",
                     **common)
    label = "初回に記録した候補" if delta["initial"] else "直近の取得で新たに記録した候補"
    summary = label + ": " + str(delta["new_count"]) + "件。現在表示できる候補: " + str(len(delta["rows"])) + "件。"
    summary += "投稿の新規公開数・削除数ではありません。今回の新着差分は未取得です。"
    return _done(summary, **common, view={"kind":"records","status":"connected",
                 "title":label,"columns":["title","type","date","thumbnail_url","url"],
                 "rows":delta["rows"],"total":delta["new_count"],"truncated":delta["truncated"]})


def _library_list(services, payload):
    listed = _need(services, "library").list(query=payload.get("query", ""))
    if listed.get("verified") is not True:
        raise ValueError("library_unverified")
    return _done("保存済みの閲覧一覧です。全 " + str(listed["total"]) + "件。外部検索はしていません。",
                 total=listed["total"], view={"kind": "library_page", "status": "connected", "data": listed})


def _library_open(services, payload):
    selected = _need(services, "library").selected([payload["candidate_id"]])
    if selected.get("verified") is not True or len(selected.get("items", [])) != 1:
        raise ValueError("library_unverified")
    item = selected["items"][0]
    if not item.get("media"):
        return _done("閲覧可能な画像・動画の参照がありません。", view={
            "kind": "library_source", "status": "connected", "item": item})
    # The existing browser viewer records the actual displayed index.
    return _done("保存済みのメディアを表示します。", view={
        "kind": "library_viewer", "status": "connected", "item": item, "index": 0})


def _library_flag(services, payload, field):
    result = _need(services, "library").update([payload["candidate_id"]], field, True)
    return _done("閲覧状態を保存しました。Tumblrへは送信していません。", **result)


def _library_clear(services, payload):
    library = _need(services, "library")
    try:
        result = library.clear_registrations([payload["candidate_id"]])
    except (OSError, sqlite3.Error):
        raise ValueError("library_store_unavailable") from None
    if result.get("verified") is not True or result.get("updated") != 1:
        raise ValueError("library_unverified")
    return _done("お気に入りとあとで見るを解除しました。Tumblrへは送信していません。")


def _library_resume(services, payload):
    item = _need(services, "library").resume_item()
    if not item:
        return _done("前回の続きはありません。")
    return _done("前回の閲覧位置から表示します。", candidate_id=item["candidate_id"], view={
        "kind": "library_viewer", "status": "connected", "item": item,
        "index": item["last_media_index"]})


def _media_candidates(services, payload):
    result = _library_list(services, {})
    result["summary"] = "保存候補を表示します。ダウンロードはしていません。"
    return result


def _media_save(services, payload, expected_kind=None, *, retry_only=False):
    options = {"rights_confirmed": True}
    if retry_only:
        options["retry_only"] = True
    if expected_kind is not None:
        options["expected_kind"] = expected_kind
    result = _need(services, "media").save(payload["candidate_id"], payload["media_index"], **options)
    if not isinstance(result, dict) or result.get("verified") is not True:
        raise ValueError("media_save_unverified")
    job = result.get("job", result)
    ident = job.get("id", job.get("job_id")) if isinstance(job, dict) else None
    if (not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident)
            or job.get("state") != "completed"):
        raise ValueError("media_save_unverified")
    # Confirm the existing private file is actually present before offering it.
    _need(services, "media").file(ident)
    return _done("保存先サーバーでファイルを確認しました。端末への取得は下のリンクから行えます。",
                 view={"kind": "media_download", "status": "connected", "id": ident,
                       "output_name": job.get("output_name", "")})


def _media_list(services, payload):
    listed = _need(services, "media").list(candidate_id=payload.get("candidate_id"))
    if listed.get("verified") is not True:
        raise ValueError("media_history_unverified")
    return _done("保存履歴です。全 " + str(listed["total"]) + "件。", total=listed["total"],
                 view={"kind": "media_history", "status": "connected", "data": listed,
                       "candidate_id": payload.get("candidate_id", "")})


def _media_capacity(services, payload):
    capacity = _need(services, "media").capacity()
    if capacity.get("verified") is not True:
        raise ValueError("media_capacity_unverified")
    return _done("保存先サーバーの実測容量です。新規ダウンロードはしていません。",
                 view=_metric_view("保存容量", [
                     ("保存済み MiB", capacity["retained_bytes"] / 1048576),
                     ("保存上限 MiB", capacity["retained_limit_bytes"] / 1048576),
                     ("ディスク空き MiB", capacity["disk_free_bytes"] / 1048576),
                     ("必要空き MiB", capacity["minimum_free_bytes"] / 1048576),
                 ]))


def _follow_candidates(services, payload):
    store = _need(services, "discovery")
    rows = store.read_blogs(limit=50)
    total = store.count_blogs()
    return _done("保存済みのブログ候補は全 " + str(total) + "件です。フォローはしていません。",
                 view={"kind": "follow_candidates", "status": "connected",
                       "blogs": rows, "total": total, "offset": 0, "limit": 50})


def _engagement_history(services, payload):
    history = _need(services, "engagement").history(offset=0, limit=100)
    if (not isinstance(history, dict) or history.get("verified") is not True
            or type(history.get("total")) is not int or not isinstance(history.get("items"), list)
            or not 0 <= len(history["items"]) <= min(100, history["total"])):
        raise ValueError("engagement_history_unverified")
    actions = {"engagement.like": "スキ", "engagement.reblog": "リブログ", "engagement.follow": "フォロー"}
    states = {"reserved": "予約済み・未確認", "sent": "送信済み・未確認", "verified": "確認済み", "undo_only": "直接解除"}
    rows = []
    for item in history["items"]:
        status = states.get(item["state"], "未確認")
        if item.get("undone") is True:
            status += "／取消確認済み"
        elif item.get("undo_state") in ("reserved", "sent"):
            status += "／取消未確認"
        rows.append({"name": item["target"], "type": actions.get(item["action"], item["action"]),
                     "status": status, "date": _observed_date(item["updated_at"])})
    view = _records_view("交流履歴", ["name", "type", "status", "date"], rows)
    view["action"] = "engagement.06"
    view["total"] = history["total"]
    view["truncated"] = len(rows) < history["total"]
    text = "保存済みの交流履歴です。全 " + str(history["total"]) + "件（表示 " + str(len(rows)) + "件）。新しい外部操作はしていません。"
    if view["truncated"]:
        text += " 続きは既存の交流履歴画面で確認できます。"
    return _done(text, total=history["total"], view=view)


def _preview(services, payload):
    item = _need(services, "drafts").preview(payload["draft_id"])
    if (not isinstance(item, dict) or item.get("verified") is not True
            or item.get("draft_id") != payload["draft_id"]
            or not isinstance(item.get("text"), str)
            or item.get("external_publication") is not False
            or item.get("tumblr_upload") is not False):
        raise ValueError("DRAFT_PREVIEW_UNVERIFIED")
    lines = ["下書きのプレビューです。この操作では公開・アップロードしていません。",
             item["text"]]
    for key, label in (("attachment_ids", "画像添付"), ("media_job_ids", "動画添付"),
                       ("tags", "タグ")):
        values = item.get(key, [])
        lines.append(label + ": " + ("、".join(values) if values else "なし"))
    return {"verified": True, "summary": "\n".join(lines),
            "draft_id": payload["draft_id"], "published": False, "tumblr_upload": False,
            "view": {"kind": "draft_preview", "status": "connected",
                     "attachment_ids": item.get("attachment_ids", []),
                     "media_job_ids": item.get("media_job_ids", [])}}


def _schedule_preview(services,payload):
    action=payload.get("action")
    if action not in ("publisher.08","publisher.09"):
        raise ValueError("schedule_preview_invalid")
    fields=normalize(action,{k:v for k,v in payload.items() if k!="action"})
    drafts=_need(services,"drafts")
    if action=="publisher.08":
        item=drafts.preview(fields["draft_id"])
        old_at=None
    else:
        match=[row for row in _need(services,"scheduler").list() if row["schedule_id"]==fields["schedule_id"] and row["state"]=="pending"]
        if len(match)!=1:raise ValueError("schedule_not_editable")
        item=drafts.preview(match[0]["draft_id"])
        if item["publish_digest"]!=match[0]["expected_digest"]:
            raise ValueError("schedule_draft_changed")
        old_at=match[0]["publish_at"]
    lines=["予約対象: "+item["draft_id"],item["text"]]
    for key,label in (("attachment_ids","画像添付"),("media_job_ids","動画添付"),("tags","タグ")):
        lines.append(label+": "+("、".join(item.get(key,[])) or "なし"))
    if old_at is not None:
        from datetime import datetime,timezone,timedelta
        lines.append("変更前: "+datetime.fromtimestamp(old_at,timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S JST"))
    return {"verified":True,"text":"\n".join(lines),"expected_digest":item["publish_digest"],"expected_at":old_at}


def _schedule(services, payload):
    drafts = _need(services, "drafts")
    current = drafts.preview(payload["draft_id"])
    digest = payload.get("expected_digest",current["publish_digest"])
    result = _need(services, "scheduler").queue(payload["draft_id"], payload["publish_at"], digest)
    return _done("予約を台帳に記録しました。時刻になるまでTumblrへは投稿しません。予約ID: " +
                 str(result.get("schedule_id", "")) + "。", published=False,
                 schedule_id=result["schedule_id"], draft_id=payload["draft_id"])


def _reschedule(services, payload):
    scheduler = _need(services, "scheduler")
    match = [row for row in scheduler.list() if row["schedule_id"] == payload["schedule_id"]]
    if len(match) != 1:
        raise ValueError("schedule_not_editable")
    scheduler.reschedule(payload["schedule_id"], payload["publish_at"],
                         payload.get("expected_digest",match[0]["expected_digest"]),
                         expected_at=payload.get("expected_at"))
    return _done("予約時刻を変更しました。Tumblrへはまだ投稿していません。", published=False,
                 schedule_id=payload["schedule_id"], draft_id=match[0]["draft_id"])


def _contest(services):
    from tumblrkit.campaign_runtime import CampaignContest, GateEligibility
    db = _need(services, "campaign_db")
    telegram = services.get("telegram")
    return CampaignContest(db, eligibility=GateEligibility(db, telegram) if telegram is not None else None)


def _campaign_terms_view(contest,campaign_id):
    row=next((item for item in contest.list_campaigns() if item["campaign_id"]==campaign_id),None)
    if row is None:raise ValueError("campaign_missing")
    from datetime import datetime,timezone,timedelta
    deadline=datetime.fromtimestamp(row["deadline"]-1,timezone(timedelta(hours=9))).strftime("%Y/%m/%d %H:%M JST")
    pairs=[("企画名",row.get("campaign_title",row["prize"])),("景品",row["prize"]),("締切",deadline),("当選人数",row["winner_count"]),("受取期限（秒）",row["claim_seconds"])]
    if row.get("entry_mode")=="channels":
        from tumblrkit.campaign_channels import tumblr_condition
        pairs.append(("Tumblr応募条件",tumblr_condition(row)))
        pairs.append(("Telegram応募条件","GATE承認・新規参加"))
        counts=row["channel_counts"];qty=row["channel_quantities"]
        pairs.extend([("Tumblr枠",counts["tumblr"]),("Telegram枠",counts["telegram"])])
        if row.get("channel_draw_mode")=="channel_bonus":pairs.append(("両方達成当選時の賞品個数",qty["both"]))
        else:pairs.append(("両方枠",counts["both"]))
    else:pairs.append(("応募条件","新規参加" if row.get("entry_mode")=="new_join" else "既存会員も対象"))
    pairs.append(("結果発表方式","本人確認・繰り上げなし" if row["result_mode"]=="self_check" else "従来通知"))
    view=_metric_view("キャンペーン設定",pairs)
    view["metrics"]=[{"label":"応募者","value":row["entries"]},{"label":"当選枠","value":row["winner_count"]},{"label":"締切","value":deadline}]
    return view


def _campaign_create(services, payload):
    contest=_contest(services)
    payload=dict(payload)
    counts=payload.get("channel_counts")
    if (payload.get("entry_mode")=="channels" and isinstance(counts,dict)
        and counts.get("both")==0 and counts.get("telegram",0)>0 and counts.get("tumblr",0)>0):
        payload.setdefault("channel_draw_mode","channel_bonus")
    if payload.get("channel_draw_mode")=="channel_bonus":
        payload.setdefault("channel_quantities",{"tumblr":1,"telegram":1,"both":2})
        payload.setdefault("reblog_post_id","pending")
        payload.setdefault("result_mode","self_check")
    result = contest.create(
        payload["campaign_id"], payload["prize"], deadline=payload["deadline"],
        winners=payload["winners"], claim_seconds=payload["claim_seconds"],
        gate_topic_id=payload.get("gate_topic_id"),entry_mode=payload.get("entry_mode","member"),
        channel_counts=payload.get("channel_counts"),channel_quantities=payload.get("channel_quantities"),reblog_post_id=payload.get("reblog_post_id"),channel_draw_mode=payload.get("channel_draw_mode"),campaign_title=payload.get("campaign_title"),result_mode=payload.get("result_mode"),owner_blog=getattr(services.get("tumblr"),"blog",None))
    return _done("企画を台帳に作成しました。公開と抽選は別の操作です。", view=_campaign_terms_view(contest,payload["campaign_id"]), **{
        key: result[key] for key in ("campaign_id", "deadline", "winners") if key in result
    })


def _campaign_terms(services, payload):
    contest=_contest(services)
    contest.configure_entry_terms(
        payload["campaign_id"], deadline=payload["deadline"], winners=payload["winners"],
        claim_seconds=payload["claim_seconds"], gate_topic_id=payload.get("gate_topic_id"),
        entry_mode=payload.get("entry_mode"),channel_counts=payload.get("channel_counts"),channel_quantities=payload.get("channel_quantities"),reblog_post_id=payload.get("reblog_post_id"),channel_draw_mode=payload.get("channel_draw_mode"),campaign_title=payload.get("campaign_title"),result_mode=payload.get("result_mode"))
    return _done("応募条件を保存しました。応募者へは通知していません。",view=_campaign_terms_view(contest,payload["campaign_id"]))


def _campaign_entry_view(title, entries, *, selected=None):
    """Return owner-only ledger details, never claimant shipping information."""
    rows = []
    grouped = any("cohort" in entry for entry in entries)
    named = any(entry.get("telegram_username") or entry.get("tumblr_blog") for entry in entries)
    for entry in entries:
        if selected is not None and entry["applicant_id"] not in selected:
            continue
        row = {"name": entry["applicant_id"], "status": entry["status"],
               "rank": entry.get("rank")}
        if named:
            row["account_names"]=" / ".join(
                value for value in (
                    "TG @"+entry["telegram_username"] if entry.get("telegram_username") else "",
                    "Tumblr "+entry["tumblr_blog"] if entry.get("tumblr_blog") else "") if value)
        if grouped:
            row.update(cohort={"tumblr": "Tumblrのみ", "telegram": "Telegramのみ",
                               "both": "両方"}[entry["cohort"]],
                       quantity=entry["quantity"])
        rows.append(row)
    columns = ["name", "status", "rank"]
    if any("result_checked" in entry for entry in entries):
        columns.append("result_checked")
        for row,entry in zip(rows,[e for e in entries if selected is None or e["applicant_id"] in selected]):
            row["result_checked"]="確認済み" if entry.get("result_checked") else "未確認"
    if named:
        columns.insert(1,"account_names")
    if grouped:
        columns += ["cohort", "quantity"]
    view=_records_view(title,columns,rows)
    view["metrics"]=[{"label":"表示対象","value":len(rows)}]
    if grouped:
        for label in ("Tumblrのみ","Telegramのみ","両方"):
            view["metrics"].append({"label":label,"value":sum(row.get("cohort")==label for row in rows)})
    return view


def _campaign_rows(services, payload, method, label):
    contest = _contest(services)
    campaign_id = payload["campaign_id"]
    if not any(row["campaign_id"] == campaign_id for row in contest.list_campaigns()):
        raise ValueError("campaign_missing")
    result = getattr(contest, method)(campaign_id)
    if method == "audit_entries":
        rows = [{"name": row["applicant_id"], "status": row["gate_state"]}
                for row in result["entries"]]
        label += "確認 " + str(result["checked"]) + " / " + str(result["total_entries"]) + "件。過去の重複応募回数は未記録です。"
    elif method == "expiry_preview":
        rows = [{"name": row["applicant_id"], "status": status,
                 "value": row.get("rank", "")}
                for key, status in (("due_unclaimed", "受取期限切れ"), ("waitlisted", "補欠"), ("already_expired", "失効済み"))
                for row in result[key]]
        label += "繰り上げは実行していません。"
    else:
        return _done(label + "表示対象: " + str(len(result)) + "件。",
                     view=_campaign_entry_view(label, result))
    return _done(label + "表示対象: " + str(len(rows)) + "件。",
                 view=_records_view(label, ["name", "status", "value"], rows))


def _campaign_deadline(services, payload):
    result = _contest(services).change_deadline(payload["campaign_id"], payload["deadline"])
    return _done("応募締切を変更しました。通知はしていません。", deadline=result["deadline"])


def _campaign_draw(services, payload):
    contest = _contest(services)
    result = contest.draw(payload["campaign_id"])
    winners = set(result.winners)
    return _done("初回抽選の確定当選者数: " + str(len(winners)) +
                 "。状態は現在の台帳です。結果案内は別の操作です。",
                 view=_campaign_entry_view("初回抽選の当選者", contest.entries(payload["campaign_id"]),
                                           selected=winners))


def _campaign_promote(services, payload):
    contest = _contest(services)
    promoted = contest.promote_expired(payload["campaign_id"])
    if not contest.expiry_preview(payload["campaign_id"])["promotion_enabled"]:
        return _done("受取期限切れを失効処理しました。本人確認方式のため繰り上げは行いません。")
    return _done("期限切れの繰り上げを台帳で実行しました。繰り上げ件数: " + str(len(promoted)) +
                 "。通知は別の操作です。",
                 view=_campaign_entry_view("今回の繰り上げ当選者", contest.entries(payload["campaign_id"]),
                                           selected=set(promoted)))


def _campaign_close(services, payload):
    state = _contest(services).close(payload["campaign_id"])
    return _done("企画を終了として記録しました。状態: " + str(state) + "。")


def _referrals(services):
    from tumblrkit.referral_runtime import ReferralManager
    from tumblrkit.campaign_runtime import GateEligibility
    db = _need(services, "campaign_db")
    telegram = services.get("telegram")
    return ReferralManager(db, gate=GateEligibility(db, telegram) if telegram is not None else None)


def _referral_issue(services, payload):
    from tumblrkit.gate_entry_runtime import GateEntry, campaign_topic, capable
    db = _need(services, "campaign_db")
    telegram = services.get("telegram")
    campaign = payload["campaign_id"]
    # Do not create an internal referral (and freeze reward terms) when
    # the owner cannot issue the actual requested public link.
    if not capable(telegram, campaign_topic(db, campaign)):
        raise ValueError("referral_gate_not_connected")
    result = _referrals(services).issue(campaign, payload["referrer_id"])
    code = result["referral_code"]
    public = GateEntry(db, telegram).prepare(
        campaign, "referral:" + code, referral_code=code, local_only=False)
    if not public["public_url"]:
        # A later attempt reuses the existing opaque code; never claim
        # that a public link was issued merely because a code exists.
        raise ValueError("referral_public_link_unverified")
    return _done("紹介コード: " + code + "。\n紹介リンク: " + public["public_url"],
                 public_url=public["public_url"])


def _referral_member(services, payload):
    try:
        result = _referrals(services).check_attribution(payload["campaign_id"], payload["member_id"])
    except PermissionError as exc:
        raise ValueError(str(exc) or "referral_gate_not_connected") from None
    summary = ("GATE会員確認と紹介成立記録を確認しました。" if result["attribution_verified"]
               else "GATE会員は確認できましたが、紹介成立の記録はありません。新規の成立・特典付与はしていません。")
    return _done(summary, state=result["state"], membership_verified=True,
                 attribution_verified=result["attribution_verified"])


def _referral_tier(services, payload):
    result = _referrals(services).set_tier(payload["campaign_id"], payload["threshold"], payload["reward"])
    return _done("段階特典を台帳に保存しました。特典はまだ付与していません。", state=result.get("state"))


def _referral_report(services, payload, label):
    result = _referrals(services).report(payload["campaign_id"])
    rows = []
    for person in result["referrers"]:
        if label == "付与履歴です。":
            for tier in person["tier_progress"]:
                if tier["awarded"]:
                    rows.append({"name": person["referrer_id"], "label": tier["reward"],
                                 "value": tier["threshold"], "status": "付与記録あり",
                                 "date": _observed_date(tier["awarded_at"])})
        elif label == "特典達成の台帳です。":
            for tier in person["tier_progress"]:
                rows.append({"name": person["referrer_id"], "label": tier["reward"],
                             "value": tier["remaining"], "status": "付与済み" if tier["awarded"] else "達成までの残人数"})
        else:
            rows.append({"name": person["referrer_id"], "value": person["verified_members"],
                         "status": person["status"], "label": "確認済み紹介人数"})
    return _done(label + "記録: " + str(len(rows)) + "件。実際のGATE確認台帳に基づきます。",
                 view=_records_view(label, ["name", "label", "value", "status", "date"], rows))


def _referral_revoke(services, payload):
    state = _referrals(services).revoke(payload["campaign_id"], payload["referrer_id"])
    return _done("紹介リンクを台帳上で停止しました。状態: " + str(state) + "。")


def _analytics(services):
    return _need(services, "analytics")


def _records_view(title, columns, rows):
    return {"kind": "records", "status": "connected", "title": title,
            "columns": columns, "rows": rows, "total": len(rows),
            "truncated": False}


def _observed_date(value):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if type(value) is int else ""


def _metric_view(title, pairs):
    return _records_view(title, ["label", "value"], [
        {"label": label, "value": round(value, 1) if isinstance(value, float) else value}
        for label, value in pairs])


def _compare(services, payload):
    result = _analytics(services).compare(payload["period"])
    if result.get("verified") is not True:
        raise ValueError("analytics_unverified")
    pairs = []
    for key, label in (("current", "今回"), ("previous", "前回")):
        period = result[key]
        pairs.extend([(label + "・新規候補", period["new_candidates"]),
                      (label + "・確認済み交流", period["verified_engagements"])])
    return _done("保存済みイベントの期間比較です。期間: " + payload["period"] +
                 "。未計測: " + "、".join(result["not_measured"]), view=_metric_view("期間比較", pairs))


def _followers(services, payload):
    history = _need(services, "followers").history()
    return _done("保存済みフォロワー実測です。新しい取得はしていません。",
                 view={"kind": "records", "status": "connected", "title": "フォロワー推移",
                       "columns": ["date", "value"], "rows": [
                           {"date": row["day"], "value": row["followers"]}
                           for row in history["rows"]]})


def _reactions(services, payload):
    result = _analytics(services).post_reactions(payload["candidate_id"])
    if result.get("verified") is not True:
        raise ValueError("analytics_unverified")
    return _done("保存済みの投稿別反応です。ノート数はスキのみの数ではありません。未計測: " +
                 "、".join(result["not_measured"]), view=_metric_view("投稿別反応", [
                     ("投稿", result["title"]), ("保存済みノート数", result["observed_notes"]),
                     ("本アプリの確認済み交流", len(result["confirmed_own_actions"])),
                 ]))


def _campaign_outcome(services, payload):
    contest = _contest(services)
    if not any(row["campaign_id"] == payload["campaign_id"] for row in contest.list_campaigns()):
        raise ValueError("campaign_missing")
    rows = contest.outcomes(payload["campaign_id"])
    notices={item["event_id"]:item["label"] for item in
             contest.winner_notice_preview(payload["campaign_id"])["items"]}
    entries = {entry["applicant_id"]: entry for entry in contest.entries(payload["campaign_id"])}
    grouped = any("cohort" in entry for entry in entries.values())
    columns = ["name", "status", "label", "value"]
    if grouped:
        columns += ["cohort", "quantity"]
    display = []
    for row in rows:
        item = {"name": row["applicant_id"], "status": row["state"],
                "label": notices.get(row["event_id"], ""), "value": row["event_id"]}
        entry = entries.get(row["applicant_id"])
        if grouped and entry and "cohort" in entry:
            item.update(cohort={"tumblr": "Tumblrのみ", "telegram": "Telegramのみ",
                                "both": "両方"}[entry["cohort"]], quantity=entry["quantity"])
        display.append(item)
    view = _records_view("企画結果", columns, display)
    # No shipping address flows through the conversational/AI layer.
    view["shipping_campaign"]=payload["campaign_id"]
    return _done("企画結果の台帳です。件数: " + str(len(rows)) + "。結果案内は実際の配送記録と区別して表示します。",view=view)


def _report_csv(services, payload):
    result = _analytics(services).report_csv(payload["period"])
    if not isinstance(result, str) or not result:
        raise ValueError("analytics_report_unverified")
    return _done("保存済み記録からCSVを作成できます。下のリンクから取得してください。",
                 view={"kind": "analytics_download", "status": "connected", "period": payload["period"]})


HANDLERS = {
    "account.01": lambda services, payload: _account_view(services, payload, "status"),
    "account.02": _account_start,
    "account.03": _account_start,
    "account.04": lambda services, payload: _account_view(services, payload, "permission"),
    "account.05": lambda services, payload: _account_view(services, payload, "settings"),
    "account.06": _account_disconnect,
    "discovery.01": _discovery_scan,
    "discovery.06": _discovery_membership,
    "discovery.07": _discovery_checkpoint,
    "library.01": _library_list,
    "library.02": _library_open,
    "library.03": lambda services, payload: _library_flag(services, payload, "seen"),
    "library.04": lambda services, payload: _library_flag(services, payload, "favorite"),
    "library.05": lambda services, payload: _library_flag(services, payload, "watch_later"),
    "library.06": _library_resume,
    "library.07": _library_list,
    "library.08": _library_clear,
    "media.01": _media_candidates,
    "media.02": lambda services, payload: _media_save(services, payload, "video"),
    "media.03": lambda services, payload: _media_save(services, payload, "image"),
    "media.04": _media_list,
    "media.05": lambda services, payload: _media_save(services, payload, retry_only=True),
    "media.06": _media_list,
    "media.07": _media_capacity,
    "engagement.04": _follow_candidates,
    "engagement.06": _engagement_history,
    "publisher.06": _preview,
    "publisher.08": _schedule,
    "publisher.09": _reschedule,
    "campaign.01": _campaign_create,
    "campaign.03": _campaign_terms,
    "campaign.04": lambda services, payload: _campaign_rows(services, payload, "entries", "応募状況です。"),
    "campaign.05": lambda services, payload: _campaign_rows(services, payload, "audit_entries", "重複・無効の確認です。"),
    "campaign.06": _campaign_deadline,
    "campaign.07": _campaign_draw,
    "campaign.09": lambda services, payload: _campaign_rows(services, payload, "expiry_preview", "期限切れの確認です。"),
    "campaign.10": _campaign_promote,
    "campaign.11": _campaign_close,
    "campaign.12": _campaign_outcome,
    "referral.01": _referral_issue,
    "referral.05": _referral_member,
    "referral.06": _referral_tier,
    "referral.07": lambda services, payload: _referral_report(services, payload, "特典達成の台帳です。"),
    "referral.08": lambda services, payload: _referral_report(services, payload, "付与履歴です。"),
    "referral.09": _referral_revoke,
    "analytics.04": _compare,
    "analytics.05": _followers,
    "analytics.06": _reactions,
    "analytics.07": _campaign_outcome,
    "analytics.08": lambda services, payload: _referral_report(services, payload, "紹介成果です。"),
    "analytics.11": _report_csv,
}
for _action in (
        "publisher.01", "publisher.02", "publisher.03", "publisher.04", "publisher.05",
        "engagement.02", "engagement.07", "campaign.02", "campaign.08",
        "referral.02", "referral.03", "referral.04", "analytics.09", "analytics.10"):
    HANDLERS[_action] = (lambda action: (lambda services, payload: _catalog(services, action, payload)))(_action)


def _registered_tags(services, payload):
    tags = _need(services, "discovery").registered_tags()
    return _done("登録済みタグ: " + str(len(tags)) + "件。", tags=tags)


def perform(action, payload, services):
    if action in CONTROLS:
        return perform_control(services.get("tumblr"),action,payload,services.get("drafts"),services.get("engagement"))
    if action in OFFICIAL_OPERATIONS:
        return perform_official(services.get("tumblr"),action,payload,services.get("discovery"))
    if action=="publisher.schedule_preview":
        if not isinstance(payload,dict):raise ValueError("schedule_preview_invalid")
        return _schedule_preview(services,payload)
    if action == "campaign.winner_notice_preview":
        if not isinstance(payload,dict) or set(payload)!={"campaign_id"}:
            raise ValueError("campaign_notice_selection_invalid")
        contest=_contest(services)
        preview=contest.winner_notice_preview(payload["campaign_id"])
        from tumblrkit.campaign_publication import result_announcement_preview
        announcement=result_announcement_preview(contest.db,payload["campaign_id"])
        return _done("現在の結果案内を確認しました。", notice_ids=preview["notice_ids"],result_announcement=announcement,
                     queued_count=preview["queued"], verified_count=preview["verified"],
                     view=_records_view("結果案内",["name","status"],[
                         {"name":x["applicant_id"],"status":x["label"]} for x in preview["items"]]))
    if action == "campaign.08" and isinstance(payload,dict) and "notice_ids" in payload:
        if set(payload) not in ({"campaign_id","notice_ids"},{"campaign_id","notice_ids","announcement_digest"}):
            raise ValueError("campaign_notice_selection_invalid")
        contest=_contest(services)
        campaign=payload["campaign_id"]
        if contest.winner_notice_preview(campaign)["notice_ids"]!=payload["notice_ids"]:
            raise ValueError("campaign_notice_selection_changed")
        announcement=None
        if "announcement_digest" in payload:
            from tumblrkit.campaign_publication import publish_result_announcement
            announcement=publish_result_announcement(contest.db,services.get("drafts"),services.get("tumblr"),campaign,payload["announcement_digest"])
        if not payload["notice_ids"] and announcement is None:raise ValueError("campaign_notice_selection_invalid")
        count=contest.authorize_winner_notices(campaign,payload["notice_ids"]) if payload["notice_ids"] else 0
        text=("Tumblrの抽選結果発表を公開・読み戻し確認しました。\n" if announcement else "")+str(count)+"件の結果確認案内を送信待ちに登録しました。個別通知はまだ送信完了ではありません。"
        return _done(text,queued=bool(count),queued_count=count,public_result=announcement,external=bool(announcement))
    if action == "discovery.registered_tags":
        return _registered_tags(services, payload if isinstance(payload, dict) else {})
    handler = HANDLERS.get(action)
    if handler is None:
        raise ValueError("catalog_operation_invalid")
    prepared = normalize(action, payload if isinstance(payload, dict) else None)
    if action.startswith("referral.") or action=="analytics.08":
        from tumblrkit.referral_runtime import require_campaign_referral
        require_campaign_referral(_need(services,"campaign_db"),prepared.get("campaign_id"))
    if action in ("publisher.08","publisher.09") and "expected_digest" in payload:
        digest=payload["expected_digest"]
        if not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
            raise ValueError("schedule_digest_invalid")
        prepared["expected_digest"]=digest
        if action=="publisher.09":
            if type(payload.get("expected_at")) is not int:raise ValueError("schedule_time_invalid")
            prepared["expected_at"]=payload["expected_at"]
    try:
        return handler(services, prepared)
    except PermissionError as exc:
        code = str(exc)
        if not re.fullmatch(r"[A-Za-z0-9_]{1,80}", code):
            code = "operation_not_permitted"
        raise ValueError(code) from None
