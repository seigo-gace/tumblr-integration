"""Additional documented Tumblr operations, reusing the existing OAuth reader.

These IDs extend rather than renumber the original 79 catalog IDs. Only
connected, schema-validated operations are exposed to the Assistant. No
arbitrary URL, method or raw provider payload is accepted.
"""
from dataclasses import dataclass
import re
from urllib.parse import quote, urlencode

from tumblrkit.tumblr_read import OfficialTransport, normalize_blog, token_from_file
from tumblrkit.official_posts import FIELDS as BLOG_POST_FIELDS
from tumblrkit.official_read_options import apply_options, next_cursor, LIKES, NOTES, OFFSET_LIMIT


@dataclass(frozen=True)
class Operation:
    name: str
    path: str
    fields: tuple = ()
    optional: tuple = ()
    response_key: str = ""


OPERATIONS = {
    "tumblr_api.avatar": Operation("ブログのアバターを見る", "/v2/blog/{blog}/avatar/{size}", ("target","size"), ("size",)),
    "tumblr_api.community_timeline": Operation("コミュニティの投稿一覧を見る", "/v2/communities/{community}/timeline", ("target","timeline_type"), ("timeline_type",)),
    "tumblr_api.user_info": Operation("Tumblrのアカウント情報を見る", "/v2/user/info"),
    "tumblr_api.limits": Operation("TumblrのAPI利用上限を見る", "/v2/user/limits"),
    "tumblr_api.blog_info": Operation("ブログの詳細情報を見る", "/v2/blog/{blog}/info", ("target",)),
    "tumblr_api.blog_posts": Operation("指定ブログの投稿を条件指定して取得する", "/v2/blog/{blog}/posts", BLOG_POST_FIELDS, BLOG_POST_FIELDS[1:], "posts"),
    "tumblr_api.filtered_tags": Operation("Tumblrのフィルター済みタグ一覧を見る", "/v2/user/filtered_tags", response_key="filtered_tags"),
    "tumblr_api.filtered_content": Operation("Tumblrのフィルター済み内容一覧を見る", "/v2/user/filtered_content", response_key="filtered_content"),
    "tumblr_api.queue": Operation("Tumblr本体の予約投稿一覧を見る", "/v2/blog/{owner}/posts/queue", ("offset","limit","post_filter"), ("offset","limit","post_filter"), "posts"),
    "tumblr_api.drafts": Operation("Tumblr本体の下書き一覧を見る", "/v2/blog/{owner}/posts/draft", ("before_id","post_filter"), ("before_id","post_filter"), "posts"),
    "tumblr_api.blocks": Operation("Tumblrのブロック一覧を見る", "/v2/blog/{owner}/blocks", ("offset","limit"), ("offset","limit"), "blocked_tumblelogs"),
    "tumblr_api.submissions": Operation("Tumblr本体の投稿募集一覧を見る", "/v2/blog/{owner}/posts/submission", ("offset","post_filter"), ("offset","post_filter"), "posts"),
    "tumblr_api.communities": Operation("参加中のTumblrコミュニティ一覧を見る", "/v2/communities"),
    "tumblr_api.community_info": Operation("Tumblrコミュニティの詳細を見る", "/v2/communities/{community}", ("target","community_context"), ("community_context",)),
    "tumblr_api.blog_likes": Operation("指定ブログのスキ投稿を見る", "/v2/blog/{blog}/likes", ("target","offset","limit","before","after"), ("offset","limit","before","after"), "liked_posts"),
    "tumblr_api.blog_following": Operation("指定ブログのフォロー先を見る", "/v2/blog/{blog}/following", ("target","offset","limit"), ("offset","limit"), "blogs"),
    "tumblr_api.followed_by": Operation("指定ブログからのフォロー状態を見る", "/v2/blog/{owner}/followed_by", ("target",)),
    "tumblr_api.dashboard": Operation("Tumblrダッシュボードの投稿を見る", "/v2/user/dashboard", ("offset","limit","post_type","since_id","reblog_info","notes_info","post_format"), ("offset","limit","post_type","since_id","reblog_info","notes_info","post_format"), "posts"),
    "tumblr_api.user_likes": Operation("自分がスキを付けたTumblr投稿を見る", "/v2/user/likes", ("offset","limit","before","after"), ("offset","limit","before","after"), "liked_posts"),
    "tumblr_api.notifications": Operation("Tumblrの通知履歴を見る", "/v2/blog/{owner}/notifications", ("before","notification_types","rollups","omit_post_ids"), ("before","notification_types","rollups","omit_post_ids"), "notifications"),
    "tumblr_api.notes": Operation("指定投稿のノートを見る", "/v2/blog/{blog}/notes", ("target","before","notes_mode"), ("before","notes_mode"), "notes"),
    "tumblr_api.post": Operation("指定投稿の詳細情報を見る", "/v2/blog/{blog}/posts/{post}", ("target","post_format"), ("post_format",)),
    "tumblr_api.community_members": Operation("コミュニティのメンバー一覧を見る", "/v2/communities/{community}/members", ("target","page","member_filter"), ("page","member_filter"), "members"),
    "tumblr_api.community_invites": Operation("コミュニティの保留中の招待を見る", "/v2/communities/{community}/invitations", ("target","before"), ("before",), "invitations"),
    "tumblr_api.community_invite_status": Operation("自分へのコミュニティ招待を確認する", "/v2/communities/{community}/invitations/{owner}", ("target","member_blog"), ("member_blog",)),
    "tumblr_api.blog_followers": Operation("指定ブログのフォロワーを条件指定して取得する", "/v2/blog/{blog}/followers", ("target","offset","limit"), ("offset","limit"), "users"),
    "tumblr_api.user_following": Operation("自分のフォロー先を条件指定して取得する", "/v2/user/following", ("offset","limit"), ("offset","limit"), "blogs"),
    "tumblr_api.tagged": Operation("タグ投稿を条件指定して取得する", "/v2/tagged", ("target","before","limit","post_filter"), ("before","limit","post_filter")),
}
FIELDS = {key: op.fields for key, op in OPERATIONS.items()}


