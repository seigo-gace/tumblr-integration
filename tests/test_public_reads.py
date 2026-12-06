import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from tumblrkit.public_avatar import AvatarTransport, AvatarRedirect, PNG, size_value, safe_image_url, perform
from tumblrkit.official_operations import perform as official
from tests.test_official_operations import Transport
from tumblrkit.tumblr_read import TumblrReadAdapter


class PublicReadsTests(unittest.TestCase):
    def test_avatar_wire_has_no_auth_and_checks_dimensions(self):
        class Reply:
            status=200
            headers=SimpleNamespace(get_content_type=lambda:"image/png")
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def geturl(self):return "https://64.media.tumblr.com/avatar.png"
            def read(self,n):return PNG+struct.pack(">I",13)+b"IHDR"+struct.pack(">II",64,64)+b"\x08\x06\x00\x00\x00"+b"\x00"*4
        class Opener:
            def open(self,request,timeout):
                self.request=request
                return Reply()
        opener=Opener()
        with patch("tumblrkit.public_avatar.build_opener",return_value=opener):
            self.assertEqual(AvatarTransport().get("source",64),"https://64.media.tumblr.com/avatar.png")
            self.assertNotIn("Authorization",opener.request.headers)
            self.assertTrue(opener.request.full_url.endswith("/source.tumblr.com/avatar/64"))
            with self.assertRaisesRegex(ValueError,"size_unverified"):
                AvatarTransport().get("source",128)

    def test_unsafe_redirect_and_invalid_size(self):
        for value in (True,0,65,1024,"../"):
            with self.assertRaises(ValueError):size_value(value)
        for url in ("http://64.media.tumblr.com/x","https://media.tumblr.com.evil.test/x","https://user@media.tumblr.com/x","https://media.tumblr.com:8443/x"):
            self.assertFalse(safe_image_url(url))
            with self.assertRaises(ValueError):
                AvatarRedirect().redirect_request(None,None,302,"",{},url)

    def test_public_read_uses_shared_budget_not_oauth(self):
        t=Transport()
        reader=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:self.fail("OAuth not needed"))
        reader.avatar_transport=SimpleNamespace(get=lambda blog,size:"https://64.media.tumblr.com/avatar.png")
        result=perform(reader,{"target":"source","size":64})
        self.assertTrue(result["verified"])
        self.assertEqual(t.reservations,[1])
        self.assertEqual(t.calls,[])

    def test_avatar_rate_limit_pauses_shared_budget(self):
        from urllib.error import HTTPError
        t=Transport()
        pauses=[]
        t.pause_after_limit=lambda:pauses.append(True)
        reader=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:self.fail("OAuth not needed"))
        opener=SimpleNamespace(open=lambda *a,**kw: (_ for _ in ()).throw(HTTPError("https://api.tumblr.com",429,"limited",{},None)))
        with patch("tumblrkit.public_avatar.build_opener",return_value=opener):
            with self.assertRaisesRegex(ValueError,"tumblr_rate_limited"):
                perform(reader,{"target":"source"})
        self.assertEqual(t.reservations,[1])
        self.assertEqual(pauses,[True])

    def test_timeline_parameters_and_unrecognized_schema(self):
        t=Transport()
        reader=TumblrReadAdapter("owner","unused",transport=t,token_provider=lambda:"fixture-token")
        result=official(reader,"tumblr_api.community_timeline",{"target":"sample","timeline_type":"polls"})
        self.assertEqual(t.calls[-1],"/v2/communities/sample/timeline?type=polls")
        self.assertEqual(result["view"]["rows"][0]["name"],"123")
        self.assertNotIn("reblog_key",str(result))
        before=len(t.calls)
        with self.assertRaises(ValueError):
            official(reader,"tumblr_api.community_timeline",{"target":"sample","timeline_type":"arbitrary"})
        self.assertEqual(len(t.calls),before)
        original=t.get
        t.get=lambda path,bearer: original(path,bearer) if path=="/v2/user/info" else {"meta":{"status":200},"response":{"unexpected":[]}}
        with self.assertRaisesRegex(ValueError,"timeline_unverified"):
            official(reader,"tumblr_api.community_timeline",{"target":"sample"})
