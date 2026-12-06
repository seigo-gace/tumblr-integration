"""Additional documented Tumblr operations, reusing the existing OAuth reader.

These IDs extend rather than renumber the original 79 catalog IDs. Only
connected, schema-validated operations are exposed to the Assistant. No
arbitrary URL, method or raw provider payload is accepted.
"""
from dataclasses import dataclass
import re
from urllib.parse import quote, urlencode

from tumblrkit.tumblr_read import OfficialTransport, normalize_blog, token_from_file


@dataclass(frozen=True)
class Operation:
    name: str
    path: str
    fields: tuple = ()
    optional: tuple = ()
    response_key: str = ""


OPERATIONS = {
    "tumblr_api.user_info": Operation("Tumblrのアカウント情報を見る", "/v2/user/info"),
    "tumblr_api.limits": Operation("TumblrのAPI利用上限を見る", "/v2/user/limits"),
    "tumblr_api.blog_info": Operation("ブログの詳細情報を見る", "/v2/blog/{blog}/info", ("target",)),
    "tumblr_api.filtered_tags": Operation("Tumblrのフィルター済みタグ一覧を見る", "/v2/user/filtered_tags", response_key="filtered_tags"),
    "tumblr_api.filtered_content": Operation("Tumblrのフィルター済み内容一覧を見る", "/v2/user/filtered_content", response_key="filtered_content"),
    "tumblr_api.queue": Operation("Tumblr本体の予約投稿一覧を見る", "/v2/blog/{owner}/posts/queue", ("offset",), ("offset",), "posts"),
    "tumblr_api.drafts": Operation("Tumblr本体の下書き一覧を見る", "/v2/blog/{owner}/posts/draft", ("before_id",), ("before_id",), "posts"),
    "tumblr_api.blocks": Operation("Tumblrのブロック一覧を見る", "/v2/blog/{owner}/blocks", ("offset",), ("offset",), "blocked_tumblelogs"),
    "tumblr_api.submissions": Operation("Tumblr本体の投稿募集一覧を見る", "/v2/blog/{owner}/posts/submission", ("offset",), ("offset",), "posts"),
    "tumblr_api.communities": Operation("参加中のTumblrコミュニティ一覧を見る", "/v2/communities"),
    "tumblr_api.community_info": Operation("Tumblrコミュニティの詳細を見る", "/v2/communities/{community}", ("target",)),
}
FIELDS = {key: op.fields for key, op in OPERATIONS.items()}


def _response(adapter, path, bearer):
    value = adapter.transport.get(path, bearer)
    if (not isinstance(value, dict) or not isinstance(value.get("meta"), dict)
            or value["meta"].get("status") != 200 or "response" not in value):
        raise ValueError("tumblr_api_response_unverified")
    return value["response"]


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


def perform(adapter, action, payload):
    spec=OPERATIONS.get(action)
    if spec is None or not isinstance(payload,dict) or set(payload)-set(spec.fields) or any(
            k not in payload for k in spec.fields if k not in spec.optional):
        raise ValueError("tumblr_api_input_invalid")
    if adapter is None or not all(hasattr(adapter,k) for k in ("blog","token_file","token_provider","transport")):
        raise ValueError("operation_not_connected")
    owner=normalize_blog(adapter.blog)
    args=dict(payload)
    path=spec.path.replace("{owner}",quote(owner+".tumblr.com",safe=""))
    target=None
    if action=="tumblr_api.blog_info":
        target=normalize_blog(args["target"])
        path=path.replace("{blog}",quote(target+".tumblr.com",safe=""))
    if action=="tumblr_api.community_info":
        target=args["target"]
        if not isinstance(target,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}",target):
            raise ValueError("tumblr_api_community_invalid")
        path=path.replace("{community}",quote(target,safe=""))
    offset=_number(args.get("offset",0)) if "offset" in spec.fields else None
    before=_number(args.get("before_id",0),10**25-1) if "before_id" in spec.fields else None
    params={}
    if offset is not None:
        params["offset"]=offset
        if action in ("tumblr_api.queue","tumblr_api.blocks"):params["limit"]=20
    if before is not None:params["before_id"]=before
    if params:path+="?"+urlencode(params)
    if isinstance(adapter.transport,OfficialTransport):
        adapter.transport.budget.reserve(1 if action=="tumblr_api.user_info" else 2)
    bearer=adapter.token_provider() if adapter.token_provider else token_from_file(adapter.token_file)
    user=_owner_identity(adapter,bearer)
    data=user if action=="tumblr_api.user_info" else _response(adapter,path,bearer)
    view=None
    if action=="tumblr_api.user_info":
        view=_view(spec.name,["label","value"],[_metric("操作対象ブログ",owner),
              _metric("アカウントのフォロー数",data.get("following")),_metric("いいね数",data.get("likes")),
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
    elif action in ("tumblr_api.filtered_tags","tumblr_api.filtered_content"):
        values=data.get(spec.response_key) if isinstance(data,dict) else None
        if not isinstance(values,list) or any(not isinstance(x,str) or len(x)>500 for x in values):
            raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["name"],[{"name":x} for x in values])
    elif action in ("tumblr_api.communities","tumblr_api.community_info"):
        values=data if action=="tumblr_api.communities" else [data]
        if not isinstance(values,list) or any(not isinstance(x,dict) or not isinstance(x.get("name"),str) for x in values):
            raise ValueError("tumblr_api_response_unverified")
        if target is not None and (len(values)!=1 or values[0]["name"]!=target):raise ValueError("tumblr_api_response_unverified")
        view=_view(spec.name,["name","title","value"],[{"name":_field(x["name"]),"title":_field(x.get("title")),
            "value":str(x["member_count"]) if type(x.get("member_count")) is int else "未確認"} for x in values])
    else:
        values=data.get(spec.response_key) if isinstance(data,dict) else None
        if not isinstance(values,list) or any(not isinstance(x,dict) for x in values):
            raise ValueError("tumblr_api_response_unverified")
        result=[]
        for item in values:
            if action=="tumblr_api.blocks":
                if not isinstance(item.get("name"),str):raise ValueError("tumblr_api_response_unverified")
                result.append({"name":_field(item["name"]),"title":_field(item.get("title"))})
                continue
            post=item.get("id_string",item.get("id"))
            if type(post) is int:post=str(post)
            if not isinstance(post,str) or not re.fullmatch(r"[0-9]{1,25}",post):
                raise ValueError("tumblr_api_response_unverified")
            # Never expose anonymous submission emails or reblog keys.
            result.append({"name":post,"title":_field(item.get("summary",item.get("title"))),
                           "type":_field(item.get("type")),"date":_field(item.get("date"))})
        columns=["name","title"] if action=="tumblr_api.blocks" else ["name","title","type","date"]
        # Bounded page, explicit continuation. Do not follow remote links.
        next_fields=None
        if offset is not None and len(values)==20:
            next_fields={"offset":str(offset+20)}
        elif before is not None and values:
            last=result[-1]["name"]
            if int(last)>0 and (not before or int(last)<before):next_fields={"before_id":last}
        view=_view(spec.name,columns,result,api_page=True,
                   next_fields=next_fields,operation_id=action)
    return {"verified":True,"summary":spec.name+"：取得した表示項目 "+str(view["total"])+"件。公式APIの取得結果です。",
            "view":view,"external":True}
