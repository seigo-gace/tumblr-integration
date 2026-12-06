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
PATROL_TTL=30*24*60*60
PATROL_KEYS=("registered_job","registered_active","registered_all","registered_total","registered_ok",
             "registered_failed","registered_group","registered_page_counts","registered_page_ids",
             "tag_queue","follow_after","follow_blogs","patrol_seen_ids","last_rows","result_snapshot",
             "result_selection","result_steps","patrol_read_inflight","bulk_follow_queue","bulk_follow_total",
             "bulk_follow_done","bulk_follow_failed","bulk_follow_inflight","patrol_cancelled","patrol_partial")


def _invalid_json(value):
    raise TypeError("checkpoint_value_invalid")


class CheckpointError(Exception):
    """Persistence failure: execution must stop, not retry."""


class PlanCheckpoint:
    def __init__(self,drafts,scope,clock=None):
        self.drafts=drafts
        self.scope=scope
        self.clock=clock or time.time

    def _db(self):
        db=self.drafts._connect()
        db.execute("CREATE TABLE IF NOT EXISTS assistant_registered_patrol_index(scope TEXT PRIMARY KEY, token TEXT NOT NULL)")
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
        keys=KEYS+PATROL_KEYS if dialog.get("registered_job") else KEYS
        data={key:dialog[key] for key in keys if key in dialog}
        raw=json.dumps(data,ensure_ascii=False,separators=(",",":"),
                       default=lambda value: sorted(value) if isinstance(value,set) else _invalid_json(value))
        if not dialog.get("registered_job") and len(raw.encode())>128*1024:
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
        expiry=now+(PATROL_TTL if dialog.get("registered_job") else TTL)
        with closing(self._db()) as db, db:
            db.execute("DELETE FROM assistant_plan_checkpoints WHERE expires<=?",(now,))
            if new:
                db.execute("INSERT INTO assistant_plan_checkpoints VALUES(?,?,?,?,?)",
                           (self.scope,digest,1,expiry,raw))
            else:
                cursor=db.execute("UPDATE assistant_plan_checkpoints SET revision=?,expires=?,payload=? "
                                  "WHERE scope=? AND token_hash=? AND revision=?",
                                  (revision+1,expiry,raw,self.scope,digest,revision))
                if cursor.rowcount!=1:raise ValueError("stale_plan_checkpoint")
            if dialog.get("registered_job"):
                if dialog.get("tag_queue") or dialog.get("bulk_follow_queue"):
                    db.execute("INSERT INTO assistant_registered_patrol_index VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET token=excluded.token",(self.scope,token))
                else:
                    db.execute("DELETE FROM assistant_registered_patrol_index WHERE scope=? AND token=?",(self.scope,token))
        dialog["plan_resume"]=token
        dialog["plan_revision"]=revision+1
        return token

    def pending_patrol(self):
        with closing(self._db()) as db:
            row=db.execute("SELECT token FROM assistant_registered_patrol_index WHERE scope=?",(self.scope,)).fetchone()
            if row is None:return None
            active=db.execute("SELECT 1 FROM assistant_plan_checkpoints WHERE scope=? AND token_hash=? AND expires>?",(self.scope,self._digest(row[0]),int(self.clock()))).fetchone()
            return row[0] if active else None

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
            keys=KEYS+PATROL_KEYS if state.get("registered_job") else KEYS
            dialog={**blank_dialog(),**{k:state[k] for k in keys if k in state}}
            if dialog.get("registered_job"):
                dialog["patrol_seen_ids"]=set(dialog.get("patrol_seen_ids",[]))
                dialog["registered_page_ids"]={k:set(v) for k,v in dialog.get("registered_page_ids",{}).items()}
                tag=dialog.pop("patrol_read_inflight",None)
                if tag and tag in dialog.get("tag_queue",[]):
                    # The remote GET may have advanced the discovery cursor.
                    # Restart this tag, deduplicating already collected identities.
                    dialog["registered_page_counts"].pop(tag,None)
                    dialog["registered_page_ids"].pop(tag,None)
                blog=dialog.pop("bulk_follow_inflight",None)
                if blog and blog in dialog.get("bulk_follow_queue",[]):
                    dialog["bulk_follow_queue"].remove(blog)
                    dialog["bulk_follow_failed"].append(blog)
                # No persisted write authorization. Remaining exact targets
                # can be approved together again; an interrupted write is UNKNOWN.
                dialog["bulk_follow_authorized"]=False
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
                       (row[0]+1,now+(PATROL_TTL if dialog.get("registered_job") else TTL),raw,self.scope,digest))
        dialog["plan_resume"]=token
        dialog["plan_revision"]=row[0]+1
        return dialog
