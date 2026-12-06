"""Local draft media supports the same formats as chat uploads."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from tumblrkit.attachments import AttachmentStore
from tumblrkit.drafts import DraftStore
from tumblrkit.catalog_operations import perform
from tumblrkit.publisher_runtime import PublisherAdapter


class DraftMediaFormatsTests(unittest.TestCase):
    def test_video_and_audio_attach_and_build_npf(self):
        with tempfile.TemporaryDirectory() as tmp:
            attachments=AttachmentStore(tmp)
            drafts=DraftStore(Path(tmp)/"drafts.sqlite3")
            draft=drafts.save("本文")
            video=attachments.save("clip.mp4",b"\x00\x00\x00\x18ftypmp42"+b"\x00"*16,media_only=True)
            audio=attachments.save("clip.mp3",b"ID3"+b"\x00"*20,media_only=True)
            ids=[video["id"],audio["id"]]
            result=perform("publisher.04",{"draft_id":draft["id"],"attachment_ids":ids,"media_job_ids":[]},
                           drafts=drafts,attachments=attachments)
            self.assertTrue(result["verified"])
            self.assertEqual(drafts.preview(draft["id"])["attachment_ids"],ids)
            publisher=SimpleNamespace(attachments=attachments,media=None)
            blocks,files=PublisherAdapter._media_parts(publisher,drafts.preview(draft["id"]))
            self.assertEqual([b["type"] for b in blocks],["video","audio"])
            self.assertEqual([b["provider"] for b in blocks],["tumblr","tumblr"])
            self.assertEqual([f[1] for f in files],["video/mp4","audio/mpeg"])
            signature=PublisherAdapter.media_signature({"content":[{"type":"text","text":"本文"},
                {"type":"video","media":{"url":"https://example.invalid/video.mp4"}},
                {"type":"audio","media":{"url":"https://example.invalid/audio.mp3"}}],"tags":[]})
            self.assertEqual([a[0] for a in signature["assets"]],["video","audio"])

    def test_document_not_accepted_as_post_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            attachments=AttachmentStore(tmp)
            drafts=DraftStore(Path(tmp)/"drafts.sqlite3")
            draft=drafts.save("本文")
            doc=attachments.save("note.txt",b"plain text")
            with self.assertRaisesRegex(ValueError,"publisher_attachment_invalid"):
                perform("publisher.04",{"draft_id":draft["id"],"attachment_ids":[doc["id"]],"media_job_ids":[]},
                        drafts=drafts,attachments=attachments)
            self.assertEqual(drafts.preview(draft["id"])["attachment_ids"],[])
