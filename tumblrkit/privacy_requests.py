"""Statutory privacy requests only, not general support or an AI inbox."""
import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from urllib.parse import parse_qs

from tumblrkit.campaign_contacts import approved_privacy_text
from tumblrkit.campaign_participant import _e, _page, _hidden

PUBLIC="/privacy/request"
STATUS=PUBLIC+"/status"
OWNER="/privacy/requests"
KINDS={
    "operator":"運営主体・安全管理措置・請求手続の確認",
    "disclosure":"個人情報の開示",
    "correction":"訂正・追加・削除",
    "restriction":"利用停止・消去・第三者提供停止",
    "complaint":"個人情報の取扱いに関する苦情",
}
SCHEMA="""CREATE TABLE IF NOT EXISTS privacy_rights_requests (
 id TEXT PRIMARY KEY, receipt_digest TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL, detail TEXT NOT NULL, created_at INTEGER NOT NULL,
 response TEXT, responded_at INTEGER, started_at INTEGER
)"""

def _db(handler):
    db=sqlite3.connect(str(handler.server.draft_store.path),timeout=5)
    try:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute(SCHEMA)
        if "started_at" not in {r[1] for r in db.execute("PRAGMA table_info(privacy_rights_requests)")}:
            db.execute("ALTER TABLE privacy_rights_requests ADD COLUMN started_at INTEGER")
        db.commit()
        return db
    except BaseException:
        db.close()
        raise

def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()

def _text(value,maximum):
    value=value.strip()
    if not 1<=len(value)<=maximum or any(ord(x)<32 and x not in "\n\r\t" for x in value):
        raise ValueError("invalid request")
    return value

def _fields(handler,keys):
    if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
        raise ValueError("invalid request")
    raw=handler._read_body(32768).decode("utf-8",errors="strict")
    data=parse_qs(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=4,errors="strict")
    if set(data)!=set(keys) or any(len(v)!=1 for v in data.values()):
        raise ValueError("invalid request")
    return {k:v[0] for k,v in data.items()}

def _form():
    options="".join('<option value="'+_e(key)+'">'+_e(label)+'</option>' for key,label in KINDS.items())
    return ('<h1>個人情報に関する請求・苦情の受付</h1>'
            '<p>個人情報保護法に関する請求・苦情に限ります。一般的なお問い合わせやキャンペーンの個別サポートは受け付けていません。</p>'
            '<p>対象のキャンペーンと請求内容を必要最小限で記載してください。住所、本人確認書類、パスワード等は入力しないでください。開示等に際して本人確認が必要となる場合があります。</p>'
            '<form method="post" action="'+PUBLIC+'"><label>請求の種類<select name="kind">'+options+'</select></label>'
            '<label>請求内容<textarea name="detail" required maxlength="2000"></textarea></label>'
            '<button>受け付ける</button></form>'
            '<h2>受付後の回答確認</h2><form method="post" action="'+STATUS+'">'
            '<label>受付コード<input name="receipt" required maxlength="43" autocomplete="off"></label>'
            '<button>確認する</button></form><p><a href="/privacy">プライバシーポリシー</a></p>')

def _owner_page(handler,db,selected="all"):
    rows=db.execute("SELECT id,kind,detail,created_at,response,started_at FROM privacy_rights_requests ORDER BY response IS NOT NULL,created_at,id").fetchall()
    body='<h1>個人情報に関する法定請求・苦情</h1><p>運営者専用。受付コードだけでは本人確認になりません。本人確認が必要な開示等は適切に確認してから処理してください。AIへの入力・転記は行わないでください。</p><p><a href="/">操作画面に戻る</a></p>'
    def state(row):
        return "done" if row[4] is not None else "working" if row[5] is not None else "pending"
    tabs=(("all","すべて"),("pending","未対応"),("working","対応中"),("done","対応済み"))
    body+='<nav class="request-tabs" aria-label="請求状態">'+''.join('<a href="'+OWNER+'?state='+key+'"'+(' aria-current="page"' if selected==key else '')+'>'+label+' '+str(sum(1 for r in rows if key=="all" or state(r)==key))+'</a>' for key,label in tabs)+'</nav>'
    rows=[row for row in rows if selected=="all" or state(row)==selected]
    if not rows:body+='<p>受付はありません。</p>'
    for ident,kind,detail,created,response,started in rows:
        stamp=time.strftime("%Y-%m-%d %H:%M UTC",time.gmtime(created))
        current="done" if response is not None else "working" if started is not None else "pending"
        badge={"done":"対応済み","working":"対応中","pending":"未対応"}[current]
        body+='<section class="request-card"><h2>'+_e(KINDS.get(kind,kind))+'</h2><span class="request-badge '+current+'">'+badge+'</span><p>'+_e(stamp)+'</p><p>管理ID：'+_e(ident)+'</p><pre>'+_e(detail)+'</pre>'
        if current=="pending":
            body+='<form method="post" action="'+OWNER+'">'+_hidden("id",ident)+_hidden("action","start")+'<button>対応を開始</button></form>'
        body+='<form method="post" action="'+OWNER+'">'+_hidden("id",ident)+_hidden("action","reply")+'<label>回答<textarea name="response" maxlength="3000" required>'+_e(response or "")+'</textarea></label><button>回答を保存</button></form>'
        if response is not None:
            body+='<form method="post" action="'+OWNER+'">'+_hidden("id",ident)+_hidden("action","delete")+'<label><input type="checkbox" name="confirm" value="yes" required>必要な対応と記録保存の判断が完了した受付を削除する</label><button>削除する</button></form>'
        body+='</section>'
    _page(handler,body)

