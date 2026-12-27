import json
import unittest

from app.services.facebook import facebook_content_type, is_facebook_url
from app.services.facebook_page import extract_media


def page(data):
    return f'<script type="application/json" data-sjs>{json.dumps(data)}</script>'


def photo(ident, width=1000):
    return {"__typename": "Photo", "id": ident, "viewer_image": {"uri": f"https://x.fbcdn.net/{ident}.jpg", "width": width}}


class PageTests(unittest.TestCase):
    def test_post_takes_only_requested_post_and_skips_comments(self):
        data = [
            {"post_id": "1", "attachments": [{"media": photo("other")}]},
            {"post_id": "2", "attachments": [
                {"all_subattachments": {"nodes": [{"media": photo("a")}, {"media": photo("b")}]}},
                {"comment_info": {"media": photo("comment")}},
            ]},
        ]
        items = extract_media("https://www.facebook.com/u/posts/2", page(data))
        self.assertEqual([i.url[-5] for i in items], ["a", "b"])
        self.assertEqual(extract_media("https://www.facebook.com/u/posts/999", page(data)), [])

    def test_story_picks_requested_card(self):
        video = {"__typename": "Video", "id": "v", "videoDeliveryLegacyFields": {
            "browser_native_sd_url": "https://x.fbcdn.net/sd.mp4",
            "browser_native_hd_url": "https://x.fbcdn.net/hd.mp4"}}
        data = {"unified_stories": {"edges": [
            {"node": {"id": "AAA=", "attachments": [{"media": video}]}},
            {"node": {"id": "BBB=", "attachments": [{"media": photo("p")}]}},
        ]}}
        url = "https://www.facebook.com/stories/10/AAA=/"
        self.assertTrue(is_facebook_url(url))
        self.assertEqual(facebook_content_type(url), "Story")
        self.assertEqual([i.url for i in extract_media(url, page(data))], ["https://x.fbcdn.net/hd.mp4"])
        self.assertEqual(len(extract_media("https://www.facebook.com/stories/10", page(data))), 2)
