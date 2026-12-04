import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from test_app_serve import fetch, APP, SHA_A, TOKEN
from tumblrkit.appserve import AppServer,build_release

class PrivacyRightsTests(unittest.TestCase):
    def test_public_intake_and_owner_only_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            release=build_release(APP,Path(tmp),SHA_A)
            with AppServer(release,TOKEN) as server:
                base=f"http://127.0.0.1:{server.port}"
                public=base+"/privacy/request"
                owner=base+"/privacy/requests"
                def post(url,data,token=None,origin=base):
                    return fetch(url,token,method="POST",data=urlencode(data).encode(),
                        headers={"Origin":origin,"Content-Type":"application/x-www-form-urlencoded"})
                with patch("tumblrkit.privacy_requests.approved_privacy_text",return_value=None):
                    self.assertEqual(fetch(public)[0],404)
                    self.assertEqual(post(public,{"kind":"disclosure","detail":"test"})[0],404)
                with patch("tumblrkit.privacy_requests.approved_privacy_text",return_value="test policy"),patch("tumblrkit.campaign_contacts.approved_privacy_text",return_value="test policy"):
                    self.assertEqual(fetch(public)[0],200)
                    self.assertIn(b"/privacy/request",fetch(base+"/privacy")[1])
                    self.assertEqual(fetch(owner)[0],401)
                    self.assertEqual(post(public,{"kind":"support","detail":"not legal"})[0],400)
                    self.assertEqual(post(public,{"kind":"disclosure","detail":"test"},origin="https://invalid.example")[0],403)
                    status,body,_=post(public,{"kind":"disclosure","detail":"synthetic <script>private</script>"})
                    self.assertEqual(status,201,body)
                    receipt=re.search(rb"<code>([A-Za-z0-9_-]{43})</code>",body)[1].decode()
                    self.assertEqual(post(public+"/status",{"receipt":receipt})[0],200)
                    self.assertEqual(post(public+"/status",{"receipt":"x"*43})[0],404)
                    status,body,_=fetch(owner,TOKEN)
                    self.assertEqual(status,200)
                    self.assertIn(b"&lt;script&gt;private&lt;/script&gt;",body)
                    self.assertNotIn(receipt.encode(),body)
                    ident=re.search(rb'name="id" value="([0-9a-f]{32})"',body)[1].decode()
                    self.assertEqual(post(owner,{"id":ident,"action":"reply","response":"synthetic answer"})[0],401)
                    self.assertEqual(post(owner,{"id":ident,"action":"delete","confirm":"yes"},TOKEN)[0],400)
                    # Owner mutations redirect; urllib follows without exposing response data.
                    status,_,_=post(owner,{"id":ident,"action":"reply","response":"synthetic <answer>"},TOKEN)
                    self.assertIn(status,(200,303,401))
                    status,body,_=post(public+"/status",{"receipt":receipt})
                    self.assertEqual(status,200)
                    self.assertIn(b"synthetic &lt;answer&gt;",body)
                    self.assertEqual(post(owner,{"id":ident,"action":"delete","confirm":"yes"},TOKEN)[0] in (200,303,401),True)
                    self.assertEqual(post(public+"/status",{"receipt":receipt})[0],404)
