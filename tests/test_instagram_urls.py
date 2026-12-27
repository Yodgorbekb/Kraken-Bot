import unittest
from unittest.mock import MagicMock, patch

import yt_dlp
from gallery_dl import extractor as gallery_dl_extractor

from app.services.instagram import (
    InstagramAccessError,
    InstagramRateLimitError,
    _translate_error,
    inspect_instagram_url,
    instagram_content_type,
    is_instagram_url,
)


class InstagramUrlTests(unittest.TestCase):
    def test_accepts_reel(self):
        self.assertTrue(is_instagram_url("https://www.instagram.com/reel/ABC123/"))

    def test_accepts_reels_path(self):
        self.assertTrue(is_instagram_url("https://instagram.com/reels/ABC123/"))

    def test_accepts_post(self):
        self.assertTrue(is_instagram_url("https://www.instagram.com/p/ABC123/"))

    def test_accepts_igtv(self):
        self.assertTrue(is_instagram_url("https://www.instagram.com/tv/ABC123/"))

    def test_installed_extractor_recognizes_reel_and_story_urls(self):
        with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
            instagram = ydl.get_info_extractor("Instagram")
            story = ydl.get_info_extractor("InstagramStory")
            self.assertTrue(instagram.suitable("https://www.instagram.com/reel/ABC123/"))
            self.assertTrue(instagram.suitable("https://www.instagram.com/p/ABC123/"))
            self.assertTrue(story.suitable("https://www.instagram.com/stories/user/123456789/"))

        highlight_urls = (
            "https://www.instagram.com/stories/highlights/123456789/",
            "https://www.instagram.com/s/aGlnaGxpZ2h0OjEyMzQ1/",
        )
        for url in highlight_urls:
            extractor = gallery_dl_extractor.find(url)
            self.assertIsNotNone(extractor)
            self.assertEqual(type(extractor).__name__, "InstagramStoriesExtractor")

    def test_accepts_story(self):
        self.assertTrue(
            is_instagram_url("https://www.instagram.com/stories/example_user/123456789/")
        )

    def test_accepts_share_path(self):
        self.assertTrue(is_instagram_url("https://www.instagram.com/share/reel/ABC123/"))

    def test_accepts_highlight_permalink(self):
        self.assertTrue(
            is_instagram_url("https://www.instagram.com/stories/highlights/123456789/")
        )

    def test_accepts_legacy_highlight_share_link(self):
        self.assertTrue(
            is_instagram_url("https://www.instagram.com/s/aGlnaGxpZ2h0OjEyMzQ1/")
        )

    def test_highlight_links_are_classified_separately_from_stories(self):
        self.assertEqual(
            instagram_content_type("https://www.instagram.com/stories/highlights/123456789/"),
            "Highlight",
        )
        self.assertEqual(
            instagram_content_type("https://www.instagram.com/stories/example/123456789/"),
            "Story",
        )

    def test_rejects_lookalike_host(self):
        self.assertFalse(is_instagram_url("https://instagram.com.example.org/reel/ABC123/"))

    def test_rejects_profile_url(self):
        self.assertFalse(is_instagram_url("https://www.instagram.com/example_user/"))

    def test_rejects_non_https_scheme(self):
        self.assertFalse(is_instagram_url("javascript://instagram.com/reel/ABC123/"))

    def test_rejects_url_credentials(self):
        self.assertFalse(is_instagram_url("https://user:pass@instagram.com/reel/ABC123/"))

    def test_login_error_is_reported_as_access_restriction(self):
        result = _translate_error(Exception("You need to log in to access this content"))
        self.assertIsInstance(result, InstagramAccessError)
        self.assertIn("login", str(result).lower())

    def test_gallery_dl_401_is_reported_as_login_or_access_restriction(self):
        result = _translate_error(
            Exception(
                "HttpError: '401 Unauthorized' for "
                "'https://www.instagram.com/api/v1/media/example/info/'"
            )
        )
        self.assertIsInstance(result, InstagramAccessError)
        self.assertIn("login", str(result).lower())

    def test_empty_media_response_is_reported_as_access_restriction(self):
        result = _translate_error(Exception("Instagram sent an empty media response"))
        self.assertIsInstance(result, InstagramAccessError)

    def test_rate_limit_is_not_misreported_as_private(self):
        result = _translate_error(Exception("rate-limit reached"))
        self.assertIsInstance(result, InstagramRateLimitError)
        self.assertNotIsInstance(result, InstagramAccessError)

    def test_inspect_extracts_carousel_qualities(self):
        fake_info = {
            "_type": "playlist",
            "title": "Instagram Carousel",
            "uploader": "example_creator",
            "entries": [
                {
                    "formats": [
                        {"height": 720, "vcodec": "h264", "url": "https://cdn.example/v1.mp4"},
                        {"height": 1080, "vcodec": "h264", "url": "https://cdn.example/v2.mp4"},
                    ],
                    "ext": "mp4",
                },
                {
                    "formats": [
                        {"height": 480, "vcodec": "h264", "url": "https://cdn.example/v3.mp4"},
                    ],
                    "ext": "mp4",
                },
            ],
        }

        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value.extract_info.return_value = fake_info

        with patch("app.services.instagram.yt_dlp.YoutubeDL", return_value=fake_ydl):
            info = inspect_instagram_url(
                "https://www.instagram.com/p/ABC123/",
                240,
            )

        self.assertEqual(info.available_heights, (1080, 720, 480))
        self.assertEqual(info.item_count, 2)
        self.assertIn("video", info.media_types)


if __name__ == "__main__":
    unittest.main()
