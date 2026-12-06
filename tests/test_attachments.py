"""Local photo/file chat upload tests: no external network or provider calls."""
import base64
import http.client
import json
import tempfile
import unittest
from pathlib import Path

from tumblrkit.appserve import AppServer, build_release
from tumblrkit.assistant import Assistant
from tumblrkit.attachments import MAX_ATTACHMENT_BYTES

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-owner-private-token"


def request(port, method, path, payload=None, auth=True, origin=True):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {}
    if auth:
        headers["Authorization"] = "Bearer " + TOKEN
    if origin:
        headers["Origin"] = "https://tumblr.hentaigay.org"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(payload).encode("utf-8")
    conn.request(method, path, body=payload, headers=headers)
    response = conn.getresponse()
    status = response.status
    data = response.read()
    headers = dict(response.getheaders())
    conn.close()
    return status, data, headers


class UploadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.release = build_release(ROOT / "app", Path(temp.name), "a" * 40)
        self.server = AppServer(self.release, TOKEN, assistant=Assistant(providers=[]))
        self.server.__enter__()
        self.addCleanup(lambda: self.server.__exit__(None, None, None))

    def upload(self, name, binary, **kwargs):
        return request(self.server.port, "POST", "/attachments",
                       {"name": name, "data": base64.b64encode(binary).decode("ascii")}, **kwargs)

    def test_photo_upload_and_private_readback(self):
        photo = b"\x89PNG\r\n\x1a\n" + b"valid-test-bytes"
        status, raw, _ = self.upload("写真.png", photo)
        self.assertEqual(status, 201)
        record = json.loads(raw)
        self.assertEqual(record["media_type"], "image/png")
        self.assertEqual(record["name"], "写真.png")
        self.assertEqual(record["size"], len(photo))
        status, body, headers = request(self.server.port, "GET", "/attachments/" + record["id"])
        self.assertEqual(status, 200)
        self.assertEqual(body, photo)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(headers["Content-Disposition"].startswith("inline"))
        status, _, _ = request(self.server.port, "GET", "/attachments/" + record["id"], auth=False)
        self.assertEqual(status, 401)
        status, raw, _ = request(
            self.server.port, "POST", "/assistant",
            {"message": "この写真を確認", "attachments": [record["id"]]},
        )
        self.assertEqual(status, 200)
        answer = json.loads(raw)
        self.assertEqual(answer["state"], "attachments_received")
        self.assertFalse(answer["executed"])
        self.assertIn("未接続", answer["text"])
        self.assertEqual(answer["attachments"][0]["id"], record["id"])

    def test_document_upload_and_download_only(self):
        status, raw, _ = self.upload("memo.txt", "テスト文書".encode("utf-8"))
        self.assertEqual(status, 201)
        ident = json.loads(raw)["id"]
        status, body, headers = request(self.server.port, "GET", "/attachments/" + ident)
        self.assertEqual(status, 200)
        self.assertEqual(body, "テスト文書".encode("utf-8"))
        self.assertIn("attachment;", headers["Content-Disposition"])
        status, raw, _ = request(self.server.port, "DELETE", "/attachments/" + ident)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["deleted"])
        status, _, _ = request(self.server.port, "GET", "/attachments/" + ident)
        self.assertEqual(status, 404)

    def test_office_zip_file_is_accepted_but_download_only(self):
        data = bytes.fromhex("504b0304") + b"mock-archive"
        status, raw, _ = self.upload("report.docx", data)
        self.assertEqual(status, 201)
        record = json.loads(raw)
        self.assertEqual(record["media_type"],
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        status, body, headers = request(self.server.port, "GET", "/attachments/" + record["id"])
        self.assertEqual(status, 200)
        self.assertEqual(body, data)
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))

    def test_auth_origin_and_invalid_files_are_rejected(self):
        photo = b"GIF89a" + b"rest"
        self.assertEqual(self.upload("image.gif", photo, auth=False)[0], 401)
        self.assertEqual(self.upload("image.gif", photo, origin=False)[0], 201)
        self.assertEqual(self.upload("malware.exe", b"MZ\x00")[0], 400)
        self.assertEqual(self.upload("too-big.png", b"\x89PNG\r\n\x1a\n" + b"a" * MAX_ATTACHMENT_BYTES)[0], 400)
        self.assertEqual(self.upload("../", photo)[0], 400)
        status, _, _ = request(self.server.port, "POST", "/assistant",
                                {"message": "test", "attachments": ["f" * 32]})
        self.assertEqual(status, 400)

    def test_client_composer_contains_attachment_picker_and_upload_flow(self):
        html = (ROOT / "app" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "app" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "app" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('id="attachments" type="file"', html)
        self.assertIn('id="attachment-list"', html)
        self.assertIn('fetch("/attachments"', js)
        self.assertIn("pendingFiles.splice", js)
        self.assertIn('"/attachments/"+encodeURIComponent(record.id)', js)
        self.assertIn(".attach-button", css)


if __name__ == "__main__":
    unittest.main()


class ChatMediaPublishTests(unittest.TestCase):
    def test_chat_upload_caption_and_confirm_reuses_real_npf_owner(self):
        from tests.assistant_acceptance_support import app, request as turn
        from tests.test_official_post_write import PostFixture
        fixture=PostFixture()
        adapter=fixture.adapter()
        with app(adapters={"tumblr":adapter}) as (server,root,oauth):
            adapter.publisher.attachments=server.httpd.attachment_store
            adapter.publisher.media=None
            files=[server.httpd.attachment_store.save("a.png",b"\x89PNG\r\n\x1a\nfixture"),
                   server.httpd.attachment_store.save("b.mp4",b"\x00\x00\x00\x18ftypmp42fixture"),
                   server.httpd.attachment_store.save("c.mp3",b"ID3\x04\x00\x00fixture")]
            ids=[f["id"] for f in files]
            proposal=turn(server,message="このメディアを投稿して",attachments=ids,
                media_post={"caption":"本文そのまま","state":"draft","tags":"art,night"})
            self.assertEqual(proposal["state"],"confirmation_required",proposal)
            self.assertEqual(fixture.calls,[])
            self.assertEqual(proposal["action"],"tumblr_api.post_npf_create")
            done=turn(server,confirm=True,request_id=proposal["request_id"])
            self.assertEqual(done["state"],"completed",done)
            self.assertEqual([x[1] for x in fixture.uploads],["image/png","video/mp4","audio/mpeg"])
            write=[x for x in fixture.calls if x[0]=="write"][0][3]
            self.assertEqual(write["state"],"draft")
            self.assertEqual(write["content"][0],{"type":"text","text":"本文そのまま"})
            self.assertEqual(write["tags"],"art,night")
            self.assertEqual(len([x for x in fixture.calls if x[0]=="write"]),1)

    def test_natural_post_and_nonpost_attachment_do_not_confuse_intent(self):
        from tumblrkit.chat_media_post import proposal
        item={"id":"a"*32,"media_type":"image/png","name":"a.png"}
        f=proposal([item],"この画像を投稿して\n本文: こんにちは\nタグ: art",None,False)
        spec=json.loads(f["post_spec"])
        self.assertEqual(spec["state"],"published")
        self.assertEqual(spec["content"][0]["text"],"こんにちは")
        self.assertEqual(spec["content"][1]["media"],[{"attachment_id":"a"*32}])
        self.assertIsNone(proposal([item],"この画像を投稿しないで",None,False))
        self.assertIsNone(proposal([item],"この画像を確認",None,False))
        self.assertIsNone(proposal([item],"この画像を投稿する方法",None,False))
        with self.assertRaises(ValueError):
            proposal([{"id":"b"*32,"media_type":"text/plain"}],"投稿して",None,False)


class LargeMediaUploadTests(unittest.TestCase):
    def test_raw_media_larger_than_existing_json_limit_and_exact_bytes(self):
        from tests.assistant_acceptance_support import app, request as turn
        from tests.test_official_post_write import PostFixture
        from tests.test_app_serve import TOKEN
        fixture=PostFixture()
        with app(adapters={"tumblr":fixture.adapter()}) as (server,root,oauth):
            def upload(name,data,auth=True):
                conn=http.client.HTTPConnection("127.0.0.1",server.port,timeout=10)
                headers={"Content-Type":"application/octet-stream","Origin":"https://tumblr.hentaigay.org"}
                if auth:headers["Authorization"]="Bearer "+TOKEN
                conn.request("POST","/attachments/media?name="+name,body=data,headers=headers)
                response=conn.getresponse();status=response.status;raw=response.read();conn.close()
                return status,json.loads(raw) if status in (200,201,400) else None
            media=b"\x00\x00\x00\x18ftypmp42"+b"a"*(MAX_ATTACHMENT_BYTES+1)
            # Rejected clients can be disconnected before their body is sent.
            self.assertEqual(upload("private.mp4",media[:32],False)[0],401)
            self.assertEqual(upload("memo.txt",b"hello")[0],400)
            status,record=upload("phone.mp4",media)
            self.assertEqual(status,201)
            self.assertEqual(record["size"],len(media))
            self.assertEqual(server.httpd.attachment_store.describe([record["id"]]),[record])
            first=turn(server,message="この動画を投稿して",attachments=[record["id"]])
            self.assertEqual(first["state"],"confirmation_required",first)
            self.assertFalse(fixture.calls)
            done=turn(server,confirm=True,request_id=first["request_id"],timeout=15)
            self.assertEqual(done["state"],"completed",done)
            self.assertEqual(fixture.uploads[0][2],media)
