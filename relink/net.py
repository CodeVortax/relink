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

# anti-bot systems: what their challenge pages say. "strong" marks are specific enough
# to mean a challenge even when the status is 200 (some shields answer with a JS page).
PROTECTIONS = {
    "cloudflare": {
        "marks": (b"Just a moment", b"cf-chl", b"_cf_chl_opt", b"cf-mitigated",
                  b"challenge-platform", b"Attention Required", b"Enable JavaScript and cookies",
                  b"Checking your browser", b"Verify you are human", b"cf_clearance"),
        "strong": (b"Just a moment", b"cf-chl", b"_cf_chl_opt", b"challenge-platform",
                   b"Attention Required"),
        "advice": "export the cookies (cf_clearance) and pass your browser User-Agent",
    },
    "ddos-guard": {
        "marks": (b"ddos-guard", b"__ddg1_", b"__ddg2_", b"Checking your browser before accessing"),
        "strong": (b"__ddg1_", b"ddos-guard.net"),
        "advice": "pass the __ddg1_/__ddg2_ cookies (or open the site once in a browser)",
    },
    "sucuri": {
        "marks": (b"sucuri_cloudproxy", b"Sucuri WebSite Firewall", b"Access Denied - Sucuri",
                  b"sucuri"),
        "strong": (b"Sucuri WebSite Firewall",),
        "advice": "pass the sucuri_cloudproxy cookies",
    },
    "imperva": {
        "marks": (b"_Incapsula_Resource", b"Incapsula incident ID", b"incap_ses", b"visid_incap"),
        "strong": (b"_Incapsula_Resource", b"Incapsula incident ID"),
        "advice": "pass the incap_ses_*/visid_incap_* cookies and the browser User-Agent",
    },
    "akamai": {
        "marks": (b"ak_bmsc", b"bm_sz", b"_abck", b"Access Denied</title>", b"Reference #"),
        "strong": (b"Reference #", b"_abck"),
        "advice": "pass the _abck/bm_sz cookies and the browser User-Agent",
    },
    "datadome": {
        "marks": (b"datadome", b"captcha-delivery.com", b"geo.captcha-delivery"),
        "strong": (b"captcha-delivery.com",),
        "advice": "pass the datadome cookie and the browser User-Agent",
    },
    "perimeterx": {
        "marks": (b"px-captcha", b"perimeterx", b"_px3", b"_px2", b"_pxhd"),
        "strong": (b"px-captcha",),
        "advice": "pass the _px* cookies and the browser User-Agent",
    },
    "kasada": {
        "marks": (b"kpsdk", b"Kasada"),
        "strong": (b"kpsdk",),
        "advice": "needs the browser's JavaScript: try --ytdlp or a browser",
    },
    "vercel": {
        "marks": (b"Vercel Security Checkpoint", b"_vcrcs"),
        "strong": (b"Vercel Security Checkpoint",),
        "advice": "pass the _vcrcs cookie and the browser User-Agent",
    },
    "recaptcha": {
        "marks": (b"g-recaptcha", b"recaptcha/api"),
        "strong": (),
        "advice": "a captcha: solve it in the browser",
    },
    "hcaptcha": {
        "marks": (b"h-captcha", b"hcaptcha.com"),
        "strong": (),
        "advice": "a captcha: solve it in the browser",
    },
}
BLOCK_STATUS = {401, 403, 405, 429, 503}


def _haystack(raw, headers=None):
    hay = (raw or b"")[:20000].lower()
    if headers is not None:
        hay += b"\n" + str(headers).lower().encode("utf-8", "replace")
    return hay


def detect_protection(raw=b"", headers=None):
    """Name of the anti-bot system (cloudflare, ddos-guard, ...) or None."""
    hay = _haystack(raw, headers)
    for name, p in PROTECTIONS.items():
        if any(m.lower() in hay for m in p["marks"]):
            return name
    return None


def challenge(status, raw, headers=None):
    """True when this reply is a bot challenge, not the page."""
    vendor = detect_protection(raw, headers)
    if vendor is None or vendor in ("recaptcha", "hcaptcha"):
        return False
    if status in BLOCK_STATUS:
        return True
    if status != 200:                 # a 404/500 page that mentions a shield is not one
        return False
    hay = _haystack(raw, headers)
    return any(m.lower() in hay for m in PROTECTIONS[vendor]["strong"])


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
    """The site answered with an anti-bot challenge instead of the page."""

    def __init__(self, message, vendor=None):
        super().__init__(message)
        self.vendor = vendor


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
                if challenge(status, raw, resp.headers):
                    vendor = detect_protection(raw, resp.headers)
                    advice = PROTECTIONS.get(vendor, {}).get("advice", "open the site in a browser")
                    raise Blocked(
                        f"{vendor or 'anti-bot'} challenge. To get inside: {advice}. "
                        "Use --cookies cookies.txt (Netscape or JSON export), --cookie 'k=v', "
                        "and --user-agent 'the browser UA'", vendor)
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
