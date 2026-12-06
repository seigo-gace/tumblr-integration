"""Durable, owner-scoped checkpoints for dependency plans.

A checkpoint is not an approval. In-flight effects are UNKNOWN after
recovery, never reissued. CAS excludes stale tabs and old processes.
"""
from contextlib import closing
import hashlib
import json
import re
import time
import uuid

from tumblrkit.conversation import blank_dialog

KEYS=("dependent_plan","queue","current","fields","active_step_id")
TTL=12*60*60

class CheckpointError(Exception):
    """Persistence failure: execution must stop, not retry."""


class PlanCheckpoint:
    def __init__(self,drafts,scope,clock=None):
        self.drafts=drafts
        self.scope=scope
        self.clock=clock or time.time

    def _db(self):
        db=self.drafts._connect()
        db.execute("CREATE TABLE IF NOT EXISTS assistant_plan_checkpoints("
                   "scope TEXT NOT NULL, token_hash TEXT NOT NULL, revision INTEGER NOT NULL,"
                   "expires INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(scope,token_hash))")
        return db

    @staticmethod
    def _digest(token):
        if not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{32}",token):
            raise ValueError("invalid_plan_reference")
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _payload(dialog):
        data={key:dialog[key] for key in KEYS if key in dialog}
        raw=json.dumps(data,ensure_ascii=False,separators=(",",":"))
        if len(raw.encode())>128*1024:
            raise ValueError("plan_checkpoint_too_large")
        return raw

    def save(self,dialog):
        token=dialog.get("plan_resume")
        revision=dialog.get("plan_revision",0)
        new=token is None
        token=uuid.uuid4().hex if new else token
        digest=self._digest(token)
        now=int(self.clock())
        raw=self._payload(dialog)
        with closing(self._db()) as db, db:
            db.execute("DELETE FROM assistant_plan_checkpoints WHERE expires<=?",(now,))
            if new:
                db.execute("INSERT INTO assistant_plan_checkpoints VALUES(?,?,?,?,?)",
                           (self.scope,digest,1,now+TTL,raw))
            else:
                cursor=db.execute("UPDATE assistant_plan_checkpoints SET revision=?,expires=?,payload=? "
                                  "WHERE scope=? AND token_hash=? AND revision=?",
                                  (revision+1,now+TTL,raw,self.scope,digest,revision))
                if cursor.rowcount!=1:raise ValueError("stale_plan_checkpoint")
        dialog["plan_resume"]=token
        dialog["plan_revision"]=revision+1
        return token

    def restore(self,token):
        digest=self._digest(token)
        now=int(self.clock())
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM assistant_plan_checkpoints WHERE expires<=?",(now,))
            row=db.execute("SELECT revision,payload FROM assistant_plan_checkpoints "
                           "WHERE scope=? AND token_hash=?",(self.scope,digest)).fetchone()
            if row is None:raise ValueError("plan_checkpoint_not_found")
            state=json.loads(row[1])
            dialog={**blank_dialog(),**{k:state[k] for k in KEYS if k in state}}
            active=dialog.get("active_step_id")
            if active:
                step=dialog["dependent_plan"][active]
                if step["state"]=="RUNNING":
                    step["state"]="UNKNOWN"
                    step["reason"]="interrupted_effect_not_replayed"
                    dialog.pop("active_step_id",None)
                    dialog["current"]=None
                    dialog["fields"]={}
                elif step["state"] in ("READY","NEEDS_USER_ACTION","RATE_WAIT"):
                    step["state"]="READY"
            else:
                dialog["current"]=None
                dialog["fields"]={}
            # No pending authorization, no automatic effects on restore.
            raw=self._payload(dialog)
            db.execute("UPDATE assistant_plan_checkpoints SET revision=?,expires=?,payload=? "
                       "WHERE scope=? AND token_hash=?",
                       (row[0]+1,now+TTL,raw,self.scope,digest))
        dialog["plan_resume"]=token
        dialog["plan_revision"]=row[0]+1
        return dialog
