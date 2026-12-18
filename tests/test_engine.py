"""Offline tests for the newer template steps (json, filter, map, join, server, vars,
host extends) and for the direct / archive templates.

Run:  python -m unittest discover -s tests -v
"""
import contextlib
import email.message
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from relink import cli  # noqa: E402
from relink.engine import (Engine, ResolveError, Template, TemplateError,  # noqa: E402
                           find_template, load_templates)
from relink.net import Response  # noqa: E402


class FakeClient:
    """request() answers from {substring: body} so a template chain needs no network."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def request(self, url, data=None, referer=None, ajax=False):
        self.calls.append((url, data))
        for key, body in self.pages.items():
            if key in url:
                return Response(200, url, email.message.Message(), body.encode("utf-8"))
        raise AssertionError(f"unexpected request {url}")


def tpl(text):
    return Template(yaml.safe_load(text))


def engine(pages):
    return Engine(FakeClient(pages))


class Steps(unittest.TestCase):
    def test_json_filter_map_chain(self):
        t = tpl("""
name: t
match: '^https?://t/(?P<id>\\w+)$'
servers:
  steps:
    - get: "https://api.test/{id}"
    - json: {path: files, as: files}
    - filter: {from: files, key: name, match: '\\.mp4$', as: media}
    - map:
        from: media
        as: servers
        fields: {name: direct, embed: "https://cdn.test/{id}/{item.name}"}
hosts:
  direct:
    steps:
      - set: {direct: "{embed}"}
    result: "{direct}"
""")
        body = json.dumps({"files": [{"name": "readme.txt"}, {"name": "movie.mp4"}]})
        r = engine({"api.test/abc": body}).resolve(t, "https://t/abc")
        self.assertEqual(r.url, "https://cdn.test/abc/movie.mp4")
        self.assertEqual(r.filename, "movie.mp4")

    def test_json_path_into_list_and_errors(self):
        t = tpl("""
name: t
match: '^https?://t/(?P<id>\\w+)$'
servers:
  steps:
    - get: "https://api.test/{id}"
    - json: {path: data.items.0.name, as: first}
    - server: {name: direct, embed: "https://cdn/{first}"}
hosts:
  direct: {steps: [{set: {direct: "{embed}"}}], result: "{direct}"}
""")
        body = json.dumps({"data": {"items": [{"name": "a.mp4"}]}})
        self.assertEqual(engine({"api.test/1": body}).resolve(t, "https://t/1").url,
                         "https://cdn/a.mp4")
        with self.assertRaises(ResolveError):
            engine({"api.test/1": "{not json"}).resolve(t, "https://t/1")
        with self.assertRaises(ResolveError):
            engine({"api.test/1": '{"data": {}}'}).resolve(t, "https://t/1")

    def test_vars_and_join(self):
        t = tpl("""
name: t
match: '^https?://j\\.test/(?P<query>\\w+)$'
vars: {cdn: "https://cdn.test", folder: media}
servers:
  steps:
    - post: {url: "{origin}/api", form: {q: "{query}"}}
    - json: {path: items, as: items}
    - join: {from: items, key: id, sep: ",", as: ids}
    - server: {name: direct, embed: "{cdn}/{folder}/{ids}.mp4"}
hosts:
  direct: {steps: [{set: {direct: "{embed}"}}], result: "{direct}"}
""")
        body = json.dumps({"items": [{"id": "a"}, {"id": "b"}]})
        r = engine({"j.test/api": body}).resolve(t, "http://j.test/hello")
        self.assertEqual(r.url, "https://cdn.test/media/a,b.mp4")

    def test_host_extends(self):
        t = tpl("""
name: t
match: '^https?://e/(?P<code>\\w+)$'
servers:
  steps:
    - server: {name: child, embed: "https://cdn/{code}.mp4"}
hosts:
  base:
    steps: [{set: {direct: "{embed}"}}]
    result: "{direct}"
  child:
    extends: base
    steps: [{set: {direct: "{embed}?hd=1"}}]
""")
        self.assertEqual(engine({}).resolve(t, "https://e/abc").url,
                         "https://cdn/abc.mp4?hd=1")
        self.assertEqual(set(t.hosts()), {"base", "child"})

    def test_host_extends_loop_is_reported(self):
        t = tpl("""
