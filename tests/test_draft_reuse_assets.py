"""Draft reuse keeps authoring assets without copying publication state."""
import tempfile
import unittest
from pathlib import Path
from tumblrkit.drafts import DraftStore


class DraftReuseAssetsTests(unittest.TestCase):
    def test_reuse_keeps_content_and_authoring_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=DraftStore(Path(tmp)/"drafts.sqlite3")
            original=store.save("本文")
            assets={"attachment_ids":["a"*32],"media_job_ids":["b"*32],"tags":["タグ"]}
            store.set_meta(original["id"],original["text"],{
                **assets,"provider_post_id":"123","catalog":"publisher.04"})
            reused=store.reuse(original["id"])
            self.assertNotEqual(reused["id"],original["id"])
            self.assertEqual(reused["text"],original["text"])
            self.assertFalse(reused["published"])
            copy=store.preview(reused["id"])
            for key,value in assets.items():
                self.assertEqual(copy[key],value)
            self.assertFalse(copy["locked"])
            self.assertEqual(copy["publish_state"],"local")
            self.assertNotIn("provider_post_id",store.meta_of(reused["id"]))
            self.assertEqual(store.meta_of(reused["id"])["source_draft_id"],original["id"])
            store.set_meta(reused["id"],reused["text"],{"tags":["別"]})
            self.assertEqual(store.preview(original["id"])["tags"],["タグ"])

    def test_missing_source_does_not_create_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=DraftStore(Path(tmp)/"drafts.sqlite3")
            with self.assertRaisesRegex(ValueError,"DRAFT_NOT_FOUND"):
                store.reuse("0"*32)
            self.assertEqual(store.count(),0)
