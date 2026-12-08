"""Choose a catalog operation from the owner's words and ask for what is missing.

The 79 names are internal operations. This module does not open a screen and
does not execute anything. The assistant asks, confirms, then calls the
existing store or Bridge.
"""
import re
from datetime import datetime, timedelta, timezone

from tumblrkit.action_catalog import BRIDGE_ROUTES, BY_ID, CATALOG
from tumblrkit.official_operations import OPERATIONS as OFFICIAL_OPERATIONS, FIELDS as OFFICIAL_FIELDS
from tumblrkit.official_controls import CONTROLS, FIELDS as CONTROL_FIELDS, confirmation, required_fields

# One question at a time, in this order. Bridge confirmation stays in the
# existing preview; local confirmation uses the catalog flag.
FIELDS = {
    "account.01": (), "account.02": (), "account.03": (),
    "account.04": (), "account.05": (), "account.06": (),
    "discovery.01": ("target",), "discovery.02": (), "discovery.03": (),
    "discovery.04": ("target",), "discovery.05": ("target",),
    "discovery.06": ("target", "mode"), "discovery.07": ("target",),
    "library.01": (), "library.02": ("candidate_id",),
    "library.03": ("candidate_id",), "library.04": ("candidate_id",),
    "library.05": ("candidate_id",), "library.06": (),
    "library.07": ("query",), "library.08": ("candidate_id",),
    "media.01": (), "media.02": ("candidate_id", "media_index", "rights"),
    "media.03": ("candidate_id", "media_index", "rights"), "media.04": (),
    "media.05": ("candidate_id", "media_index", "rights"),
    "media.06": ("candidate_id",), "media.07": (),
    "engagement.01": ("target",), "engagement.02": ("candidate_id", "comment"),
    "engagement.03": ("target",), "engagement.04": (), "engagement.05": ("target",),
    "engagement.06": (), "engagement.07": ("engagement_action", "target"),
    "publisher.01": ("text",),
    "publisher.02": ("draft_id", "text", "expected_text"),
    "publisher.03": ("draft_id",),
    "publisher.04": ("draft_id", "attachment_ids", "media_job_ids"),
    "publisher.05": ("draft_id", "apply"), "publisher.06": ("draft_id",),
    "publisher.07": ("draft_id",), "publisher.08": ("draft_id", "publish_at"),
    "publisher.09": ("schedule_id", "publish_at"),
    "publisher.10": ("target",), "publisher.11": ("target",),
    "publisher.12": ("target",),
    "campaign.01": ("campaign_id", "prize", "deadline", "winners", "claim_seconds", "gate_topic_id", "entry_mode", "channel_counts", "channel_quantities", "reblog_post_id", "channel_draw_mode", "campaign_title", "result_mode"),
    "campaign.02": ("campaign_id", "source_draft_id"),
    "campaign.03": ("campaign_id", "deadline", "winners", "claim_seconds", "gate_topic_id", "entry_mode", "channel_counts", "channel_quantities", "reblog_post_id", "channel_draw_mode", "campaign_title", "result_mode"),
    "campaign.04": ("campaign_id",), "campaign.05": ("campaign_id",),
    "campaign.06": ("campaign_id", "deadline"), "campaign.07": ("campaign_id",),
    "campaign.08": ("campaign_id", "event_id"), "campaign.09": ("campaign_id",),
    "campaign.10": ("campaign_id",), "campaign.11": ("campaign_id",),
    "campaign.12": ("campaign_id",),
    "referral.01": ("campaign_id", "referrer_id"),
    "referral.02": ("campaign_id", "referrer_id"),
    "referral.03": ("campaign_id", "source_post_id", "destination"),
    "referral.04": ("campaign_id", "name", "gate_topic_id"),
    "referral.05": ("campaign_id", "member_id"),
    "referral.06": ("campaign_id", "threshold", "reward"),
    "referral.07": ("campaign_id",), "referral.08": ("campaign_id",),
    "referral.09": ("campaign_id", "referrer_id"),
    "analytics.01": (), "analytics.02": (), "analytics.03": (),
    "analytics.04": ("period",), "analytics.05": (),
    "analytics.06": ("candidate_id",), "analytics.07": ("campaign_id",),
    "analytics.08": ("campaign_id",), "analytics.09": (), "analytics.10": (),
    "analytics.11": ("period",),
}
ALL_FIELDS = {**FIELDS, **OFFICIAL_FIELDS, **CONTROL_FIELDS}
BRIDGE_TARGET_FIELD = {
    "discovery.04": "target", "discovery.05": "target",
    "publisher.07": "draft_id", "publisher.10": "target",
    "publisher.11": "target", "publisher.12": "target",
    "engagement.01": "target", "engagement.03": "target",
    "engagement.05": "target",
}
LOCAL_CONFIRM = frozenset(
    action.action_id for action in CATALOG
    if action.confirmation and action.action_id not in BRIDGE_ROUTES
) | frozenset({"engagement.07"}) | frozenset(CONTROLS)
QUESTIONS = {
    "text": "本文を書いてください。",
    "expected_text": "現在の本文を書いてください。",
    "draft_id": "下書きIDを書いてください。",
    "source_draft_id": "承認済み原稿の下書きIDを書いてください。",
    "target": "対象を書いてください。",
    "filter_values": "追加するフィルターをJSON文字列配列で指定してください。",
    "post_spec": "投稿内容と状態・タグ等をJSONオブジェクトで指定してください。NPFはcontent、旧形式はtypeと種類別の本文を指定します。",
    "size": "画像サイズを指定してください（16、24、30、40、48、64、96、128、512）。",
    "timeline_type": "一覧種類を指定してください（recent、polls、discover）。",
    "community_context": "編集用詳細情報を取得する場合はeditを指定してください。",
    "member_filter": "メンバーの絞り込み（all、admin、moderator、following、mutual）を指定してください。",
    "insert_after": "移動先の投稿ID（先頭は0）を書いてください。",
    "mute_seconds": "ミュート秒数（解除までなら0）を書いてください。",
    "community_post_id": "コミュニティ投稿のIDを書いてください。",
    "reaction": "リアクションの絵文字、slug、または解除対象IDを書いてください。",
    "reaction_kind": "追加形式を指定できます（grapheme または slug、省略時はgrapheme）。",
    "community_setting": "変更する設定名（title、description、handle、privacy、tags、about、guidelines、invite_links_enabled、join_type）を書いてください。",
    "community_value": "その設定の新しい値を書いてください。配列の項目はJSON配列で指定します。",
    "member_blog": "対象メンバーのTumblrブログ名を書いてください。",
    "member_role": "新しい役割（member、moderator、admin）を書いてください。",
    "removal_reason": "退出・除外理由（community_guidelines、off_topic、spam、inappropriate_behavior、tumblr_guidelines、other）を書いてください。",
    "removal_note": "除外理由の補足を書いてください（otherの場合は必須）。",
    "ban_user": "永久参加禁止も行う場合はtrue、省略時はfalseです。",
    "invite_message": "招待メッセージ（任意、100文字以内）を書いてください。",
    "do_not_invite": "今後の招待も拒否する場合はtrue、省略時はfalseです。",
    "post_type": "投稿種類（text、quote、link、answer、video、audio、photo、chat）を書いてください。",
    "post_id": "取得対象の投稿IDを書いてください。",
    "post_tags": "タグ1件、または最大4件のJSON配列を指定してください。",
    "limit": "1回の取得件数（1〜20）を書いてください。",
    "after": "取得開始境界のUnix秒を書いてください。",
    "sort": "取得順（asc、desc）を書いてください。",
    "post_format": "投稿形式（npf、legacy）を書いてください。",
    "post_filter": "投稿内容形式（text、raw）を書いてください。",
    "reblog_info": "リブログ情報を要求する場合はtrue。",
    "notes_info": "ノート情報を要求する場合はtrue。",
    "since_id": "取得開始の投稿IDを書いてください。",
    "notes_mode": "ノート形式（all、likes、conversation、rollup、reblogs_with_tags）を書いてください。",
    "notification_types": "通知の種類をJSON配列で指定してください。",
    "rollups": "通知を集約する場合はtrue、しない場合はfalse。",
    "omit_post_ids": "除外する自分の投稿IDを文字列のJSON配列で指定してください。",
    "offset": "取得開始位置を書いてください。",
    "before_id": "前の投稿IDを書いてください。",
    "before": "取得境界のUnix秒を書いてください。",
    "page": "取得するページ番号を書いてください。",
    "query": "検索語を書いてください。",
    "candidate_id": "候補IDを書いてください。",
    "comment": "リブログ文を書いてください。",
    "engagement_action": "取り消す操作（like、reblog、follow）を書いてください。",
    "campaign_id": "企画IDを書いてください。",
    "prize": "景品の内容を書いてください。",
    "deadline": "締切の日時を書いてください。例: 2030年12月10日 21時00分 JST（日本時間）、またはタイムゾーン付きISO日時。",
    "winners": "当選人数を数字で書いてください。",
    "claim_seconds": "受取期限の秒数を数字で書いてください。",
    "gate_topic_id": "GATE話題IDを書くか、なければ「なし」と書いてください。",
    "entry_mode": "応募条件：既存会員も対象／新規参加／Tumblr・Telegramの条件別。",
    "channel_counts": "当選人数をTumblr、Telegram、両方の順に入力してください（独立3区分：3,3,3／2枠＋特典：3,3,0）。合計人数の再入力は不要です。",
    "channel_quantities": "当選者1人あたりの賞品個数をTumblrのみ、Telegramのみ、両方の順に入力できます（省略時は新規企画すべて1点）。",
    "result_mode": "結果発表方式：本人確認（self_check、繰り上げなし）または従来通知（notify）。省略時は従来方式。",
    "campaign_title": "企画名を指定できます（省略時は賞品名）。",
    "channel_draw_mode": "抽選方式：独立3区分（exclusive）または2枠＋両方応募特典（channel_bonus）。後者は当選人数をTumblr枠、Telegram枠、0の順で指定。省略時は従来方式。",
    "reblog_post_id": "リブログを必須にする場合は対象投稿ID、告知公開前は pending を入力してください。省略時は従来条件です。",
    "event_id": "通知IDを書いてください。",
    "referrer_id": "紹介者IDを書いてください。",
    "source_post_id": "紹介元の投稿IDを書いてください。",
    "destination": "共有先を書くか、台帳だけなら「なし」と書いてください。",
    "name": "名前を書いてください。",
    "member_id": "メンバーIDを書いてください。",
    "threshold": "段階の人数を数字で書いてください。",
    "reward": "特典の内容を書いてください。",
    "period": "期間（today、week、month）を書いてください。",
    "publish_at": "予約する日時を書いてください。例: 2030年12月10日 21時00分 JST（日本時間）、またはタイムゾーン付きISO日時。",
    "schedule_id": "予約IDを書いてください。",
    "media_index": "メディア番号を数字で書いてください。",
    "rights": "保存する権利を確認できた場合は「承諾」と書いてください。",
    "mode": "登録するか解除するかを書いてください。",
    "attachment_ids": "添付IDをカンマ区切りで書くか、なければ「なし」と書いてください。",
    "media_job_ids": "動画ジョブIDをカンマ区切りで書くか、なければ「なし」と書いてください。",
    "apply": "付けるタグをカンマ区切りで書くか、提案だけなら「なし」と書いてください。",
}
LABELS = (
    ("原稿ID", "source_draft_id"), ("結果発表方式", "result_mode"), ("企画名", "campaign_title"), ("抽選方式", "channel_draw_mode"), ("リブログ対象投稿ID", "reblog_post_id"), ("条件別賞品個数", "channel_quantities"), ("条件別当選人数", "channel_counts"), ("応募条件", "entry_mode"), ("現在の本文", "expected_text"), ("下書きID", "draft_id"),
    ("画像サイズ", "size"), ("一覧種類", "timeline_type"), ("コミュニティ取得方式", "community_context"), ("メンバー絞り込み", "member_filter"),
    ("移動先投稿ID", "insert_after"), ("ミュート秒数", "mute_seconds"),
    ("コミュニティ投稿ID", "community_post_id"), ("リアクション形式", "reaction_kind"), ("リアクション", "reaction"),
    ("コミュニティ設定名", "community_setting"), ("コミュニティ設定値", "community_value"),
    ("追加フィルター一覧", "filter_values"), ("投稿仕様", "post_spec"),
    ("メンバーブログ", "member_blog"), ("メンバー役割", "member_role"), ("除外理由", "removal_reason"), ("除外補足", "removal_note"),
    ("永久参加禁止", "ban_user"), ("招待メッセージ", "invite_message"), ("今後の招待拒否", "do_not_invite"),
    ("取得対象投稿ID", "post_id"), ("投稿種類", "post_type"), ("取得タグ", "post_tags"), ("取得件数", "limit"),
    ("取得開始境界", "after"), ("取得順", "sort"), ("投稿形式", "post_format"), ("投稿内容形式", "post_filter"),
    ("リブログ情報", "reblog_info"), ("ノート情報", "notes_info"),
    ("取得開始投稿ID", "since_id"), ("ノート形式", "notes_mode"), ("通知種類", "notification_types"),
    ("通知集約", "rollups"), ("除外投稿ID", "omit_post_ids"),
    ("取得開始位置", "offset"), ("前の投稿ID", "before_id"),
    ("取得境界", "before"), ("ページ番号", "page"),
    ("候補ID", "candidate_id"), ("企画ID", "campaign_id"),
    ("取消操作", "engagement_action"), ("通知ID", "event_id"),
    ("紹介者", "referrer_id"), ("投稿ID", "source_post_id"),
    ("共有先", "destination"), ("メンバー", "member_id"),
    ("段階人数", "threshold"), ("当選人数", "winners"),
    ("受取秒数", "claim_seconds"), ("GATE話題", "gate_topic_id"),
    ("予約時刻", "publish_at"), ("予約ID", "schedule_id"),
    ("メディア番号", "media_index"), ("検索語", "query"),
    ("コメント", "comment"), ("対象", "target"), ("本文", "text"),
    ("景品", "prize"), ("締切", "deadline"), ("名前", "name"),
    ("特典", "reward"), ("期間", "period"), ("権利", "rights"),
    ("登録解除", "mode"), ("添付ID", "attachment_ids"),
    ("動画ジョブ", "media_job_ids"), ("適用タグ", "apply"),
)
_NAMES = tuple(sorted([(item.name,item.action_id) for item in CATALOG]+[(op.name, ident) for ident,op in OFFICIAL_OPERATIONS.items()]+[(op[0],ident) for ident,op in CONTROLS.items()]+[("指定ブログのいいね投稿を見る","tumblr_api.blog_likes"),("自分がいいねしたTumblr投稿を見る","tumblr_api.user_likes"),("指定投稿のいいねを解除する","tumblr_api.unlike"),("結果確認の案内を送る","campaign.08"),("期限切れを処理する","campaign.10")], key=lambda item: len(item[0]), reverse=True))


