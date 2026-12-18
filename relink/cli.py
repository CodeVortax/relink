"""relink command line."""
import argparse
import json
import re
import shlex
import sys
from pathlib import Path

from . import __version__, discover, generic, hls, jobs, search_api, text, webui
from .download import DownloadError, download, human
from .engine import Engine, ResolveError, TemplateError, find_template, load_templates
from .net import Blocked, Client, NetError, cookies_from_file, detect_protection

MEDIA_EXT = {".mp4", ".mkv", ".webm", ".ts", ".avi"}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def rtl_arg(p):
    """--rtl / --no-rtl on a subcommand (default: auto, see relink/text.py)."""
    p.add_argument("--rtl", action=argparse.BooleanOptionalAction, default=None,
                   help="RTL-friendly output for Arabic/Hebrew titles (default: auto)")


def extra_args(text):
    """Extra yt-dlp arguments from one string, shell-style: '--embed-subs --write-info-json'."""
    return tuple(shlex.split(text)) if text else ()


def make_engine(tpl, cookie=None, retries=None, cookies=None, user_agent=None, url=None):
    req = tpl.d.get("request") or {}
    client = Client(headers=req.get("headers"), timeout=req.get("timeout", 60),
                    retries=retries or req.get("retries", 5),
                    cookie=cookie_header(cookie, cookies, url), user_agent=user_agent, log=log)
    return Engine(client, log)


def cookie_header(cookie=None, cookies=None, url=None):
    """--cookie plus the browser cookies in --cookies, as one Cookie header."""
    more = cookies_from_file(cookies, url) if cookies else ""
    return "; ".join(x for x in (cookie, more) if x)


def net_arg(p):
    p.add_argument("--cookies", help="cookies file (Netscape cookies.txt or a JSON export)")
    p.add_argument("--user-agent", help="override the User-Agent (Cloudflare ties "
                                       "cf_clearance to the browser's UA)")


def default_outdir():
    shared = Path.home() / "storage" / "downloads"
    return shared / "relink" if shared.is_dir() else Path("downloads")


def pick_dest(out, filename):
    if out:
        p = Path(out).expanduser()
        if p.suffix.lower() in MEDIA_EXT:
            p.parent.mkdir(parents=True, exist_ok=True)
            return p
        p.mkdir(parents=True, exist_ok=True)
        return p / filename
    d = default_outdir()
    d.mkdir(parents=True, exist_ok=True)
    return d / filename


def do_generic(url, quality, out, dry, cookie=None, extra=()):
    """No template for this site: let yt-dlp do it (resumes, retries forever)."""
    generic.need_ytdlp()
    if dry:
        return generic.run(url, quality, ".", dry=True, cookie=cookie, extra=extra)
    outdir = Path(out).expanduser() if out else default_outdir()
    outdir.mkdir(parents=True, exist_ok=True)
    jid = jobs.job_id(url, quality)
    job = {"id": jid, "url": url, "quality": quality, "engine": "ytdlp",
           "dest": str(outdir), "title": url, "status": "downloading"}
    jobs.save(job)
    log("no template for this site, using yt-dlp (generic mode)")
    code = generic.run(url, quality, outdir, cookie=cookie, extra=extra)
    job["status"] = "done" if code == 0 else ("paused" if code == 130 else "failed")
    jobs.save(job)
    if code == 130:
        log("\nstopped. Run the same command or `relink resume` to continue.")
    return code


