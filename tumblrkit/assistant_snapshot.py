"""Restore verified read snapshots without restoring mutation approval.

Uses the app's existing private SQLite store. A resume ID is opaque, scoped
to the authenticated owner credential, expires on the existing 12-hour
conversation window and never authorizes execution.
"""
from contextlib import closing
import hashlib
import json
import re
import time
import uuid

from tumblrkit.result_operations import BLOG, POST


class SnapshotStore:
    TTL=12*60*60

    def __init__(self,drafts,owner_scope,clock=None):
        self.drafts=drafts
        self.scope=owner_scope
        self.clock=clock or time.time

    def _db(self):
        db=self.drafts._connect()
        db.execute("CREATE TABLE IF NOT EXISTS assistant_read_snapshots("
                   "scope TEXT NOT NULL, resume_hash TEXT NOT NULL, expires INTEGER NOT NULL,"
                   "payload TEXT NOT NULL, PRIMARY KEY(scope,resume_hash))")
        return db

    @staticmethod
    def _rows(rows):
        result=[]
        for row in rows:
            if not isinstance(row,dict):continue
            blog,post=row.get("blog"),row.get("candidate_id")
            if not isinstance(blog,str) or not BLOG.fullmatch(blog):continue
            if post and (not isinstance(post,str) or not POST.fullmatch(post) or post.split(":")[0]!=blog):continue
            item={"blog":blog,"candidate_id":post or None}
            for name in ("title","type","date","url","thumbnail_url"):
                if isinstance(row.get(name),str):
                    item[name]=row[name][:500]
            if type(row.get("result_index")) is int and row["result_index"]>0:
                item["result_index"]=row["result_index"]
            result.append(item)
        return result

    def save(self,rows,selection=None):
        items=self._rows(rows)
        if not items and selection is None:return None
        selected=None
        if selection is not None:
            identities={(r["blog"],r.get("candidate_id")):r for r in items}
            selected=[]
            for row in self._rows(selection):
                key=(row["blog"],row.get("candidate_id"))
                if key not in identities:raise ValueError("snapshot_selection_mismatch")
                selected.append(identities[key])
        payload=json.dumps({"rows":items,"selection":selected},ensure_ascii=False,separators=(",",":"))
        if len(payload.encode("utf-8"))>5*1024*1024:
            raise ValueError("assistant_snapshot_too_large")
        token=uuid.uuid4().hex
        digest=hashlib.sha256(token.encode()).hexdigest()
        now=int(self.clock())
        with closing(self._db()) as db:
            with db:
                db.execute("DELETE FROM assistant_read_snapshots WHERE expires<=?",(now,))
                db.execute("INSERT INTO assistant_read_snapshots VALUES(?,?,?,?)",
                           (self.scope,digest,now+self.TTL,payload))
                db.execute("DELETE FROM assistant_read_snapshots WHERE scope=? AND resume_hash NOT IN "
                           "(SELECT resume_hash FROM assistant_read_snapshots WHERE scope=? ORDER BY expires DESC,rowid DESC LIMIT 12)",
                           (self.scope,self.scope))
        return token

    def load_state(self,token):
        if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):
            return None
        digest=hashlib.sha256(token.encode()).hexdigest()
        now=int(self.clock())
        with closing(self._db()) as db:
            with db:
                db.execute("DELETE FROM assistant_read_snapshots WHERE expires<=?",(now,))
                row=db.execute("SELECT payload FROM assistant_read_snapshots WHERE scope=? AND resume_hash=?",
                               (self.scope,digest)).fetchone()
        if row is None:return None
        data=json.loads(row[0])
        if isinstance(data,list):
            return {"rows":self._rows(data),"selection":None}
        if not isinstance(data,dict) or not isinstance(data.get("rows"),list):return None
        rows=self._rows(data["rows"])
        selection=data.get("selection")
        if selection is not None:
            if not isinstance(selection,list):return None
            identities={(r["blog"],r.get("candidate_id")):r for r in rows}
            selected=self._rows(selection)
            if len(selected)!=len(selection) or any((r["blog"],r.get("candidate_id")) not in identities for r in selected):return None
            selection=[identities[(r["blog"],r.get("candidate_id"))] for r in selected]
        return {"rows":rows,"selection":selection}

    def load(self,token):
        state=self.load_state(token)
        return state["rows"] if state is not None else None
