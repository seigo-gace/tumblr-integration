"""Durable owner-confirmed scheduled Tumblr drafts.

Stores only schedule metadata in the existing private DraftStore SQLite.
Uses the existing PublisherAdapter for one actual send and provider readback.
An uncertain send is never auto-retried after process restart.
"""
import hashlib
from tumblrkit.drafts import DraftStore
import sqlite3
import time
import uuid
from contextlib import closing


SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduled_publications(
 schedule_id TEXT PRIMARY KEY,
 draft_id TEXT NOT NULL REFERENCES operation_drafts(id),
 expected_digest TEXT NOT NULL,
 publish_at INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN
 ('pending','sending','verified','needs_reconcile','cancelled')),
 post_id TEXT,
 updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS scheduled_active_draft
 ON scheduled_publications(draft_id)
 WHERE state IN ('pending','sending','needs_reconcile');
"""


class ScheduledPublisher:
    def __init__(self, drafts, publisher=None, clock=None):
        self.drafts=drafts
        self.publisher=publisher
        self.clock=clock or time.time
        with closing(self.drafts._connect()) as db:
            db.executescript(SCHEMA)

    @staticmethod
    def _digest(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def queue(self, draft_id, publish_at, expected_digest):
        if type(publish_at) is not int or publish_at <= int(self.clock()):
            raise ValueError("schedule_time_invalid")
        if (not isinstance(expected_digest,str) or
                len(expected_digest)!=64 or
                any(ch not in "0123456789abcdef" for ch in expected_digest)):
            raise ValueError("schedule_digest_invalid")
        schedule_id=uuid.uuid4().hex
        now=int(self.clock())
        with closing(self.drafts._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row=db.execute("SELECT text,meta FROM operation_drafts WHERE id=?",
                               (draft_id,)).fetchone()
                if not row or DraftStore.publication_digest(*row)!=expected_digest:
                    raise ValueError("schedule_draft_changed")
                existing=db.execute(
                    "SELECT schedule_id,publish_at,expected_digest FROM scheduled_publications "
                    "WHERE draft_id=? AND state IN ('pending','sending','needs_reconcile')",
                    (draft_id,)).fetchone()
                if existing:
                    if existing[1]==publish_at and existing[2]==expected_digest:
                        db.commit()
                        return {"schedule_id":existing[0],"state":"already_scheduled"}
                    raise ValueError("schedule_existing_operation")
                # A previously sent or otherwise reserved draft cannot be
                # presented as a new scheduled publication. Reuse creates
                # a new draft identity for a genuinely new publication.
                if (DraftStore._has_publish_receipt(db,draft_id) or db.execute(
                        "SELECT 1 FROM scheduled_publications WHERE draft_id=? AND state='verified'",
                        (draft_id,)).fetchone() is not None):
                    raise ValueError("schedule_draft_locked")
                db.execute(
                    "INSERT INTO scheduled_publications "
                    "(schedule_id,draft_id,expected_digest,publish_at,state,updated_at) "
                    "VALUES(?,?,?,?,'pending',?)",
                    (schedule_id,draft_id,expected_digest,publish_at,now))
                db.commit()
                return {"schedule_id":schedule_id,"state":"pending"}
            except Exception:
                db.rollback()
                raise

    def reschedule(self,schedule_id,new_at,expected_digest,*,expected_at=None):
        if type(new_at) is not int or new_at<=int(self.clock()):
            raise ValueError("schedule_time_invalid")
        now=int(self.clock())
        with closing(self.drafts._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row=db.execute(
                    "SELECT d.text,s.expected_digest,s.state,d.meta,s.publish_at FROM scheduled_publications s "
                    "JOIN operation_drafts d ON d.id=s.draft_id WHERE s.schedule_id=?",
                    (schedule_id,)).fetchone()
                if not row or row[2]!="pending":
                    raise ValueError("schedule_not_editable")
                if expected_at is not None and (type(expected_at) is not int or row[4]!=expected_at):
                    raise ValueError("schedule_time_changed")
                if row[1]!=expected_digest or DraftStore.publication_digest(row[0],row[3])!=expected_digest:
                    raise ValueError("schedule_draft_changed")
                db.execute(
                    "UPDATE scheduled_publications SET publish_at=?,updated_at=? WHERE schedule_id=?",
                    (new_at,now,schedule_id))
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"schedule_id":schedule_id,"publish_at":new_at}

    def cancel(self,schedule_id):
        with closing(self.drafts._connect()) as db:
            changed=db.execute(
                "UPDATE scheduled_publications SET state='cancelled',updated_at=? "
                "WHERE schedule_id=? AND state='pending'",
                (int(self.clock()),schedule_id)).rowcount
            db.commit()
        return changed==1

    def list(self):
        with closing(self.drafts._connect()) as db:
            rows=db.execute(
                "SELECT schedule_id,draft_id,publish_at,state,post_id,expected_digest FROM "
                "scheduled_publications ORDER BY publish_at,schedule_id").fetchall()
        return [{"schedule_id":r[0],"draft_id":r[1],"publish_at":r[2],
                 "state":r[3],"provider_post_id":r[4],
                 "expected_digest":r[5]} for r in rows]

    def reconcile(self, schedule_id):
        """Recover a known provider post ID via readback, without another POST."""
        if not isinstance(schedule_id,str) or not schedule_id:
            raise ValueError("schedule_id_invalid")
        publisher=self.publisher
        if publisher is not None and not hasattr(publisher,"perform") and callable(publisher):
            publisher=publisher()
        recover=getattr(publisher,"reconcile_published_draft",None)
        if not callable(recover):
            return {"state":"not_connected"}
        with closing(self.drafts._connect()) as db:
            row=db.execute(
                "SELECT draft_id,state FROM scheduled_publications "
                "WHERE schedule_id=?",(schedule_id,)).fetchone()
        if row is None or row[1] not in ("needs_reconcile","sending"):
            raise ValueError("schedule_not_reconcilable")
        # A failed/uncertain readback leaves state unchanged and does NOT send.
        result=recover(row[0])
        if not isinstance(result,dict) or result.get("verified") is not True:
            return {"state":"needs_reconcile","schedule_id":schedule_id}
        post_id=result.get("provider_post_id")
        if not isinstance(post_id,str) or not post_id:
            return {"state":"needs_reconcile","schedule_id":schedule_id}
        with closing(self.drafts._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            updated=db.execute(
                "UPDATE scheduled_publications SET state='verified',post_id=?,updated_at=? "
                "WHERE schedule_id=? AND draft_id=? "
                "AND state IN ('needs_reconcile','sending')",
                (post_id,int(self.clock()),schedule_id,row[0])).rowcount
            db.commit()
        return {"state":"verified" if updated else "not_reconciled",
                "schedule_id":schedule_id,"provider_post_id":post_id}

    def dispatch_due(self):
        """Send one due item, once; must be called by the adopted owner runner."""
        publisher = self.publisher
        if publisher is not None and not hasattr(publisher,"perform") and callable(publisher):
            publisher = publisher()
        if publisher is None:
            return {"state":"not_connected"}
        now=int(self.clock())
        with closing(self.drafts._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row=db.execute(
                    "SELECT schedule_id,draft_id,expected_digest FROM scheduled_publications "
                    "WHERE state='pending' AND publish_at<=? "
                    "ORDER BY publish_at,schedule_id LIMIT 1",(now,)).fetchone()
                if not row:
                    db.commit()
                    return {"state":"idle"}
                schedule_id,draft_id,digest=row
                draft=db.execute("SELECT text,meta FROM operation_drafts WHERE id=?",
                                 (draft_id,)).fetchone()
                if not draft or DraftStore.publication_digest(*draft)!=digest:
                    db.execute(
                        "UPDATE scheduled_publications SET state='cancelled',updated_at=? "
                        "WHERE schedule_id=?",(now,schedule_id))
                    db.commit()
                    return {"state":"draft_changed","schedule_id":schedule_id}
                db.execute(
                    "UPDATE scheduled_publications SET state='sending',updated_at=? "
                    "WHERE schedule_id=?",(now,schedule_id))
                db.commit()
            except Exception:
                db.rollback()
                raise
        # No automatic retry even if the provider threw before returning.
        try:
            result=publisher.perform(
                "tumblr.publish_draft",draft_id,{"expected_digest":digest})
            post_id=result.get("provider_post_id") if isinstance(result,dict) else None
            verified=(isinstance(result,dict) and result.get("verified") is True
                      and isinstance(post_id,str) and bool(post_id))
            if not verified:
                post_id=None
        except Exception:
            verified=False
            post_id=None
        with closing(self.drafts._connect()) as db:
            db.execute(
                "UPDATE scheduled_publications SET state=?,post_id=?,updated_at=? "
                "WHERE schedule_id=? AND state='sending'",
                ("verified" if verified else "needs_reconcile",
                 post_id,int(self.clock()),schedule_id))
            # A concurrent readback may already have finalized the row.
            # Return the durable outcome rather than the stale send result.
            stored=db.execute(
                "SELECT state,post_id FROM scheduled_publications WHERE schedule_id=?",
                (schedule_id,)).fetchone()
            db.commit()
        return {"state":stored[0] if stored else "not_reconciled",
                "schedule_id":schedule_id, "provider_post_id":stored[1] if stored else None}
