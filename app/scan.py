"""'Get files': find every video, audio, image and document on a web page."""
from __future__ import annotations

import concurrent.futures as cf
import http.cookiejar
import os
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import yt_dlp

import files

# Video hosts commonly embedded in course/training pages; yt-dlp knows all of them.
EMBED_HOSTS = re.compile(r"(youtube(-nocookie)?\.com/embed|youtu\.be|player\.vimeo\.com|vimeo\.com/\d|fast\.wistia\.(net|com)|"
                         r"wistia\.com/medias|loom\.com/(embed|share)|vidyard\.com|players\.brightcove\.net|"
                         r"jwplayer\.com|cdn\.jwplayer|dailymotion\.com/embed|streamable\.com|bunny|mediadelivery\.net|"
                         r"kaltura|spotlightr|sproutvideo|vidalytics|muse\.ai|bilibili|tiktok\.com/embed|facebook\.com/plugins/video)", re.I)
MEDIA_EXT = re.compile(r"\.(mp4|m4v|webm|mkv|mov|m3u8|mpd|mp3|m4a|aac|ogg|opus|wav|flac)(?:$|[?#])", re.I)
DOC_EXT = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|txt|csv|epub)(?:$|[?#])", re.I)
IMG_EXT = re.compile(r"\.(png|jpe?g|gif|webp|avif|bmp|tiff?|psd|psb|heic|svg)(?:$|[?#])", re.I)
IMG_JUNK = re.compile(r"(logo|icon|sprite|avatar|favicon|badge|emoji|pixel|spacer|tracking|button|arrow|loader|placeholder)", re.I)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, dict]] = []  # (tag, url, attrs)
        self.title = ""
        self._in_title = False
        self.og: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            p = (a.get("property") or a.get("name") or "").lower()
            if p in ("og:video", "og:video:url", "og:video:secure_url", "og:image", "og:title", "twitter:player"):
                self.og[p] = a.get("content", "")
        for attr in ("src", "href", "data-src", "data-video-src", "data-url", "poster", "srcset"):
            v = a.get(attr)
            if v:
                if attr == "srcset":
                    v = v.split(",")[-1].strip().split(" ")[0]  # largest candidate
                self.links.append((tag, v.strip(), a))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _opener(cookiefile: str | None):
    handlers = []
    if cookiefile and os.path.exists(cookiefile):
        jar = http.cookiejar.MozillaCookieJar(cookiefile)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        except Exception:
            pass
    return urllib.request.build_opener(*handlers)


def _name(url: str) -> str:
    return urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]) or url


def _size_of(url: str, referer: str, opener) -> int:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer, "Range": "bytes=0-0"})
        with opener.open(req, timeout=8) as r:
            cr = r.headers.get("Content-Range") or ""
            if "/" in cr and cr.split("/")[-1].isdigit():
                return int(cr.split("/")[-1])
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def _outputs(kind: str):
    return [{"id": i, "label": l} for i, l in files.OUTPUTS[kind]]


def _direct_item(url: str, kind: str, referer: str, title: str = "", sub: str = "") -> dict:
    ext = os.path.splitext(_name(url))[1].lower().lstrip(".")
    label = ("Original · " + ext.upper()) if ext else "Original"
    if ext in ("m3u8", "mpd"):
        label = "Best available (stream)"
    if kind == "image" and ext in ("psd", "psb", "tif", "tiff", "heic"):
        default = "png"
    elif kind == "video":
        default = "mp4"
    elif kind == "audio":
        default = "mp3" if ext not in ("mp3",) else "original"
    else:
        default = "original"
    return {"url": url, "kind": kind, "title": title or _name(url), "sub": sub, "thumb": url if kind == "image" and files.view_type(_name(url)) == "image" else "",
            "size": 0, "duration": 0, "formats": [{"id": "", "label": label}], "outputs": _outputs(kind if kind in files.OUTPUTS else "file"),
            "output": default, "referer": referer, "direct": True, "checked": kind in ("video", "audio")}


