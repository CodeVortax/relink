# relink

A downloader for the sites that don't give you a real file link.

## The problem

When you download a movie or an episode from a site, you often don't get a
permanent link. You get a **temporary one** that expires after a few minutes.
If your connection drops halfway, the link is dead and the download is lost.
Starting over is painful, especially on mobile data.

## The idea

A download should never be tied to one link. relink remembers the **page**
and **how to get the link from it**. When the link expires or the connection
drops, it fetches a fresh link and **continues from where it stopped**.

## Goals

- **Survive bad connections.** Retry, refresh the link, resume. No manual restarts.
- **Continuous link refresh.** Expired or tokenized links get replaced automatically.
- **Generic mode.** Works like a normal video downloader for any site it already understands.
- **Template mode.** Per-site recipes for popular sites that generic tools handle badly.
- **Easy to extend.** Adding a site means writing a small template file, not new code.
- **Runs on a phone.** Built for Termux first.

## How it works

1. A **template** (`templates/<site>.yml`) says how to get from a page to a direct file link:
   read the page's server list, open the download host, pick a quality, submit the form.
   Templates are small step lists (`get`, `post`, `form`, `find`, `choose`), see `relink/engine.py`.
2. The downloader saves to `name.mp4.part` and resumes with HTTP Range.
3. If the link dies (403/410, a web page instead of the file, a dropped connection) it runs
   the template again for a fresh link and continues from the same byte.
4. Job state is saved in `~/.relink/jobs`, so `relink resume` continues after a reboot.

Templates need only Python and PyYAML. yt-dlp is optional (generic mode).

## Install (Termux)

```bash
pkg install -y python git
git clone https://github.com/CodeVortax/relink
cd relink
pip install -e .          # installs pyyaml and the `relink` command
```

## Usage

```bash
relink sites                              # list the templates and the hosts they know
relink check https://some-site.tv          # analyze one URL: protection, search, links, embeds, sitemap
relink search the mentalist               # small search API (episodes)
relink search --all love                  # search every template that has search
relink servers <episode-url>              # servers on a page and which have an adapter
relink get <episode-url>                  # best quality, saved to ~/storage/downloads/relink
relink get <url> --quality low --out ~/storage/downloads
relink get <url> --dry                    # only print the direct link
relink get <url> --dry --json             # link, file name, server, quality as JSON
relink get <url> --no-progress            # quiet progress line
relink get <url> --cookies cookies.txt    # browser cookies (Cloudflare, logins)
relink get <url> --user-agent "Mozilla/5.0 ..."
relink batch urls.txt                    # every URL in a file, one per line (# comments)
relink serve                             # local web UI: search, providers, stream/download
relink list                               # jobs and progress
relink resume                             # continue unfinished jobs
```

If a site shows an anti-bot challenge, give relink the browser's cookies and the same
User-Agent: `--cookies cookies.txt` (Netscape `cookies.txt` or a JSON export from
Cookie-Editor), or `--cookie "cf_clearance=..." --user-agent "Mozilla/5.0 ..."`.
It recognises Cloudflare, DDoS-Guard, Sucuri, Imperva/Incapsula, Akamai, DataDome,
PerimeterX, Kasada and Vercel, and says which cookie each one wants.
`relink check URL` shows what a site answers before you start.
The same flags work on `get`, `batch`, `servers`, `search`, `web`, `discover`
and `resume`.

## Arabic / RTL terminals

Arabic and Hebrew titles stay in logical order (so copying them is correct) and every title
gets its own line. In RTL mode they are wrapped in Unicode directional isolates, which
bidi-aware terminals (RtlTerminal-style terminals, mlterm, patched Windows Terminal) honour
and others simply ignore. Mode: `--rtl` / `--no-rtl` on `get`, `batch`, `servers`, `search`,
`web`, `list`, `resume`; or `RELINK_RTL=1`; auto when the locale is Arabic/Hebrew/Persian/Urdu
or `RTL_TERM` is set.

```bash
relink --rtl search "the mentalist" --site mycima
RELINK_RTL=1 relink web مسلسل ذا مينتاليست
```

## Templates that ship with relink

- `templates/mycima.yml` - MyCima episode pages, through the vipserver host, HD and low.
- `templates/noorplay.yml` - Noorplay show pages, through the mangomolo player (HLS).
- `templates/direct.yml` - any URL that already points at a media file: nothing to read,
  so the downloader's resume/retry does the work.
- `templates/archive.yml` - archive.org item pages, using its public metadata JSON API.

HLS (`.m3u8`) links are downloaded segment by segment (`relink/hls.py`): the best/hd/low
variant is picked, a `.part` file is resumed by segment after the playlist is refreshed,
and the result is saved as `.ts` (playable in VLC, mpv, ...).

A template is small step list: `get`, `post`, `form`, `find`, `json`, `filter`, `map`,
`join`, `choose`, `server`, `set`. A template can define `vars:` (defaults for every step)
and a host adapter can `extends:` another one to reuse its steps and result.
`relink/engine.py` documents every step; `relink sites` shows what is loaded.

## Generic mode (yt-dlp fallback)

If no template matches a URL, relink hands it to yt-dlp, with settings for a bad connection
(continue `.part` files, retry forever). Same commands, same `relink list` / `resume`:

