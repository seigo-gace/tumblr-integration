"""Exact owner commands for attachment publishing and scheduling."""
import json
import unittest
from tumblrkit.chat_media_post import proposal


class ChatMediaScheduleTests(unittest.TestCase):
    def setUp(self):
        self.records=[{"id":"a"*32,"media_type":"video/mp4"}]

    def test_schedule_keeps_exact_timezone_and_caption(self):
        result=proposal(self.records,"添付した動画をTumblrに予約投稿して\n予約日時: 2030-01-01T12:30:00+09:00\n本文: 本文\nタグ: art",None,False)
        spec=json.loads(result["post_spec"])
        self.assertEqual(spec["state"],"queue")
        self.assertEqual(spec["publish_on"],"2030-01-01T12:30:00+09:00")
        self.assertEqual(spec["content"][0]["text"],"本文")
        self.assertEqual(spec["tags"],"art")

    def test_explicit_schedule_and_timezone_guard(self):
        opts={"state":"queue","publish_on":"2030-01-01T03:30:00Z"}
        spec=json.loads(proposal(self.records,"",opts,True)["post_spec"])
        self.assertEqual(spec["publish_on"],opts["publish_on"])
        for bad in ({"state":"published","publish_on":opts["publish_on"]},
                    {"state":"queue","publish_on":"2030-01-01T12:30:00"}):
            with self.assertRaisesRegex(ValueError,"media_post_input_invalid"):
                proposal(self.records,"",bad,True)
        with self.assertRaisesRegex(ValueError,"media_post_input_invalid"):
            proposal(self.records,"この動画を予約投稿して",None,False)

    def test_save_is_not_publication_and_negative_not_matched(self):
        self.assertIsNone(proposal(self.records,"この動画を保存して",None,False))
        self.assertIsNone(proposal(self.records,"この動画を投稿しないで",None,False))
        result=proposal(self.records,"この動画を下書きに保存して",None,False)
        self.assertEqual(json.loads(result["post_spec"])["state"],"draft")

    def test_original_particle_optional_remains_supported(self):
        for message in ("この動画投稿して","この動画を投稿して","投稿して"):
            self.assertEqual(json.loads(proposal(self.records,message,None,False)["post_spec"])["state"],"published")