def media_item(info: dict, url: str, referer: str) -> dict:
    """Turn yt-dlp info into a list row with quality choices."""
    fmts = info.get("formats") or [info]

    def audio_only(f):
        if f.get("vcodec") == "none":
            return True
        if f.get("vcodec") is None and not f.get("height"):
            return (f.get("ext") or "") in ("mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac") or \
                (f.get("video_ext") == "none" and f.get("audio_ext") not in (None, "none"))
        return False

    has_video = any(not audio_only(f) for f in fmts)
    kind = "video" if has_video else "audio"
    options = [{"id": "", "label": "Best available"}]
    if kind == "video":
        by_h: dict[int, dict] = {}
        for f in fmts:
            h = f.get("height")
            if not h or (f.get("vcodec") or "none") == "none":
                continue
            score = ((f.get("vcodec") or "").startswith("avc"), f.get("tbr") or 0)
            if h not in by_h or score > by_h[h]["_score"]:
                by_h[h] = {**f, "_score": score}
        for h in sorted(by_h, reverse=True):
            f = by_h[h]
            spec = f["format_id"] if (f.get("acodec") or "none") != "none" else f"{f['format_id']}+ba/{f['format_id']}"
            codec = (f.get("vcodec") or "").split(".")[0]
            codec = {"avc1": "H.264", "avc3": "H.264", "vp09": "VP9", "vp9": "VP9", "av01": "AV1", "hev1": "HEVC", "hvc1": "HEVC"}.get(codec, codec)
            size = f.get("filesize") or f.get("filesize_approx")
            options.append({"id": spec, "label": f"{h}p" + (f" · {codec}" if codec and codec != "none" else "") + (f" · ~{size / 1048576:.0f} MB" if size else "")})
    auds = sorted([f for f in fmts if (f.get("vcodec") or "none") == "none" and (f.get("acodec") or "none") != "none"],
                  key=lambda f: f.get("abr") or f.get("tbr") or 0, reverse=True)
    seen = set()
    for f in auds:
        key = (f.get("ext"), int(f.get("abr") or 0))
        if key in seen:
            continue
        seen.add(key)
        options.append({"id": f["format_id"], "label": f"Audio only · {f.get('ext', '')}" + (f" {int(f['abr'])}k" if f.get("abr") else "")})
        if len(seen) >= 3:
            break
    dur = int(info.get("duration") or 0)
    size = info.get("filesize") or info.get("filesize_approx") or 0
    site = info.get("extractor_key") or ""
    return {"url": info.get("webpage_url") or url, "kind": kind, "title": info.get("title") or _name(url),
            "sub": " · ".join(x for x in [f"{dur // 60}:{dur % 60:02d}" if dur else "", site if site != "Generic" else ""] if x),
            "thumb": info.get("thumbnail") or "", "size": size, "duration": dur, "formats": options[:14],
            "outputs": _outputs(kind), "output": "mp4" if kind == "video" else "mp3", "referer": referer,
            "direct": False, "checked": True}