def _response(adapter, path, bearer):
    value = adapter.transport.get(path, bearer)
    if (not isinstance(value, dict) or not isinstance(value.get("meta"), dict)
            or value["meta"].get("status") != 200 or "response" not in value):
        raise ValueError("tumblr_api_response_unverified")
    return value["response"]


def _community_read_target(value):
    # Tumblr UUIDs are opaque, case-sensitive identifiers, not handles.
    if isinstance(value,str) and re.fullmatch(r"t:[A-Za-z0-9_-]{1,100}",value):
        return value
    if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}",value):
        return value.lower()
    raise ValueError("tumblr_api_community_invalid")


def _number(value, maximum=10**15):
    if isinstance(value,str) and re.fullmatch(r"0|[1-9][0-9]{0,24}",value):
        value=int(value)
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("tumblr_api_number_invalid")
    return value


def _field(value):
    return value[:500] if isinstance(value,str) else ""


def _metric(label, value):
    if type(value) is bool:
        value="はい" if value else "いいえ"
    elif not isinstance(value,(str,int)) or isinstance(value,bool):
        value="未確認"
    return {"label":label,"value":str(value)[:500]}


def _view(title, columns, rows, total=None, **extra):
    return {"kind":"records","status":"connected","title":title,"columns":columns,
            "rows":rows,"total":len(rows) if total is None else total,**extra}


def _owner_identity(adapter, bearer):
    identity=_response(adapter,"/v2/user/info",bearer)
    user=identity.get("user") if isinstance(identity,dict) else None
    blogs=user.get("blogs") if isinstance(user,dict) else None
    if not isinstance(blogs,list) or not any(isinstance(blog,dict) and isinstance(blog.get("name"),str)
            and blog["name"].lower().removesuffix(".tumblr.com")==adapter.blog for blog in blogs):
        raise ValueError("oauth_owner_not_verified")
    return user


