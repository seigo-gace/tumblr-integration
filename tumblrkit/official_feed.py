"""Project verified published feed items into the existing discovery owner."""
import hashlib
import json
import re
from tumblrkit.tumblr_read import normalize_blog

def connect_candidates(action,items,view,params,store):
    if not store:return
    from tumblrkit.discovery import DiscoveryEngine
    blocked=store.excluded_blogs()
    candidates={}
    for item,row in zip(items,view["rows"]):
        try:blog=normalize_blog(item.get("blog_name"))
        except ValueError:continue
        ident=row["name"]
        if not re.fullmatch(r"[1-9][0-9]{0,24}",ident):continue
        key=blog+":"+ident
        state=item.get("state")
        if state in ("private","draft","queued","queue","submission"):
            store.mark_unavailable(key)
            continue
        if state!="published":continue
        candidate=DiscoveryEngine._post(item,blocked)
        if candidate is None or candidate["candidate_id"]!=key:continue
        candidates[key]=candidate
        row.update({k:candidate[k] for k in ("blog","candidate_id","title","type","date","thumbnail_url","url")})
    if candidates:
        source="official:feed:"+hashlib.sha256(json.dumps([action,params],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        blogs=[{"name":b,"url":"https://"+b+".tumblr.com"} for b in sorted({c["blog"] for c in candidates.values()})]
        store.save_page(source,blogs,list(candidates.values()),0,True)
        for row in view["rows"]:
            ident=row.get("candidate_id")
            if ident and store.candidate(ident)["state"]!="visible":
                row.pop("candidate_id",None);row.pop("blog",None)
    view.update(action="tumblr.discover",replace_result_context=True)
    view["columns"]=list(dict.fromkeys(view["columns"]+["thumbnail_url","url"]))