def _ydl(url: str, referer: str, cookiefile: str | None, flat: bool = False) -> dict | None:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 20,
            "http_headers": {"Referer": referer, "User-Agent": UA}, "noplaylist": False,
            "playlistend": 50}
    if flat:
        opts["extract_flat"] = "in_playlist"
    if cookiefile and os.path.exists(cookiefile):
        opts["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def scan(url: str, cookiefile: str | None = None) -> dict:
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Paste an http(s) link")
    items: list[dict] = []
    seen: set[str] = set()
    notes: list[str] = []
    page_title = ""

    def add(it):
        key = it["url"].split("#")[0]
        if key not in seen:
            seen.add(key)
            items.append(it)

    path = urllib.parse.urlparse(url).path
    # A direct file link: just that one file.
    if (MEDIA_EXT.search(path) and not re.search(r"\.(m3u8|mpd)", path, re.I)) or IMG_EXT.search(path) or DOC_EXT.search(path):
        view = files.view_type(_name(url))
        kind = {"video": "video", "audio": "audio", "image": "image", "convert": "image"}.get(view, "file")
        it = _direct_item(url, kind, url)
        it["checked"] = True
        it["size"] = _size_of(url, url, _opener(cookiefile))
        return {"title": _name(url), "items": [it], "notes": notes}

    # 1) What yt-dlp sees on the page (main video, or a playlist/course list)
    try:
        info = _ydl(url, url, cookiefile, flat=True)
        if info and info.get("_type") in ("playlist", "multi_video"):
            page_title = info.get("title") or ""
            entries = [e for e in (info.get("entries") or []) if e][:50]
            # flat entries lack formats; resolve them in parallel (bounded)
            with cf.ThreadPoolExecutor(6) as ex:
                futs = [ex.submit(_ydl, e.get("url") or e.get("webpage_url"), url, cookiefile) for e in entries if e.get("url") or e.get("webpage_url")]
                for fut in futs:
                    try:
                        sub = fut.result()
                        if sub:
                            add(media_item(sub, sub.get("webpage_url") or url, url))
                    except Exception:
                        pass
        elif info and (info.get("formats") or info.get("url")):
            page_title = info.get("title") or ""
            if info.get("formats") or info.get("url"):
                add(media_item(info, url, url))
    except yt_dlp.utils.DownloadError as e:
        msg = str(e)
        if "DRM" in msg:
            notes.append("The main video on this page is DRM-protected, so it can't be downloaded.")
        elif "login" in msg.lower() or "sign in" in msg.lower() or "401" in msg or "403" in msg:
            notes.append("This page needs you to be signed in. Open it in Chrome, sign in, then press “Open this page in the app” in the RaXa Downloader extension.")
    except Exception:
        pass

    # 2) Read the page itself: embedded players, <video>/<audio>, images, documents
    opener = _opener(cookiefile)
    html = ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
        with opener.open(req, timeout=20) as r:
            if "html" in (r.headers.get("Content-Type") or "html"):
                html = r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
            base = r.url
    except Exception as e:
        base = url
        if not items:
            raise ValueError(f"Couldn't open this link: {e}")

    if html:
        c = _Collector()
        try:
            c.feed(html)
        except Exception:
            pass
        page_title = page_title or c.title.strip()
        # media URLs hidden in scripts/JSON (common for players)
        for m in re.finditer(r"""https?:(?:\\?/){2}[^\s"'<>]+?\.(?:m3u8|mp4|webm|mp3|m4a)(?:\?[^\s"'<>\\]*)?""", html, re.I):
            c.links.append(("script", m.group(0).replace("\\/", "/"), {}))
        for k in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player"):
            if c.og.get(k):
                c.links.append(("meta", c.og[k], {}))

        embeds, directs = [], []
        for tag, link, attrs in c.links:
            if link.startswith(("data:", "blob:", "javascript:", "mailto:", "#")):
                continue
            full = urllib.parse.urljoin(base, link)
            if not full.startswith("http"):
                continue
            if tag in ("iframe", "meta", "a", "div") and EMBED_HOSTS.search(full):
                embeds.append(full)
            elif MEDIA_EXT.search(full):
                directs.append((full, "audio" if re.search(r"\.(mp3|m4a|aac|ogg|opus|wav|flac)", full, re.I) else "video"))
            elif DOC_EXT.search(full) and tag == "a":
                directs.append((full, "file"))
            elif IMG_EXT.search(full) and tag in ("img", "a", "source", "meta", "video") and not IMG_JUNK.search(full):
                try:
                    w = int(re.sub(r"\D", "", attrs.get("width", "")) or 0)
                except ValueError:
                    w = 0
                if w and w < 150:
                    continue
                directs.append((full, "image"))

        # resolve embedded players with yt-dlp, in parallel
        embeds = list(dict.fromkeys(embeds))[:20]
        with cf.ThreadPoolExecutor(6) as ex:
            futs = {ex.submit(_ydl, e, url, cookiefile): e for e in embeds}
            for fut, e in futs.items():
                try:
                    info = fut.result()
                    if info and info.get("_type") == "playlist":
                        info = next((x for x in info.get("entries") or [] if x), None)
                    if info:
                        add(media_item(info, e, url))
                except yt_dlp.utils.DownloadError as err:
                    if "DRM" in str(err):
                        notes.append("One embedded video is DRM-protected and can't be downloaded.")
                except Exception:
                    pass

        for full, kind in directs:
            sub = {"video": "Video file", "audio": "Audio file", "image": "Picture", "file": "Document"}[kind]
            if re.search(r"\.m3u8", full, re.I):
                sub = "Stream (HLS)"
            elif re.search(r"\.mpd", full, re.I):
                sub = "Stream (DASH)"
            add(_direct_item(full, kind, url, sub=sub))

        if og := c.og.get("og:image"):
            for it in items:
                if it["kind"] in ("video", "audio") and not it["thumb"]:
                    it["thumb"] = urllib.parse.urljoin(base, og)
        if not page_title and c.og.get("og:title"):
            page_title = c.og["og:title"]

    items = items[:150]
    # sizes for direct files (parallel, quick)
    need = [it for it in items if it["direct"] and not it["size"]][:60]
    with cf.ThreadPoolExecutor(10) as ex:
        for it, size in zip(need, ex.map(lambda i: _size_of(i["url"], url, opener), need)):
            it["size"] = size
    # drop tiny images (icons) once we know their size
    items = [it for it in items if not (it["kind"] == "image" and it["size"] and it["size"] < 15_000)]
    order = {"video": 0, "audio": 1, "image": 2, "file": 3}
    items.sort(key=lambda it: order.get(it["kind"], 9))
    if not items and not notes:
        notes.append("No downloadable media was found on this page. If it plays a video after you sign in, "
                     "open it in Chrome and press “Open this page in the app” in the RaXa Downloader extension.")
    return {"title": page_title.strip(), "items": items, "notes": list(dict.fromkeys(notes))}
