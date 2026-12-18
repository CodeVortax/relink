"""Offline tests for HLS downloads (relink/hls.py) against a local fake HLS server."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from relink import cli, hls  # noqa: E402


class Link:
    def __init__(self, url, referer=None):
        self.url, self.referer = url, referer


class HlsSite:
    INIT = b"INIT"
    HD = [b"hd0", b"hd1", b"hd2", b"hd3"]
    LOW = [b"lo0", b"lo1"]

    def __init__(self):
        self.requests = []
        hd = ("#EXTM3U\n#EXT-X-MAP:URI=\"init.mp4\"\n"
              + "".join(f"#EXTINF:4,\nseg{i}.ts\n" for i in range(len(self.HD)))
              + "#EXT-X-ENDLIST\n")
        low = ("#EXTM3U\n"
               + "".join(f"#EXTINF:4,\nseg{i}.ts\n" for i in range(len(self.LOW)))
               + "#EXT-X-ENDLIST\n")
        self.files = {
            "/master.m3u8": ("#EXTM3U\n"
                             "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360\n"
                             "/low/index.m3u8\n"
                             "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n"
                             "/hd/index.m3u8\n"),
            "/hd/index.m3u8": hd,
            "/hd/init.mp4": self.INIT,
            "/low/index.m3u8": low,
            **{f"/hd/seg{i}.ts": b for i, b in enumerate(self.HD)},
            **{f"/low/seg{i}.ts": b for i, b in enumerate(self.LOW)},
        }
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urlsplit(self.path)
                outer.requests.append(self.path)
                body = outer.files.get(path.path)
                if body is None or "dead=1" in path.query:
                    self.send_response(403 if "dead=1" in path.query else 404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(200)
                ctype = ("application/vnd.apple.mpegurl" if path.path.endswith(".m3u8")
                         else "video/mp2t")
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Parsing(unittest.TestCase):
    def test_is_hls(self):
        self.assertTrue(hls.is_hls("https://x/a/playlist.m3u8?sign=1"))
        self.assertTrue(hls.is_hls("https://x/stream", "application/vnd.apple.mpegurl"))
        self.assertFalse(hls.is_hls("https://x/a.mp4"))

    def test_parse_and_choose(self):
        master = hls.parse("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x360\nl.m3u8\n"
                           "#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=1920x1080\nh.m3u8\n",
                           "https://x/a/master.m3u8")
        self.assertEqual([v["url"] for v in master["variants"]],
                         ["https://x/a/l.m3u8", "https://x/a/h.m3u8"])
        self.assertEqual(hls.choose_variant(master["variants"], "best"),
                         "https://x/a/h.m3u8")
        self.assertEqual(hls.choose_variant(master["variants"], "low"),
                         "https://x/a/l.m3u8")
        media = hls.parse("#EXTM3U\n#EXT-X-MAP:URI=\"i.mp4\"\n#EXTINF:4,\ns0.ts\n"
                          "#EXTINF:4,\nhttps://y/s1.ts\n#EXT-X-ENDLIST\n",
                          "https://x/a/p.m3u8")
        self.assertEqual(media["segments"], ["https://x/a/s0.ts", "https://y/s1.ts"])
        self.assertEqual(media["init"], "https://x/a/i.mp4")
        self.assertTrue(media["endlist"])


class Download(unittest.TestCase):
    def setUp(self):
        self.site = HlsSite()
        self.tmp = Path(tempfile.mkdtemp())
        self.dest = self.tmp / "movie.ts"

    def tearDown(self):
        self.site.close()

    def run_hls(self, get_link, **kw):
        return hls.download(get_link, str(self.dest), progress=False, log=lambda m: None,
                            sleep=lambda s: None, **kw)

    def master(self, quality="best"):
        return lambda refresh: Link(self.site.base + "/master.m3u8")

    def test_best_variant_with_init_segment(self):
        self.run_hls(self.master())
        self.assertEqual(self.dest.read_bytes(), HlsSite.INIT + b"".join(HlsSite.HD))
        self.assertIn("/hd/index.m3u8", self.site.requests)
        self.assertNotIn("/low/index.m3u8", self.site.requests)
        self.assertFalse(Path(str(self.dest) + ".part").exists())

    def test_low_quality(self):
        self.run_hls(self.master(), quality="low")
        self.assertEqual(self.dest.read_bytes(), b"".join(HlsSite.LOW))
        self.assertIn("/low/index.m3u8", self.site.requests)
        self.assertNotIn("/hd/index.m3u8", self.site.requests)

    def test_resume_skips_done_segments(self):
        part = Path(str(self.dest) + ".part")
        part.write_bytes(HlsSite.INIT + HlsSite.HD[0])
        Path(str(part) + ".hls").write_text(
            json.dumps({"done": 1, "total": len(HlsSite.HD), "init_written": True}))
        self.run_hls(self.master())
        self.assertEqual(self.dest.read_bytes(), HlsSite.INIT + b"".join(HlsSite.HD))
        self.assertNotIn("/hd/seg0.ts", self.site.requests)
        self.assertIn("/hd/seg1.ts", self.site.requests)

    def test_expired_playlist_asks_for_a_fresh_link(self):
        calls = []

        def get_link(refresh):
            calls.append(refresh)
            if len(calls) == 1:
                return Link(self.site.base + "/master.m3u8?dead=1")
            return Link(self.site.base + "/master.m3u8")

        self.run_hls(get_link)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1])
        self.assertEqual(self.dest.read_bytes(), HlsSite.INIT + b"".join(HlsSite.HD))

    def test_gives_up_when_the_playlist_never_works(self):
        with self.assertRaises(hls.HlsError):
            self.run_hls(lambda refresh: Link(self.site.base + "/master.m3u8?dead=1"),
                         max_fails=1)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = os.environ.get("RELINK_HOME")
        os.environ["RELINK_HOME"] = str(self.tmp)
        self.site = HlsSite()

    def tearDown(self):
        self.site.close()
        if self.home is None:
            os.environ.pop("RELINK_HOME", None)
        else:
            os.environ["RELINK_HOME"] = self.home

    def test_get_m3u8_url_downloads_segments(self):
        out = self.tmp / "out"
        code = cli.main(["get", self.site.base + "/master.m3u8", "--out", str(out),
                         "--no-progress"])
        self.assertEqual(code, 0)
        self.assertEqual((out / "master.ts").read_bytes(), HlsSite.INIT + b"".join(HlsSite.HD))


if __name__ == "__main__":
    unittest.main()