```bash
pip install yt-dlp && pkg install -y ffmpeg      # once
relink get https://www.youtube.com/watch?v=...   # no template: uses yt-dlp
relink get <url> --ytdlp                         # force yt-dlp even if a template matches
relink get <url> --fallback-ytdlp                # try the template, else yt-dlp
relink get <url> --cookie "cf_clearance=..."     # cookie is passed to yt-dlp too
relink get <url> --ytdlp-args "--embed-subs"     # extra yt-dlp arguments
```

## Web search API: `relink web`

One call over Google (basic no-JS page), DuckDuckGo, Bing, Brave and Mojeek. No API keys.
Results are merged (a page several engines return ranks higher) and the report says which
engine failed and why (captcha, timeout, page changed), so one blocked engine never hides the rest.

```bash
relink web the mentalist s01e01                      # google + ddg + bing
relink web -e google -e mojeek --lang ar --region eg مسلسل ذا مينتاليست
relink web --pages 2 --limit 20 --json some query   # JSON for scripts
relink web --serve --port 8765                       # local API: curl 'localhost:8765/search?q=...&engines=google,ddg'
```

From Python: `from relink.search_api import search; search("query", ["google", "bing"], lang="ar")`.
Engines change their pages and block scripts now and then: each has its own parser plus a
generic fallback, but expect Google in particular to refuse some networks.

## Web UI: `relink serve`

A small page for the sites you already have templates for:

```bash
relink serve --port 8765
```

Open http://127.0.0.1:8765/ (phone or desktop). Type a query: it searches every template
with `search` and lists what the sites return. Click a result: relink reads the page and
shows the **providers** (servers, supported ones in green), then for each one a
**Show** button (inline player / HLS playlist), a **Download** button and copy-link.
Downloads go through relink, so cookies, referer and HLS segments are handled.
It is local-only by default (`--host 0.0.0.0` if you really want to expose it) and takes
`--cookie`, `--cookies` and `--user-agent` like the other commands.

## Finding more sites: `relink discover`

Search for sites, study each one, group the clones, and pack a small bundle to send back
so templates can be written without browsing by hand:

```bash
relink discover --title "The Mentalist" --title "Breaking Bad"   # 5 queries per title (EN + AR)
relink discover "مشاهدة مسلسلات مترجمة اون لاين"                   # or your own words
relink discover --site https://some-site.tv --urls sites.txt     # skip search, study these
```

It searches with the web API above (Google, DuckDuckGo, Bing; `--engine` picks), fingerprints every site
(CMS and theme, search form, watch/download links, embed hosts, Cloudflare) and groups sites
with the same theme into a **family**: one template usually covers the whole family.
It also reads each site's `robots.txt` / `sitemap.xml` (episode pages are often listed
there even when the home page is empty and search engines ignore the site), notices HLS
players (`m3u8`) even without an iframe, and samples the embedded player page, not only
the watch page.
For the best sites it saves trimmed sample pages (home, search, watch, download) into
`relink-discover/relink-discover.tar.gz` (usually well under 100 KB) with `report.md`.
Results are saved after each site, so re-running continues where it stopped.
If the search engines refuse your network, pass sites with `--site` / `--urls`.

## Studying a new site

`tools/probe.py` fetches one page and prints its structure (iframes, forms with hidden
fields, scripts, links, media URLs). Useful options: `--html FILE --show REGEX` (offline),
`--data "a=b"` (POST), `--submit-form` (post the first form and show the reply).
Then write the steps in `templates/<site>.yml`. `templates/mycima.yml` is the worked example.

## Status

- [x] Template engine, resumable downloader with automatic link refresh, job state
- [x] First template: MyCima, episode page to direct link (vipserver host, HD and low)
- [x] Offline test with a fake site (cut connection, expired link): `python -m unittest discover -s tests`
- [ ] Prove the chain on the real site (needs a run on a connection that reaches it)
- [ ] Series mode: all episodes of a season, next-episode following
- [x] Generic mode: yt-dlp fallback when no template matches
- [x] `relink discover`: search, fingerprint, group into families, bundle samples
- [x] More template steps: `json`, `filter`, `map`, `join`, `server`, `vars`, host `extends`
- [x] More templates: direct media links, archive.org, Noorplay; `relink sites`, `relink batch`, `--json`
- [x] HLS (`.m3u8`) downloads with per-segment resume (`relink/hls.py`)
- [x] RTL-friendly output for Arabic/Hebrew terminals (`--rtl`, `RELINK_RTL=1`, auto locale)
- [x] discover reads sitemaps, detects HLS players, samples player pages
- [x] yt-dlp passthrough: cookies, extra arguments, `--fallback-ytdlp`
- [x] Cloudflare-aware client: challenge detection, cookie files, User-Agent override
- [x] Anti-bot analysis: `relink check`, vendors (DDoS-Guard, Sucuri, Imperva, Akamai, DataDome, PerimeterX, Kasada, Vercel)
- [x] Local web UI: `relink serve` (search the sites, providers, stream and download)
- [ ] Adapters for the other hosts (mixdrop, abstream, minochinos, hgcloud, bysebuho)
- [ ] Site analyzer that drafts a template from a family's bundle

## Notes

Only download content you have the right to download, and respect each site's terms.

## License

AGPL-3.0-only. See [LICENSE](LICENSE).
