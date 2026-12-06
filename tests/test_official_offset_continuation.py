"""Short official offset pages must not discard continuation."""
import unittest
from urllib.parse import urlsplit, parse_qs
from tumblrkit.tumblr_read import TumblrReadAdapter
from tumblrkit.official_operations import perform


class ShortPageTransport:
    def __init__(self):
        self.calls=[]
    def get(self,path,bearer):
        self.calls.append(path)
        if path=="/v2/user/info":
            data={"user":{"blogs":[{"name":"owner"}]}}
        else:
            offset=int(parse_qs(urlsplit(path).query).get("offset",["0"])[0])
            data={"posts":[{"id_string":str(123-offset),"summary":"sample","type":"text","date":"today"}] if offset<3 else []}
            if offset<2:
                data["_links"]={"next":{"href":"https://untrusted.invalid","query_params":{"offset":offset+1}}}
        return {"meta":{"status":200},"response":data}


class OfficialOffsetContinuationTests(unittest.TestCase):
    def test_queue_and_submissions_keep_filters_and_short_page_continuation(self):
        for action in ("tumblr_api.queue","tumblr_api.submissions"):
            with self.subTest(action=action):
                transport=ShortPageTransport()
                adapter=TumblrReadAdapter("owner","unused",transport=transport,token_provider=lambda:"fixture")
                fields={"offset":"1","post_filter":"text"}
                if action=="tumblr_api.queue":fields["limit"]="5"
                first=perform(adapter,action,fields)["view"]
                self.assertTrue(first["partial"])
                self.assertEqual(first["next_fields"],{**fields,"offset":"2"})
                second=perform(adapter,action,first["next_fields"])["view"]
                self.assertFalse(second["partial"])
                self.assertIsNone(second["next_fields"])
                self.assertNotIn("untrusted.invalid",str(transport.calls))