def blank_dialog():
    return {"current": None, "fields": {}, "queue": [], "paused": False,
            "choices": None, "goal_set": ()}


def _action_spans(text):
    """Official names, longest first, preserving the original positions."""
    if not isinstance(text, str) or not text:
        return []
    # Labelled owner data (draft text, prize, candidate IDs, etc.) is
    # not an additional operation, even when it contains a catalog name.
    _, text = _extract_fields(text)
    occupied = [False] * len(text)
    spans = []
    for name, action_id in _NAMES:
        start = 0
        while True:
            index = text.find(name, start)
            if index < 0:
                break
            end = index + len(name)
            if not any(occupied[index:end]):
                spans.append((index, action_id))
                for cursor in range(index, end):
                    occupied[cursor] = True
            start = index + len(name)
    spans.sort()
    return spans


def find_actions(text):
    return [action_id for _, action_id in _action_spans(text)]


def _extract_fields(text):
    if not isinstance(text, str):
        return {}, ""
    masked = text
    found = {}
    for label, key in LABELS:
        pattern = r"[^\n\r]+"
        if key == "target":
            # Explicitly prefixed multiline tag lists remain one data field.
            pattern = r"(?:(?:#|tag:)[^\n\r]*(?:\r?\n[ \t]*(?:#|tag:)[^\n\r]*)*|[^\n\r]+)"
        matches = list(re.finditer(re.escape(label) + r"[ \t]*[:：][ \t]*(" + pattern + ")", masked))
        for match in matches:
            found.setdefault(key, match.group(1).strip())
            masked = masked[:match.start()] + (" " * (match.end() - match.start())) + masked[match.end():]
    return found, masked


