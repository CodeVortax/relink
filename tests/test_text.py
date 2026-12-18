"""Offline tests for RTL terminal output (relink/text.py) and its CLI flags."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from relink import cli, jobs, text  # noqa: E402

ENV_KEYS = ("RELINK_RTL", "RTL_TERM", "LC_ALL", "LC_CTYPE", "LANG")


class Text(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ENV_KEYS:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        text.set_mode(None)

    def test_detects_rtl(self):
        self.assertTrue(text.has_rtl("مسلسل The Mentalist"))
        self.assertTrue(text.has_rtl("עברית"))
        self.assertFalse(text.has_rtl("The Mentalist S03E17"))
        self.assertFalse(text.has_rtl(""))

    def test_isolate_only_rtl_lines(self):
        lines = text.isolate("plain title\nمسلسل الحلقة 3\nhttps://x/y").split("\n")
        self.assertEqual(lines[0], "plain title")
        self.assertEqual(lines[1], "\u2067مسلسل الحلقة 3\u2069")
        self.assertEqual(lines[2], "https://x/y")

    def test_mode_flag_wins(self):
        os.environ["RELINK_RTL"] = "0"
        self.assertTrue(text.rtl_mode(True))
        self.assertFalse(text.rtl_mode(False))

    def test_mode_from_env(self):
        self.assertFalse(text.rtl_mode())            # no locale, no env: off
        for value, want in (("1", True), ("yes", True), ("0", False), ("off", False)):
            os.environ["RELINK_RTL"] = value
            self.assertEqual(text.rtl_mode(), want, value)
        os.environ.pop("RELINK_RTL")
        os.environ["RTL_TERM"] = "1"
        self.assertTrue(text.rtl_mode())

    def test_mode_from_locale(self):
        os.environ["LANG"] = "ar_EG.UTF-8"
        self.assertTrue(text.rtl_mode())
        os.environ["LANG"] = "en_US.UTF-8"
        self.assertFalse(text.rtl_mode())

    def test_out_follows_mode(self):
        text.set_mode(False)
        self.assertEqual(text.out("مسلسل"), "مسلسل")
        text.set_mode(True)
        self.assertEqual(text.out("مسلسل"), "\u2067مسلسل\u2069")
        self.assertEqual(text.out("hello"), "hello")


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = os.environ.get("RELINK_HOME")
        os.environ["RELINK_HOME"] = str(self.tmp)
        jobs.save({"id": "abc123", "url": "https://x/1", "quality": "best",
                   "dest": str(self.tmp / "مسلسل الحلقة 3.mp4"), "status": "done"})

    def tearDown(self):
        if self.home is None:
            os.environ.pop("RELINK_HOME", None)
        else:
            os.environ["RELINK_HOME"] = self.home

    def run_list(self, *flags):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["list", *flags])
        return code, buf.getvalue()

    def test_list_rtl_flag(self):
        code, out = self.run_list("--rtl")
        self.assertEqual(code, 0)
        self.assertIn("\u2067", out)
        self.assertIn("مسلسل الحلقة 3.mp4", out)

    def test_list_no_rtl_flag(self):
        code, out = self.run_list("--no-rtl")
        self.assertEqual(code, 0)
        self.assertNotIn("\u2067", out)
        self.assertIn("مسلسل الحلقة 3.mp4", out)

    def test_rtl_env(self):
        os.environ["RELINK_RTL"] = "1"
        try:
            code, out = self.run_list()
        finally:
            os.environ.pop("RELINK_RTL", None)
        self.assertEqual(code, 0)
        self.assertIn("\u2067", out)


if __name__ == "__main__":
    unittest.main()