def perform(adapter, action, payload, discovery_store=None):
    spec=OPERATIONS.get(action)
    if spec is None or not isinstance(payload,dict) or set(payload)-set(spec.fields) or any(
            k not in payload for k in spec.fields if k not in spec.optional):
        raise ValueError("tumblr_api_input_invalid")
    if adapter is None or not all(hasattr(adapter,k) for k in ("blog","token_file","token_provider","transport")):
        raise ValueError("operation_not_connected")
    if action=="tumblr_api.avatar":
        from tumblrkit.public_avatar import perform as avatar
        return avatar(adapter,payload)
    owner=normalize_blog(adapter.blog)
    args=dict(payload)
    recipient=normalize_blog(args.get("member_blog",owner)) if action=="tumblr_api.community_invite_status" else owner
    path=spec.path.replace("{owner}",quote(recipient+".tumblr.com",safe=""))
    target=None
    post_id=None
    if action in ("tumblr_api.notes","tumblr_api.post"):
        value=args["target"]
        if not isinstance(value,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}:[0-9]{1,25}",value):
            raise ValueError("tumblr_api_post_target_invalid")
        target,post_id=value.split(":")
        path=path.replace("{blog}",quote(target+".tumblr.com",safe="")).replace("{post}",post_id)
    elif action in ("tumblr_api.blog_info","tumblr_api.blog_likes","tumblr_api.blog_following","tumblr_api.followed_by","tumblr_api.blog_posts","tumblr_api.blog_followers"):
        target=normalize_blog(args["target"])
        path=path.replace("{blog}",quote(target+".tumblr.com",safe=""))
    if action.startswith("tumblr_api.community_"):
        target=_community_read_target(args["target"])
        path=path.replace("{community}",quote(target,safe=""))
    offset=_number(args.get("offset",0)) if "offset" in spec.fields else None
    before=_number(args.get("before_id",0),10**25-1) if "before_id" in spec.fields else None
    params={}
    if action=="tumblr_api.tagged":
        from tumblrkit.official_relationships import tag_query
        params=tag_query(args)
    if action=="tumblr_api.community_info" and "community_context" in args:
        if args["community_context"]!="edit":raise ValueError("tumblr_api_context_invalid")
        params["context"]="edit"
    if action=="tumblr_api.community_members" and "member_filter" in args:
        if args["member_filter"] not in ("all","admin","moderator","following","mutual"):
            raise ValueError("tumblr_api_member_filter_invalid")
        params["filter"]=args["member_filter"]
    if action=="tumblr_api.community_timeline":
        kind=args.get("timeline_type","recent")
        if not isinstance(kind,str) or kind not in ("recent","polls","discover"):
            raise ValueError("tumblr_api_timeline_type_invalid")
        params["type"]=kind
    if offset is not None and action in ("tumblr_api.blog_likes","tumblr_api.user_likes") and offset>1000:
        raise ValueError("tumblr_api_offset_limit")
    if "before" in args:
        params["before_timestamp" if action==NOTES else "before"]=_number(args["before"],10**18 if action==NOTES and args.get("notes_mode")=="conversation" else 10**12)
    if "page" in spec.fields:
        page=_number(args.get("page",1),10**6)
        if page<1:raise ValueError("tumblr_api_page_invalid")
        params["page"]=page
    if action=="tumblr_api.followed_by":params["query"]=target
    if action=="tumblr_api.notes":params.update(id=post_id,mode="all")
    if action=="tumblr_api.post":params["post_format"]="npf"
    if offset is not None and action!="tumblr_api.blog_posts":
        params["offset"]=offset
        if action in ("tumblr_api.queue","tumblr_api.blocks","tumblr_api.blog_likes","tumblr_api.blog_following","tumblr_api.dashboard","tumblr_api.user_likes"):params["limit"]=20
    if before is not None:params["before_id"]=before
    if action=="tumblr_api.blog_posts":
        from tumblrkit.official_posts import query
        params=query(args)
    params=apply_options(action,args,params)
    if action in LIKES and ("before" in args or "after" in args):offset=None
    if params:path+="?"+urlencode(params)
    if isinstance(adapter.transport,OfficialTransport):
        adapter.transport.budget.reserve(1 if action=="tumblr_api.user_info" else 2)
    bearer=adapter.token_provider() if adapter.token_provider else token_from_file(adapter.token_file)
    user=_owner_identity(adapter,bearer)
    if action=="tumblr_api.community_invite_status":
        if not any(isinstance(b,dict) and isinstance(b.get("name"),str)
                   and b["name"].lower().removesuffix(".tumblr.com")==recipient for b in user["blogs"]):
            raise ValueError("oauth_owner_not_verified")
    data=user if action=="tumblr_api.user_info" else _response(adapter,path,bearer)
    view=None
    if action=="tumblr_api.user_info":
        view=_view(spec.name,["label","value"],[_metric("操作対象ブログ",owner),
              _metric("アカウントのフォロー数",data.get("following")),_metric("スキ数",data.get("likes")),
              _metric("既定投稿形式",data.get("default_post_format"))])
    elif action=="tumblr_api.limits":
        limits=data.get("user") if isinstance(data,dict) else None
        if not isinstance(limits,dict):raise ValueError("tumblr_api_response_unverified")
        items=[]
        for name,entry in limits.items():
            if not isinstance(name,str) or not isinstance(entry,dict):continue
            if not all(type(entry.get(k)) is int and entry[k]>=0 for k in ("limit","remaining","reset_at")):continue
            if entry["remaining"]>entry["limit"]:continue
            items.append({"name":name[:80],"value":str(entry["remaining"])+"/"+str(entry["limit"]),
                          "date":str(entry["reset_at"])+" (Unix秒)"})
        if not items:raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["name","value","date"],items)
    elif action=="tumblr_api.blog_info":
        blog=data.get("blog") if isinstance(data,dict) else None
        if not isinstance(blog,dict) or blog.get("name")!=target:raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["label","value"],[_metric("ブログ",target),_metric("タイトル",blog.get("title")),
            _metric("投稿数",blog.get("posts")),_metric("フォロー済み",blog.get("followed"))])
    elif action=="tumblr_api.blog_posts":
        from tumblrkit.official_posts import result
        view=result(data,target,args,params,discovery_store)
    elif action in ("tumblr_api.blog_followers","tumblr_api.user_following","tumblr_api.blog_following","tumblr_api.tagged"):
        from tumblrkit.official_relationships import result
        view=result(action,spec.name,data,args,params,discovery_store)
    elif action=="tumblr_api.followed_by":
        followed=data.get("followed_by") if isinstance(data,dict) else None
        if type(followed) is not bool:raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["label","value"],[_metric(target+"からのフォロー",followed)])
    elif action=="tumblr_api.post":
        if not isinstance(data,dict) or str(data.get("id_string",data.get("id")))!=post_id:
            raise ValueError("tumblr_api_response_unverified")
        blog_name=data.get("blog_name")
        if blog_name is not None and normalize_blog(blog_name)!=target:
            raise ValueError("tumblr_api_response_unverified")
        # No authentication keys or full arbitrary raw API responses exposed.
        if params["post_format"]=="npf":
            if not isinstance(data.get("content"),list):raise ValueError("tumblr_api_response_unverified")
            kinds=[b.get("type") for b in data["content"] if isinstance(b,dict) and isinstance(b.get("type"),str)]
        else:
            from tumblrkit.official_posts import TYPES
            if not isinstance(data.get("type"),str) or data["type"] not in TYPES:raise ValueError("tumblr_api_response_unverified")
            kinds=[data["type"]]
        from tumblrkit.official_details import post_rows
        view=_view(spec.name,["label","value"],[_metric("ブログ",target),_metric("投稿ID",post_id),
            _metric("種類",",".join(kinds)),_metric("リブログ許可",data.get("interactability_reblog")),
            _metric("予約時刻",data.get("scheduled_publish_time"))]+post_rows(data,params["post_format"]))
    elif action=="tumblr_api.community_timeline":
        # Beta endpoint documents a standard timeline, not a stable expanded schema.
        # Accept the recognized envelope only; never follow provider-supplied links.
        timeline=data.get("timeline") if isinstance(data,dict) else None
        entries=timeline.get("elements") if isinstance(timeline,dict) else None
        if not isinstance(entries,list):
            raise ValueError("tumblr_api_timeline_unverified")
        rows=[]
        for entry in entries:
            if not isinstance(entry,dict) or entry.get("object_type")!="post":
                raise ValueError("tumblr_api_timeline_unverified")
            post=entry.get("id_string",entry.get("id"))
            if type(post) is int:post=str(post)
            if not isinstance(post,str) or not re.fullmatch(r"[0-9]{1,25}",post):
                raise ValueError("tumblr_api_timeline_unverified")
            rows.append({"name":post,"title":_field(entry.get("summary",entry.get("title"))),
                         "type":_field(entry.get("type")),"date":_field(entry.get("date"))})
        links=timeline.get("_links",data.get("_links"))
        view=_view(spec.name,["name","title","type","date"],rows,
                   partial=bool(isinstance(links,dict) and links.get("next")),
                   api_page=True,next_fields=None,operation_id=action)
    elif action=="tumblr_api.community_invite_status":
        sender=data.get("sender") if isinstance(data,dict) else None
        if not isinstance(sender,dict) or not isinstance(sender.get("name"),str):
            raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["label","value"],[_metric("コミュニティ",target),_metric("受取ブログ",recipient),_metric("招待者",sender["name"])])
    elif action in ("tumblr_api.filtered_tags","tumblr_api.filtered_content"):
        values=data.get(spec.response_key) if isinstance(data,dict) else None
        if not isinstance(values,list) or any(not isinstance(x,str) or len(x)>500 for x in values):
            raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["name"],[{"name":x} for x in values])
    elif action in ("tumblr_api.communities","tumblr_api.community_info"):
        values=data if action=="tumblr_api.communities" else [data]
        if not isinstance(values,list) or any(not isinstance(x,dict) or not isinstance(x.get("name"),str) for x in values):
            raise ValueError("tumblr_api_response_unverified")
        if target is not None:
            if len(values)!=1:raise ValueError("tumblr_api_response_unverified")
            identity=values[0].get("uuid") if target.startswith("t:") else values[0]["name"].lower()
            if identity!=target:raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["name","title","value","uuid"],[{"name":_field(x["name"]),"title":_field(x.get("title")),
            "value":str(x["member_count"]) if type(x.get("member_count")) is int else "未確認",
            "uuid":x["uuid"] if isinstance(x.get("uuid"),str) and re.fullmatch(r"t:[A-Za-z0-9_-]{1,100}",x["uuid"]) else ""} for x in values])
        if action=="tumblr_api.community_info":
            from tumblrkit.official_details import community_rows
            item=values[0]
            edit=args.get("community_context")=="edit"
            if edit and not isinstance(item.get("settings"),dict):raise ValueError("tumblr_api_response_unverified")
            details=community_rows(item,edit)
            if edit:
                rows=[_metric("名称",item["name"]),_metric("タイトル",item.get("title")),_metric("UUID",item.get("uuid"))]+details
                view=_view(spec.name,["label","value"],rows)
            else:
                rows=view["rows"]+[{"name":row["label"],"value":row["value"]} for row in details]
                view=_view(spec.name,["name","title","value","uuid"],rows)
    else:
        values=data.get(spec.response_key) if isinstance(data,dict) else None
        if not isinstance(values,list) or any(not isinstance(x,dict) for x in values):
            raise ValueError("tumblr_api_response_unverified")
        if action in OFFSET_LIMIT and len(values)>params["limit"]:raise ValueError("tumblr_api_response_unverified")
        result=[]
        for item in values:
            if action in ("tumblr_api.blocks","tumblr_api.blog_following","tumblr_api.community_members"):
                if not isinstance(item.get("name"),str):raise ValueError("tumblr_api_response_unverified")
                row={"name":_field(item["name"]),"title":_field(item.get("title"))}
                if action=="tumblr_api.community_members":
                    for key in ("is_admin","is_moderator","is_following_you","followed","is_mutual"):
                        if key in item and type(item[key]) is not bool:raise ValueError("tumblr_api_response_unverified")
                        row[key]="はい" if item.get(key) is True else "いいえ" if item.get(key) is False else "未確認"
                    if "joined_ts" in item and (type(item["joined_ts"]) is not int or item["joined_ts"]<0):
                        raise ValueError("tumblr_api_response_unverified")
                    row["date"]=str(item["joined_ts"]) if "joined_ts" in item else ""
                result.append(row)
                continue
            if action in ("tumblr_api.notifications","tumblr_api.notes"):
                timestamp=item.get("timestamp")
                kind=item.get("type")
                if type(timestamp) is not int or timestamp<0 or not isinstance(kind,str):
                    raise ValueError("tumblr_api_response_unverified")
                row={"type":_field(kind),"date":str(timestamp)+(" (Unix時刻・API値)" if timestamp>10**12 else " (Unix秒)"),
                    "name":_field(item.get("from_tumblelog_name",item.get("blog_name")))}
                if action==NOTES and args.get("notes_mode")=="reblogs_with_tags":
                    tags=item.get("tags")
                    if not isinstance(tags,list) or any(not isinstance(x,str) for x in tags):raise ValueError("tumblr_api_response_unverified")
                    row["title"]=_field(", ".join(tags))
                result.append(row)
                continue
            if action=="tumblr_api.community_invites":
                sender,recipient=item.get("sender"),item.get("recipient")
                stamp=item.get("sent_on")
                if not isinstance(sender,dict) or not isinstance(recipient,dict) or not all(isinstance(x.get("name"),str) for x in (sender,recipient)) or type(stamp) is not int or stamp<0:
                    raise ValueError("tumblr_api_response_unverified")
                result.append({"name":_field(recipient["name"]),"title":_field(sender["name"]),"date":str(stamp)+" (Unix秒)"})
                continue
            post=item.get("id_string",item.get("id"))
            if type(post) is int:post=str(post)
            if not isinstance(post,str) or not re.fullmatch(r"[0-9]{1,25}",post):
                raise ValueError("tumblr_api_response_unverified")
            # Never expose anonymous submission emails or reblog keys.
            result.append({"name":post,"title":_field(item.get("summary",item.get("title"))),
                           "type":_field(item.get("type")),"date":_field(item.get("date"))})
        columns=["name","title"] if action in ("tumblr_api.blocks","tumblr_api.blog_following","tumblr_api.community_members") else ["name","type","date"] if action in ("tumblr_api.notifications","tumblr_api.notes") else ["name","title","date"] if action=="tumblr_api.community_invites" else ["name","title","type","date"]
        # Bounded page, explicit continuation. Never follow an opaque remote URL.
        next_fields=None
        links=data.get("_links")
        has_next=bool(isinstance(links,dict) and links.get("next"))
        partial=has_next
        page_limit=params.get("limit",20)
        if offset is not None and values and (len(values)==page_limit or has_next):
            following=offset+len(values)
            partial=True
            if following<=10**15 and (action not in LIKES or following<=1000):
                next_fields={**args,"offset":str(following)}
        elif before is not None and values:
            last=result[-1]["name"]
            if int(last)>0 and (not before or int(last)<before):next_fields={**args,"before_id":last}
        if action in LIKES and offset is None and has_next:
            key="before" if "before" in args else "after"
            cursor=next_cursor(data,key,args.get(key),ascending=key=="after")
            if cursor is not None:next_fields={**args,key:str(cursor)}
        if action in (NOTES,"tumblr_api.notifications","tumblr_api.community_invites") and values and has_next:
            key="before_timestamp" if action==NOTES else "before"
            micro=action==NOTES and args.get("notes_mode")=="conversation"
            stamp=next_cursor(data,key,args.get("before"),maximum=10**18 if micro else 10**12)
            if stamp is None and not micro:
                candidate=values[-1].get("sent_on" if action=="tumblr_api.community_invites" else "timestamp")
                if type(candidate) is int and candidate>0 and ("before" not in args or candidate<_number(args["before"],10**12)):
                    stamp=candidate
            if stamp is not None:next_fields={**args,"before":str(stamp)}
        if action=="tumblr_api.community_members":
            columns=["name","title","date","is_admin","is_moderator","is_following_you","followed","is_mutual"]
            # The documented response has no total or end marker. A nonempty
            # page cannot prove exhaustion; the empty page terminates scanning.
            if values:
                partial=True
                if page<10**6:next_fields={**args,"target":target,"page":str(page+1)}
        if action in LIKES and offset is not None and "liked_count" in data:
            total=data["liked_count"]
            if type(total) is not int or total<0:raise ValueError("tumblr_api_response_unverified")
            following=offset+len(values)
            if not values and offset<total:raise ValueError("tumblr_api_response_unverified")
            partial=has_next or following<total
            next_fields={**args,"offset":str(following)} if partial and values and following<=1000 else None
        if next_fields is not None:partial=True
        if action==NOTES and args.get("notes_mode")=="reblogs_with_tags":
            columns=["name","type","date","title"]
        if action==NOTES and args.get("notes_mode")=="conversation":
            rollups=data.get("rollup_notes",[])
            if not isinstance(rollups,list):raise ValueError("tumblr_api_response_unverified")
            # Distinguish these from the primary conversation page.
            for item in rollups:
                if not isinstance(item,dict) or not isinstance(item.get("type"),str):raise ValueError("tumblr_api_response_unverified")
                result.append({"name":_field(item.get("blog_name")),"type":"集約："+_field(item["type"]),"date":str(item["timestamp"]) if type(item.get("timestamp")) is int else ""})
        view=_view(spec.name,columns,result,api_page=True,partial=partial,
                   next_fields=next_fields,operation_id=action)
        if action in LIKES or action=="tumblr_api.dashboard":
            from tumblrkit.official_feed import connect_candidates
            connect_candidates(action,values,view,params,discovery_store)
    return {"verified":True,"summary":spec.name+"：取得した表示項目 "+str(view["total"])+"件。公式APIの取得結果です。",
            "view":view,"external":True}
