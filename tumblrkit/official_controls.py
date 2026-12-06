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
from tumblrkit.tumblr_read import API,MAX_REPLY,OfficialTransport,normalize_blog
from tumblrkit.official_operations import _owner_identity,_response

BLOCK_KIND="blocked_tumblelogs"
BLOCK_ACTIONS=frozenset(("tumblr_api.block_add","tumblr_api.block_remove"))
CONTROLS={
    "tumblr_api.block_add":("指定ブログをブロックする",BLOCK_KIND,True),
    "tumblr_api.block_remove":("指定ブログのブロックを解除する",BLOCK_KIND,False),
    "tumblr_api.filter_tag_add":("Tumblrのタグフィルターを追加する","filtered_tags",True),
    "tumblr_api.filter_tag_remove":("Tumblrのタグフィルターを解除する","filtered_tags",False),
    "tumblr_api.filter_content_add":("Tumblrの内容フィルターを追加する","filtered_content",True),
    "tumblr_api.filter_content_remove":("Tumblrの内容フィルターを解除する","filtered_content",False),
}
FIELDS={key:("target",) for key in CONTROLS}


def target_value(payload,action=None):
    if not isinstance(payload,dict) or set(payload)!={"target"}:
        raise ValueError("filter_input_invalid")
    value=payload["target"]
    if not isinstance(value,str) or not value.strip() or len(value)>250 or re.search(r"[\x00-\x1f\x7f]",value) or value.strip() in (".",".."):
        raise ValueError("filter_input_invalid")
    return normalize_blog(value) if action in BLOCK_ACTIONS else value.strip()


class Rejected(ValueError):
    def __init__(self,code,kind=None):
        self.code=code
        super().__init__(("tumblr_block_http_" if kind==BLOCK_KIND else "tumblr_filter_http_")+str(code))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("filter_write_uncertain")


class FilterWriter:
    """Existing fixed-path owner writer; blocks share the same transport and receipt flow."""
    def __init__(self,owner=None):
        self.owner=owner

    def change(self,key,value,add,bearer,budget):
        if key not in ("filtered_tags","filtered_content",BLOCK_KIND):
            raise ValueError("filter_key_invalid")
        path="/v2/user/"+key
        data=None
        content_type="application/json"
        if key==BLOCK_KIND:
            owner=normalize_blog(self.owner)
            target=normalize_blog(value)
            if owner==target:
                raise ValueError("block_self_invalid")
            path="/v2/blog/"+quote(owner+".tumblr.com",safe="")+"/blocks"
            params=urlencode({"blocked_tumblelog":target+".tumblr.com"})
            content_type="application/x-www-form-urlencoded"
            if add:data=params.encode("ascii")
            else:path+="?"+params
        elif add:
            data=json.dumps({key:[value]},ensure_ascii=False).encode("utf-8")
        elif key=="filtered_tags":
            path+="/"+quote(value,safe="")
        else:
            path+="?"+urlencode({key:value})
        request=Request(API+path,data=data,method="POST" if add else "DELETE",
            headers={"Authorization":"Bearer "+bearer,"Content-Type":content_type,
            "Accept":"application/json","User-Agent":"TGtumbler-Operation-Assistant/1.0"})
        try:
            with build_opener(NoRedirect()).open(request,timeout=15) as response:
                status=response.status
                raw=response.read(MAX_REPLY+1)
        except HTTPError as exc:
            if exc.code==429:budget.pause_after_limit()
            if 400<=exc.code<500:raise Rejected(exc.code,key) from None
            raise ValueError("filter_write_uncertain") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("filter_write_uncertain") from None
        try:
            result=json.loads(raw)
        except (ValueError,UnicodeError):
            raise ValueError("filter_write_uncertain") from None
        if len(raw)>MAX_REPLY or status!=(201 if add else 200) or not isinstance(result,dict) or not isinstance(result.get("meta"),dict) or result["meta"].get("status")!=status:
            raise ValueError("filter_write_uncertain")


def _db(drafts):
    db=drafts._connect()
    db.execute("CREATE TABLE IF NOT EXISTS tumblr_filter_receipts("
               "owner TEXT NOT NULL,kind TEXT NOT NULL,target_hash TEXT NOT NULL,"
               "desired INTEGER NOT NULL,state TEXT NOT NULL,updated INTEGER NOT NULL,"
               "PRIMARY KEY(owner,kind,target_hash))")
    return db


def _read_state(adapter,kind,value,bearer):
    if kind==BLOCK_KIND:
        path="/v2/blog/"+quote(normalize_blog(adapter.blog)+".tumblr.com",safe="")+"/blocks?offset=0&limit=20"
        data=_response(adapter,path,bearer)
        values=data.get(BLOCK_KIND) if isinstance(data,dict) else None
        if not isinstance(values,list) or len(values)>20 or any(not isinstance(x,dict) for x in values):
            raise ValueError("tumblr_block_readback_invalid")
        names={normalize_blog(x.get("name")) for x in values}
        if value in names:return True
        # Absence on a partial page is not proof of unblocking. Do not exceed
        # the existing three-call reservation or follow provider URLs.
        links=data.get("_links")
        if not isinstance(links,dict) or links.get("next"):
            raise ValueError("tumblr_block_readback_incomplete")
        return False
    data=_response(adapter,"/v2/user/"+kind,bearer)
    values=data.get(kind) if isinstance(data,dict) else None
    if not isinstance(values,list) or any(not isinstance(x,str) for x in values):
        raise ValueError("tumblr_filter_readback_invalid")
    return value in values