def extract(text):
    return _extract_fields(text)[0]


def consultation_request(text):
    """Explicit how-to questions must not dispatch a named operation.
    Inspect only instructions, never labelled owner data.
    """
    _, instruction=_extract_fields(text)
    return bool(re.search(r"(?:方法|やり方|仕方|手順)(?:を|について)?(?:教えて|説明|知りたい|相談)|(?:とは何|とはどう|とは[？?]|どうすれば|どういう仕組み)",instruction))


def unlisted_management_request(text):
    """Keep unsupported account/blog destruction and privilege changes outside the catalog.
    Labelled owner input is data, never a management instruction.
    """
    _, instruction=_extract_fields(text)
    return bool(re.search(
        r"(?:ブログ|アカウント)(?:全体|自体|そのもの)?(?:を|の)?(?:削除|消去|消して|閉鎖)"
        r"|権限(?:を|の)?(?:変更|追加|拡張|昇格|付与|剥奪|削除|解除)",instruction))


def _wanted(action):
    return ALL_FIELDS[action]


def _required(action,fields=None):
    fields=fields or {}
    if action in CONTROLS:
        return required_fields(action,fields)
    if action in OFFICIAL_OPERATIONS:
        return tuple(k for k in ALL_FIELDS[action] if k not in OFFICIAL_OPERATIONS[action].optional)
    multi=action in ("campaign.01","campaign.03") and fields.get("entry_mode") in ("channels","Tumblr・Telegramの条件別")
    return tuple(field for field in _wanted(action)
                 if not (action=="campaign.08" and field=="event_id")
                 and not (action=="campaign.02" and field=="source_draft_id")
                 and field not in ("entry_mode","channel_quantities","reblog_post_id","channel_draw_mode","campaign_title","result_mode")
                 and not (field=="channel_counts" and not multi)
                 and not (field=="winners" and multi))


