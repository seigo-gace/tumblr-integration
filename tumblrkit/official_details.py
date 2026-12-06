"""Explicit display projection of documented Tumblr details.

Never serialize provider objects, credentials, invitation capability links,
anonymous email or reblog keys. Preserve long textual fields in ordered chunks
rather than silently dropping the remainder. No new network or write authority.
"""
from urllib.parse import urlsplit

def rows_for(label,value):
    if type(value) is bool:
        return [{"label":label,"value":"はい" if value else "いいえ"}]
    if type(value) is int:
        return [{"label":label,"value":str(value)}]
    if isinstance(value,str):
        chunks=[value[i:i+500] for i in range(0,len(value),500)] or [""]
        return [{"label":label if len(chunks)==1 else label+" "+str(i+1)+"/"+str(len(chunks)),"value":part} for i,part in enumerate(chunks)]
    return []

def add_fields(rows,item,fields):
    for label,key in fields:
        if key in item:rows.extend(rows_for(label,item[key]))

def add_strings(rows,label,items):
    if isinstance(items,list) and all(isinstance(x,str) for x in items):
        for i,item in enumerate(items,1):rows.extend(rows_for(label+" "+str(i),item))

def display_url(value):
    if not isinstance(value,str):return None
    try:
        u=urlsplit(value)
        if u.scheme not in ("http","https") or not u.hostname or u.username or u.password:return None
        # Credential-bearing query strings or fragments are not needed for
        # displaying source metadata; do not leak them into a chat response.
        return u._replace(query="",fragment="").geturl()
    except ValueError:return None

def post_rows(data,fmt):
    rows=[]
    add_fields(rows,data,(("公開状態","state"),("投稿日時","date"),("Unix時刻","timestamp"),
                          ("タイトル","title"),("概要","summary"),("親投稿ID","parent_post_id"),
                          ("投稿者UUID","tumblelog_uuid"),("ノート数","note_count"),("いいね済み","liked"),
                          ("ミュート","muted"),("ミュート終了時刻","mute_end_timestamp")))
    add_strings(rows,"タグ",data.get("tags"))
    for label,key in (("投稿URL","post_url"),("出典URL","source_url")):
        rows.extend(rows_for(label,display_url(data.get(key))))
    if fmt=="legacy":
        add_fields(rows,data,(("本文","body"),("引用","text"),("引用元","source"),("説明","description"),
                              ("会話","conversation"),("キャプション","caption"),("音声タイトル","track_name"),
                              ("アーティスト","artist"),("アルバム","album")))
        return rows
    blocks=data.get("content",[])
    for index,block in enumerate(blocks,1):
        if not isinstance(block,dict):continue
        prefix="ブロック "+str(index)+" "
        for label,key in (("種類","type"),("本文","text"),("書式","subtype"),("代替テキスト","alt_text"),
                          ("キャプション","caption"),("タイトル","title"),("説明","description"),
                          ("作者","author"),("提供元","provider"),("アーティスト","artist"),("アルバム","album")):
            rows.extend(rows_for(prefix+label,block.get(key)))
        rows.extend(rows_for(prefix+"URL",display_url(block.get("url"))))
        media=block.get("media")
        for j,item in enumerate(media if isinstance(media,list) else [media],1):
            if not isinstance(item,dict):continue
            rows.extend(rows_for(prefix+"メディア "+str(j)+" URL",display_url(item.get("url"))))
            add_fields(rows,item,((prefix+"メディア形式","type"),(prefix+"幅","width"),(prefix+"高さ","height")))
    return rows

def community_rows(item,edit):
    rows=[]
    add_fields(rows,item,(("説明","description"),("概要","about"),("公開範囲","visibility"),
        ("メンバー数","member_count"),("オンライン数","members_online_count"),("メンションタグ","mention_tag"),
        ("参加済み","is_member"),("閲覧可能","can_view"),("投稿可能","can_post"),("編集可能","can_edit"),
        ("交流可能","can_interact"),("招待可能","can_invite"),("コメント閲覧可能","can_view_comments"),
        ("投稿数","post_count"),("未読投稿数","unread_post_count"),("作成時刻","created_ts"),
        ("参加方式","join_type"),("定員","population_cap"),("保留中招待数","pending_invitations_count")))
    add_strings(rows,"タグ",item.get("tags"))
    add_strings(rows,"ガイドライン",item.get("guidelines"))
    invitation=item.get("invitation")
    if isinstance(invitation,dict):
        add_fields(rows,invitation,(("招待種類","type"),))
        sender=invitation.get("sender")
        if isinstance(sender,dict):add_fields(rows,sender,(("招待者","name"),))
    if edit:
        add_fields(rows,item,(("ハンドル変更可否","handle_can_change"),("次回変更可能時刻","handle_next_change_ts")))
        settings=item["settings"]
        add_fields(rows,settings,(("招待リンク有効","invite_links_enabled"),))
        if "join_type" not in item:add_fields(rows,settings,(("参加方式","join_type"),))
    return rows
