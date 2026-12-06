"""Explicit, bounded blog-post queries, using the existing discovery owner.
No arbitrary URL or provider-supplied cursor is followed.
"""
import hashlib
import json
import re
from urllib.parse import urlencode
from tumblrkit.tumblr_read import normalize_blog,media_thumbnail

FIELDS=("target","post_type","post_id","post_tags","limit","offset","before","after","sort","post_format","post_filter","reblog_info","notes_info")
TYPES=frozenset(("text","quote","link","answer","video","audio","photo","chat"))

def number(value,low,high):
    if isinstance(value,str) and re.fullmatch(r"0|[1-9][0-9]{0,24}",value):value=int(value)
    if type(value) is not int or not low<=value<=high:raise ValueError("tumblr_api_number_invalid")
    return value

def boolean(value):
    if type(value) is bool:return str(value).lower()
    if isinstance(value,str) and value in ("true","false"):return value
    raise ValueError("tumblr_api_boolean_invalid")

def query(args):
    limit=number(args.get("limit",20),1,20)
    params={"limit":limit}
    if "before" in args and "offset" in args:raise ValueError("tumblr_api_post_cursor_conflict")
    if "post_id" in args and set(args)&{"offset","before","after","post_tags","post_type"}:
        raise ValueError("tumblr_api_post_id_conflict")
    if "post_type" in args:
        if not isinstance(args["post_type"],str) or args["post_type"] not in TYPES:raise ValueError("tumblr_api_post_type_invalid")
        params["type"]=args["post_type"]
    if "post_id" in args:params["id"]=number(args["post_id"],1,10**25-1)
    if "post_tags" in args:
        raw=args["post_tags"]
        if not isinstance(raw,str) or len(raw)>1000:raise ValueError("tumblr_api_post_tags_invalid")
        try:tags=json.loads(raw) if raw.startswith("[") else [raw]
        except (ValueError,TypeError):raise ValueError("tumblr_api_post_tags_invalid") from None
        if (not isinstance(tags,list) or not 1<=len(tags)<=4 or any(not isinstance(x,str) or not x.strip() or len(x)>250 or re.search(r"[\x00-\x1f\x7f]",x) for x in tags) or len(set(tags))!=len(tags)):
            raise ValueError("tumblr_api_post_tags_invalid")
        if len(tags)==1:params["tag"]=tags[0]
        else:
            for i,tag in enumerate(tags):params["tag["+str(i)+"]"]=tag
    for key in ("before","after"):
        if key in args:params[key]=number(args[key],1,253402300799)
    if "before" in params and "after" in params and params["after"]>=params["before"]:raise ValueError("tumblr_api_post_cursor_conflict")
    if "before" not in args and "post_id" not in args:params["offset"]=number(args.get("offset",0),0,10**12)
    sort=args.get("sort","asc" if "after" in args else "desc")
    if sort not in ("asc","desc"):raise ValueError("tumblr_api_post_sort_invalid")
    params["sort"]=sort
    fmt=args.get("post_format","npf")
    if fmt not in ("npf","legacy"):raise ValueError("tumblr_api_post_format_invalid")
    params["npf"]="true" if fmt=="npf" else "false"
    if "post_filter" in args:
        if args["post_filter"] not in ("text","raw"):raise ValueError("tumblr_api_post_filter_invalid")
        params["filter"]=args["post_filter"]
    for key in ("reblog_info","notes_info"):
        if key in args:params[key]=boolean(args[key])
    return params

def result(data,target,args,params,store=None):
    from tumblrkit.discovery import DiscoveryEngine
    if not isinstance(data,dict) or not isinstance(data.get("blog"),dict) or normalize_blog(data["blog"].get("name"))!=target:
        raise ValueError("tumblr_api_response_unverified")
    posts=data.get("posts")
    if not isinstance(posts,list) or len(posts)>params["limit"]:raise ValueError("tumblr_api_response_unverified")
    if "id" in params and len(posts)!=1:raise ValueError("tumblr_api_response_unverified")
    blocked=store.excluded_blogs() if store else set()
    rows=[];candidates=[];seen=set();unavailable=[]
    for item in posts:
        if not isinstance(item,dict):raise ValueError("tumblr_api_response_unverified")
        raw=item.get("id_string",item.get("id"))
        ident=str(raw) if type(raw) is int or isinstance(raw,str) else ""
        if not re.fullmatch(r"[1-9][0-9]{0,24}",ident) or ident in seen or ("id" in params and ident!=str(params["id"])):
            raise ValueError("tumblr_api_response_unverified")
        seen.add(ident)
        if "blog_name" in item and normalize_blog(item["blog_name"])!=target:raise ValueError("tumblr_api_response_unverified")
        # Only explicit published state enters the existing actionable discovery store.
        # Private or unknown state is display-only and never becomes a candidate.
        def field(v,n=500):return v[:n] if isinstance(v,str) else ""
        thumb,kind=media_thumbnail(item)
        row={"name":ident,"title":field(item.get("summary") or item.get("title")),"type":field(kind or item.get("type"),40),"date":field(item.get("date"),60),"status":field(item.get("state"),40),"thumbnail_url":thumb or ""}
        if type(item.get("note_count")) is int and item["note_count"]>=0:row["value"]=str(item["note_count"])
        if item.get("state")=="published":
            row["url"]="https://"+target+".tumblr.com/post/"+ident
            candidate=DiscoveryEngine._post({**item,"blog_name":target},blocked)
            if store and candidate:
                candidates.append(candidate)
                row.update({k:candidate[k] for k in ("blog","candidate_id","title","type","date","thumbnail_url","url")})
        elif item.get("state") in ("private","draft","queued"):
            unavailable.append(target+":"+ident)
        rows.append(row)
    if store:
        # Only explicit non-public state for an exact observed post invalidates
        # an old discovery candidate. A missing result is never deletion proof.
        for ident in unavailable:store.mark_unavailable(ident)
    if store and candidates:
        source="official:blog_posts:"+hashlib.sha256(json.dumps([target,params],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        store.save_page(source,[{"name":target,"url":"https://"+target+".tumblr.com"}],candidates,0,True)
        # Recheck visibility using the existing authoritative candidate table.
        for row in rows:
            if row.get("candidate_id") and store.candidate(row["candidate_id"])["state"]!="visible":
                row.pop("candidate_id",None);row.pop("blog",None)
    next_fields=None;partial=False
    total=data.get("total_posts")
    total=total if type(total) is int and total>=0 else None
    if "id" not in params and len(posts)==params["limit"]:
        if "offset" in params and (total is None or params["offset"]+len(posts)<total) and params["offset"]+len(posts)<=10**12:
            next_fields={**args,"offset":str(params["offset"]+len(posts))}
        elif "before" in params:
            # Timestamp cursors may omit equal-time posts. Do not claim full
            # coverage or silently advance; an explicit boundary can be supplied.
            partial=True
    if total is not None and "offset" in params and params["offset"]+len(posts)<total and next_fields is None:partial=True
    view={"kind":"records","status":"connected","title":"指定ブログの投稿取得結果","columns":["name","title","type","date","status","value","thumbnail_url","url"],"rows":rows,"total":len(rows),"api_page":True,"operation_id":"tumblr_api.blog_posts","next_fields":next_fields,"partial":partial}
    if store:
        view["action"]="tumblr.discover"
        view["replace_result_context"]=True
    return view