def do_get(url, quality="best", server=None, out=None, dry=False, cookie=None, retries=None,
           ytdlp=False, json_out=False, progress=True, fallback=False, ytdlp_args=(),
           cookies=None, user_agent=None):
    extra = tuple(ytdlp_args or ())
    header = cookie_header(cookie, cookies, url)
    tpl = None if ytdlp else find_template(url, load_templates())
    if not tpl:
        return do_generic(url, quality, out, dry, header, extra)
    eng = make_engine(tpl, cookie, retries, cookies, user_agent, url)
    log(f"site: {tpl.name}")
    try:
        resolved = eng.resolve(tpl, url, server, quality)
    except (ResolveError, NetError) as e:
        if not fallback:
            raise
        log(f"template failed ({e}); falling back to yt-dlp")
        return do_generic(url, quality, out, dry, header, extra)
    title = text.out(resolved.title) if resolved.title else resolved.filename
    log(f"{title}\n  server: {resolved.server}   "
        f"quality: {resolved.label or quality}")
    if json_out:
        print(json.dumps({"url": resolved.url, "filename": resolved.filename,
                          "server": resolved.server, "label": resolved.label,
                          "title": resolved.title}, ensure_ascii=False))
    if dry:
        if not json_out:
            print(resolved.url)
        return 0

    dest = pick_dest(out, resolved.filename)
    jid = jobs.job_id(url, quality)
    job = {"id": jid, "url": url, "quality": quality, "server": server, "dest": str(dest),
           "title": resolved.title, "status": "downloading"}
    jobs.save(job)
    if dest.exists():
        log(f"already downloaded: {dest}")
        job["status"] = "done"
        jobs.save(job)
        return 0

    holder = {"r": resolved}

    def get_link(refresh):
        if not refresh:
            return holder["r"]
        try:
            holder["r"] = holder["r"].refresh()
        except (ResolveError, NetError) as e:
            log(f"  quick refresh failed ({e}); resolving again from the episode page")
            holder["r"] = eng.resolve(tpl, url, server, quality)
        return holder["r"]

    log(f"saving to: {dest}")
    try:
        if hls.is_hls(resolved.url):
            log("HLS playlist: downloading the segments")
            hls.download(get_link, str(dest), quality=quality, log=log, progress=progress)
        else:
            download(get_link, str(dest), log=log, progress=progress)
    except KeyboardInterrupt:
        job["status"] = "paused"
        jobs.save(job)
        log("\nstopped. Run the same command or `relink resume` to continue.")
        return 130
    except (DownloadError, ResolveError, NetError, hls.HlsError) as e:
        job["status"] = "failed"
        job["error"] = str(e)
        jobs.save(job)
        raise
    job["status"] = "done"
    jobs.save(job)
    log(f"done: {dest}  ({human(dest.stat().st_size)})")
    return 0


def cmd_get(a):
    return do_get(a.url, a.quality, a.server, a.out, a.dry, a.cookie, a.retries, a.ytdlp,
                  a.json, not a.no_progress, a.fallback_ytdlp, extra_args(a.ytdlp_args),
                  a.cookies, a.user_agent)


def cmd_batch(a):
    path = Path(a.file).expanduser()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        raise ResolveError(f"cannot read {path}: {e}")
    urls = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    if not urls:
        log(f"no URLs in {path}")
        return 1
    code = 0
    for i, url in enumerate(urls, 1):
        log(f"--- [{i}/{len(urls)}] {url}")
        try:
            code |= do_get(url, a.quality, a.server, a.out, a.dry, a.cookie, a.retries,
                           a.ytdlp, a.json, not a.no_progress, a.fallback_ytdlp,
                           extra_args(a.ytdlp_args), a.cookies, a.user_agent)
        except (DownloadError, ResolveError, NetError, hls.HlsError) as e:
            log(f"failed: {e}")
            code = 1
        except KeyboardInterrupt:
            log("\nstopped")
            return 130
    return code


def cmd_check(a):
    """Analyze one URL the way discover does: protection, search, links, embeds, sitemap."""
    client = Client(timeout=25, retries=2, cookie=cookie_header(a.cookie, a.cookies, a.url),
                    user_agent=a.user_agent)
    print(f"url: {a.url}")
    try:
        r = client.request(a.url)
    except Blocked as e:
        print(f"blocked: {e.vendor or 'anti-bot'} challenge")
        print(f"protection: {e.vendor or 'unknown'}")
        return 1
    except NetError as e:
        print(f"unreachable: {e}")
        return 1
    html = r.text
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    watch, dl = discover.classify_links(html, r.url)
    sitemap = discover.sitemap_urls(client, r.url)
    media_urls = [u for u in sitemap if discover.SITEMAP_MEDIA_RE.search(u)]
    server = r.headers.get("Server") if r.headers else ""
    search = discover.find_search_form(html, r.url)
    print(f"final: {r.url}")
    print(f"status: {r.status}  {len(r.text)} bytes  server: {server or '-'}")
    print(f"title: {text.out(discover.clean(title.group(1), 90)) if title else '-'}")
    print(f"protection: {detect_protection(r.body, r.headers) or '-'}")
    if search:
        print(f"search: {search['action']} ({search['method']} {search['param']})")
    else:
        print("search: -")
    print(f"links: {len(watch)} watch, {len(dl)} download")
    print(f"embeds: {', '.join(discover.embed_hosts(html)) or '-'}")
    print(f"media: {', '.join(discover.media_hints(html)) or '-'}")
    print(f"sitemap: {len(sitemap)} urls, {len(media_urls)} media-ish")
    for u in media_urls[:5]:
        print(f"  {u}")
    return 0


