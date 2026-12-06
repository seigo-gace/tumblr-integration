"""Owner-confirmed filter settings, with fixed API routes and readback.

The access token is obtained through the existing write-consent boundary.
No user-provided HTTP method, host, authorization or arbitrary JSON.
"""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote,urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler
from tumblrkit.tumblr_read import API,MAX_REPLY,OfficialTransport
from tumblrkit.official_operations import _owner_identity,_response
from tumblrkit import blog_management,community_management,community_admin,official_post_write
MANAGEMENT_ACTIONS={**blog_management.ACTIONS,**community_management.ACTIONS,**community_admin.ACTIONS,**official_post_write.ACTIONS}

FILTER_CONTROLS={
    "tumblr_api.filter_tag_add":("Tumblrのタグフィルターを追加する","filtered_tags",True),
    "tumblr_api.filter_tag_remove":("Tumblrのタグフィルターを解除する","filtered_tags",False),
    "tumblr_api.filter_content_add":("Tumblrの内容フィルターを追加する","filtered_content",True),
    "tumblr_api.filter_content_remove":("Tumblrの内容フィルターを解除する","filtered_content",False),
}
DIRECT_CONTROLS={
    "tumblr_api.unfollow":("指定ブログのフォローを解除する","engagement.follow",None),
    "tumblr_api.unlike":("指定投稿のいいねを解除する","engagement.like",None),
}
CONTROLS={**FILTER_CONTROLS,**DIRECT_CONTROLS,**{key:(spec[0],"management",None) for key,spec in MANAGEMENT_ACTIONS.items()}}
FILTER_ADDS=frozenset(key for key,spec in FILTER_CONTROLS.items() if spec[2])
FIELDS={**{key:("target","filter_values") if key in FILTER_ADDS else ("target",) for key in (*FILTER_CONTROLS,*DIRECT_CONTROLS)},**{key:spec[1] for key,spec in MANAGEMENT_ACTIONS.items()}}
def required_fields(action,fields=None):
    if action in FILTER_ADDS:
        return ("filter_values",) if fields and "filter_values" in fields else ("target",)
    return tuple(k for k in FIELDS[action] if k not in (MANAGEMENT_ACTIONS[action][2] if action in MANAGEMENT_ACTIONS else ()))

def confirmation(action,fields):
    if action in DIRECT_CONTROLS:
        from tumblrkit.conversation import explicit_blog_target,explicit_post_target
        raw=target_value(fields)
        target=(explicit_blog_target if action=="tumblr_api.unfollow" else explicit_post_target)(raw)
        if not target:raise ValueError("engagement_target_invalid")
        return {"target":target},DIRECT_CONTROLS[action][0]+"： "+target+"。公式APIで状態を照合し、必要な場合のみ解除します。"
    if action in blog_management.ACTIONS:return blog_management.prepare(action,fields)
    if action in community_management.ACTIONS:return community_management.prepare(action,fields)
    if action in community_admin.ACTIONS:return community_admin.prepare(action,fields)
    if action in official_post_write.ACTIONS:return official_post_write.prepare(action,fields)
    values,batch=filter_targets(action,fields)
    if batch:
        encoded=json.dumps(values,ensure_ascii=False,separators=(",",":"))
        return {"filter_values":encoded},CONTROLS[action][0]+"： "+encoded+"。この全対象を一括変更します。"
    target=values[0]
    return {"target":target},CONTROLS[action][0]+"： "+target+"。この対象の設定を変更します。"


def target_value(payload):
    if not isinstance(payload,dict) or set(payload)!={"target"}:
        raise ValueError("filter_input_invalid")
    value=payload["target"]
    if not isinstance(value,str) or not value.strip() or len(value)>250 or re.search(r"[\x00-\x1f\x7f]",value) or value.strip() in (".",".."):
        raise ValueError("filter_input_invalid")
    return value.strip()


def filter_targets(action,payload):
    if action in FILTER_ADDS and isinstance(payload,dict) and set(payload)=={"filter_values"}:
        raw=payload["filter_values"]
        if not isinstance(raw,str) or len(raw)>2000:raise ValueError("filter_input_invalid")
        try:items=json.loads(raw)
        except (ValueError,TypeError):raise ValueError("filter_input_invalid") from None
        if not isinstance(items,list) or not items:raise ValueError("filter_input_invalid")
        values=[target_value({"target":value}) for value in items]
        if len({value.casefold() for value in values})!=len(values):
            raise ValueError("filter_input_invalid")
        if action=="tumblr_api.filter_content_add" and len(values)>200:
            raise ValueError("filter_input_invalid")
        return values,True
    return [target_value(payload)],False


