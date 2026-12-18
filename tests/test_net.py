"""Offline tests for cookie files, challenge detection and the User-Agent override."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from relink.net import Client, challenge, cookies_from_file  # noqa: E402

NETSCAPE = """# Netscape HTTP Cookie File
.example.org\tTRUE\t/\tFALSE\t0\tcf_clearance\tabc123
#HttpOnly_.example.org\tTRUE\t/\tFALSE\t0\tsession\thidden
.other.com\tTRUE\t/\tFALSE\t0\ttracker\tno
"""

JSON_COOKIES = """[
 {"domain": ".example.org", "name": "cf_clearance", "value": "abc123"},
 {"domain": "other.com", "name": "x", "value": "y"}
]"""


class Cookies(unittest.TestCase):
    def file(self, text, name="cookies.txt"):
        p = Path(tempfile.mkdtemp()) / name
        p.write_text(text, encoding="utf-8")
        return p

    def test_netscape_file_for_a_domain(self):
        h = cookies_from_file(self.file(NETSCAPE), "https://www.example.org/watch/1")
        self.assertEqual(h, "cf_clearance=abc123; session=hidden")

    def test_netscape_without_url_keeps_everything(self):
        h = cookies_from_file(self.file(NETSCAPE))
        self.assertIn("tracker=no", h)
        self.assertIn("cf_clearance=abc123", h)

    def test_json_export(self):
        h = cookies_from_file(self.file(JSON_COOKIES, "cookies.json"), "https://example.org/")
        self.assertEqual(h, "cf_clearance=abc123")

    def test_unknown_domain_gives_nothing(self):
        self.assertEqual(cookies_from_file(self.file(NETSCAPE), "https://nope.test/"), "")


class Challenge(unittest.TestCase):
    def test_cloudflare_pages(self):
        self.assertTrue(challenge(403, b"<title>Just a moment...</title>"))
        self.assertTrue(challenge(503, b"<script>window._cf_chl_opt={}</script>"))
        self.assertTrue(challenge(429, b"<div id='challenge-platform'>"))

    def test_normal_errors_are_not_challenges(self):
        self.assertFalse(challenge(403, b"<h1>Forbidden</h1>"))
        self.assertFalse(challenge(404, b"Just a moment"))
        self.assertFalse(challenge(200, b"Just a moment"))

    def test_user_agent_override(self):
        c = Client(user_agent="Mozilla/5.0 (test)")
        self.assertEqual(c.headers["User-Agent"], "Mozilla/5.0 (test)")


if __name__ == "__main__":
    unittest.main()
