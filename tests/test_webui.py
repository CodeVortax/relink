"""Offline tests for the local web UI (relink/webui.py) against the fake sites."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import fake_site  # noqa: E402
from test_hls import HlsSite  # noqa: E402
from relink import webui  # noqa: E402


def local_template_dir(tmp, port):
    """The real mycima.yml with only `match` and `site.root` pointed at the fake site."""
    d = yaml.safe_load((ROOT / "templates" / "mycima.yml").read_text(encoding="utf-8"))
    d["match"] = r"^http://127\.0\.0\.1:\d+/(?:play|watch|downloads)\.php\?vid=(?P<vid>\w+)"
    d["site"] = {"root": f"http://127.0.0.1:{port}/"}
    tdir = Path(tmp) / "templates"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "local.yml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


class WebUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.environ.get("RELINK_HOME")
        os.environ["RELINK_HOME"] = self.tmp
        self.server, self.state, self.port = fake_site.start("clean")
        local_template_dir(self.tmp, self.port)
        self.hls_site = HlsSite()
        api = webui.Api(retries=1, timeout=15, log=lambda m: None)
        self.http = webui.make_server(0, "127.0.0.1", api)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.play = f"http://127.0.0.1:{self.port}/play.php?vid={fake_site.VID}"

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.server.shutdown()
        self.server.server_close()
        self.hls_site.close()
        if self.home is None:
            os.environ.pop("RELINK_HOME", None)
        else:
            os.environ["RELINK_HOME"] = self.home

    def get(self, path):
        with urlopen(self.base + path) as r:
            return r.read()

    def test_index_page(self):
        page = self.get("/").decode("utf-8")
        self.assertIn("relink", page)
        self.assertIn("بحث", page)
        self.assertIn("/api/search", page)

    def test_sites_lists_search_templates(self):
        rows = json.loads(self.get("/api/sites"))
        self.assertIn("mycima", [r["name"] for r in rows])

    def test_search(self):
        out = json.loads(self.get("/api/search?q=mentalist&site=mycima"))
        self.assertEqual(len(out["results"]), 3)
        self.assertEqual(out["results"][0]["site"], "mycima")
        self.assertTrue(out["results"][0]["title"].startswith("مسلسل The Mentalist"))
        self.assertTrue(out["results"][0]["url"].startswith(f"http://127.0.0.1:{self.port}/watch.php"))
        self.assertEqual(out["errors"], {})

    def test_info_shows_providers_and_stream(self):
        out = json.loads(self.get("/api/info?url=" + quote(self.play, safe="") + "&quality=hd"))
        self.assertEqual(out["site"], "mycima")
        self.assertTrue(out["title"].startswith("مسلسل The Mentalist"))
        names = {s["name"]: s["supported"] for s in out["servers"]}
        self.assertEqual(names, {"Vipserver": True, "Vkvideo": False, "Mixdrop": False})
        self.assertEqual(len(out["streams"]), 1)
        stream = out["streams"][0]
        self.assertEqual(stream["server"], "Vipserver")
        self.assertIn("HD quality", stream["quality"])
        self.assertTrue(stream["url"].endswith("?t=tok1&s=1&e=43200"))
        self.assertEqual(stream["filename"], "The.Mentalist.S03.E17.mp4")
        self.assertFalse(stream["hls"])

    def test_download_goes_through_relink(self):
        data = self.get("/download?url=" + quote(self.play, safe="") +
                        "&server=Vipserver&quality=hd")
        self.assertEqual(data, fake_site.FILE)

    def test_download_of_an_hls_playlist(self):
        url = quote(self.hls_site.base + "/master.m3u8", safe="")
        data = self.get("/download?url=" + url + "&quality=best")
        self.assertEqual(data, HlsSite.INIT + b"".join(HlsSite.HD))

    def test_stream_redirects_an_hls_playlist(self):
        url = quote(self.hls_site.base + "/master.m3u8", safe="")
        with urlopen(self.base + "/stream?url=" + url) as r:
            self.assertEqual(r.status, 200)          # urlopen follows the 302
            self.assertTrue(r.geturl().endswith("/master.m3u8"))

    def test_bad_url_is_a_json_error(self):
        from urllib.error import HTTPError
        with self.assertRaises(HTTPError) as cm:
            self.get("/api/info?url=" + quote("https://nothing.test/x", safe=""))
        body = json.loads(cm.exception.read())
        cm.exception.close()
        self.assertIn("no template", body["error"])


if __name__ == "__main__":
    unittest.main()
