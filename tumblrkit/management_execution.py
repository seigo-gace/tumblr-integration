"""Durable owner-confirmed mutation execution shared by typed management routes.
No user-defined URL, method, credentials, or retry policy enters this layer.
"""
from contextlib import closing
import hashlib
import json
import sqlite3
import time
from tumblrkit.official_operations import _owner_identity

def _db(drafts):
    db=drafts._connect()
    db.execute("CREATE TABLE IF NOT EXISTS tumblr_management_receipts("
               "owner TEXT NOT NULL,scope TEXT NOT NULL,digest TEXT NOT NULL,"
               "state TEXT NOT NULL,updated INTEGER NOT NULL,PRIMARY KEY(owner,scope))")
    # Preserve the original send time across unknown-result recovery.
    # Existing receipts may have no start time; never invent one.
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns={row[1] for row in db.execute("PRAGMA table_info(tumblr_management_receipts)")}
        if "started" not in columns:
            db.execute("ALTER TABLE tumblr_management_receipts ADD COLUMN started INTEGER")
        if "community_uuid" not in columns:
            db.execute("ALTER TABLE tumblr_management_receipts ADD COLUMN community_uuid TEXT")
        if "result_ref" not in columns:
            db.execute("ALTER TABLE tumblr_management_receipts ADD COLUMN result_ref TEXT")
    return db


def _community_scope_tail(scope):
    if scope=="community:rename":return "rename"
    parts=scope.split(":",2)
    return parts[2] if len(parts)==3 and parts[0]=="community" else None


def _uncertain_aliases(db,owner,scope):
    tail=_community_scope_tail(scope)
    if tail is None:return []
    return [(old,uuid) for old,uuid in db.execute(
        "SELECT scope,community_uuid FROM tumblr_management_receipts WHERE owner=? AND state IN ('reserved','unknown')",
        (owner,)) if _community_scope_tail(old)==tail]


def _assert_aliases(db,owner,scope,community_uuid,canonicalizer):
    if not canonicalizer:return
    for old,known in _uncertain_aliases(db,owner,scope):
        if old==scope:
            if known and community_uuid!=known:
                raise ValueError("management_unknown_write_no_replay")
        elif community_uuid:
            # A legacy unknown handle may have been renamed. Without a stable
            # identity do not assume it is a different community.
            if known is None or known==community_uuid:
                raise ValueError("management_unknown_write_no_replay")
        elif known:
            # An alias became uncertain after preflight; no unverified write.
            raise ValueError("management_unknown_write_no_replay")