def _commands(text, spans):
    # Bind each operation to its own explicitly labelled section.
    # A shared label must not silently target a second operation.
    result = []
    for index, (start, action) in enumerate(spans):
        end = spans[index + 1][0] if index + 1 < len(spans) else len(text)
        fields = extract(text[(0 if index == 0 else start):end])
        result.append({"action": action, "fields": {k:v for k,v in fields.items() if k in _wanted(action)}})
    return result


def advance_dialog(dialog):
    if dialog.get("dependent_plan"):
        from tumblrkit.dependent_plan import advance
        advance(dialog)
        return
    item = dialog["queue"].pop(0)
    if isinstance(item, str):
        dialog["current"], dialog["fields"] = item, {}
    else:
        dialog["current"], dialog["fields"] = item["action"], dict(item["fields"])


def ingest(dialog, text):
    """Return active when the utterance belongs to the catalog conversation."""
    spans = _action_spans(text)
    found = [action for _,action in spans]
    extracted = extract(text)
    current = dialog.get("current")
    if current and not found:
        # Accept all explicitly labelled fields for the current operation;
        # do not discard the owner's remaining answers or apply unrelated labels.
        useful = {k: v for k, v in extracted.items() if k in _wanted(current)}
        if useful:
            dialog["fields"].update(useful)
            return "active"
        # A labelled answer for another operation must not become the
        # current operation's free-form value (e.g. body as a candidate ID).
        if extracted:
            return "active"
        missing = [field for field in _required(current,dialog["fields"]) if field not in dialog["fields"]]
        if missing and text.strip():
            value = text.strip()
            if value:
                dialog["fields"][missing[0]] = value
        return "active"
    if not found:
        return "passthrough"
    commands = _commands(text, spans)
    if current and current not in found and not dialog.get("fields"):
        dialog["choices"] = None
        dialog["queue"] = commands
        advance_dialog(dialog)
        return "active"
    if current and current not in found:
        # Only explicitly labelled answers before the next operation belong
        # to the current operation; do not borrow another operation's data.
        prefix = extract(text[:spans[0][0]])
        dialog["fields"].update({k:v for k,v in prefix.items() if k in _wanted(current)})
        dialog["queue"].extend(commands)
        return "active"
    if current:
        index = found.index(current)
        dialog["fields"].update(commands[index]["fields"])
        dialog["queue"].extend(commands[:index] + commands[index+1:])
        return "active"
    dialog["queue"] = commands
    advance_dialog(dialog)
    return "active"


_TIME_FIELDS = ("deadline", "publish_at")
_JST = timezone(timedelta(hours=9), "JST")


def operation_timestamp(value):
    """Absolute, explicitly zoned dates only; retain legacy UNIX seconds."""
    try:
        if type(value) is int or (isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value.strip())):
            stamp = int(value)
        elif isinstance(value, str):
            raw = value.strip()
            japanese = re.fullmatch(
                r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日\s+([0-9]{1,2})時([0-9]{1,2})分\s*(?:JST|日本時間)",
                raw)
            if japanese:
                stamp = int(datetime(*(int(part) for part in japanese.groups()), tzinfo=_JST).timestamp())
            elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", raw):
                stamp = int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
            else:
                raise ValueError
        else:
            raise ValueError
        if stamp < 0:
            raise ValueError
        datetime.fromtimestamp(stamp, _JST)
        return stamp
    except (ValueError, OverflowError, OSError):
        raise ValueError("operation_time_invalid") from None


def step(dialog):
    action = dialog.get("current")
    if not action:
        return {"kind": "done"}
    missing = [field for field in _required(action,dialog["fields"]) if field not in dialog["fields"]]
    name = CONTROLS[action][0] if action in CONTROLS else OFFICIAL_OPERATIONS[action].name if action in OFFICIAL_OPERATIONS else BY_ID[action].name
    if missing:
        question = _ASK.get((action, missing[0]), "「" + name + "」の" + QUESTIONS[missing[0]])
        return {"kind": "ask", "action": action,
                "text": question + "実行はまだしていません。"}
    fields = dict(dialog["fields"])
    for key,value in fields.items():
        limit=16000 if (action=="discovery.06" and key=="target" and isinstance(value,str) and value.startswith(("#","tag:"))) or (action.startswith("tumblr_api.post_") and key=="post_spec") else 2000
        if isinstance(value,str) and len(value)>limit:
            dialog["fields"].pop(key,None)
            return {"kind":"ask","action":action,
                    "text":"入力が長すぎます。内容を切り捨てず、実行を停止しました。"+QUESTIONS[key]}
    details = []
    for field in _TIME_FIELDS:
        if field not in fields:
            continue
        try:
            stamp = operation_timestamp(fields[field])
        except ValueError:
            dialog["fields"].pop(field, None)
            return {"kind": "ask", "action": action,
                    "text": "日時を特定できません。推測で実行しません。" + QUESTIONS[field]}
        fields[field] = str(stamp)
        label = "締切" if field == "deadline" else "予約日時"
        details.append(label + ": " + datetime.fromtimestamp(stamp, _JST).strftime("%Y-%m-%d %H:%M:%S JST"))
    if action in CONTROLS:
        try:
            prepared,description=confirmation(action,fields)
        except ValueError:
            dialog["fields"]={}
            return {"kind":"ask","action":action,"text":"指定した対象または入力値を確認してください。実行していません。"}
        return {"kind":"confirm","action":action,"fields":prepared,"text":description+"確認を押すまで実行しません。"}
    if action in LOCAL_CONFIRM:
        note = ("\n" + "\n".join(details)) if details else ""
        return {"kind": "confirm", "action": action, "fields": fields,
                "text": "「" + name + "」を実行します。" + note + "\n確認を押すまで実行しません。"}
    return {"kind": "run", "action": action, "fields": fields}