def _fail(handler,status=400):
    _page(handler,'<h1>手続きを確認できません</h1><p>入力内容を確認してからやり直してください。</p><p><a href="'+PUBLIC+'">受付に戻る</a></p>',status)

def handle_get(handler,parts,authorized):
    if parts.path not in (PUBLIC,OWNER):return False
    if parts.path==OWNER and not authorized(handler):
        handler._unauthorized();return True
    selected="all"
    if parts.query:
        if parts.path!=OWNER or parts.query not in ("state=all","state=pending","state=working","state=done"):
            _fail(handler);return True
        selected=parts.query.split("=",1)[1]
    if parts.path==PUBLIC:
        if approved_privacy_text() is None:
            handler._send(404,"not found\n","text/plain; charset=utf-8")
        else:_page(handler,_form())
        return True
    try:
        with closing(_db(handler)) as db:_owner_page(handler,db,selected)
    except (OSError,sqlite3.Error):_fail(handler,503)
    return True

def handle_post(handler,parts,authorized,same_origin):
    if parts.path not in (PUBLIC,STATUS,OWNER):return False
    if parts.path==OWNER and not authorized(handler):
        handler._unauthorized();return True
    if parts.query or not same_origin(handler):
        _fail(handler,403);return True
    if parts.path!=OWNER and approved_privacy_text() is None:
        handler._send(404,"not found\n","text/plain; charset=utf-8");return True
    try:
        if parts.path==PUBLIC:
            data=_fields(handler,{"kind","detail"})
            kind=data["kind"]
            if kind not in KINDS:raise ValueError("invalid kind")
            detail=_text(data["detail"],2000)
            receipt=secrets.token_urlsafe(32)
            ident=secrets.token_hex(16)
            now=int(time.time())
            with closing(_db(handler)) as db,db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT COUNT(*) FROM privacy_rights_requests WHERE created_at>?",(now-86400,)).fetchone()[0]>=200 or db.execute("SELECT COUNT(*) FROM privacy_rights_requests").fetchone()[0]>=1000:
                    _page(handler,'<h1>受付が混み合っています</h1><p>時間をおいて再度お試しください。</p>',503);return True
                db.execute("INSERT INTO privacy_rights_requests(id,receipt_digest,kind,detail,created_at) VALUES(?,?,?,?,?)",(ident,_digest(receipt),kind,detail,now))
            _page(handler,'<h1>受け付けました</h1><p>以下の受付コードを保存してください。回答確認のために必要です。他の人と共有しないでください。</p><p><code>'+_e(receipt)+'</code></p><p><a href="'+PUBLIC+'">回答確認ページ</a></p>',201)
        elif parts.path==STATUS:
            receipt=_fields(handler,{"receipt"})["receipt"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}",receipt):raise ValueError("invalid receipt")
            with closing(_db(handler)) as db:
                row=db.execute("SELECT response FROM privacy_rights_requests WHERE receipt_digest=?",(_digest(receipt),)).fetchone()
            if row is None:_fail(handler,404)
            else:_page(handler,'<h1>受付結果</h1><p>'+("確認中です。" if row[0] is None else "運営者からの回答")+'</p>'+("" if row[0] is None else '<pre>'+_e(row[0])+'</pre>')+'<p><a href="'+PUBLIC+'">受付に戻る</a></p>')
        else:
            # Both owner actions have three exact fields. Inspect action only
            # after bounded decoding; never accept arbitrary form data.
            if handler.headers.get("Content-Type","").split(";",1)[0].strip().lower()!="application/x-www-form-urlencoded":
                raise ValueError("invalid request")
            raw=handler._read_body(32768).decode("utf-8",errors="strict")
            fields=parse_qs(raw,keep_blank_values=True,strict_parsing=True,max_num_fields=3,errors="strict")
            if any(len(v)!=1 for v in fields.values()):raise ValueError("invalid request")
            data={k:v[0] for k,v in fields.items()}
            ident=data.get("id","")
            if not re.fullmatch(r"[0-9a-f]{32}",ident):raise ValueError("invalid request")
            with closing(_db(handler)) as db,db:
                if set(data)=={"id","action"} and data["action"]=="start":
                    result=db.execute("UPDATE privacy_rights_requests SET started_at=? WHERE id=? AND started_at IS NULL AND response IS NULL",(int(time.time()),ident))
                elif set(data)=={"id","action","response"} and data["action"]=="reply":
                    result=db.execute("UPDATE privacy_rights_requests SET response=?,responded_at=? WHERE id=?",(_text(data["response"],3000),int(time.time()),ident))
                elif set(data)=={"id","action","confirm"} and data["action"]=="delete" and data["confirm"]=="yes":
                    result=db.execute("DELETE FROM privacy_rights_requests WHERE id=? AND response IS NOT NULL",(ident,))
                else:raise ValueError("invalid request")
                if result.rowcount!=1:raise ValueError("request unavailable")
            handler._send(303,"","text/plain; charset=utf-8",extra=[("Location",OWNER)])
    except (ValueError,UnicodeError):_fail(handler)
    except (OSError,sqlite3.Error):_fail(handler,503)
    return True
