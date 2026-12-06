"""Documented NPF media details; offline validation only."""
import json
import unittest
from tumblrkit.official_post_write import prepare


class OfficialNPFDetailsTests(unittest.TestCase):
    def check(self,blocks):
        fields,_=prepare("tumblr_api.post_npf_create",{"post_spec":json.dumps({"content":blocks,"state":"draft"})})
        return json.loads(fields["post_spec"])["content"]

    def test_documented_media_details_retained(self):
        blocks=[{"type":"image","media":[{"url":"https://example.org/x.jpg","cropped":True,"has_original_dimensions":False}],"colors":{"c0":"abc","c1":"aabbcc"}},
                {"type":"audio","provider":"spotify","url":"https://example.org/audio","metadata":{"track":{"duration":15,"labels":["a",True,None]}}},
                {"type":"video","provider":"youtube","url":"https://example.org/video","metadata":{"id":"xyz"}}]
        self.assertEqual(self.check(blocks),blocks)

    def test_reject_malformed_and_consumption_only_fields(self):
        for media in ({"url":"https://example.org/x.jpg","cropped":"true"},
                      {"url":"https://example.org/x.jpg","original_dimensions_missing":True}):
            with self.assertRaises(ValueError):
                self.check([{"type":"image","media":[media]}])
        for metadata in ([],{"bad":float("nan")}):
            with self.assertRaises(ValueError):
                self.check([{"type":"audio","provider":"spotify","url":"https://example.org/audio","metadata":metadata}])
        with self.assertRaises(ValueError):
            self.check([{"type":"image","media":[{"url":"https://example.org/x.jpg"}],"colors":{"x":"no"}}])
