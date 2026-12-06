"""Typed direct reads of relationship and tag pages, separate from patrol state."""
import hashlib
import json
import re
from tumblrkit.official_posts import number
from tumblrkit.tumblr_read import normalize_blog

def tag_query(args):
    tag=args.get("target")
    if not isinstance(tag,str) or not tag.strip() or len(tag)>250 or re.search(r"[\x00-\x1f\x7f]",tag):
        raise ValueError("tumblr_api_tag_invalid")
    tag=tag.strip()
    if tag.startswith("#"):tag=tag[1:].strip()
    if not tag:raise ValueError("tumblr_api_tag_invalid")
    params={"tag":tag,"limit":number(args.get("limit",20),1,20)}
    if "before" in args:params["before"]=number(args["before"],1,253402300799)
    if "post_filter" in args:
        if args["post_filter"] not in ("text","raw"):raise ValueError("tumblr_api_post_filter_invalid")
        params["filter"]=args["post_filter"]
    return params

def result(action,title,data,args,params,store=None):
    def field(v):return v[:500] if isinstance(v,str) else ""
    def view(rows,columns,partial,next_fields,**extra):
        return {"kind":"records","status":"connected","title":title,"columns":columns,
                "rows":rows,"total":len(rows),"partial":partial,"api_page":True,
                "next_fields":next_fields,"operation_id":action,**extra}
    if action!="tumblr_api.tagged":
        key="users" if action=="tumblr_api.blog_followers" else "blogs"
        values=data.get(key) if isinstance(data,dict) else None
        total=data.get("total_"+key) if isinstance(data,dict) else None
        if not isinstance(values,list) or len(values)>params["limit"] or type(total) is not int or total<0:
            raise ValueError("tumblr_api_response_unverified")
        offset=params["offset"]
        if not values and offset<total:raise ValueError("tumblr_api_response_unverified")
        rows=[]
        for item in values:
            if not isinstance(item,dict):raise ValueError("tumblr_api_response_unverified")
            name=normalize_blog(item.get("name"))
            updated=item.get("updated")
            rows.append({"name":name,"title":field(item.get("title")),
                         "date":str(updated) if type(updated) is int and updated>=0 else "",
                         "value":("はい" if item["following"] else "いいえ") if type(item.get("following")) is bool else ""})
        if len({r["name"] for r in rows})!=len(rows):raise ValueError("tumblr_api_response_unverified")
        next_offset=offset+len(rows)
        partial=next_offset<total
        return view(rows,["name","title","date","value"],partial,
                    {**args,"offset":str(next_offset)} if partial and rows else None,provider_total=total)
    if not isinstance(data,list) or len(data)>params["limit"]:
        raise ValueError("tumblr_api_response_unverified")
    from tumblrkit.discovery import DiscoveryEngine
    blocked=store.excluded_blogs() if store else set()
    rows=[];candidates=[];seen=set();stamps=[]
    for item in data:
        if not isinstance(item,dict):raise ValueError("tumblr_api_response_unverified")
        blog=normalize_blog(item.get("blog_name"))
        post=str(item.get("id_string",item.get("id")))
        ident=blog+":"+post
        if not re.fullmatch(r"[1-9][0-9]{0,24}",post) or ident in seen:
            raise ValueError("tumblr_api_response_unverified")
        seen.add(ident)
        stamp=item.get("featured_timestamp",item.get("timestamp"))
        stamps.append(stamp if type(stamp) is int and stamp>0 else None)
        row={"name":post,"title":field(item.get("summary") or item.get("title")),
             "type":field(item.get("type")),"date":field(item.get("date")),
             "status":field(item.get("state"))}
        if item.get("state")=="published":
            row["url"]="https://"+blog+".tumblr.com/post/"+post
            candidate=DiscoveryEngine._post(item,blocked)
            if store and candidate:
                candidates.append(candidate)
                row.update({k:candidate[k] for k in ("blog","candidate_id","title","type","date","thumbnail_url","url")})
        rows.append(row)
    if store and candidates:
        source="official:tagged:"+hashlib.sha256(json.dumps(params,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        blogs=[{"name":b,"url":"https://"+b+".tumblr.com"} for b in sorted({x["blog"] for x in candidates})]
        store.save_page(source,blogs,candidates,0,True)
        for row in rows:
            if row.get("candidate_id") and store.candidate(row["candidate_id"])["state"]!="visible":
                row.pop("candidate_id",None);row.pop("blog",None)
    partial=len(data)==params["limit"]
    cursor=None
    # Timestamp pages cannot prove completeness at equal-time boundaries.
    if partial and all(x is not None for x in stamps) and stamps==sorted(stamps,reverse=True):
        if stamps.count(stamps[-1])==1 and stamps[-1]<params.get("before",253402300800):
            cursor={**args,"before":str(stamps[-1])}
    v=view(rows,["name","title","type","date","status","thumbnail_url","url"],partial,cursor)
    if store:v.update(action="tumblr.discover",replace_result_context=True)
    return v
