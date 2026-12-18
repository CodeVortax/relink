"""HLS (m3u8) downloads.

Many sites do not give one file, they give a playlist: a master .m3u8 lists variants
(different qualities), and a media playlist lists segments (#EXTINF + URL), plus a
#EXT-X-MAP init segment for fMP4. Segments are fetched in order and appended to
dest.part. A small state file (dest.part.hls) remembers how many are done, so a
dropped connection or an expired signed playlist continues from the next segment
after a fresh playlist is fetched.

Playlist URLs from these sites carry a signature that expires: get_link(True) must
return a fresh one, exactly like the normal downloader.
"""
import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, build_opener

from .net import UA, safe_url

CHUNK = 64 * 1024
STATE_SUFFIX = ".hls"
MEDIA_EXT = (".mp4", ".m4v", ".mkv", ".ts", ".m4s", ".aac", ".mp3")


class HlsError(Exception):
    pass


def is_hls(url, content_type=""):
    return url.lower().split("?")[0].split("#")[0].endswith(".m3u8") \
        or "mpegurl" in (content_type or "").lower()


def parse(text, base):
    """A playlist -> {variants, segments, init, endlist, sequence}."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    variants, segments, init, endlist, sequence = [], [], None, False, 0
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            attrs = dict(re.findall(r'([A-Z-]+)=("[^"]*"|[^,]*)', line))
            res = attrs.get("RESOLUTION", "").strip('"')
            w, h = (int(x) for x in res.lower().split("x")) if "x" in res.lower() else (0, 0)
            nxt = next((ln for ln in lines[i + 1:] if ln and not ln.startswith("#")), None)
            if nxt:
                variants.append({"url": urljoin(base, nxt), "width": w, "height": h,
                                 "bandwidth": int(attrs.get("BANDWIDTH", "0").strip('"') or 0)})
        elif line.startswith("#EXT-X-MAP"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                init = urljoin(base, m.group(1))
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE"):
            try:
                sequence = int(line.split(":", 1)[1].strip())
            except ValueError:
                sequence = 0
        elif line.startswith("#EXT-X-ENDLIST"):
            endlist = True
        elif line and not line.startswith("#"):
            segments.append(urljoin(base, line))
    return {"variants": variants, "segments": segments, "init": init,
            "endlist": endlist, "sequence": sequence}


def choose_variant(variants, quality="best"):
    """best: highest quality; hd: highest up to 1080p; low: the smallest."""
    if not variants:
        return None
    def h(v):
        return v["height"] or 0
    if quality == "low":
        return min(variants, key=lambda v: (h(v) or 10 ** 9, v["bandwidth"]))["url"]
    if quality == "hd":
        under = [v for v in variants if 0 < h(v) <= 1080] or variants
        return max(under, key=lambda v: (h(v), v["bandwidth"]))["url"]
    return max(variants, key=lambda v: (h(v), v["bandwidth"]))["url"]


def _open(opener, url, referer=None):
    headers = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if referer:
        headers["Referer"] = referer
    return opener.open(Request(safe_url(url), headers=headers), timeout=45)


def read_text(opener, url, referer=None):
    with _open(opener, url, referer) as resp:
        return resp.read().decode("utf-8", errors="replace")


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def download(get_link, dest, *, quality="best", log=print, progress=True,
             sleep=time.sleep, max_fails=6):
    """get_link(refresh) -> object with .url and .referer. Saves the segments into dest."""
    part = dest + ".part"
    state_path = part + STATE_SUFFIX
    state = read_state(state_path)
    opener = build_opener()
    fails = 0
    link = None
    while True:
        if link is None:
            link = get_link(True)            # playlist signatures expire: always refresh
        try:
            url = link.url
            playlist = parse(read_text(opener, url, link.referer), url)
            if playlist["variants"]:
                url = choose_variant(playlist["variants"], quality)
                playlist = parse(read_text(opener, url, link.referer), url)
            segments = playlist["segments"]
            if not segments:
                raise HlsError("the playlist has no segments")
            total = len(segments)
            done = int(state.get("done") or 0)
            same = state.get("total") == total or (playlist["endlist"] and done <= total)
            if done and not same:
                log("  the playlist changed; starting over")
                done = 0
            if not done:
                open(part, "wb").close()
                state = {"done": 0, "total": total}
            if playlist["init"] and not state.get("init_written"):
                with _open(opener, playlist["init"], link.referer) as resp, open(part, "ab") as f:
                    f.write(resp.read())
                state["init_written"] = True
            started, last = time.time(), 0.0
            with open(part, "ab") as f:
                for i in range(done, total):
                    with _open(opener, segments[i], link.referer) as resp:
                        while True:
                            chunk = resp.read(CHUNK)
                            if not chunk:
                                break
                            f.write(chunk)
                    f.flush()
                    state.update(done=i + 1, total=total, playlist=url)
                    write_state(state_path, state)
                    now = time.time()
                    if progress and now - last >= 0.5:
                        last = now
                        speed = os.path.getsize(part) / max(now - started, 0.001)
                        sys.stderr.write(f"\r{(i + 1) * 100 // total:3d}%  segment {i + 1}/{total}"
                                         f"  {speed / 1024:.0f} KB/s   ")
                        sys.stderr.flush()
            if progress:
                sys.stderr.write("\n")
            os.replace(part, dest)
            try:
                os.remove(state_path)
            except OSError:
                pass
            return dest
        except (HTTPError, URLError, OSError, HlsError) as e:
            if isinstance(e, HTTPError):
                e.close()
            fails += 1
            if fails > max_fails:
                raise HlsError(f"gave up after {fails} tries ({e})")
            log(f"\nHLS problem: {e}; refreshing the playlist ({fails}/{max_fails})")
            sleep(min(2 ** fails, 20))
            link = None
