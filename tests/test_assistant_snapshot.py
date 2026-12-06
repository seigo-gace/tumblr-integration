"""Durable read snapshots must never restore permission to write."""
import tempfile
import unittest
from pathlib import Path
from tumblrkit.assistant import Assistant
from tumblrkit.assistant_snapshot import SnapshotStore
from tumblrkit.drafts import DraftStore
from tumblrkit.bridge import Bridge
from tests.test_result_operations import ReadAdapter, rows
from tests.assistant_acceptance_support import app,request
from tests.test_app_serve import fetch,TOKEN
import json


class SnapshotTests(unittest.TestCase):
    def test_restart_scope_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"drafts.sqlite3"
            now=[1000]
            first=SnapshotStore(DraftStore(path),"scope",clock=lambda:now[0])
            token=first.save(rows())
            restored=SnapshotStore(DraftStore(path),"scope",clock=lambda:now[0])
            self.assertEqual(restored.load(token),rows())
            self.assertIsNone(SnapshotStore(DraftStore(path),"different",clock=lambda:now[0]).load(token))
            self.assertIsNone(restored.load("invalid"))
            now[0]+=SnapshotStore.TTL
            self.assertIsNone(restored.load(token))

    def test_http_restore_after_assistant_restart_without_external_reads(self):
        adapter=ReadAdapter()
        with app(adapters={"tumblr":adapter}) as (server,root,oauth):
            result=request(server,selected_action="tumblr.discover",selected_target="tag:art")
            self.assertEqual(result["state"],"completed",result)
            token=result["resume_snapshot"]
            # New process-equivalent engine, same private DB, no old in-memory context.
            fresh=Assistant(bridge=Bridge({"tumblr":adapter}),providers=[])
            original=server.httpd.assistant
            fresh.snapshot_store=SnapshotStore(server.httpd.draft_store,original.snapshot_store.scope)
            server.httpd.assistant=fresh
            self.assertEqual(request(server,message="その中から動画だけ",request_id=result["context_id"])["state"],"failed")
            restored=request(server,resume_snapshot=token)
            self.assertEqual(restored["state"],"completed",restored)
            self.assertFalse(restored["executed"])
            self.assertEqual(restored["view"]["total"],3)
            self.assertEqual(restored["view"]["candidate_actions"],["view"])
            self.assertEqual(request(server,confirm=True,request_id=restored["context_id"])["state"],"failed")
            followup=request(server,message="その中から動画だけ見せて",request_id=restored["context_id"])
            self.assertEqual(followup["state"],"completed",followup)
            self.assertEqual([r["candidate_id"] for r in followup["views"][-1]["rows"]],["alpha:1","beta:3"])
            self.assertEqual(len(adapter.calls),1)
            status,_,_=fetch("http://127.0.0.1:"+str(server.port)+"/assistant",TOKEN,method="POST",data=json.dumps({"resume_snapshot":token,"confirm":True}).encode(),headers={"Content-Type":"application/json"})
            self.assertEqual(status,400)
            self.assertEqual(len(adapter.calls),1)