class Rejected(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__("tumblr_filter_http_"+str(code))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("filter_write_uncertain")


class FilterWriter:
    def change(self,key,value,add,bearer,budget):
        if key not in ("filtered_tags","filtered_content"):
            raise ValueError("filter_key_invalid")
        path="/v2/user/"+key
        data=None
        if add:
            data=json.dumps({key:value if isinstance(value,list) else [value]},ensure_ascii=False).encode("utf-8")
        elif key=="filtered_tags":
            path+="/"+quote(value,safe="")
        else:
            path+="?"+urlencode({key:value})
        return self.send(path,"POST" if add else "DELETE",data,(201,) if add else (200,),bearer,budget)

    def send_legacy(self,path,method,data,files,expected,bearer,budget):
        if method!="POST" or not re.fullmatch(r"/v2/blog/[a-z0-9-]+\.tumblr\.com/post(?:/edit|/reblog)?",path):
            raise ValueError("management_wire_invalid")
        if files:
            from tumblrkit.official_post_media import legacy_multipart
            encoded,content_type=legacy_multipart(data,files)
        else:
            encoded=urlencode({k:str(v).lower() if type(v) is bool else v for k,v in data.items()}).encode("ascii")
            content_type="application/x-www-form-urlencoded"
        return self.send(path,method,encoded,expected,bearer,budget,content_type)

    def send_npf_media(self,path,method,data,files,expected,bearer,budget):
        if not ((method=="POST" and re.fullmatch(r"/v2/blog/[a-z0-9-]+\.tumblr\.com/posts",path)) or
                (method=="PUT" and re.fullmatch(r"/v2/blog/[a-z0-9-]+\.tumblr\.com/posts/[0-9]{1,25}",path))):
            raise ValueError("management_wire_invalid")
        from tumblrkit.publisher_runtime import PostTransport
        encoded,content_type=PostTransport._multipart(data,files)
        return self.send(path,method,encoded,expected,bearer,budget,content_type)

    def send(self,path,method,data,expected,bearer,budget,content_type="application/json"):
        if not path.startswith("/v2/") or "//" in path or method not in ("POST","PUT","DELETE"):
            raise ValueError("management_wire_invalid")
        if isinstance(data,dict):
            # The community member-removal contract explicitly uses a DELETE JSON body.
            # Other DELETE contracts retain their existing query-parameter encoding.
            member_delete=method=="DELETE" and re.fullmatch(r"/v2/communities/(?:[a-z0-9][a-z0-9_-]{0,99}|t%3A[A-Za-z0-9_-]{1,100})/members/[a-z0-9][a-z0-9-]{0,62}(?:\.tumblr\.com)?",path)
            if method=="DELETE" and not member_delete:
                if data:path+="?"+urlencode({k:str(value).lower() if type(value) is bool else value for k,value in data.items()})
                data=None
            else:data=json.dumps(data,ensure_ascii=False).encode("utf-8")
        request=Request(API+path,data=data,method=method,
            headers={"Authorization":"Bearer "+bearer,"Content-Type":content_type,
            "Accept":"application/json","User-Agent":"TGtumbler-Operation-Assistant/1.0"})
        try:
            with build_opener(NoRedirect()).open(request,timeout=15) as response:
                status=response.status
                raw=response.read(MAX_REPLY+1)
        except HTTPError as exc:
            if exc.code==429:budget.pause_after_limit()
            if 400<=exc.code<500 and exc.code!=408:raise Rejected(exc.code) from None
            raise ValueError("filter_write_uncertain") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("filter_write_uncertain") from None
        try:
            result=json.loads(raw)
        except (ValueError,UnicodeError):
            raise ValueError("filter_write_uncertain") from None
        if len(raw)>MAX_REPLY or status not in expected or not isinstance(result,dict) or not isinstance(result.get("meta"),dict) or result["meta"].get("status")!=status:
            raise ValueError("filter_write_uncertain")
        return result


def _db(drafts):
    db=drafts._connect()
    db.execute("CREATE TABLE IF NOT EXISTS tumblr_filter_receipts("
               "owner TEXT NOT NULL,kind TEXT NOT NULL,target_hash TEXT NOT NULL,"
               "desired INTEGER NOT NULL,state TEXT NOT NULL,updated INTEGER NOT NULL,"
               "PRIMARY KEY(owner,kind,target_hash))")
    return db


def _read_values(adapter,kind,bearer):
    data=_response(adapter,"/v2/user/"+kind,bearer)
    values=data.get(kind) if isinstance(data,dict) else None
    if not isinstance(values,list) or any(not isinstance(x,str) for x in values):
        raise ValueError("tumblr_filter_readback_invalid")
    return set(values)


def _read_state(adapter,kind,value,bearer):
    return value in _read_values(adapter,kind,bearer)


def perform(adapter,action,payload,drafts,engagement=None):
    if action in DIRECT_CONTROLS:
        if engagement is None:raise ValueError("operation_not_connected")
        fields,_=confirmation(action,payload)
        return engagement.undo_explicit(DIRECT_CONTROLS[action][1],fields["target"])
    if action in official_post_write.ACTIONS:
        return official_post_write.perform(adapter,action,payload,drafts,getattr(adapter,"management_writer",None) or FilterWriter(),Rejected)
    if action in community_admin.ACTIONS:
        return community_admin.perform(adapter,action,payload,drafts,getattr(adapter,"management_writer",None) or FilterWriter(),Rejected)
    if action in community_management.ACTIONS:
        return community_management.perform(adapter,action,payload,drafts,getattr(adapter,"management_writer",None) or FilterWriter(),Rejected)
    if action in blog_management.ACTIONS:
        return blog_management.perform(adapter,action,payload,drafts,getattr(adapter,"management_writer",None) or FilterWriter(),Rejected)
    try:
        return _perform_filter(adapter,action,payload,drafts)
    except (sqlite3.Error,OSError):
        raise ValueError("tumblr_filter_receipt_unavailable") from None


def _perform_filter(adapter,action,payload,drafts):
    if action not in FILTER_CONTROLS:raise ValueError("filter_action_invalid")
    name,kind,desired=CONTROLS[action]
    values,batch=filter_targets(action,payload)
    if adapter is None or drafts is None:
        raise ValueError("operation_not_connected")
    publisher=getattr(adapter,"publisher",None)
    token_provider=getattr(publisher,"token_provider",None)
    if not callable(token_provider):
        raise ValueError("tumblr_write_not_connected")
    reader=adapter.transport
    budget=getattr(reader,"budget",None)
    if not callable(getattr(budget,"reserve",None)):
        raise ValueError("tumblr_budget_unavailable")
    writer=getattr(adapter,"filter_writer",None) or FilterWriter()
    keys=[(adapter.blog,kind,hashlib.sha256(value.casefold().encode()).hexdigest()) for value in values]
    # One owner identity check, one provider mutation for the whole request,
    # one state readback; each target shares the existing scalar receipt key.
    with closing(_db(drafts)) as db:
        previous=[db.execute("SELECT desired,state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone() for key in keys]
    recovery=any(row and row[1] in ("reserved","unknown") for row in previous)
    budget.reserve(2 if recovery else 3)
    bearer=token_provider()
    _owner_identity(adapter,bearer)
    if recovery:
        current=_read_values(adapter,kind,bearer)
        unresolved=False
        with closing(_db(drafts)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            for key,value,row in zip(keys,values,previous):
                if not row or row[1] not in ("reserved","unknown"):continue
                if (value in current)!=bool(row[0]):
                    unresolved=True
                    continue
                db.execute("UPDATE tumblr_filter_receipts SET state='verified',updated=? WHERE owner=? AND kind=? AND target_hash=? AND state IN ('reserved','unknown') AND desired=?",
                           (int(time.time()),*key,row[0]))
        if unresolved:raise ValueError("tumblr_filter_reconcile_required")
        if any((value in current)!=desired for value in values):
            raise ValueError("tumblr_filter_previous_resolved_request_again")
        return {"verified":True,"external":True,"summary":"前回の変更結果を照合しました。再送していません。"}
    # Reserve all targets atomically. A scalar request or an overlapping
    # batch cannot race a previously uncertain or in-flight effect.
    with closing(_db(drafts)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        for key in keys:
            current=db.execute("SELECT state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone()
            if current and current[0] in ("reserved","unknown"):
                raise ValueError("tumblr_filter_reconcile_required")
        for key in keys:
            db.execute("INSERT INTO tumblr_filter_receipts VALUES(?,?,?,?,?,?) "
                       "ON CONFLICT(owner,kind,target_hash) DO UPDATE SET desired=excluded.desired,state=excluded.state,updated=excluded.updated",
                       (*key,int(desired),"reserved",int(time.time())))
    def mark(states):
        with closing(_db(drafts)) as db,db:
            for key,state in zip(keys,states):
                db.execute("UPDATE tumblr_filter_receipts SET state=?,updated=? WHERE owner=? AND kind=? AND target_hash=? AND desired=?",
                           (state,int(time.time()),*key,int(desired)))
    rejected=None
    try:
        writer.change(kind,values if batch else values[0],desired,bearer,budget)
    except Rejected as exc:
        rejected=exc.code
        if rejected!=400:
            mark(["rejected"]*len(keys))
            raise
    except (ValueError,OSError,TimeoutError):
        mark(["unknown"]*len(keys))
        raise ValueError("tumblr_filter_effect_unknown") from None
    try:
        actual=_read_values(adapter,kind,bearer)
    except (ValueError,OSError,TimeoutError):
        mark(["unknown" if rejected is None else "rejected"]*len(keys))
        raise ValueError("tumblr_filter_readback_unavailable") from None
    states=["verified" if (value in actual)==desired else "unknown" if rejected is None else "rejected" for value in values]
    mark(states)
    if any(state!="verified" for state in states):raise ValueError("tumblr_filter_readback_mismatch")
    return {"verified":True,"external":True,
            "summary":"Tumblrのフィルター状態を公式APIで確認しました。"+("既に希望状態です。" if rejected else "変更後の状態を照合済みです。"),
            "view":{"kind":"records","status":"connected","title":"フィルター確認結果",
                    "columns":["name","value"],"rows":[{"name":value,"value":"登録済み" if desired else "解除済み"} for value in values],"total":len(values)}}