def cmd_sites(a):
    templates = load_templates()
    if a.json:
        print(json.dumps([{"name": t.name, "match": t.d.get("match"),
                           "hosts": sorted(t.hosts()),
                           "search": bool(t.d.get("search")),
                           "path": str(t.path) if t.path else None}
                          for t in templates], ensure_ascii=False, indent=1))
        return 0
    for t in templates:
        hosts = ", ".join(sorted(t.hosts())) or "-"
        search = "  search" if t.d.get("search") else ""
        print(f"{t.name:<12} hosts: {hosts}{search}")
        print(f"    {t.d.get('match')}")
    if not templates:
        print("no templates found")
    return 0


def cmd_servers(a):
    tpl = find_template(a.url, load_templates())
    if not tpl:
        raise ResolveError("no template matches this URL")
    ctx, servers = make_engine(tpl, a.cookie, cookies=a.cookies,
                               user_agent=a.user_agent, url=a.url).servers(tpl, a.url)
    hosts = tpl.hosts()
    print(text.out(ctx.get("title", "").strip() or a.url))
    for s in servers:
        ok = "supported" if s["name"].lower() in hosts else "no adapter yet"
        print(f"  {s['name']:<12} {ok:<15} {s['embed']}")
    return 0


def cmd_search(a):
    templates = [t for t in load_templates() if t.d.get("search")]
    if a.site:
        templates = [t for t in templates if t.name == a.site]
    if not templates:
        raise ResolveError("no template with search" + (f" named {a.site}" if a.site else ""))
    if not a.all:
        templates = templates[:1]
    code = 0
    for tpl in templates:
        if len(templates) > 1:
            print(f"== {tpl.name}")
        rows = make_engine(tpl, a.cookie, cookies=a.cookies, user_agent=a.user_agent,
                   url=a.base).search(tpl, " ".join(a.query), a.base)
        if not rows:
            print("no results")
            code = 1
        for r in rows:
            # the title gets its own line so a right-to-left title is never mixed with the id
            print(f"{text.out(r.get('title', ''))}\n    {r.get('url', '')}")
    return code