def operation_names():
    return ",".join([item.action_id + ":" + item.name for item in CATALOG]+[ident+":"+op.name for ident,op in OFFICIAL_OPERATIONS.items()]+[ident+":"+op[0] for ident,op in CONTROLS.items()])


def operation_field_schema():
    """Use the existing catalog inputs, not a separate AI-only registry."""
    labels={key:label for label,key in LABELS}
    return ";".join(action+"("+",".join(key+"="+labels.get(key,key) for key in fields)+")"
                    for action,fields in ALL_FIELDS.items())


_GOAL_ORDER = ("巡回", "投稿", "キャンペーン", "集計", "メディア")
_GOAL_START = {
    "投稿": "publisher.01",
    "キャンペーン": "campaign.04",
    "集計": "analytics.01",
    "メディア": "media.01",
}
_GOAL_OPTIONS = {
    "巡回": (
        ("フォロワー", "discovery.02"),
        ("フォロー先", "discovery.03"),
        ("フォロー中", "discovery.03"),
        ("新着", "discovery.01"),
        ("タグ", "discovery.05"),
        ("差分", "discovery.07"),
    ),
}
_PLAIN = (
    ("フォロワー", "discovery.02"),
    ("フォロー先", "discovery.03"),
    ("保存候補", "media.01"),
    ("容量", "media.07"),
    ("応募状況", "campaign.04"),
    ("付与履歴", "referral.08"),
    ("未分類", "analytics.10"),
    ("流入", "analytics.09"),
)
_ASK = {
    ("discovery.01", "target"): "どのタグ、またはどのブログを巡回しますか。例: cats。",
    ("discovery.04", "target"): "探すブログ名を書いてください。",
    ("discovery.05", "target"): "探すタグを書いてください。例: cats。",
    ("publisher.01", "text"): "投稿する本文を書いてください。AIで作る場合は、内容を指定して投稿文を書いてと依頼してください。",
    ("campaign.04", "campaign_id"): "状況を見る企画IDを書いてください。",
    ("referral.08", "campaign_id"): "履歴を見る企画IDを書いてください。",
}
_DO = re.compile(r"(して|しろ|してくれ|やれ|お願い|頼む|見せて|見たい|見て|確認して|確認しろ)")
_PARTICLES = frozenset({"を", "は", "が", "に", "で", "と", "も", "から", "して", "しろ", "見て", "新着", "巡回", "タグ"})


SHORTCUT_CHOICES = {
    "巡回": (("登録タグの新着","登録タグを巡回"),("フォロワー","フォロワー"),("フォロー先","フォロー先"),("指定タグ","タグ"),("指定ブログ・新着","新着")),
    "投稿": (("新規投稿文","投稿文をゼロから作る"),("下書きの修正","元文を手直しする"),("Tumblr本体の下書き","Tumblr本体の下書き一覧を見る"),("今すぐ投稿","今すぐ投稿"),("予約投稿","予約投稿"),("予約一覧","Tumblr本体の予約投稿一覧を見る"),("投稿編集","投稿を編集"),("投稿結果","投稿結果を見る")),
    "キャンペーン": (("新規企画","新規企画を作る"),("企画文","企画文を作る"),("応募条件","応募条件を設定"),("応募状況","応募状況を見る"),("抽選","抽選を実行"),("企画結果","企画結果を見る")),
    "集計": (("今日","今日の集計"),("今週","今週の集計"),("今月","今月の集計"),("期間比較","期間比較"),("フォロワー推移","フォロワー推移"),("API利用上限","TumblrのAPI利用上限を見る")),
    "メディア": (("保存候補","保存候補を見る"),("投稿一覧","投稿一覧を見る"),("検索","検索する"),("保存履歴","保存状況を見る"),("保存済み検索","保存済みを探す"),("保存容量","容量を確認")),
}


def choice_prompt(dialog):
    choices = dialog.get("choices")
    if choices == "several":
        names = "、".join(dialog.get("goal_set") or ())
        return "どれを実行しますか。" + names + " のどれか一言で書いてください。"
    if choices == "巡回":
        return "巡回を実行します。どのような巡回をしますか？ 登録タグ、フォロワー、フォロー先、新着を選べます。"
    if choices in SHORTCUT_CHOICES:
        return "「"+choices+"」では何をしますか？ 下の選択肢、または自由な日本語で答えてください。"
    return None


def _goals_in(text, selected):
    if not text and selected:
        return [goal for goal in _GOAL_ORDER if goal in selected]
    if not text:
        return []
    compact = re.sub(r"[\sをはがにでも、。！!？?]+", "", text)
    commands = {
        goal + suffix
        for goal in _GOAL_ORDER
        for suffix in ("", "して", "しろ", "してくれ", "やれ", "お願い", "見せて", "見て", "確認して", "確認しろ", "開始")
    }
    if compact not in commands:
        return []
    return [goal for goal in _GOAL_ORDER if goal in text]


