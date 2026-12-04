import base64
import shutil
import subprocess
import time
import unittest
from tests.assistant_acceptance_support import app,execute,operation,request,candidate
from tests.test_post_lifecycle import OfficialFake,Budget
from tumblrkit.publisher_runtime import PublisherAdapter
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.media_save import MediaError,Transcoder

PIXEL=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")

class PublisherMediaAcceptance(unittest.TestCase):
    def test_publisher_01_to_12_existing_owners(self):
        with app() as (server,root,oauth):
            store=server.httpd.discovery_store
            drafts=server.httpd.draft_store
            candidate(store)
            remote=OfficialFake()
            publisher=PublisherAdapter("owner",drafts,lambda:"test-owner-token",
                read_transport=remote,write_transport=remote,budget=Budget())
            publisher.attachments=server.httpd.attachment_store
            publisher.media=server.httpd.media_save
            reader=TumblrReadAdapter("owner",oauth/"token",transport=remote,token_provider=lambda:"test-owner-token")
            reader.publisher=publisher
            server.assistant.bridge.adapters["tumblr"]=reader
            execute(self,server,"publisher.01",text="art draft")
            ident=drafts.list()[0]["id"]
            execute(self,server,"publisher.02",draft_id=ident,text="art revised",expected_text="art draft")
            self.assertEqual(drafts.get(ident)["text"],"art revised")
            execute(self,server,"publisher.03",draft_id=ident)
            other=next(x["id"] for x in drafts.list() if x["id"]!=ident)
            image=server.httpd.attachment_store.save("pixel.png",PIXEL)
            execute(self,server,"publisher.04",draft_id=other,attachment_ids=image["id"],media_job_ids="なし")
            self.assertEqual(drafts.preview(other)["attachment_ids"],[image["id"]])
            execute(self,server,"publisher.05",draft_id=other,apply="art")
            self.assertEqual(drafts.preview(other)["tags"],["art"])
            self.assertIn("art revised",execute(self,server,"publisher.06",draft_id=other)["text"])
            due=int(time.time())+3600
            queued=execute(self,server,"publisher.08",draft_id=other,publish_at=due)
            scheduled=server.httpd.scheduler.list()[0]
            self.assertEqual(queued["next_context"]["schedule_id"],scheduled["schedule_id"])
            changed=execute(self,server,"publisher.09",schedule_id=scheduled["schedule_id"],publish_at=due+60)
            self.assertEqual(changed["next_context"]["draft_id"],other)
            self.assertEqual(server.httpd.scheduler.list()[0]["publish_at"],due+60)
            self.assertEqual(remote.calls,[])
            published=execute(self,server,"publisher.07",draft_id=ident)
            self.assertEqual(published["next_context"]["target"],ident)
            self.assertEqual(remote.text,"art revised")
            initial=execute(self,server,"publisher.12",target=ident)
            self.assertEqual(initial["view"]["rows"][0]["status"],"published")
            execute(self,server,"publisher.01",text="edited fixture")
            revision=next(x["id"] for x in drafts.list() if x["text"]=="edited fixture")
            # Invalid natural-language edit must return a structured error,
            # not drop the authenticated HTTP connection.
            bad=operation(server,"publisher.10",target="x"*65)
            self.assertEqual(bad["state"],"invalid_tool")
            self.assertEqual(remote.text,"art revised")
            edit=execute(self,server,"publisher.10",target=ident+":"+revision)
            self.assertEqual(edit["next_context"]["target"],ident)
            self.assertEqual(remote.text,"edited fixture")
            edited=execute(self,server,"publisher.12",target=ident)
            self.assertEqual(edited["view"]["rows"][0]["status"],"edited")
            self.assertEqual(edited["view"]["rows"][0]["title"],"edited fixture")
            remote.remote_change=True
            mismatch=operation(server,"publisher.12",target=ident)
            self.assertEqual(mismatch["state"],"failed")
            remote.remote_change=False
            removed=execute(self,server,"publisher.11",target=ident)
            self.assertEqual(removed["next_context"]["target"],ident)
            self.assertTrue(remote.deleted)
            deleted=execute(self,server,"publisher.12",target=ident)
            self.assertEqual(deleted["view"]["rows"][0]["status"],"deleted")
            self.assertEqual(deleted["view"]["rows"][0]["url"],"")
            self.assertEqual([x[0] for x in remote.calls].count("create"),1)
            self.assertEqual([x[0] for x in remote.calls].count("edit"),1)
            self.assertEqual([x[0] for x in remote.calls].count("delete"),1)

    def test_ai_paraphrased_post_deletion_uses_existing_confirmation_and_readback(self):
        from tumblrkit.assistant import ScriptedProvider
        provider=ScriptedProvider("openrouter",paid=False)
        with app(providers=[provider]) as (server,root,oauth):
            drafts=server.httpd.draft_store
            remote=OfficialFake()
            publisher=PublisherAdapter("owner",drafts,lambda:"test-owner-token",
                read_transport=remote,write_transport=remote,budget=Budget())
            reader=TumblrReadAdapter("owner",oauth/"token",transport=remote,token_provider=lambda:"test-owner-token")
            reader.publisher=publisher
            server.assistant.bridge.adapters["tumblr"]=reader
            execute(self,server,"publisher.01",text="fixture delete")
            ident=drafts.list()[0]["id"]
            execute(self,server,"publisher.07",draft_id=ident)
            provider.payload={"action":"publisher.11","fields":{"target":ident}}
            result=request(server,message="公開済みの記事を削除してください。\n対象: "+ident)
            self.assertEqual(result["state"],"confirmation_required",result)
            self.assertEqual(result["provider"],"openrouter")
            self.assertFalse(remote.deleted)
            done=request(server,confirm=True,request_id=result["request_id"])
            self.assertEqual(done["state"],"completed",done)
            self.assertTrue(remote.deleted)
            self.assertEqual(len(provider.prompts),1)
            self.assertEqual([x[0] for x in remote.calls].count("delete"),1)
            forbidden=request(server,message="ブログ自体を削除して")
            self.assertEqual(forbidden["state"],"refused_unlisted")
            self.assertEqual(len(provider.prompts),1)

    def test_media_01_to_07_actual_ledger_files_and_ffmpeg(self):
        with app() as (server,root,oauth):
            store=server.httpd.discovery_store
            media=server.httpd.media_save
            ffmpeg=shutil.which("ffmpeg");ffprobe=shutil.which("ffprobe")
            self.assertTrue(ffmpeg and ffprobe)
            original=root/"source.mkv"
            subprocess.run([ffmpeg,"-hide_banner","-loglevel","error","-nostdin","-f","lavfi","-i",
                            "color=c=blue:s=160x90:r=10:d=1","-c:v","mpeg4",str(original)],
                           check=True,capture_output=True,timeout=20)
            video=original.read_bytes()
            class Transfer:
                def __init__(self,raw,fail=False):self.raw=raw;self.fail=fail;self.calls=0
                def probe(self,url):return len(self.raw)
                def fetch(self,url,path,size):
                    self.calls+=1
                    if self.fail:raise MediaError("MEDIA_SIZE_CHANGED")
                    path.write_bytes(self.raw)
                    return size
            media.downloader=Transfer(video)
            media.image_downloader=Transfer(PIXEL,True)
            media.transcoder=Transcoder(ffprobe,ffmpeg)
            candidate(store,media=[{"type":"video","url":"https://64.media.tumblr.com/video.mp4"},
                                   {"type":"image","url":"https://64.media.tumblr.com/pixel.png"}])
            self.assertEqual(execute(self,server,"media.01")["view"]["data"]["total"],1)
            common={"candidate_id":"source:123","rights":"承諾"}
            result=execute(self,server,"media.02",media_index=0,**common)
            video_id=result["view"]["id"]
            self.assertEqual(media.transcoder._probe(media.file(video_id))["video"],"h264")
            execute(self,server,"media.02",media_index=0,**common)
            self.assertEqual(media.downloader.calls,1)
            failed=operation(server,"media.03",media_index=1,**common)
            self.assertEqual(failed["state"],"failed")
            failed_id=next(x["id"] for x in media.list()["jobs"] if x["state"]=="failed")
            media.image_downloader.fail=False
            retried=execute(self,server,"media.05",media_index=1,**common)
            self.assertEqual(retried["view"]["id"],failed_id)
            self.assertEqual(media.file(failed_id).read_bytes(),PIXEL)
            execute(self,server,"media.03",media_index=1,**common)
            self.assertEqual(media.image_downloader.calls,2)
            for action,fields in (("media.04",{}),("media.06",{"candidate_id":"source:123"})):
                self.assertEqual(execute(self,server,action,**fields)["view"]["data"]["total"],2)
            self.assertEqual(execute(self,server,"media.07")["view"]["kind"],"records")
            self.assertEqual(media.capacity()["completed_jobs"],2)
