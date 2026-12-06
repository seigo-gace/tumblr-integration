"""Explicit typed official post routes for the configured owner only.

Reuses management receipts and OAuth/budget; never accepts arbitrary paths or
provider keys from model output. Remote uploads via existing media owner remain
a separate authoring path. Provider normalization is fail-closed on readback.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit
from tumblrkit.tumblr_read import normalize_blog
from tumblrkit.official_operations import _response
from tumblrkit.management_execution import execute

ACTIONS={
    "tumblr_api.post_npf_create":("NPF形式でTumblr投稿を作成する",("post_spec",),()),
    "tumblr_api.post_npf_edit":("NPF形式で既存Tumblr投稿を編集する",("target","post_spec"),()),
    "tumblr_api.post_npf_reblog":("NPF形式でTumblr投稿をリブログする",("target","post_spec"),("post_spec",)),
    "tumblr_api.post_legacy_create":("旧形式でTumblr投稿を作成する",("post_spec",),()),
    "tumblr_api.post_legacy_edit":("旧形式で既存Tumblr投稿を編集する",("target","post_spec"),()),
    "tumblr_api.post_legacy_reblog":("旧形式でTumblr投稿をリブログする",("target","post_spec"),("post_spec",)),
    "tumblr_api.post_delete":("指定IDのTumblr投稿を削除する",("target",),()),
}
NPF_COMMON={"content","layout","state","publish_on","date","tags","source_url","send_to_twitter","is_private","slug","interactability_reblog"}
LEGACY_COMMON={"type","state","tags","tweet","date","format","slug","native_inline_images"}
LEGACY_TYPES={
    "text":({"title","body"},{"body"}),
    "photo":({"caption","link","source"},{"source"}),
    "quote":({"quote","source"},{"quote"}),
    "link":({"title","url","description","thumbnail","excerpt","author"},{"url"}),
    "chat":({"title","conversation"},{"conversation"}),
    "audio":({"caption","external_url"},{"external_url"}),
    "video":({"caption","embed"},{"embed"}),
}
BLOCKS={
    "text":{"type","text","subtype","indent_level","formatting"},
    "image":{"type","media","alt_text","caption","attribution","poster","colors"},
    "link":{"type","url","title","description","author","site_name","poster","attribution"},
    "audio":{"type","url","media","provider","title","artist","album","poster","embed_url","embed_html","attribution","metadata"},
    "video":{"type","url","media","provider","poster","embed_url","embed_html","embed_iframe","duration","can_autoplay_on_cellular","attribution","metadata"},
}
def invalid():
    raise ValueError("official_post_spec_invalid")

def text(value,maximum=16000):
    if not isinstance(value,str) or len(value)>maximum or "\x00" in value:invalid()
    return value

def url(value):
    text(value,2048)
    try:p=urlsplit(value)
    except ValueError:invalid()
    if p.scheme not in ("https","http") or not p.hostname or p.username or p.password:invalid()

def integer(value,low,high):
    if type(value) is not int or not low<=value<=high:invalid()

def media(obj,upload=False):
    from tumblrkit.official_post_media import reference
    allowed={"url","type","width","height","cropped","has_original_dimensions"}
    if upload:allowed|={"attachment_id","media_job_id"}
    if not isinstance(obj,dict) or set(obj)-allowed:invalid()
    for k in ("cropped","has_original_dimensions"):
        if k in obj and type(obj[k]) is not bool:invalid()
    ref=reference(obj)
    if ref:
        if not upload or "url" in obj:invalid()
    elif "url" not in obj:invalid()
    else:url(obj["url"])
    if "type" in obj and not re.fullmatch(r"(?:image|audio|video)/[a-zA-Z0-9.+-]+",text(obj["type"],80)):invalid()
    for k in ("width","height"):
        if k in obj:integer(obj[k],1,100000)

def media_list(items,upload=False):
    if not isinstance(items,list) or not items:invalid()
    for item in items:media(item,upload)

def blog_info(obj):
    if not isinstance(obj,dict) or set(obj)-{"uuid","name","url"} or not isinstance(obj.get("uuid"),str) or not re.fullmatch(r"t:[A-Za-z0-9_-]{1,128}",obj["uuid"]):invalid()
    if "name" in obj:normalize_blog(obj["name"])
    if "url" in obj:url(obj["url"])

def attribution(obj):
    if not isinstance(obj,dict):invalid()
    kind=obj.get("type")
    if kind=="link":
        if set(obj)!={"type","url"}:invalid()
    elif kind=="blog":
        if set(obj)-{"type","blog","url"} or "blog" not in obj:invalid()
        blog_info(obj["blog"])
    elif kind=="post":
        if set(obj)!={"type","post","blog","url"}:invalid()
        blog_info(obj["blog"])
        post=obj["post"]
        if not isinstance(post,dict) or set(post)!={"id"}:invalid()
        ident=post["id"]
        if type(ident) not in (str,int) or not re.fullmatch(r"[1-9][0-9]{0,24}",str(ident)):invalid()
    elif kind=="app":
        if set(obj)-{"type","url","app_name","display_text","logo"} or "url" not in obj:invalid()
        for k in ("app_name","display_text"):
            if k in obj:text(obj[k],4096)
        if "logo" in obj:media(obj["logo"])
    else:invalid()
    if "url" in obj:url(obj["url"])

def formatting(items,value):
    if not isinstance(items,list):invalid()
    for item in items:
        if not isinstance(item,dict) or set(item)-{"start","end","type","url","hex","blog"} or not {"start","end","type"}<=set(item):invalid()
        integer(item["start"],0,len(value));integer(item["end"],item["start"]+1,len(value))
        kind=item["type"]
        if kind not in ("bold","italic","strikethrough","small","link","color","mention"):invalid()
        if kind=="link":
            if set(item)!={"start","end","type","url"}:invalid()
            url(item["url"])
        elif kind=="color":
            if set(item)!={"start","end","type","hex"} or not re.fullmatch(r"#[0-9A-Fa-f]{6}",text(item["hex"],7)):invalid()
        elif kind=="mention":
            if set(item)!={"start","end","type","blog"}:invalid()
            blog_info(item["blog"])
        elif set(item)!={"start","end","type"}:invalid()

def provider_metadata(value,depth=0):
    # Provider-specific JSON object, not an executable adapter or arbitrary request.
    # Retain exact JSON types while bounding depth and rejecting non-finite values.
    import math
    if depth>8:invalid()
    if isinstance(value,dict):
        if len(value)>100:invalid()
        for k,v in value.items():
            text(k,128)
            provider_metadata(v,depth+1)
    elif isinstance(value,list):
        if len(value)>100:invalid()
        for v in value:provider_metadata(v,depth+1)
    elif isinstance(value,str):text(value,4096)
    elif type(value) is float:
        if not math.isfinite(value):invalid()
    elif value is not None and type(value) not in (int,bool):invalid()

def content(items):
    if not isinstance(items,list) or len(items)>1000:invalid()
    counts={};mentions=links=native_videos=0
    for block in items:
        if not isinstance(block,dict) or not isinstance(block.get("type"),str) or block["type"] not in BLOCKS or set(block)-BLOCKS[block["type"]]:invalid()
        kind=block["type"]
        counts[kind]=counts.get(kind,0)+1
        if counts[kind]>{"image":30,"link":10,"audio":10,"video":10}.get(kind,1000):invalid()
        if kind=="text":
            value=text(block.get("text"),4096)
            if "subtype" in block and block["subtype"] not in ("heading1","heading2","quirky","quote","indented","chat","ordered-list-item","unordered-list-item"):invalid()
            if "indent_level" in block:integer(block["indent_level"],0,7)
            if "formatting" in block:
                formatting(block["formatting"],value)
                mentions+=sum(x["type"]=="mention" for x in block["formatting"])
                links+=sum(x["type"]=="link" for x in block["formatting"])
                if mentions>50 or links>100:invalid()
        elif kind=="image":media_list(block.get("media"),True)
        elif kind=="link":url(block.get("url"))
        else:
            from tumblrkit.official_post_media import reference
            ref=reference(block.get("media",{}))
            if not ({"media","url"}&set(block)) or (not ref and not block.get("provider")):invalid()
            if "provider" in block and (not isinstance(block["provider"],str) or not block["provider"]):invalid()
            if ref and block.get("provider","tumblr")!="tumblr":invalid()
            if kind=="video" and (ref or block.get("provider")=="tumblr"):
                native_videos+=1
                if native_videos>1:invalid()
            if "media" in block:media(block["media"],True)
        for key in ("url","embed_url"):
            if key in block:url(block[key])
        if "poster" in block:media_list(block["poster"])
        if "attribution" in block:attribution(block["attribution"])
        if "embed_html" in block:text(block["embed_html"])
        if "embed_iframe" in block:
            frame=block["embed_iframe"]
            if not isinstance(frame,dict) or set(frame)!={"url","width","height"}:invalid()
            url(frame["url"])
            integer(frame["width"],1,100000);integer(frame["height"],1,100000)
        for key in ("alt_text","caption","title","description","author","site_name","provider","artist","album"):
            if key in block:text(block[key],4096)
        if "metadata" in block:
            if not isinstance(block["metadata"],dict):invalid()
            provider_metadata(block["metadata"])
        if "colors" in block:
            colors=block["colors"]
            if not isinstance(colors,dict) or len(colors)>100:invalid()
            for key,value in colors.items():
                if not re.fullmatch(r"c[0-9]+",key) or not re.fullmatch(r"(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})",text(value,6)):invalid()
        if "duration" in block:integer(block["duration"],0,2**31-1)
        if "can_autoplay_on_cellular" in block and type(block["can_autoplay_on_cellular"]) is not bool:invalid()

def layout(items,n):
    if not isinstance(items,list):invalid()
    seen=set()
    for item in items:
        if not isinstance(item,dict) or item.get("type")!="rows" or set(item)-{"type","display","truncate_after"}:invalid()
        rows=item.get("display")
        if not isinstance(rows,list):invalid()
        for row in rows:
            if not isinstance(row,dict) or set(row)-{"blocks","mode"} or not isinstance(row.get("blocks"),list) or not row["blocks"]:invalid()
            for index in row["blocks"]:
                integer(index,0,n-1)
                if index in seen:invalid()
                seen.add(index)
            if "mode" in row and row["mode"] not in ({"type":"weighted"},{"type":"carousel"}):invalid()
        if "truncate_after" in item:integer(item["truncate_after"],0,n-1)

def time_value(value,future=False):
    try:
        stamp=datetime.fromisoformat(text(value,64).replace("Z","+00:00"))
        if stamp.tzinfo is None:invalid()
        if not future and stamp>datetime.now(timezone.utc):invalid()
    except (TypeError,ValueError,OverflowError):invalid()

def parse(action,raw):
    if not isinstance(raw,str) or len(raw)>16000:invalid()
    try:body=json.loads(raw)
    except (ValueError,TypeError):invalid()
    if not isinstance(body,dict):invalid()
    npf="_npf_" in action
    reblog=action.endswith("_reblog")
    if npf:
        extra={"hide_trail","exclude_trail_items"} if reblog or action.endswith("_edit") else set()
        if set(body)-NPF_COMMON-extra:invalid()
        if not reblog and "content" not in body:invalid()
        content(body.get("content",[]))
        if not reblog and not body["content"]:invalid()
        if "layout" in body:layout(body["layout"],len(body.get("content",[])))
        if "hide_trail" in body and "exclude_trail_items" in body:invalid()
        if "exclude_trail_items" in body:
            indices=body["exclude_trail_items"]
            if not isinstance(indices,list) or any(type(i) is not int or i<0 for i in indices) or len(set(indices))!=len(indices):invalid()
        if "interactability_reblog" in body and body["interactability_reblog"] not in ("everyone","noone"):invalid()
        if "source_url" in body:url(body["source_url"])
        if "publish_on" in body:
            if body.get("state")!="queue":invalid()
            time_value(body["publish_on"],True)
        for k in ("send_to_twitter","is_private","hide_trail"):
            if k in body and type(body[k]) is not bool:invalid()
        body.setdefault("send_to_twitter",False)
    else:
        kind=body.get("type")
        if reblog:
            if set(body)-LEGACY_COMMON-{"comment"}:invalid()
            if kind is not None and kind not in LEGACY_TYPES:invalid()
            if "comment" in body:text(body["comment"])
        else:
            if not isinstance(kind,str) or kind not in LEGACY_TYPES:invalid()
            optional,required=LEGACY_TYPES[kind]
            if "upload_refs" in body:
                from tumblrkit.official_post_media import reference
                refs=body["upload_refs"]
                if kind not in ("photo","audio","video") or not isinstance(refs,list) or not refs or (kind!="photo" and len(refs)!=1):invalid()
                if any(not isinstance(obj,dict) or not reference(obj) or len(obj)!=1 for obj in refs):invalid()
                if required&set(body):invalid()
                required=set();optional=optional|{"upload_refs"}
            if set(body)-LEGACY_COMMON-optional or not required<=set(body):invalid()
            for k in (optional-{"upload_refs"})&set(body):text(body[k])
            for k in ({"url","thumbnail","link","external_url"}|({"source"} if kind=="photo" else set()))&set(body):url(body[k])
            if kind=="video" and "embed" in body and not body["embed"].lstrip().startswith("<"):url(body["embed"])
        if "format" in body and body["format"] not in ("html","markdown"):invalid()
        if "native_inline_images" in body and type(body["native_inline_images"]) is not bool:invalid()
        body.setdefault("tweet","off")
    if "state" in body and body["state"] not in (("published","draft","queue","private","unapproved") if npf else ("published","draft","queue","private")):invalid()
    for k in ("tags","slug","tweet"):
        if k in body:text(body[k],4096)
    if "date" in body:time_value(body["date"])
    if action.endswith("_edit"):
        if "state" not in body:invalid()
        if npf and body["state"]=="queue" and "publish_on" not in body:invalid()
    else:body.setdefault("state","published")
    return body

def prepare(action,payload):
    if action not in ACTIONS or not isinstance(payload,dict):invalid()
    name,fields,optional=ACTIONS[action]
    if set(payload)-set(fields) or not set(fields)-set(optional)<=set(payload):invalid()
    out={}
    if "target" in fields:
        raw=payload["target"]
        if action.endswith("_reblog"):
            from tumblrkit.conversation import explicit_post_target
            raw=explicit_post_target(raw)
            if not raw:invalid()
        else:
            if not isinstance(raw,str) or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}:)?[1-9][0-9]{0,24}",raw):invalid()
        out["target"]=raw
    if "post_spec" in fields:
        body=parse(action,payload.get("post_spec","{}"))
        out["post_spec"]=json.dumps(body,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    # The entire normalized spec is shown in the existing confirmation UI.
    from tumblrkit.official_post_media import has_uploads
    warning="。添付ファイルを公開する権利を確認して承認してください" if "post_spec" in out and has_uploads(json.loads(out["post_spec"])) else ""
    return out,name+"。接続済み自ブログのみ。対象："+out.get("target","新規")+"。投稿仕様："+out.get("post_spec","削除")+warning+"。"

def _post(adapter,blog,ident,bearer,fmt="npf"):
    data=_response(adapter,"/v2/blog/"+blog+".tumblr.com/posts/"+ident+"?post_format="+fmt,bearer)
    if not isinstance(data,dict) or str(data.get("id_string",data.get("id")))!=ident:invalid()
    observed=data.get("blog_name")
    if observed is None and isinstance(data.get("blog"),dict):observed=data["blog"].get("name")
    if observed!=blog:invalid()
    return data

def preflight(adapter,owner,action,fields,body,bearer):
    if "publish_on" in body and datetime.fromisoformat(body["publish_on"].replace("Z","+00:00"))<=datetime.now(timezone.utc):
        invalid()
    if action.endswith("_reblog"):
        blog,ident=fields["target"].split(":")
        parent=_post(adapter,blog,ident,bearer)
        key=parent.get("reblog_key")
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",key) or parent.get("state")!="published":invalid()
        if "_npf_" in action:
            uuid=parent.get("tumblelog_uuid")
            if not isinstance(uuid,str) or not re.fullmatch(r"t:[A-Za-z0-9_-]{1,128}",uuid):invalid()
            return {**body,"parent_tumblelog_uuid":uuid,"parent_post_id":int(ident),"reblog_key":key}
        return {**body,"id":ident,"reblog_key":key}
    if action.endswith("_edit") or action.endswith("_delete"):
        current=_post(adapter,owner,fields["target"],bearer,"legacy" if "_legacy_" in action else "npf")
        if action.endswith("_edit"):
            # Do not silently publish or unschedule an existing post.
            state=current.get("state")
            if state=="queued":state="queue"
            if "state" not in body and state not in ("published","draft","private","queue","unapproved"):invalid()
            if "state" not in body and state=="queue" and "_npf_" in action and "publish_on" not in body:invalid()
            if "_legacy_" in action:return {**body,"id":fields["target"]}
        return body
    return body

def subset(expected,actual):
    if isinstance(expected,dict):
        return isinstance(actual,dict) and all(k in actual and subset(v,actual[k]) for k,v in expected.items())
    if isinstance(expected,list):
        return isinstance(actual,list) and len(expected)==len(actual) and all(subset(a,b) for a,b in zip(expected,actual))
    return type(expected) is type(actual) and expected==actual

def verify(adapter,owner,action,fields,ident,bearer):
    if action.endswith("_delete"):
        try:_post(adapter,owner,ident,bearer)
        except ValueError as exc:
            if str(exc)=="tumblr_post_unavailable":return {"target":owner+":"+ident}
            raise
        invalid()
    fmt="npf" if "_npf_" in action else "legacy"
    actual=_post(adapter,owner,ident,bearer,fmt)
    body=json.loads(fields["post_spec"])
    if action.endswith("_edit") and ident!=fields["target"]:invalid()
    if action.endswith("_reblog") and str(actual.get("parent_post_id"))!=fields["target"].split(":")[1]:invalid()
    if "state" in body:
        expected=body["state"]
        if actual.get("state") not in (("queue","queued") if expected=="queue" else (expected,)):invalid()
    if "tags" in body and (not isinstance(actual.get("tags"),list) or sorted(actual["tags"])!=sorted(body["tags"].split(",") if body["tags"] else [])):invalid()
    from tumblrkit.official_post_media import has_uploads, verify_uploaded_content
    uploaded=has_uploads(body)
    if fmt=="npf":
        for key in ("content","layout","interactability_reblog","source_url"):
            if key not in body:continue
            if key=="content" and uploaded:
                if not verify_uploaded_content(body[key],actual.get(key),subset):invalid()
            elif not subset(body[key],actual.get(key)):invalid()
    else:
        for key in ("type","title","body","quote","source","url","description","conversation","caption"):
            if key in body and key not in ("source",) and not subset(body[key],actual.get("text" if key=="quote" else key)):invalid()
    # Provider normalizes several optional values; mark those variants as
    # acknowledged unless an independent field can be compared exactly.
    unverifiable=set(body)-({"state","tags","content","layout","interactability_reblog","source_url","send_to_twitter"} if fmt=="npf" else {"state","tags","type","title","body","quote","url","description","conversation","caption","tweet"})
    if "publish_on" in body:
        expected=datetime.fromisoformat(body["publish_on"].replace("Z","+00:00"))
        observed_times=[]
        for key in ("scheduled_publish_time","publish_on"):
            scheduled=actual.get(key)
            try:
                observed=datetime.fromtimestamp(scheduled,timezone.utc) if type(scheduled) is int else datetime.fromisoformat(scheduled.replace("Z","+00:00"))
            except (ValueError,TypeError,AttributeError,OverflowError,OSError):continue
            if observed.tzinfo is None:continue
            if observed!=expected:invalid()
            observed_times.append(observed)
        if observed_times:unverifiable.discard("publish_on")
    if "hide_trail" in body and body["hide_trail"] is True and isinstance(actual.get("trail"),list):
        if actual["trail"]:invalid()
        unverifiable.discard("hide_trail")
    if uploaded:
        if fmt=="legacy":
            kind=body["type"]
            if kind=="photo" and (not isinstance(actual.get("photos"),list) or len(actual["photos"])!=len(body["upload_refs"])):invalid()
            if kind=="audio" and not (actual.get("audio_url") or actual.get("player")):invalid()
            if kind=="video" and not (actual.get("video_url") or actual.get("player")):invalid()
        unverifiable.add("media_bytes")
    if body.get("send_to_twitter") is True or body.get("tweet","off")!="off":unverifiable.add("crosspost")
    result={"target":owner+":"+ident,"view":{"kind":"records","status":"connected","title":"Tumblr投稿結果","columns":["name","status"],"rows":[{"name":ident,"status":actual.get("state","取得済み")}],"total":1}}
    if unverifiable:
        result["effect_verification"]="acknowledged"
        result["summary"]="投稿IDと照合可能な状態を確認しました。一部の指定項目は独立照合できていません。"
    return result

def perform(adapter,action,payload,drafts,writer,rejected_type):
    fields,desc=prepare(action,payload)
    if adapter is None or drafts is None:raise ValueError("operation_not_connected")
    owner=normalize_blog(adapter.blog)
    if "target" in fields and not action.endswith("_reblog") and ":" in fields["target"]:
        blog,ident=fields["target"].split(":")
        if blog!=owner:raise ValueError("oauth_owner_not_verified")
        fields["target"]=ident
    base="/v2/blog/"+owner+".tumblr.com/"
    delete=action.endswith("_delete");edit=action.endswith("_edit");reblog=action.endswith("_reblog")
    body=json.loads(fields["post_spec"]) if not delete else {"id":fields["target"]}
    if delete:path,method,status=base+"post/delete","POST",(200,)
    elif "_legacy_" in action:path,method,status=base+("post/edit" if edit else "post/reblog" if reblog else "post"),"POST",(200,) if edit else (201,)
    else:path,method,status=base+"posts"+("/"+fields["target"] if edit else ""),("PUT" if edit else "POST"),(200,) if edit else (201,)
    scope="post:"+fields["target"] if edit or delete else "post-create:"+hashlib.sha256(json.dumps([action,fields],sort_keys=True).encode()).hexdigest()
    if delete:
        def observe(a,o,act,f,b):
            verify(a,o,act,f,f["target"],b)
            return True
        return execute(adapter,owner,action,fields,desc,(path,method,body,status,scope),observe,drafts,writer,rejected_type,wire_preflight=preflight)
    from tumblrkit.official_post_media import has_uploads, bind_uploads, BoundWriter
    upload=has_uploads(body)
    bound=BoundWriter(writer,legacy="_legacy_" in action)
    def prepare_wire(a,o,act,f,b,bearer):
        b=preflight(a,o,act,f,b,bearer)
        if upload:
            b,bound.files=bind_uploads(a.publisher,b,"_legacy_" in act)
        return b
    return execute(adapter,owner,action,fields,desc,(path,method,body,status,scope),None,drafts,bound,rejected_type,
                   wire_preflight=prepare_wire if upload or edit or reblog or "publish_on" in body else None,
                   wire_preflight_calls=int(edit or reblog),
                   response_observer=lambda a,o,f,i,b:verify(a,o,action,f,i,b))