def _option(choices, text):
    if not text:
        return None
    for phrase, action in _GOAL_OPTIONS.get(choices, ()):
        if phrase in text:
            return action
    return None


def _plain(text):
    if not text:
        return None
    # A loose substring must not silently discard the rest of a compound
    # request. Only an isolated alias with a simple read verb is local.
    compact=re.sub(r"\s+","",text).strip("。！!？?")
    for phrase, action in _PLAIN:
        if re.fullmatch(r"(?:今の|現在の|自分の|残りの|Tumblrの)?"+re.escape(phrase)
                        +r"(?:一覧|状態|状況|数|を|が|は|の)*(?:確認(?:して|しろ|する|したい)?|見(?:る|て|せて|たい)|教えて|表示(?:して|する)?|取得(?:して|する)?)?(?:ください)?",compact):
            return action
    return None


def _fields_for(action, text):
    fields = {key: value for key, value in extract(text).items() if key in FIELDS[action]}
    if action in ("discovery.01", "discovery.05") and "target" not in fields:
        tagged = re.search(r"タグ\s*[:：]?\s*([^\s、。]{1,40})", text or "")
        if tagged and tagged.group(1) not in _PARTICLES:
            fields["target"] = tagged.group(1)
    if action == "discovery.01" and "target" not in fields:
        tokens = [part for part in re.split(r"[\s、。]+", text or "") if part and part not in _PARTICLES]
        if len(tokens) == 1 and len(tokens[0]) <= 64:
            fields["target"] = tokens[0]
    return fields


def pick_waiting(dialog, text):
    """Continue a goal question. Return True when the dialog changed."""
    choices = dialog.get("choices")
    if not choices or not text or find_actions(text):
        if find_actions(text):
            dialog["choices"] = None
        return False
    if choices == "several":
        hits = [goal for goal in (dialog.get("goal_set") or ()) if goal in text]
        if len(hits) != 1:
            return False
        dialog["choices"] = None
        dialog["goal_set"] = ()
        return everyday(dialog, hits[0], [hits[0]])
    if choices in SHORTCUT_CHOICES and choices!="巡回":
        matches=[command for label,command in SHORTCUT_CHOICES[choices] if text.strip()==label]
        if len(matches)==1 and find_actions(matches[0]):
            dialog["choices"]=None
            ingest(dialog,matches[0])
            return True
    action = _option(choices, text) or _plain(text)
    if not action:
        return False
    dialog["choices"] = None
    dialog["current"] = action
    dialog["fields"] = _fields_for(action, text)
    return True


def continuation_request(text):
    """Recognize an explicit continuation, not a quoted command or tag name."""
    if not isinstance(text, str):
        return False
    import unicodedata
    value=unicodedata.normalize("NFKC",text.strip())
    return bool(re.fullmatch(
        r"(?:続ける|続けて|続けろ|続けなさい|つづける|つづけて|つづけろ|続行|続行して|続行しろ|続きを取得|続きを取得して|続きを実行して|再開して|再開しろ)(?:ください|くれ|よ|ね)?[。！!]*",
        value))


def tag_registration_request(text):
    """Explicit owner import is local data, never another action or an AI prompt."""
    if not isinstance(text,str):
        return None
    first,sep,rest=text.strip().partition("\n")
    heads={"登録タグを追加":"登録","登録タグを登録":"登録",
           "Tumblrのフォロー中タグを登録":"登録","登録タグを解除":"解除","登録タグを削除":"解除"}
    mode=heads.get(first.strip())
    if mode:
        return mode,rest.strip()
    # Instruction headers are never literal tag names.
    header=re.fullmatch(r"(?:下記|以下|次の|これらの)(?:の)?(?:ハッシュ)?タグ(?:を)?(?:登録|追加|解除|削除)(?:して(?:ください|くれ)?|しろ|する|お願い)?[。！!：:]*",first.strip())
    if header:
        return ("解除" if "解除" in first or "削除" in first else "登録"),rest.strip()
    # Explicit removal of a displayed tag. Keep the literal tag intact,
    # including a possible "tag:" prefix in the stored tag name.
    remove=re.fullmatch(
        r"((?:#|tag:).+?)(?:[ \t]+(?:この|その)タグ(?:は|を)?|[ \t]*を)[ \t]*(?:削除|解除|消去)(?:して(?:ください|くれ)?|しろ|する)?[。！!]*",
        first.strip())
    if remove and not rest.strip():
        return "解除",remove.group(1).strip()
    remove=re.fullmatch(r"((?:#|tag:).+?)(?:[ \t]+(?:この|その)タグ(?:は|を)?|[ \t]*を)[ \t]*消して(?:ください|くれ)?[。！!]*",first.strip())
    if remove and not rest.strip():
        return "解除",remove.group(1).strip()
    # Common direct instructions, not discussion, negation, or a new tool.
    suffix=r"(?:して(?:ください|くれ)?|しろ|する|お願い)?[。！!]*"
    command=r"(?:タグ(?:を)?(?:登録|追加)|登録タグ(?:を)?追加)"
    match=re.fullmatch(command+suffix+r"(?:[ \t:：]+(.+))?",first.strip())
    if match:
        return "登録","\n".join(p for p in (match.group(1) or "",rest) if p).strip()
    match=re.fullmatch(r"(.+?)(?:をタグ(?:に)?登録|を登録|をタグ追加)"+suffix,first.strip())
    if match and (match.group(1).startswith("#") or "タグ" in first):
        return "登録","\n".join(p for p in (match.group(1),rest) if p).strip()
    return None