def perform(adapter,action,payload,drafts):
    try:
        return _perform_filter(adapter,action,payload,drafts)
    except (sqlite3.Error,OSError):
        raise ValueError("tumblr_filter_receipt_unavailable") from None


def _perform_filter(adapter,action,payload,drafts):
    if action not in CONTROLS:raise ValueError("filter_action_invalid")
    name,kind,desired=CONTROLS[action]
    value=target_value(payload,action)
    is_block=kind==BLOCK_KIND
    if adapter is None or drafts is None:
        raise ValueError("operation_not_connected")
    if is_block and value==normalize_blog(adapter.blog):raise ValueError("block_self_invalid")
    publisher=getattr(adapter,"publisher",None)
    token_provider=getattr(publisher,"token_provider",None)
    if not callable(token_provider):
        raise ValueError("tumblr_write_not_connected")
    reader=adapter.transport
    budget=getattr(reader,"budget",None)
    if not callable(getattr(budget,"reserve",None)):
        raise ValueError("tumblr_budget_unavailable")
    writer=getattr(adapter,"filter_writer",None) or FilterWriter(adapter.blog)
    key=(adapter.blog,kind,hashlib.sha256(value.casefold().encode()).hexdigest())
    # Read the outstanding receipt and reserve a bounded operation before network use.
    with closing(_db(drafts)) as db:
        previous=db.execute("SELECT desired,state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone()
    recovery=previous is not None and previous[1] in ("reserved","unknown")
    budget.reserve(2 if recovery else 3)
    bearer=token_provider()
    _owner_identity(adapter,bearer)
    if recovery:
        try:
            state=_read_state(adapter,kind,value,bearer)
        except (ValueError,OSError,TimeoutError):
            if is_block:raise ValueError("tumblr_mutation_uncertain") from None
            raise
        if state!=bool(previous[0]):raise ValueError("tumblr_mutation_uncertain" if is_block else "tumblr_filter_reconcile_required")
        with closing(_db(drafts)) as db,db:
            db.execute("UPDATE tumblr_filter_receipts SET state='verified',updated=? WHERE owner=? AND kind=? AND target_hash=? AND state IN ('reserved','unknown') AND desired=?",
                       (int(time.time()),*key,previous[0]))
        if state!=desired:raise ValueError("tumblr_block_previous_resolved_request_again" if is_block else "tumblr_filter_previous_resolved_request_again")
        return {"verified":True,"external":True,"summary":"前回の変更結果を照合しました。再送していません。"}
    # Atomic reservation prevents a different process sending the same target.
    with closing(_db(drafts)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        current=db.execute("SELECT state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone()
        if current and current[0] in ("reserved","unknown"):
            raise ValueError("tumblr_mutation_uncertain" if is_block else "tumblr_filter_reconcile_required")
        db.execute("INSERT INTO tumblr_filter_receipts VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(owner,kind,target_hash) DO UPDATE SET desired=excluded.desired,state=excluded.state,updated=excluded.updated",
                   (*key,int(desired),"reserved",int(time.time())))
    def mark(state):
        with closing(_db(drafts)) as db,db:
            db.execute("UPDATE tumblr_filter_receipts SET state=?,updated=? WHERE owner=? AND kind=? AND target_hash=? AND desired=?",
                       (state,int(time.time()),*key,int(desired)))
    rejected=None
    try:
        writer.change(kind,value,desired,bearer,budget)
    except Rejected as exc:
        rejected=exc.code
        if rejected!=400 or is_block:
            mark("rejected")
            raise
    except (ValueError,OSError,TimeoutError):
        mark("unknown")
        raise ValueError("tumblr_mutation_uncertain" if is_block else "tumblr_filter_effect_unknown") from None
    try:
        actual=_read_state(adapter,kind,value,bearer)
    except (ValueError,OSError,TimeoutError):
        mark("unknown" if rejected is None else "rejected")
        raise ValueError("tumblr_mutation_uncertain" if is_block else "tumblr_filter_readback_unavailable") from None
    if actual!=desired:
        mark("unknown" if rejected is None else "rejected")
        raise ValueError("tumblr_mutation_uncertain" if is_block else "tumblr_filter_readback_mismatch")
    mark("verified")
    if is_block:
        return {"verified":True,"external":True,"summary":"Tumblrのブロック状態を公式APIで照合しました。",
                "view":{"kind":"records","status":"connected","title":"ブロック確認結果",
                        "columns":["name","value"],"rows":[{"name":value,"value":"ブロック済み" if desired else "解除済み"}],"total":1}}
    return {"verified":True,"external":True,
            "summary":"Tumblrのフィルター状態を公式APIで確認しました。"+("既に希望状態です。" if rejected else "変更後の状態を照合済みです。"),
            "view":{"kind":"records","status":"connected","title":"フィルター確認結果",
                    "columns":["name","value"],"rows":[{"name":value,"value":"登録済み" if desired else "解除済み"}],"total":1}}
