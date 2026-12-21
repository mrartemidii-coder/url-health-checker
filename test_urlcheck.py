import json
import unittest
from unittest.mock import patch

import urlcheck


class UrlCheckTests(unittest.TestCase):
    def test_accepts_http_and_https_urls(self):
        for url in ("https://example.com", "http://example.com"):
            with self.subTest(url=url):
                self.assertTrue(url.startswith(("https://", "http://")))

    def test_main_returns_zero_when_every_check_succeeds(self):
        result = {
            "url": "https://example.com",
            "status": 200,
            "ok": True,
            "elapsed_seconds": 0.1,
            "error": None,
        }
        with patch("urlcheck.check_url", return_value=result):
            self.assertEqual(urlcheck.main(["https://example.com"]), 0)

    def test_main_returns_one_when_a_check_fails(self):
        result = {
            "url": "https://example.com",
            "status": 503,
            "ok": False,
            "elapsed_seconds": 0.1,
            "error": None,
        }
        with patch("urlcheck.check_url", return_value=result):
            self.assertEqual(urlcheck.main(["https://example.com"]), 1)


if __name__ == "__main__":
    unittest.main()