def bulk_follow_request(text):
    """Only explicit, bounded owner instructions; no inferred automatic follows."""
    if not isinstance(text, str):
        return None
    import unicodedata
    text=unicodedata.normalize("NFKC",text.strip())
    end=r"(?:して(?:ください|くれ|ほしい)?|しろ|お願い(?:します)?|する)?(?:よ|ね)?[。！!]*"
    verb=r"(?:一括(?:で)?|まとめて)?フォロ(?:ー)?"
    # An explicit request for every not-yet-followed blog in the current
    # result is one scoped batch, not a blog name or a new AI request.
    if re.fullmatch(r"(?:(?:今回の|この|その|表示中の|取得済みの)?(?:未フォロ(?:ー)?(?:の)?|(?:まだ)?フォロ(?:ー)?して(?:い)?ない)(?:ところ|所|ブログ|ユーザー|アカウント|対象|候補|もの)?)(?:を|は|だけ)?\s*(?:全部|全件|すべて|全て)?\s*"+verb+end,text):
        return ("all",None)
    if re.fullmatch(r"(?:全部|全件|すべて|全て)(?:を)?\s*"+verb+end,text):
        return ("all",None)
    m=re.fullmatch(r"(.+?)(?:を|は)\s*((?:全部|全件|すべて|全て)\s*)?"+verb+end,text)
    if m:
        target=m.group(1).strip()
        if m.group(2) and not re.fullmatch(r"(?:この|今回の|直近の|さっきの)?(?:巡回結果|表示(?:中|した)?(?:の)?(?:ブログ|候補|結果|投稿)?|候補)(?:の)?(?:全部|全件|すべて|全て)?",target):
            return ("invalid",None)
        if re.fullmatch(r"(?:この|今回の|直近の|さっきの)?(?:巡回結果|表示(?:中|した)?(?:の)?(?:ブログ|候補|結果|投稿)?|候補)(?:の)?(?:全部|全件|すべて|全て)?",target) and (re.search(r"全部|全件|すべて|全て|一括|まとめて",text) or target.endswith("巡回結果")):
            return ("all",None)
        if target in ("全部","全件","すべて","全て"):
            return ("all",None)
        if re.fullmatch(r"(?:選択(?:済み|中|した)|選んだ)(?:の)?(?:ブログ|候補|投稿|もの|対象)?",target):
            return ("selected",None)
        # Numbers refer only to actual numbered results in this conversation.
        if target.endswith("まで"):
            target=target[:-2].strip()
        if re.fullmatch(r"[0-9]+(?:番目|番|件目)?(?:\s*(?:[、,・]|と|から|[〜~\-])\s*[0-9]+(?:番目|番|件目)?)+",target):
            parts=re.split(r"\s*([、,・]|と|から|[〜~\-])\s*",target)
            first=int(re.match(r"[0-9]+",parts[0]).group()) if len(parts[0])<=10 else 0
            numbers=[first]
            previous=first
            for sep,part in zip(parts[1::2],parts[2::2]):
                current=int(re.match(r"[0-9]+",part).group()) if len(part)<=10 else 0
                if not 1<=current<=100000 or not 1<=previous<=100000:
                    return ("invalid",None)
                if sep in ("から","〜","~","-"):
                    if not previous<=current or current-previous>=50:
                        return ("invalid",None)
                    numbers.extend(range(previous+1,current+1))
                else:
                    numbers.append(current)
                previous=current
                if len(numbers)>50:
                    return ("invalid",None)
            return ("numbers",numbers)
        if re.search(r"一括|まとめて",text):
            # Explicit blog names, separated by a list delimiter, are also allowed.
            names=re.split(r"\s*(?:[、,・]|と)\s*",target)
            if 2<=len(names)<=50 and all(re.fullmatch(r"@?[A-Za-z0-9][A-Za-z0-9-]{0,62}",name) for name in names):
                return ("names",[name.lstrip("@").lower() for name in names])
            return ("invalid",None)
    if re.fullmatch(r"(?:一括(?:で)?|まとめて)フォロ(?:ー)?"+end,text):
        return ("selected",None)
    return None


def numbered_engagement_sequence(text):
    """Resolve an explicitly numbered result and ordered positive actions.

    Only whole utterances with a bounded, unambiguous sequence are accepted.
    No target is inferred and no consent is granted here.
    """
    if not isinstance(text,str):return None
    m=re.fullmatch(r"((?:第)?[0-9]{1,3}(?:番目|番|件目))(?:の投稿)?[をの]\s*(.+?)[。！!]*",text.strip())
    if not m:return None
    phrase=m.group(2)
    actions=[];end=0
    names={"フォロ":"engagement.05","フォロー":"engagement.05",
           "リブログ":"engagement.03","いいね":"engagement.01","スキ":"engagement.01","好き":"engagement.01","すき":"engagement.01"}
    for item in re.finditer(r"(フォロー?|リブログ|いいね|スキ|好き|すき)(?:を)?",phrase):
        gap=phrase[end:item.start()]
        if (not actions and gap) or (actions and not re.fullmatch(r"\s*(?:して(?:から)?|と|、)(?:\s*(?:、|その後|続けて|次に|そして))?\s*",gap)):
            return None
        actions.append(names[item.group(1)])
        end=item.end()
    if not 2<=len(actions)<=3 or len(set(actions))!=len(actions) or not re.fullmatch(r"(?:して(?:ください|くれ)?|しろ|お願い(?:します)?|する)",phrase[end:]):
        return None
    return int(re.search(r"[0-9]+",m.group(1)).group()),actions


