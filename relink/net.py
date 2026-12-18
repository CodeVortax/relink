"""Small HTTP client: cookies, retries, gzip, clear errors. Standard library only."""
import gzip
import json
import time
import zlib
from http.client import HTTPException
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36")

RETRY_STATUS = {429, 500, 502, 503, 504}

# what a Cloudflare (or similar) challenge page says; cf_clearance alone is not enough
CHALLENGE_MARKS = (b"Just a moment", b"cf-chl", b"_cf_chl_opt", b"cf-mitigated",
                  b"challenge-platform", b"Attention Required", b"Enable JavaScript and cookies",
                  b"Checking your browser", b"Verify you are human")


def challenge(status, raw):
    return status in (403, 429, 503) and any(m in raw[:20000] for m in CHALLENGE_MARKS)


def cookies_from_file(path, url=None):
    """Browser cookies -> 'a=b; c=d'.

    Accepts a Netscape cookies.txt (curl / browser export, #HttpOnly_ lines included)
    and the JSON array that Cookie-Editor and similar extensions export. When url is
    given, only cookies for its domain are kept.
    """
    text = Path(path).expanduser().read_text(encoding="utf-8", errors="replace")
    host = (urlsplit(url).hostname or "").lower() if url else ""
    rows = []
    try:
        data = json.loads(text)
        if isinstance(data, list):
            for c in data:
                if isinstance(c, dict) and c.get("name"):
                    rows.append((str(c.get("domain", "")), str(c["name"]), str(c.get("value", ""))))
    except ValueError:
        for line in text.splitlines():
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            elif not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                rows.append((parts[0], parts[5], parts[6]))
    pairs = []
    for domain, name, value in rows:
        d = domain.lstrip(".").lower()
        if host and not (host == d or host.endswith("." + d)):
            continue
        pairs.append(f"{name}={value}")
    return "; ".join(pairs)


class NetError(Exception):
    pass


class Blocked(NetError):
    """The site answered with a Cloudflare challenge instead of the page."""


def safe_url(url):
    """Percent-encode what urllib cannot send (spaces, Arabic) but keep [] and %XX as they are."""
    return quote(url, safe="%:/?&=+,;@!$*'()~#[]-._")


class Response:
    def __init__(self, status, url, headers, body):
        self.status, self.url, self.headers, self.body = status, url, headers, body

    @property
    def text(self):
        charset = self.headers.get_content_charset() or "utf-8"
        return self.body.decode(charset, errors="replace")


class Client:
    def __init__(self, headers=None, timeout=60, retries=5, cookie=None, user_agent=None,
                 log=lambda m: None, sleep=time.sleep):
        self.jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.jar))
        self.timeout, self.retries, self.log, self.sleep = timeout, retries, log, sleep
        self.headers = {
            "User-Agent": user_agent or UA,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
        }
        self.headers.update(headers or {})
        if cookie:
            self.headers["Cookie"] = cookie

    def request(self, url, data=None, referer=None, ajax=False):
        """GET, or POST when data (a urlencoded string) is given. Retries network trouble."""
        headers = dict(self.headers)
        if referer:
            headers["Referer"] = referer
        body = None
        if data is not None:
            body = data.encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"

        last = None
        for attempt in range(1, self.retries + 1):
            try:
                req = Request(safe_url(url), data=body, headers=headers)
                try:
                    resp = self.opener.open(req, timeout=self.timeout)
                except HTTPError as e:
                    resp = e
                try:
                    raw = resp.read()
                    enc = (resp.headers.get("Content-Encoding") or "").lower()
                    if enc == "gzip":
                        raw = gzip.decompress(raw)
                    elif enc == "deflate":
                        raw = zlib.decompress(raw)
                    status = getattr(resp, "status", None) or resp.code
                    out = Response(status, resp.geturl(), resp.headers, raw)
                finally:
                    resp.close()               # an HTTPError keeps its socket open too
                if challenge(status, raw):
                    raise Blocked(
                        "Cloudflare challenge. Open the site in your browser, export the cookies "
                        "(or copy cf_clearance) and pass them:  --cookie 'cf_clearance=...'  or "
                        "--cookies cookies.txt  (the User-Agent must match the browser: "
                        "--user-agent '...')")
                if status in RETRY_STATUS and attempt < self.retries:
                    last = f"HTTP {status}"
                    self.log(f"  {url}: HTTP {status}, retrying")
                    self.sleep(min(3 * attempt, 20))
                    continue
                return out
            except Blocked:
                raise
            except (URLError, OSError, HTTPException, zlib.error, EOFError) as e:
                last = e
                self.log(f"  network trouble ({e}); try {attempt}/{self.retries}")
                self.sleep(min(3 * attempt, 20))
        raise NetError(f"{url}: {last}")