name: t
match: '^https?://e/$'
hosts:
  a: {extends: b, steps: [{set: {x: "1"}}]}
  b: {extends: a, steps: [{set: {x: "2"}}]}
""")
        with self.assertRaises(TemplateError):
            t.hosts()


class ShippedTemplates(unittest.TestCase):
    def test_every_template_loads(self):
        names = {t.name for t in load_templates()}
        self.assertTrue({"mycima", "direct", "archive"} <= names)

    def test_direct_matches_media_urls(self):
        t = find_template("https://cdn.example.com/a/movie.mp4?sig=1", load_templates())
        self.assertEqual(t.name, "direct")
        self.assertIsNone(find_template("https://example.com/page", load_templates()))

    def test_noorplay_template_offline(self):
        data = yaml.safe_load((ROOT / "templates" / "noorplay.yml").read_text(encoding="utf-8"))
        t = Template(data)
        watch = ('<html><head><title>مسلسل تجريبي</title></head><body>'
                 '<div data-embed-url="//player.mangomolo.com/v1/video?id=1&amp;user_id=2">'
                 '</div></body></html>')
        player = ('<script>var source = [{ src: '
                  '"https://cdn.test/x/playlist.m3u8?sign=1&amp;t=2" }];</script>')
        c = FakeClient({"noorplay.com/ar/show/1": watch, "player.mangomolo.com": player})
        r = Engine(c).resolve(t, "https://noorplay.com/ar/show/1/slug")
        self.assertEqual(r.url, "https://cdn.test/x/playlist.m3u8?sign=1&t=2")
        self.assertEqual(r.filename, "مسلسل تجريبي.ts")
        self.assertEqual(r.server, "mangomolo")

    def test_archive_template_against_metadata_api(self):
        data = yaml.safe_load((ROOT / "templates" / "archive.yml").read_text(encoding="utf-8"))
        t = Template(data)
        body = json.dumps({"files": [{"name": "cover.jpg"}, {"name": "movie.MP4"},
                                     {"name": "notes.txt"}]})
        r = engine({"archive.org/metadata/abc": body}).resolve(
            t, "https://archive.org/details/abc")
        self.assertEqual(r.url, "https://archive.org/download/abc/movie.MP4")
        self.assertEqual(r.filename, "movie.MP4")


class FileServer:
    """A tiny server that serves whole files (enough for a clean direct download)."""

    def __init__(self, files):
        self.files = files
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                body = outer.files.get(self.path.split("?")[0])
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = os.environ.get("RELINK_HOME")
        os.environ["RELINK_HOME"] = str(self.tmp)
        self.srv = FileServer({"/a.mp4": b"a" * 5000, "/b.mp4": b"b" * 7000})
        self.out = self.tmp / "out"

    def tearDown(self):
        self.srv.close()
        if self.home is None:
            os.environ.pop("RELINK_HOME", None)
        else:
            os.environ["RELINK_HOME"] = self.home

    def test_get_direct_template(self):
        code = cli.main(["get", self.srv.base + "/a.mp4", "--out", str(self.out), "--no-progress"])
        self.assertEqual(code, 0)
        self.assertEqual((self.out / "a.mp4").read_bytes(), b"a" * 5000)

    def test_get_json_output(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["get", self.srv.base + "/a.mp4", "--dry", "--json"])
        self.assertEqual(code, 0)
        info = json.loads(buf.getvalue())
        self.assertEqual(info["filename"], "a.mp4")
        self.assertEqual(info["server"], "direct")

    def test_batch(self):
        listing = self.tmp / "urls.txt"
        listing.write_text(f"# two files\n{self.srv.base}/a.mp4\n\n{self.srv.base}/b.mp4\n",
                           encoding="utf-8")
        code = cli.main(["batch", str(listing), "--out", str(self.out), "--no-progress"])
        self.assertEqual(code, 0)
        self.assertEqual((self.out / "a.mp4").read_bytes(), b"a" * 5000)
        self.assertEqual((self.out / "b.mp4").read_bytes(), b"b" * 7000)

    def test_sites_lists_templates(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["sites"])
        self.assertEqual(code, 0)
        self.assertIn("mycima", buf.getvalue())
        self.assertIn("direct", buf.getvalue())
        self.assertIn("archive", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