def execute(adapter,owner,action,fields,desc,route,observer,drafts,writer,rejected_type,ack_result=None,observe_started=False,canonicalizer=None,wire_preflight=None,response_observer=None,wire_preflight_calls=1):
    path,method,body,status,scope=route
    token=getattr(getattr(adapter,"publisher",None),"token_provider",None)
    if not callable(token):raise ValueError("tumblr_write_not_connected")
    budget=getattr(adapter.transport,"budget",None)
    if not callable(getattr(budget,"reserve",None)):raise ValueError("tumblr_budget_unavailable")
    observe=observer is not None
    resolved=False
    community_uuid=None
    observation_fields=fields
    # Resolve opaque UUIDs, or a named request that may alias an uncertain UUID
    # receipt. All identity/read/write calls share one atomic quota reservation.
    if canonicalizer:
        with closing(_db(drafts)) as db:
            needs_resolution=fields["target"].startswith("t:") or any(
                known for _,known in _uncertain_aliases(db,owner,scope))
        if needs_resolution:
            budget.reserve(4 if observe else 3)
            bearer=token()
            _owner_identity(adapter,bearer)
            fields,desc,route,observation_fields,community_uuid=canonicalizer(adapter,owner,action,fields,desc,bearer)
            path,method,body,status,scope=route
            resolved=True
    # A join is the same desired membership effect regardless of credential.
    # Never persist the invite secret, even indirectly as a guessable digest.
    identity_fields={k:v for k,v in fields.items() if k!="invite_hash"} if action=="tumblr_api.community_join" else fields
    digest=hashlib.sha256(json.dumps([action,identity_fields],sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
    key=(owner,scope)
    with closing(_db(drafts)) as db:
        _assert_aliases(db,owner,scope,community_uuid,canonicalizer)
        previous=db.execute("SELECT digest,state,started,result_ref FROM tumblr_management_receipts WHERE owner=? AND scope=?",key).fetchone()
    recovery=previous is not None and previous[1] in ("reserved","unknown")
    if recovery and (previous[0]!=digest or not (observe or (response_observer and previous[3]))):
        raise ValueError("management_unknown_write_no_replay")
    if not resolved:
        budget.reserve(2 if recovery else 2+int(observe or response_observer is not None)+(wire_preflight_calls if wire_preflight else 0))
        bearer=token()
        _owner_identity(adapter,bearer)
    def mark(state):
        with closing(_db(drafts)) as db,db:
            db.execute("UPDATE tumblr_management_receipts SET state=?,updated=? WHERE owner=? AND scope=? AND digest=?",
                       (state,int(time.time()),*key,digest))
    def readback(started):
        if observe_started:
            return observer(adapter,owner,action,observation_fields,bearer,started)
        return observer(adapter,owner,action,observation_fields,bearer)
    if recovery and response_observer:
        try:result=response_observer(adapter,owner,fields,previous[3],bearer)
        except (ValueError,OSError,TimeoutError):
            mark("unknown");raise ValueError("management_readback_unavailable") from None
        mark("acknowledged" if result.get("effect_verification")=="acknowledged" else "verified")
        return {"verified":True,"external":True,"summary":"前回の操作結果を照合しました。再送していません。",**result}
    if recovery:
        try:actual=readback(previous[2])
        except (ValueError,OSError,TimeoutError):
            mark("unknown");raise ValueError("management_readback_unavailable") from None
        if actual is not True:
            mark("unknown");raise ValueError("management_readback_unresolved")
        mark("verified")
        return {"verified":True,"external":True,"summary":"前回の操作結果を照合しました。再送していません。"}
    if wire_preflight:
        body=wire_preflight(adapter,owner,action,fields,body,bearer)
    with closing(_db(drafts)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        _assert_aliases(db,owner,scope,community_uuid,canonicalizer)
        row=db.execute("SELECT state FROM tumblr_management_receipts WHERE owner=? AND scope=?",key).fetchone()
        if row and row[0] in ("reserved","unknown"):raise ValueError("management_unknown_write_no_replay")
        started=int(time.time())
        db.execute("INSERT INTO tumblr_management_receipts(owner,scope,digest,state,updated,started,community_uuid) VALUES(?,?,?,?,?,?,?) "
                   "ON CONFLICT(owner,scope) DO UPDATE SET digest=excluded.digest,state=excluded.state,updated=excluded.updated,started=excluded.started,community_uuid=excluded.community_uuid,result_ref=NULL",
                   (*key,digest,"reserved",started,started,community_uuid))
    try:
        written=writer.send(path,method,body,status,bearer,budget)
    except rejected_type:
        mark("rejected");raise
    except (ValueError,OSError,TimeoutError):
        mark("unknown");raise ValueError("management_write_uncertain") from None
    if response_observer:
        try:
            raw=written.get("response") if isinstance(written,dict) else None
            ident=raw.get("id") if isinstance(raw,dict) else None
            if ident is None and action=="tumblr_api.post_legacy_edit":
                ident=fields["target"]
            ident=str(ident) if type(ident) in (str,int) else ""
            if not ident.isascii() or not ident.isdecimal() or not 1<=len(ident)<=25 or ident.startswith("0"):
                raise ValueError("management_post_id_invalid")
            with closing(_db(drafts)) as db,db:
                db.execute("UPDATE tumblr_management_receipts SET result_ref=? WHERE owner=? AND scope=? AND digest=?",(ident,*key,digest))
            result=response_observer(adapter,owner,fields,ident,bearer)
        except (ValueError,OSError,TimeoutError):
            mark("unknown");raise ValueError("management_readback_unavailable") from None
        mark("acknowledged" if result.get("effect_verification")=="acknowledged" else "verified")
        return {"verified":True,"external":True,"summary":desc+"公式APIの状態を照合しました。",**result}
    if observe:
        try:actual=readback(started)
        except (ValueError,OSError,TimeoutError):
            mark("unknown");raise ValueError("management_readback_unavailable") from None
        if actual is not True:
            mark("unknown");raise ValueError("management_readback_unresolved")
        mark("verified")
        return {"verified":True,"external":True,"summary":desc+"公式APIの状態を照合しました。"}
    result={"verified":True,"external":True,"effect_verification":"acknowledged",
            "summary":desc+"公式APIの成功応答を確認しました。独立した状態読戻しは未確認です。"}
    if ack_result is not None:
        try:result.update(ack_result(written))
        except (ValueError,TypeError,KeyError):
            mark("unknown");raise ValueError("management_readback_unavailable") from None
    mark("acknowledged")
    return result


