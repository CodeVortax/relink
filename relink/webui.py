"""A small local web UI for relink.

    relink serve            -> http://127.0.0.1:8765/

Type a query, it searches every template that has `search`, lists the results; clicking
one resolves the page and shows the providers (servers), the stream and download
buttons. Download goes through relink (cookies, referer, HLS segments), so a link that
only works inside the site still works here.

Standard library only. The page is plain HTML/CSS/JS with no external assets.
"""
import json
import os
import re
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, build_opener

from . import hls
from .engine import Engine, ResolveError, find_template, load_templates
from .net import Blocked, Client, NetError, UA, safe_url


class Api:
    """The JSON side of the UI: search, info, resolve."""

    def __init__(self, cookie=None, user_agent=None, retries=3, timeout=45, log=lambda m: None):
        self.cookie, self.user_agent = cookie, user_agent
        self.retries, self.timeout, self.log = retries, timeout, log

    def templates(self):
        """Every template once, in load order: a local override shadows the shipped one."""
        seen, out = set(), []
        for tpl in load_templates():
            if tpl.name not in seen:
                seen.add(tpl.name)
                out.append(tpl)
        return out

    def client(self, tpl):
        req = tpl.d.get("request") or {}
        return Client(headers=req.get("headers"), timeout=req.get("timeout", self.timeout),
                      retries=self.retries or req.get("retries", 3), cookie=self.cookie,
                      user_agent=self.user_agent, log=self.log)

    def engine(self, tpl):
        return Engine(self.client(tpl), self.log)

    def search(self, query, site=None):
        out = {"query": query, "results": [], "errors": {}}
        if not query:
            return out
        for tpl in self.templates():
            if not tpl.d.get("search") or (site and tpl.name != site):
                continue
            try:
                rows = self.engine(tpl).search(tpl, query)
            except Exception as e:                     # one broken site never hides the rest
                out["errors"][tpl.name] = str(e)[:200]
                continue
            for row in rows:
                out["results"].append({"site": tpl.name, "title": row.get("title", ""),
                                       "url": row.get("url", "")})
        return out

    def info(self, url, quality="best", server=None):
        tpl = find_template(url, self.templates())
        if not tpl:
            raise ResolveError("no template matches this URL")
        eng = self.engine(tpl)
        ctx, servers = eng.servers(tpl, url)
        hosts = tpl.hosts()
        out = {"url": url, "site": tpl.name, "title": ctx.get("title") or "",
               "servers": [{"name": s["name"], "supported": s["name"].lower() in hosts,
                            "embed": s["embed"]} for s in servers],
               "streams": []}
        tries = [s for s in servers if s["name"].lower() in hosts]
        if server:
            tries = [s for s in tries if s["name"].lower() == server.lower()]
        for s in tries[:4]:
            try:
                r = eng.resolve(tpl, url, s["name"], quality)
                out["streams"].append({"server": s["name"], "quality": r.label,
                                       "url": r.url, "filename": r.filename,
                                       "hls": hls.is_hls(r.url), "referer": r.referer})
            except (ResolveError, NetError) as e:
                out["streams"].append({"server": s["name"], "error": str(e)[:200]})
        if not out["title"] and out["streams"]:
            out["title"] = out["streams"][0].get("filename", "")
        return out

    def resolve(self, url, quality="best", server=None):
        tpl = find_template(url, self.templates())
        if not tpl:
            raise ResolveError("no template matches this URL")
        return self.engine(tpl).resolve(tpl, url, server, quality)


def content_disposition(name):
    name = name or "download"
    ascii_name = re.sub(r"[^\x20-\x7e]", "_", name).replace('"', "_")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'


# ---------------------------------------------------------------------------- the page

