import unittest

from app.services.pinterest import is_pinterest_url, pinterest_content_type


class PinterestUrlTests(unittest.TestCase):
    def test_accepts_pin_and_short_urls(self):
        self.assertTrue(is_pinterest_url("https://www.pinterest.com/pin/123456789/"))
        self.assertTrue(is_pinterest_url("https://pin.it/abcDEF1"))
        self.assertTrue(is_pinterest_url("https://id.pinterest.com/pin/987654321/"))

    def test_classifies_content_types(self):
        self.assertEqual(pinterest_content_type("https://pin.it/abc/"), "Short Pin")
        self.assertEqual(pinterest_content_type("https://www.pinterest.com/pin/123/"), "Pin")

    def test_rejects_lookalike_and_credentials(self):
        self.assertFalse(is_pinterest_url("https://pinterest.com.evil.org/pin/123/"))
        self.assertFalse(is_pinterest_url("https://user:pass@pinterest.com/pin/123/"))


if __name__ == "__main__":
    unittest.main()