def single_owner_request(text):
    """Resolve explicitly requested single operations, never inferred bulk writes."""
    if not isinstance(text,str):
        return None
    text=text.strip()
    end=r"(?:して(?:ください|くれ|こい)?|しろ|お願い)[。！!]*"
    for pattern,action in ((r"フォロー(?:を)?解除","tumblr_api.unfollow"),(r"(?:スキ|好き|すき|いいね)(?:を)?(?:解除|取り消し)","tumblr_api.unlike")):
        m=re.fullmatch(r"(?:(.+?)\s*を\s*)?"+pattern+end,text)
        if m:return action,(m.group(1) or "").strip()
    m=re.fullmatch(r"(?:(.+?)\s*を\s*)?フォロ(?:ー)?"+end,text)
    if m:
        return "follow",(m.group(1) or "").strip()
    m=re.fullmatch(r"フォロ(?:ー)?"+end+r"[ \t:：]+(.+)",text)
    if m:
        return "follow",m.group(1).strip()
    m=re.fullmatch(r"フォロ(?:ー)?"+end+r"\s*\n対象[:：]\s*(.+)",text)
    if m:
        return "follow",m.group(1).strip()
    m=re.fullmatch(r"(?:(.+?)の)?(?:本投稿|元の投稿|元投稿|オリジナル投稿)(?:の本文)?(?:を)?(見せて|開いて|見たい|表示して|参照して|取得して|読んで)[。！!]*",text)
    if m:
        return ("original" if m.group(2)=="開いて" else "original_read"),(m.group(1) or "").strip()
    for pattern,action in ((r"(?:いいね|スキ|好き|すき)(?:を)?","engagement.01"),(r"リブログ","engagement.03")):
        m=re.fullmatch(r"(?:(.+?)\s*を\s*)?"+pattern+(r"(?:して(?:ください|くれ|こい)?|付けて(?:ください|くれ)?|しろ|お願い)[。！!]*" if action=="engagement.01" else end),text)
        if m:
            target=(m.group(1) or "").strip()
            if not target or explicit_post_target(target):
                return action,target
    # Exact numbered-post requests use the existing catalog rather than
    # asking the model to invent a candidate ID.
    m=re.fullmatch(r"((?:第)?[0-9]+(?:番目|番|件目))(?:の投稿)?[をの](.+?)[。！!]*",text)
    if m:
        phrase=m.group(2)
        patterns=(
            (r"(?:画像|動画|画像・動画|メディア)(?:を)?(?:見せて|開いて|表示して|閲覧して)","library.02"),
            (r"既読に(?:して|する)","library.03"),
            (r"お気に入りに(?:して|入れて|登録して)","library.04"),
            (r"あとで見るに(?:して|入れて|登録して)","library.05"),
            (r"登録(?:を)?解除して","library.08"),
            (r"画像(?:を)?保存して","media.03"),
            (r"動画(?:を)?(?:MP4で)?保存して","media.02"),
            (r"(?:いいね|スキ|好き|すき)(?:を)?(?:して|付けて)","engagement.01"),
            (r"リブログ(?:して|する)","engagement.03"),
            (r"リブログ下書きにして","engagement.02"),
            (r"(?:投稿の)?反応(?:を)?(?:見せて|確認して|表示して)","analytics.06"),
        )
        for pattern,action in patterns:
            if re.fullmatch(pattern,phrase):
                return action,m.group(1)
    return None


def explicit_blog_target(value):
    """Exact Tumblr blog name or first-party URL; no guessed external targets."""
    from urllib.parse import urlsplit
    if not isinstance(value,str):
        return None
    value=value.strip()
    if value.startswith("@"):
        value=value[1:]
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,62}",value):
        return value.lower()
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,62}\.tumblr\.com",value,re.I):
        return value.split(".")[0].lower()
    try:
        url=urlsplit(value)
        if url.scheme!="https" or url.username or url.password or url.port not in (None,443):
            return None
        host=(url.hostname or "").lower()
        if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.tumblr\.com",host) and host!="www.tumblr.com":
            return host.split(".")[0]
        if host in ("www.tumblr.com","tumblr.com"):
            parts=[p for p in url.path.split("/") if p]
            if parts[:2]==["blog","view"]:
                parts=parts[2:]
            if parts and parts[0] not in ("dashboard","login","search","tagged","settings","explore","blog","register"):
                return explicit_blog_target(parts[0]) if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,62}",parts[0]) else None
    except ValueError:
        pass
    return None


def explicit_post_target(value):
    """Accept only exact first-party Tumblr post links or stable IDs."""
    from urllib.parse import urlsplit
    if not isinstance(value,str):
        return None
    value=value.strip()
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",value):
        return value
    try:
        url=urlsplit(value)
        if url.scheme!="https" or url.username or url.password or url.port not in (None,443):
            return None
        host=(url.hostname or "").lower()
        parts=[p for p in url.path.split("/") if p]
        if host in ("www.tumblr.com","tumblr.com"):
            if parts[:2]==["blog","view"]:
                parts=parts[2:]
            if len(parts)<2:
                return None
            blog,post_id=parts[:2]
        elif re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.tumblr\.com",host) and parts[:1]==["post"] and len(parts)>=2:
            blog,post_id=host.split(".")[0],parts[1]
        else:
            return None
        ident=blog.lower()+":"+post_id
        return ident if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",ident) else None
    except ValueError:
        return None


def registered_patrol(text):
    """「登録されている#を巡回してフォローして」is one concrete request."""
    if not isinstance(text, str) or not text:
        return None
    _, text = _extract_fields(text)
    registered = "登録" in text and ("#" in text or "タグ" in text or "ハッシュ" in text)
    if not (registered and "巡回" in text):
        return None
    return {"follow": "フォロ" in text}


def everyday(dialog, text, goals):
    """Turn 「巡回をしろ」 into a concrete operation or one plain question."""
    if find_actions(text or ""):
        return False
    action = _plain(_extract_fields(text)[1])
    if action and not dialog.get("current"):
        dialog["choices"] = None
        dialog["current"] = action
        dialog["fields"] = _fields_for(action, text or "")
        return True
    hits = _goals_in(text or "", goals or [])
    if not hits or dialog.get("current"):
        return False
    if len(hits) > 1:
        dialog["choices"] = "several"
        dialog["goal_set"] = tuple(hits)
        return True
    goal = hits[0]
    if goal == "巡回":
        dialog["choices"] = "巡回"
        return True
    dialog["choices"] = None
    dialog["current"] = _GOAL_START[goal]
    dialog["fields"] = {}
    return True