PAGE = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>relink</title>
<style>
:root{--bg:#0f1115;--card:#181c24;--line:#2a3140;--text:#e8ecf3;--dim:#8b96a8;--acc:#4c9aff}
*{box-sizing:border-box}
body{margin:0;font:15px/1.5 system-ui,Arial,sans-serif;background:var(--bg);color:var(--text)}
header{padding:16px 18px;border-bottom:1px solid var(--line);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0 0 0 4px}
h2{font-size:17px;margin:0 0 4px}
input,select,button{font:inherit;color:var(--text);background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
input{flex:1;min-width:200px}
button{cursor:pointer}
button.primary{background:var(--acc);border-color:var(--acc);color:#06101f;font-weight:600}
main{padding:18px;max-width:1000px;margin:auto;display:grid;gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px}
.result{display:block;width:100%;text-align:right;margin-bottom:8px}
.site{color:var(--dim);font-size:12px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.chip{border:1px solid var(--line);border-radius:999px;padding:4px 10px;font-size:13px}
.chip.ok{border-color:#2e7d32;color:#8ce99a}
.chip.no{color:var(--dim);text-decoration:line-through}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
a.btn{display:inline-block;padding:9px 14px;border-radius:10px;background:var(--acc);color:#06101f;text-decoration:none;font-weight:600}
a.btn.alt{background:transparent;color:var(--text);border:1px solid var(--line)}
video{width:100%;max-height:420px;background:#000;border-radius:10px;margin-top:10px}
.muted{color:var(--dim);font-size:13px}
.err{color:#ff8a8a}
</style>
</head>
<body>
<header>
  <h1>relink</h1>
  <input id="q" placeholder="ابحث في المواقع… / search the sites" autofocus>
  <select id="site"><option value="">كل المواقع (all)</option></select>
  <select id="quality">
    <option value="best">أفضل جودة (best)</option>
    <option value="hd">HD</option>
    <option value="low">منخفضة (low)</option>
  </select>
  <button class="primary" onclick="doSearch()">بحث</button>
</header>
<main>
  <section id="results"></section>
  <section id="info"></section>
</main>
<script>
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s || "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function jget(url) {
  const r = await fetch(url);
  const j = await r.json().catch(() => ({error: r.status}));
  if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}
fetch("/api/sites").then(r => r.json()).then(rows => {
  for (const s of rows) {
    const o = document.createElement("option");
    o.value = o.textContent = s.name;
    $("site").appendChild(o);
  }
});
async function doSearch() {
  const q = $("q").value.trim();
  if (!q) return;
  $("results").innerHTML = '<div class="card muted">…</div>';
  $("info").innerHTML = "";
  try {
    const out = await jget("/api/search?q=" + encodeURIComponent(q) +
                           "&site=" + encodeURIComponent($("site").value));
    const errs = Object.entries(out.errors || {})
      .map(([s, e]) => `<div class="muted err">${esc(s)}: ${esc(e)}</div>`).join("");
    const rows = out.results.map((r, i) =>
      `<button class="result" onclick="openInfo(${i})">${esc(r.title) || esc(r.url)}` +
      `<br><span class="site">${esc(r.site)} · ${esc(r.url)}</span></button>`).join("");
    $("results").innerHTML = `<div class="card"><div class="muted">${out.results.length} نتيجة` +
      `</div>${rows || '<div class="muted">لا نتائج</div>'}${errs}</div>`;
    window._rows = out.results;
  } catch (e) {
    $("results").innerHTML = `<div class="card err">${esc(e.message)}</div>`;
  }
}
async function openInfo(i) {
  const r = window._rows[i];
  const quality = $("quality").value;
  $("info").innerHTML = '<div class="card muted">…</div>';
  $("info").scrollIntoView({behavior: "smooth", block: "start"});
  try {
    const out = await jget("/api/info?url=" + encodeURIComponent(r.url) +
                           "&quality=" + encodeURIComponent(quality));
    const servers = (out.servers || []).map(s =>
      `<span class="chip ${s.supported ? "ok" : "no"}">${esc(s.name)}</span>`).join("");
    const streams = (out.streams || []).map(s => {
      if (s.error) return `<div class="err">${esc(s.server)}: ${esc(s.error)}</div>`;
      const dl = "/download?url=" + encodeURIComponent(r.url) +
                 "&server=" + encodeURIComponent(s.server) +
                 "&quality=" + encodeURIComponent(quality);
      const play = "/stream?url=" + encodeURIComponent(r.url) +
                   "&server=" + encodeURIComponent(s.server) +
                   "&quality=" + encodeURIComponent(quality);
      const player = s.hls
        ? `<div class="muted">HLS playlist: <a href="${esc(s.url)}" target="_blank" rel="noreferrer">${esc(s.url)}</a></div>`
        : `<video controls preload="none" src="${esc(play)}"></video>`;
      return `<div class="row" style="margin-top:10px">
          <strong>${esc(s.server)}</strong>
          <span class="muted">${esc(s.quality || "")}</span>
          <a class="btn" href="${esc(play)}" target="_blank" rel="noreferrer">تشغيل / Show</a>
          <a class="btn alt" href="${dl}">تحميل / Download</a>
          <button onclick="navigator.clipboard.writeText('${esc(s.url)}')">نسخ الرابط</button>
        </div>${player}`;
    }).join("");
    $("info").innerHTML = `<div class="card"><h2>${esc(out.title || r.title)}</h2>
      <div class="muted">${esc(out.site)} · ${esc(r.url)}</div>
      <div class="chips">${servers || '<span class="muted">لا سيرفرات</span>'}</div>
      ${streams || '<div class="muted">لا يوجد بث جاهز لهذا الرابط</div>'}</div>`;
  } catch (e) {
    $("info").innerHTML = `<div class="card err">${esc(e.message)}</div>`;
  }
}
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(); });
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------- the server

def make_server(port=8765, host="127.0.0.1", api=None):
    api = api or Api()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send_body(self, body, code=200, ctype="text/plain; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, obj, code=200):
            self.send_body(json.dumps(obj, ensure_ascii=False), code,
                           "application/json; charset=utf-8")

        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/":
                    return self.send_body(PAGE, ctype="text/html; charset=utf-8")
                if u.path == "/api/sites":
                    return self.send_json([{"name": t.name} for t in api.templates()
                                           if t.d.get("search")])
                if u.path == "/api/search":
                    return self.send_json(api.search(q.get("q", "").strip(), q.get("site")))
                if u.path in ("/api/info", "/stream", "/download"):
                    if not q.get("url"):
                        return self.send_json({"error": "url is required"}, 400)
                    if u.path == "/api/info":
                        return self.send_json(api.info(q["url"], q.get("quality", "best"),
                                                       q.get("server")))
                    return self.proxy(q, attachment=u.path == "/download")
                return self.send_body("not found", 404)
            except Blocked as e:
                self.send_json({"error": f"{e.vendor or 'anti-bot'} challenge",
                                "detail": str(e)}, 502)
            except (ResolveError, NetError, OSError, KeyError) as e:
                self.send_json({"error": str(e)}, 502)

        def proxy(self, q, attachment):
            quality, server = q.get("quality", "best"), q.get("server")
            r = api.resolve(q["url"], quality, server)
            if hls.is_hls(r.url):
                if not attachment:                     # let the browser open the playlist
                    self.send_response(302)
                    self.send_header("Location", r.url)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                fd, tmp = tempfile.mkstemp(suffix=".ts")
                os.close(fd)
                try:
                    hls.download(lambda refresh: r, tmp, quality=quality, log=api.log,
                                 progress=False)
                    self.send_file(Path(tmp), r.filename)
                finally:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
                return
            headers = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}
            if r.referer:
                headers["Referer"] = r.referer
            if self.headers.get("Range"):
                headers["Range"] = self.headers["Range"]
            resp = build_opener().open(Request(safe_url(r.url), headers=headers), timeout=60)
            try:
                status = getattr(resp, "status", None) or 200
                self.send_response(status)
                for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                    if resp.headers.get(h):
                        self.send_header(h, resp.headers[h])
                if not resp.headers.get("Content-Length"):
                    self.send_header("Connection", "close")
                self.send_header("Content-Disposition",
                                 content_disposition(r.filename) if attachment else "inline")
                self.end_headers()
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            finally:
                resp.close()

        def send_file(self, path, name):
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", content_disposition(name))
            self.end_headers()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    return ThreadingHTTPServer((host, port), H)
