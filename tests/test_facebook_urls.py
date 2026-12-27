import unittest

from app.services.facebook import facebook_content_type, is_facebook_url


class FacebookUrlTests(unittest.TestCase):
    def test_accepts_watch_and_reel_urls(self):
        self.assertTrue(is_facebook_url("https://www.facebook.com/watch/?v=123456789"))
        self.assertTrue(is_facebook_url("https://www.facebook.com/reel/987654321"))
        self.assertTrue(is_facebook_url("https://fb.watch/abcDEF123/"))

    def test_classifies_content_types(self):
        self.assertEqual(facebook_content_type("https://fb.watch/abc/"), "Watch")
        self.assertEqual(facebook_content_type("https://www.facebook.com/reel/123/"), "Reel")
        self.assertEqual(facebook_content_type("https://www.facebook.com/watch/?v=1"), "Video")

    def test_rejects_lookalike_and_credentials(self):
        self.assertFalse(is_facebook_url("https://facebook.com.evil.org/watch/?v=1"))
        self.assertFalse(is_facebook_url("https://user:pass@facebook.com/watch/?v=1"))


if __name__ == "__main__":
    unittest.main()