def cmd_web(a):
    if a.serve:
        srv = search_api.make_server(a.port)
        log(f"search API on http://127.0.0.1:{a.port}/search?q=...  (Ctrl-C to stop)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            log("\nstopped")
        return 0
    if not a.query:
        raise ResolveError("give a query, or use --serve")
    client = None
    if a.cookie or a.cookies or a.user_agent:
        client = Client(timeout=20, retries=2, cookie=cookie_header(a.cookie, a.cookies),
                        user_agent=a.user_agent)
    out = search_api.search(" ".join(a.query), a.engine or search_api.DEFAULT, a.pages,
                            a.lang, a.region, a.limit, client=client)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    for i, r in enumerate(out["results"], 1):
        # the title gets its own line so a right-to-left title is never mixed with the URL
        print(f"{i}. {text.out(r['title'])}\n   {r['url']}  [{','.join(r['engines'])}]")
        if r["snippet"] and not a.short:
            print(f"   {text.out(r['snippet'])}")
    for name, st in out["engines"].items():
        if not st["ok"]:
            log(f"{name}: {st['error']}")
    if not out["results"]:
        print("no results")
    return 0 if out["results"] else 1


def cmd_serve(a):
    api = webui.Api(cookie=cookie_header(a.cookie, a.cookies), user_agent=a.user_agent, log=log)
    srv = webui.make_server(a.port, a.host, api)
    log(f"relink web UI on http://{a.host}:{a.port}/  (Ctrl-C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("\nstopped")
    return 0


def cmd_discover(a):
    queries = list(a.query)
    for t in a.title or []:
        queries += discover.expand_title(t)
    sites = list(a.site or [])
    if a.urls:
        # any text works: a copied Google results page, a saved page, one URL per line
        sites += discover.urls_from_text(Path(a.urls).expanduser().read_text(encoding="utf-8",
                                                                             errors="replace"))
    sites = [s if "://" in s else "https://" + s for s in sites]
    if not queries and not sites:
        raise ResolveError("give something to search (a title or words) or sites with --site/--urls")
    client = Client(timeout=25, retries=2, cookie=cookie_header(a.cookie, a.cookies),
                    user_agent=a.user_agent)
    res = discover.run(client, a.out, queries, sites, a.engine, a.top, a.probe_query, a.refresh, log)
    fps = res["fingerprints"]
    print(f"\n{len(fps)} sites studied, {sum(1 for f in fps if f.get('ok'))} reachable")
    for fam, members in list(res["families"].items())[:8]:
        print(f"  {fam}: {len(members)} site(s)")
    print(f"bundle: {res['bundle']}  ({res['bundle'].stat().st_size // 1024} KB)")
    print(f"report: {res['report']}\nSend me the bundle and I will write the templates.")
    return 0


def cmd_list(a):
    items = jobs.load_all()
    if not items:
        print("no jobs yet")
    for j in items:
        if j.get("engine") == "ytdlp":
            print(f"{j['id']}  {j['status']:<11} (yt-dlp) {j['url']}")
            continue
        part = Path(j["dest"] + ".part")
        size = f"  {human(part.stat().st_size)} so far" if part.exists() else ""
        print(f"{j['id']}  {j['status']:<11} {text.out(Path(j['dest']).name)}{size}")
    return 0


def cmd_resume(a):
    code = 0
    for j in jobs.load_all():
        if j["status"] == "done":
            continue
        log(f"--- resuming {Path(j['dest']).name}")
        try:
            code |= do_get(j["url"], j["quality"], j.get("server"), j["dest"], cookie=a.cookie,
                           ytdlp=j.get("engine") == "ytdlp", fallback=a.fallback_ytdlp,
                           cookies=a.cookies, user_agent=a.user_agent)
        except (DownloadError, ResolveError, NetError, hls.HlsError) as e:
            log(f"failed: {e}")
            code = 1
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(prog="relink", description="Download from sites with temporary links.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("get", help="download an episode/movie page")
    g.add_argument("url")
    g.add_argument("--quality", default="best", help="best (default), hd or low")
    g.add_argument("--server", help="force one server, e.g. vipserver")
    g.add_argument("--out", help="folder or file path (default: ~/storage/downloads/relink)")
    g.add_argument("--dry", action="store_true", help="only print the direct link")
    g.add_argument("--cookie", help="e.g. 'cf_clearance=...' if the site shows a challenge")
    g.add_argument("--retries", type=int)
    g.add_argument("--ytdlp", action="store_true", help="skip templates, use yt-dlp for this URL")
    g.add_argument("--fallback-ytdlp", action="store_true",
                   help="if the template fails, try yt-dlp instead of stopping")
    g.add_argument("--ytdlp-args", help="extra yt-dlp arguments, e.g. '--embed-subs'")
    g.add_argument("--json", action="store_true", help="print the resolved link info as JSON")
    g.add_argument("--no-progress", action="store_true", help="no live progress line")
    rtl_arg(g)
    net_arg(g)
    g.set_defaults(fn=cmd_get)

    b = sub.add_parser("batch", help="download every URL in a file (one per line, # comments)")
    b.add_argument("file")
    b.add_argument("--quality", default="best")
    b.add_argument("--server")
    b.add_argument("--out")
    b.add_argument("--dry", action="store_true")
    b.add_argument("--cookie")
    b.add_argument("--retries", type=int)
    b.add_argument("--ytdlp", action="store_true")
    b.add_argument("--fallback-ytdlp", action="store_true")
    b.add_argument("--ytdlp-args")
    b.add_argument("--json", action="store_true")
    b.add_argument("--no-progress", action="store_true")
    rtl_arg(b)
    net_arg(b)
    b.set_defaults(fn=cmd_batch)

    t = sub.add_parser("sites", help="list the site templates")
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_sites)

    c = sub.add_parser("check", help="analyze one URL: protection, search, links, embeds, sitemap")
    c.add_argument("url")
    c.add_argument("--cookie")
    net_arg(c)
    rtl_arg(c)
    c.set_defaults(fn=cmd_check)

    s = sub.add_parser("servers", help="list the servers of a page")
    s.add_argument("url")
    s.add_argument("--cookie")
    rtl_arg(s)
    net_arg(s)
    s.set_defaults(fn=cmd_servers)

    q = sub.add_parser("search", help="search a site")
    q.add_argument("query", nargs="+")
    q.add_argument("--site", help="template name")
    q.add_argument("--all", action="store_true", help="search every template that has search")
    q.add_argument("--base", help="site origin, e.g. https://cima.my-cima.net")
    q.add_argument("--cookie")
    rtl_arg(q)
    net_arg(q)
    q.set_defaults(fn=cmd_search)

    w = sub.add_parser("web", help="search the web (google, ddg, bing, brave, mojeek), merged")
    w.add_argument("query", nargs="*")
    w.add_argument("--engine", "-e", action="append", choices=list(search_api.ENGINES),
                   help="repeat to pick engines (default: google ddg bing)")
    w.add_argument("--pages", type=int, default=1)
    w.add_argument("--lang", help="e.g. ar, en")
    w.add_argument("--region", help="e.g. eg, us")
    w.add_argument("--limit", type=int)
    w.add_argument("--json", action="store_true")
    w.add_argument("--short", action="store_true", help="titles and links only")
    w.add_argument("--serve", action="store_true", help="run a local JSON API instead")
    w.add_argument("--port", type=int, default=8765)
    rtl_arg(w)
    net_arg(w)
    w.set_defaults(fn=cmd_web)

    v = sub.add_parser("serve", help="local web UI: search the sites, then stream or download")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--cookie")
    net_arg(v)
    rtl_arg(v)
    v.set_defaults(fn=cmd_serve)

    d = sub.add_parser("discover", help="find and study sites so templates can be written")
    d.add_argument("query", nargs="*", help="search words, e.g. 'watch series online free'")
    d.add_argument("--title", action="append", help="a title; expands to several queries "
                   "(English and Arabic). Repeat it for more titles")
    d.add_argument("--site", action="append", help="study this site, no search (repeatable)")
    d.add_argument("--urls", help="text file with URLs, or any text that contains them (a copied Google results page)")
    d.add_argument("--engine", choices=["all", "google", "ddg", "bing", "brave", "mojeek", "both"], default="all")
    d.add_argument("--top", type=int, default=6, help="sites to sample pages from (default 6)")
    d.add_argument("--probe-query", default="love", help="word used to test each site's search")
    d.add_argument("--out", default="relink-discover", help="work folder (default relink-discover)")
    d.add_argument("--refresh", action="store_true", help="study again, ignore saved results")
    d.add_argument("--cookie")
    net_arg(d)
    d.set_defaults(fn=cmd_discover)

    lp = sub.add_parser("list", help="show jobs")
    rtl_arg(lp)
    lp.set_defaults(fn=cmd_list)
    r = sub.add_parser("resume", help="continue unfinished jobs")
    r.add_argument("--cookie")
    r.add_argument("--fallback-ytdlp", action="store_true")
    rtl_arg(r)
    net_arg(r)
    r.set_defaults(fn=cmd_resume)

    a = ap.parse_args(argv)
    text.set_mode(getattr(a, "rtl", None))
    try:
        return a.fn(a)
    except Blocked as e:
        log(f"blocked: {e}")
    except (TemplateError, ResolveError, NetError, DownloadError, hls.HlsError) as e:
        log(f"error: {e}")
    except KeyboardInterrupt:
        log("\nstopped")
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
