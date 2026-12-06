"""Owner-approved Tumblr filter changes with durable ambiguity handling.

No automatic replay of an uncertain change. A repeat request with an
unresolved receipt performs readback only. The shared budget is unchanged.
"""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

from tumblrkit.tumblr_read import API, MAX_REPLY, OfficialTransport, token_from_file
from tumblrkit.official_operations import _owner_identity, _response


FILTER_CHANGES={
    "tumblr_api.filter_tag_add":("filtered_tags",True),
    "tumblr_api.filter_tag_remove":("filtered_tags",False),
    "tumblr_api.filter_content_add":("filtered_content",True),
    "tumblr_api.filter_content_remove":("filtered_content",False),
}


class Rejected(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__("tumblr_filter_http_"+str(code))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("tumblr_filter_redirect_refused")


def validate_target(value,kind="filtered_content"):
    maximum=250 if kind=="filtered_content" else 2000
    if (not isinstance(value,str) or not value.strip() or len(value)>maximum
            or value in (".","..") or any(ord(c)<32 or ord(c)==127 for c in value)):
        raise ValueError("tumblr_filter_target_invalid")
    try:value.encode("utf-8")
    except UnicodeError:raise ValueError("tumblr_filter_target_invalid") from None
    return value


class FilterTransport:
    def change(self,kind,present,value,bearer,budget):
        if kind not in ("filtered_tags","filtered_content") or type(present) is not bool:
            raise ValueError("tumblr_filter_operation_invalid")
        value=validate_target(value,kind)
        path="/v2/user/"+kind
        body=None
        if present:
            body=json.dumps({kind:[value]},ensure_ascii=False).encode("utf-8")
        elif kind=="filtered_tags":
            path+="/"+quote(value,safe="")
        else:
            path+="?"+urlencode({kind:value})
        req=Request(API+path,data=body,method="POST" if present else "DELETE",
                    headers={"Authorization":"Bearer "+bearer,"Content-Type":"application/json",
                             "Accept":"application/json","User-Agent":"TGtumbler-Operation-Assistant/1.0"})
        try:
            with build_opener(_NoRedirect()).open(req,timeout=15) as response:
                status=response.status
                raw=response.read(MAX_REPLY+1)
        except HTTPError as exc:
            if exc.code==429:budget.pause_after_limit()
            if 400<=exc.code<500:raise Rejected(exc.code) from None
            raise ValueError("tumblr_filter_effect_unknown") from None
        except (URLError,OSError,TimeoutError):
            raise ValueError("tumblr_filter_effect_unknown") from None
        expected=201 if present else 200
        if status!=expected or len(raw)>MAX_REPLY:
            raise ValueError("tumblr_filter_effect_unknown")
        try:
            data=json.loads(raw.decode("utf-8"))
        except (UnicodeError,ValueError):
            raise ValueError("tumblr_filter_effect_unknown") from None
        if not isinstance(data,dict) or not isinstance(data.get("meta"),dict) or data["meta"].get("status")!=expected:
            raise ValueError("tumblr_filter_effect_unknown")


def _db(drafts):
    db=drafts._connect()
    db.execute("CREATE TABLE IF NOT EXISTS tumblr_filter_receipts("
               "owner TEXT NOT NULL,kind TEXT NOT NULL,target_hash TEXT NOT NULL,"
               "desired INTEGER NOT NULL,state TEXT NOT NULL,updated INTEGER NOT NULL,"
               "PRIMARY KEY(owner,kind,target_hash))")
    return db


def _read_state(adapter,kind,value,bearer):
    data=_response(adapter,"/v2/user/"+kind,bearer)
    values=data.get(kind) if isinstance(data,dict) else None
    if not isinstance(values,list) or any(not isinstance(x,str) for x in values):
        raise ValueError("tumblr_filter_readback_invalid")
    return value in values


def perform_filter(adapter,action,payload,drafts):
    try:
        return _perform_filter(adapter,action,payload,drafts)
    except (sqlite3.Error,OSError):
        raise ValueError("tumblr_filter_receipt_unavailable") from None


def _perform_filter(adapter,action,payload,drafts):
    if action not in FILTER_CHANGES or not isinstance(payload,dict) or set(payload)!={"target"}:
        raise ValueError("tumblr_filter_operation_invalid")
    kind,desired=FILTER_CHANGES[action]
    value=validate_target(payload["target"],kind)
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
    writer=getattr(adapter,"filter_transport",None)
    if writer is None:
        if budget is None:raise ValueError("operation_not_connected")
        writer=FilterTransport()
    key=(adapter.blog,kind,hashlib.sha256(value.casefold().encode()).hexdigest())
    # Read the outstanding receipt and reserve a bounded operation before network use.
    with closing(_db(drafts)) as db:
        previous=db.execute("SELECT desired,state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone()
    recovery=previous is not None and previous[1] in ("reserved","unknown")
    budget.reserve(2 if recovery else 3)
    bearer=token_provider()
    _owner_identity(adapter,bearer)
    if recovery:
        state=_read_state(adapter,kind,value,bearer)
        if state!=bool(previous[0]):raise ValueError("tumblr_filter_reconcile_required")
        with closing(_db(drafts)) as db,db:
            db.execute("UPDATE tumblr_filter_receipts SET state='verified',updated=? WHERE owner=? AND kind=? AND target_hash=? AND state IN ('reserved','unknown') AND desired=?",
                       (int(time.time()),*key,previous[0]))
        if state!=desired:raise ValueError("tumblr_filter_previous_resolved_request_again")
        return {"verified":True,"external":True,"summary":"前回の変更結果を照合しました。再送していません。"}
    # Atomic reservation prevents a different process sending the same target.
    with closing(_db(drafts)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        current=db.execute("SELECT state FROM tumblr_filter_receipts WHERE owner=? AND kind=? AND target_hash=?",key).fetchone()
        if current and current[0] in ("reserved","unknown"):
            raise ValueError("tumblr_filter_reconcile_required")
        db.execute("INSERT INTO tumblr_filter_receipts VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(owner,kind,target_hash) DO UPDATE SET desired=excluded.desired,state=excluded.state,updated=excluded.updated",
                   (*key,int(desired),"reserved",int(time.time())))
    def mark(state):
        with closing(_db(drafts)) as db,db:
            db.execute("UPDATE tumblr_filter_receipts SET state=?,updated=? WHERE owner=? AND kind=? AND target_hash=? AND desired=?",
                       (state,int(time.time()),*key,int(desired)))
    rejected=None
    try:
        writer.change(kind,desired,value,bearer,budget)
    except Rejected as exc:
        rejected=exc.code
        if rejected!=400:
            mark("rejected")
            raise
    except (ValueError,OSError,TimeoutError):
        mark("unknown")
        raise ValueError("tumblr_filter_effect_unknown") from None
    try:
        actual=_read_state(adapter,kind,value,bearer)
    except (ValueError,OSError,TimeoutError):
        mark("unknown" if rejected is None else "rejected")
        raise ValueError("tumblr_filter_readback_unavailable") from None
    if actual!=desired:
        mark("unknown" if rejected is None else "rejected")
        raise ValueError("tumblr_filter_readback_mismatch")
    mark("verified")
    return {"verified":True,"external":True,
            "summary":"Tumblrのフィルター状態を公式APIで確認しました。"+("既に希望状態です。" if rejected else "変更後の状態を照合済みです。"),
            "view":{"kind":"records","status":"connected","title":"フィルター確認結果",
                    "columns":["name","value"],"rows":[{"name":value,"value":"登録済み" if desired else "解除済み"}],"total":1}}
