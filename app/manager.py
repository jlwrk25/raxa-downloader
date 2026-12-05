"""Download queue and workers. yt-dlp does the actual downloading.

yt-dlp handles normal file links (mp4, mp3, zip...), HLS (.m3u8) and DASH (.mpd)
streams, and pages from 1000+ supported sites. It refuses DRM-protected media,
and so do we.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yt_dlp

import files

APP_NAME = "MediaDownloader"

# Plans (2026-12-05): Free = 5 downloads in any rolling 24 hours. Unlimited = PHP 300/month
# (3 months 810 / 6 months 1,530 / 1 year 2,880; prices live in index.html PLAN_PRICES).
# Paying (2026-12-05): Upgrade opens raxa1.app/downloader in the browser -> PayMongo -> the page shows a key (also emailed).
# The key is typed into the app once; the app checks it with the RaXa Apps database and remembers until when it is paid.
FREE_DAILY = 5
DAY = 24 * 3600
BUY_URL = "https://raxa1.app/downloader/?buy="
BUY_PERIODS = ("month", "quarter", "half", "year")
RECHECK = 12 * 3600


def _load_config() -> dict:
    """Read config.json (supabase_url, supabase_key). Looked for in the bundle, next to the exe, then next to this file."""
    places = []
    if getattr(sys, "frozen", False):
        places += [Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent]
    places.append(Path(__file__).resolve().parent)
    for p in places:
        f = p / "config.json"
        if f.is_file():
            try:
                return json.loads(f.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                pass
    return {}


_CONFIG = _load_config()
_SB_URL = (_CONFIG.get("supabase_url") or "").rstrip("/")
LICENSE_URL = f"{_SB_URL}/rest/v1/rpc/downloader_license" if _SB_URL else ""
LICENSE_APIKEY = _CONFIG.get("supabase_key") or ""


def check_license(key: str) -> dict:
    """Ask RaXa if this key is paid. Returns {"paid": bool, "until": epoch} or raises ValueError with a plain message."""
    import urllib.request, urllib.error
    from datetime import datetime
    if not LICENSE_URL or not LICENSE_APIKEY:
        raise ValueError("Licence checks are not set up in this build (config.json missing).")
    req = urllib.request.Request(LICENSE_URL, data=json.dumps({"p": {"key": key}}).encode(), method="POST",
                                 headers={"apikey": LICENSE_APIKEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode() or "{}")
    except urllib.error.URLError:
        raise ValueError("No internet connection. Please connect and try again.")
    if not isinstance(d, dict) or not d.get("ok"):
        raise ValueError((d or {}).get("error") or "That key is not correct.")
    until = d["data"].get("until") or ""
    try:
        ts = datetime.fromisoformat(until.replace("Z", "+00:00")).timestamp()
    except ValueError:
        ts = 0.0
    return {"paid": bool(d["data"].get("paid")), "until": ts}


def data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_download_dir() -> str:
    return str(Path.home() / "Downloads" / APP_NAME)


DEFAULT_SETTINGS = {
    "download_dir": default_download_dir(),
    "max_concurrent": 3,
    "quality": "best",          # best | 1080 | 720 | 480 | audio
    "audio_format": "mp3",      # used when quality == audio
    "concurrent_fragments": 8,  # parallel segments for HLS/DASH (the "IDM speed boost")
    "speed_limit_kbps": 0,      # 0 = unlimited
    "recent_dirs": [],          # last folders picked in "Save to"
}

QUALITY_FORMATS = {
    "best": "bv*+ba/b",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]/b",
    "720": "bv*[height<=720]+ba/b[height<=720]/b",
    "480": "bv*[height<=480]+ba/b[height<=480]/b",
    "audio": "ba/b",
}


# Links with these endings are plain files: download them directly instead of via yt-dlp.
FILE_EXT = re.compile(r"\.(psd|psb|ai|eps|tif|tiff|png|jpe?g|gif|webp|bmp|svg|heic|heif|avif|ico|raw|cr2|nef|dng|"
                      r"pdf|docx?|xlsx?|pptx?|txt|csv|json|xml|md|rtf|odt|epub|"
                      r"zip|rar|7z|tar|gz|bz2|xz|iso|img|exe|msi|apk|dmg|deb|"
                      r"ttf|otf|woff2?|blend|fbx|obj|stl|glb|gltf)$", re.I)


def unique_path(folder: str, name: str) -> str:
    base, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:180] or "download"


LIB_FOLDERS = {"video": "Videos", "audio": "Audio", "image": "Images", "convert": "Images", "pdf": "Documents", "text": "Documents"}


class Cancelled(Exception):
    pass


@dataclass
class Job:
    url: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    title: str = ""
    page_url: str = ""
    referer: str = ""
    user_agent: str = ""
    kind: str = ""               # video | audio | hls | dash | file | page
    quality: str = ""            # empty = use settings default
    format: str = ""             # yt-dlp format chosen in the app (empty = best)
    format_label: str = ""
    output: str = ""             # mp4 | mp3 | png | ... | original ("" = old behaviour)
    save_dir: str = ""           # empty = the Library (sorted into Videos/Audio/Images/Documents)
    cookies: str = ""            # cookie file for members-only pages (from the extension)
    status: str = "queued"       # queued | downloading | processing | done | error | paused | cancelled
    progress: float = 0.0        # 0..100
    downloaded: int = 0
    total: int = 0
    speed: float = 0.0           # bytes/s
    eta: int = 0
    filename: str = ""
    error: str = ""
    stream: str = ""             # Send to RaXa Stream: "" | waiting | sending | sent | failed
    stream_error: str = ""
    stream_progress: float = 0.0
    added: float = field(default_factory=time.time)
    finished: float = 0.0


class Manager:
    def __init__(self):
        self.lock = threading.RLock()
        self.jobs: dict[str, Job] = {}
        self.order: list[str] = []
        self.stop_flags: dict[str, str] = {}   # id -> "pause" | "cancel"
        self.active: set[str] = set()
        self.settings = dict(DEFAULT_SETTINGS)
        self.usage: list[float] = []   # start times of downloads in the last 24 hours (free plan)
        self.license = ""              # paid plan key (RXD-XXXXX-XXXXX-XXXXX)
        self.paid_until = 0.0          # epoch seconds; 0 = free
        self.license_checked = 0.0
        self.state_file = data_dir() / "state.json"
        self._load()
        import stream
        self.stream = stream.Stream(data_dir(), _CONFIG.get("google_client_id", ""), _CONFIG.get("google_client_secret", ""))
        self.wake = threading.Event()
        threading.Thread(target=self._scheduler, daemon=True).start()
        threading.Thread(target=self._autosave, daemon=True).start()

    # ---------- persistence ----------
    def _load(self):
        try:
            data = json.loads(self.state_file.read_text("utf-8"))
        except Exception:
            return
        self.settings.update(data.get("settings", {}))
        self.usage = [float(t) for t in data.get("usage", []) if isinstance(t, (int, float))]
        self.license = str(data.get("license", "") or "")
        self.paid_until = float(data.get("paid_until", 0) or 0)
        self.license_checked = float(data.get("license_checked", 0) or 0)
        for j in data.get("jobs", []):
            try:
                job = Job(**{k: v for k, v in j.items() if k in Job.__dataclass_fields__})
            except TypeError:
                continue
            if job.stream in ("waiting", "sending"):
                job.stream, job.stream_error = "failed", "The app was closed during the upload."
            if job.status in ("downloading", "processing", "queued"):
                job.status = "paused"  # app was closed mid-download; user can resume
                job.speed = 0
            self.jobs[job.id] = job
            self.order.append(job.id)

    def save(self):
        with self.lock:
            data = {"settings": self.settings, "usage": self.usage, "license": self.license, "paid_until": self.paid_until,
                    "license_checked": self.license_checked, "jobs": [asdict(self.jobs[i]) for i in self.order]}
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        os.replace(tmp, self.state_file)

    def _autosave(self):
        while True:
            time.sleep(5)
            try:
                self.save()
            except Exception:
                pass

    # ---------- public API ----------
    def list(self) -> list[dict]:
        with self.lock:
            return [asdict(self.jobs[i]) for i in reversed(self.order)]

    # ---------- plan (free: 5 downloads a day, rolling 24 hours) ----------
    def plan_info(self) -> dict:
        self._recheck_license()
        with self.lock:
            now = time.time()
            self.usage = [t for t in self.usage if now - DAY < t <= now]
            used = len(self.usage)
            if self.license and self.paid_until > now:
                return {"plan": "paid", "until": self.paid_until, "key": self.license[-5:], "used": used, "limit": 0, "per": "day", "left": 10**9,
                        "next_free": 0, "buy": BUY_URL}
            return {"plan": "free", "used": used, "limit": FREE_DAILY, "per": "day", "left": max(0, FREE_DAILY - used),
                    "next_free": (min(self.usage) + DAY) if used >= FREE_DAILY else 0, "buy": BUY_URL,
                    "ended": bool(self.license and self.paid_until), "until": self.paid_until}

    def set_license(self, key: str) -> dict:
        key = re.sub(r"\s+", "", str(key or "")).upper()
        if not re.fullmatch(r"RXD-[0-9A-F]{5}-[0-9A-F]{5}-[0-9A-F]{5}", key):
            raise ValueError("The key looks like RXD-XXXXX-XXXXX-XXXXX. Please check it and try again.")
        r = check_license(key)
        with self.lock:
            self.license, self.paid_until, self.license_checked = key, r["until"], time.time()
        self.save()
        if not r["paid"]:
            raise ValueError("This key's paid time has ended. Tap Upgrade to add more time.")
        return self.plan_info()

    def _recheck_license(self):
        # renewals: look again at most every 12 hours, in the background; offline keeps the saved date
        if not self.license or time.time() - self.license_checked < RECHECK:
            return
        self.license_checked = time.time()

        def run():
            try:
                r = check_license(self.license)
                with self.lock:
                    self.paid_until = r["until"]
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def check_quota(self, n: int = 1):
        info = self.plan_info()
        if info["plan"] == "paid":
            return
        if n > info["left"]:
            when = ""
            if info["next_free"]:
                when = " Next free download: " + time.strftime("%a %I:%M %p", time.localtime(info["next_free"])).replace(" 0", " ") + "."
            if info["left"]:
                raise ValueError(f"Free plan: only {info['left']} download{'s' if info['left'] != 1 else ''} left today. Pick fewer files, or upgrade for unlimited downloads.")
            raise ValueError(f"Free plan: you used your {info['limit']} downloads for today (any 24 hours).{when} Upgrade for unlimited downloads.")

    def add(self, url: str, **kw) -> Job:
        if not url or not url.lower().startswith(("http://", "https://")):
            raise ValueError("Only http(s) links can be downloaded")
        job = Job(url=url, **{k: v for k, v in kw.items() if k in Job.__dataclass_fields__ and k not in ("id", "cookies", "status", "filename")})
        if not job.title:
            job.title = url.rsplit("/", 1)[-1].split("?")[0][:120] or url
        if not job.cookies:
            job.cookies = self.cookie_for(job.page_url or job.url)  # signed-in sites (from the extension)
        if job.save_dir and not os.path.isabs(job.save_dir):
            raise ValueError("Pick a full folder path")
        self.check_quota(1)
        with self.lock:
            self.usage.append(time.time())
            self.jobs[job.id] = job
            self.order.append(job.id)
        self.wake.set()
        return job

    def add_done_file(self, path: str, title: str = "") -> Job:
        """Add an already-saved file (e.g. a conversion) to the list as finished."""
        size = os.path.getsize(path)
        job = Job(url="file:///" + path.replace("\\", "/"), title=title or os.path.basename(path), kind="file",
                  status="done", progress=100.0, downloaded=size, total=size, filename=path, finished=time.time())
        with self.lock:
            self.jobs[job.id] = job
            self.order.append(job.id)
        return job

    def pause(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            if not job:
                return
            if jid in self.active:
                self.stop_flags[jid] = "pause"
            elif job.status == "queued":
                job.status = "paused"

    def resume(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            if job and job.status in ("paused", "error", "cancelled"):
                job.status, job.error, job.speed = "queued", "", 0
        self.wake.set()

    def cancel(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            if not job:
                return
            if jid in self.active:
                self.stop_flags[jid] = "cancel"
            elif job.status in ("queued", "paused"):
                job.status = "cancelled"

    def remove(self, jid):
        self.cancel(jid)
        with self.lock:
            if jid in self.jobs and jid not in self.active:
                del self.jobs[jid]
                self.order.remove(jid)

    def clear_finished(self):
        with self.lock:
            for jid in list(self.order):
                if self.jobs[jid].status in ("done", "cancelled"):
                    del self.jobs[jid]
                    self.order.remove(jid)

    def update_settings(self, new: dict):
        with self.lock:
            for k, v in new.items():
                if k == "recent_dirs":
                    self.settings[k] = [str(x) for x in v][:6]
                elif k in DEFAULT_SETTINGS:
                    self.settings[k] = type(DEFAULT_SETTINGS[k])(v)
        self.save()
        self.wake.set()

    def media_path(self, jid: str) -> str | None:
        """Path of a finished download, for the built-in player."""
        with self.lock:
            job = self.jobs.get(jid)
            if job and job.status == "done" and job.filename and os.path.isfile(job.filename):
                return job.filename
        return None

    def open_file(self, jid: str):
        """Open a finished download in the system's default player."""
        path = self.media_path(jid)
        if not path:
            raise ValueError("File not found. It may have been moved or deleted.")
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    def open_folder(self, jid: str | None = None):
        path = self.settings["download_dir"]
        if jid and jid in self.jobs and self.jobs[jid].filename and os.path.exists(self.jobs[jid].filename):
            target = self.jobs[jid].filename
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", target])
                return
            path = os.path.dirname(target)
        os.makedirs(path, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])

    def job_dir(self, job: Job) -> str:
        return job.save_dir or self.settings["download_dir"]

    def staging(self, job: Job) -> str:
        d = os.path.join(self.job_dir(job), ".parts", job.id, "out")
        os.makedirs(d, exist_ok=True)
        return d

    def remember_dir(self, d: str):
        if not d:
            return
        with self.lock:
            r = [x for x in self.settings.get("recent_dirs", []) if x != d]
            self.settings["recent_dirs"] = [d] + r[:5]

    # ---------- link detection ----------
    def probe(self, url: str, referer: str = "") -> dict:
        """Work out what a link is and which formats/outputs make sense for it."""
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("Paste an http(s) link")
        path = urllib.parse.urlparse(url).path
        if FILE_EXT.search(path):
            return self._probe_file(url, referer)
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True,
                "http_headers": {"Referer": referer} if referer else {}, "socket_timeout": 20}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except yt_dlp.utils.DownloadError as e:
            if "Unsupported URL" in str(e):
                return self._probe_file(url, referer)
            msg = str(e).replace("ERROR: ", "")
            if "DRM" in msg:
                msg = "This media is DRM-protected and can't be downloaded."
            raise ValueError(msg[:300])
        if info.get("_type") == "playlist":
            entries = [e for e in (info.get("entries") or []) if e]
            if not entries:
                raise ValueError("No media found at this link")
            info = entries[0]
        fmts = info.get("formats") or [info]
        has_video = any((f.get("vcodec") or "none") != "none" or f.get("height") for f in fmts)
        kind = "video" if has_video else "audio"
        options = [{"id": "", "label": "Best available"}]
        if kind == "video":
            by_h: dict[int, dict] = {}
            for f in fmts:
                h = f.get("height")
                if not h or (f.get("vcodec") or "none") == "none":
                    continue
                cur = by_h.get(h)
                # prefer H.264 (plays everywhere), then higher bitrate
                score = ((f.get("vcodec") or "").startswith("avc"), f.get("tbr") or 0)
                if not cur or score > cur["_score"]:
                    by_h[h] = {**f, "_score": score}
            for h in sorted(by_h, reverse=True):
                f = by_h[h]
                spec = f["format_id"] if (f.get("acodec") or "none") != "none" else f"{f['format_id']}+ba/{f['format_id']}"
                size = f.get("filesize") or f.get("filesize_approx")
                codec = (f.get("vcodec") or "").split(".")[0].replace("avc1", "H.264").replace("vp09", "VP9").replace("av01", "AV1")
                label = f"{h}p · {f.get('ext', '')}" + (f" ({codec})" if codec and codec != "none" else "") + (f" · ~{size / 1048576:.0f} MB" if size else "")
                options.append({"id": spec, "label": label})
        auds = [f for f in fmts if (f.get("vcodec") or "none") == "none" and (f.get("acodec") or "none") != "none"]
        auds.sort(key=lambda f: f.get("abr") or f.get("tbr") or 0, reverse=True)
        seen = set()
        for f in auds:
            key = (f.get("ext"), int(f.get("abr") or 0))
            if key in seen:
                continue
            seen.add(key)
            options.append({"id": f["format_id"], "label": f"Audio only · {f.get('ext', '')}" + (f" {int(f['abr'])}k" if f.get("abr") else "")})
            if len(seen) >= 3:
                break
        return {
            "kind": kind, "title": info.get("title") or "", "ext": info.get("ext") or "",
            "duration": info.get("duration") or 0, "thumbnail": info.get("thumbnail") or "",
            "site": info.get("extractor_key") or "", "formats": options[:14],
            "outputs": [{"id": i, "label": l} for i, l in files.OUTPUTS[kind]],
        }

    def _probe_file(self, url: str, referer: str) -> dict:
        headers = {"User-Agent": "Mozilla/5.0"}
        if referer:
            headers["Referer"] = referer
        ctype, size, name = "", 0, urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
        try:
            req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                cr = r.headers.get("Content-Range") or ""
                size = int(cr.split("/")[-1]) if "/" in cr and cr.split("/")[-1].isdigit() else int(r.headers.get("Content-Length") or 0)
                cd = r.headers.get("Content-Disposition") or ""
                m = re.search(r'filename="?([^";]+)"?', cd, re.I)
                if m:
                    name = m.group(1)
        except Exception as e:
            raise ValueError(f"Couldn't reach this link: {e}")
        ext = os.path.splitext(name)[1].lower()
        view = files.view_type(name)
        if ctype.startswith("text/html") and not ext:
            raise ValueError("No downloadable media found on this page")
        if view in ("image", "convert") or ctype.startswith("image/"):
            kind = "image"
        elif view == "video" or ctype.startswith("video/"):
            kind = "video"
        elif view == "audio" or ctype.startswith("audio/"):
            kind = "audio"
        else:
            kind = "file"
        label = (ext[1:].upper() or ctype or "file") + (f" · {size / 1048576:.1f} MB" if size > 1048576 else f" · {size // 1024} KB" if size else "")
        return {"kind": kind, "title": name, "ext": ext[1:], "duration": 0, "thumbnail": "", "site": "",
                "formats": [{"id": "", "label": label}],
                "outputs": [{"id": i, "label": l} for i, l in files.OUTPUTS[kind]], "direct": True}

    # ---------- workers ----------
    def _scheduler(self):
        while True:
            self.wake.wait(1)
            self.wake.clear()
            with self.lock:
                free = max(1, int(self.settings["max_concurrent"])) - len(self.active)
                for jid in self.order:
                    if free <= 0:
                        break
                    job = self.jobs[jid]
                    if job.status == "queued" and jid not in self.active:
                        self.active.add(jid)
                        job.status = "downloading"
                        free -= 1
                        threading.Thread(target=self._run, args=(jid,), daemon=True).start()

    def _ydl_opts(self, job: Job) -> dict:
        s = self.settings
        quality = job.quality or s["quality"]
        if job.kind == "audio" and not job.quality:
            quality = "audio"
        headers = {}
        if job.referer:
            headers["Referer"] = job.referer
        if job.user_agent:
            headers["User-Agent"] = job.user_agent
        d = self.job_dir(job)
        os.makedirs(d, exist_ok=True)
        fmt = QUALITY_FORMATS.get(quality, QUALITY_FORMATS["best"])
        if job.format:
            fmt = job.format
        elif job.output in files.AUDIO_OUT:
            fmt = "ba/b"
        opts = {
            # everything happens in the job's own staging folder; _finalize moves the result
            "paths": {"home": self.staging(job), "temp": os.path.join(d, ".parts", job.id)},
            "outtmpl": "%(title).150B.%(ext)s",
            "format": fmt,
            "noplaylist": True,
            "continuedl": True,
            "retries": 10,
            "fragment_retries": 10,
            "concurrent_fragment_downloads": int(s["concurrent_fragments"]),
            "http_headers": headers,
            **({"cookiefile": job.cookies} if job.cookies and os.path.exists(job.cookies) else {}),
            "progress_hooks": [lambda d: self._hook(job, d)],
            "postprocessor_hooks": [lambda d: self._pp_hook(job, d)],
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "windowsfilenames": True,
            "merge_output_format": "mp4",
        }
        if int(s["speed_limit_kbps"]) > 0:
            opts["ratelimit"] = int(s["speed_limit_kbps"]) * 1024
        if job.output == "mp4" and not job.format:
            opts["format_sort"] = ["vcodec:h264", "res", "acodec:aac"]  # avoid slow re-encoding when possible
        if quality == "audio" and not job.output:
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": s["audio_format"],
            }]
        # Bundled ffmpeg next to the app (ffmpeg\ffmpeg.exe) is used if present.
        here = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
        for cand in (here / "ffmpeg", here / "ffmpeg" / "bin"):
            if (cand / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")).exists():
                opts["ffmpeg_location"] = str(cand)
                break
        return opts

    def _hook(self, job: Job, d: dict):
        flag = self.stop_flags.get(job.id)
        if flag:
            raise Cancelled(flag)
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            frag_n, frag_i = d.get("fragment_count"), d.get("fragment_index")
            with self.lock:
                job.downloaded, job.total = int(done), int(total)
                job.speed = float(d.get("speed") or 0)
                job.eta = int(d.get("eta") or 0)
                if total:
                    job.progress = min(99.9, done * 100.0 / total)
                elif frag_n and frag_i:
                    job.progress = min(99.9, frag_i * 100.0 / frag_n)
                if d.get("filename"):
                    job.filename = d["filename"]
        elif d["status"] == "finished":
            with self.lock:
                job.status = "processing"
                job.speed = 0

    def _pp_hook(self, job: Job, d: dict):
        if d.get("status") == "finished":
            fp = d.get("info_dict", {}).get("filepath")
            if fp:
                with self.lock:
                    job.filename = fp

    def _direct(self, job: Job):
        """Plain HTTP download (any file type), with resume and progress."""
        parts = os.path.join(self.job_dir(job), ".parts", job.id)
        os.makedirs(parts, exist_ok=True)
        part = os.path.join(parts, "file.part")
        have = os.path.getsize(part) if os.path.exists(part) else 0
        headers = {"User-Agent": job.user_agent or "Mozilla/5.0"}
        if job.referer:
            headers["Referer"] = job.referer
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(job.url, headers=headers)
        opener = urllib.request.build_opener()
        if job.cookies and os.path.exists(job.cookies):
            import http.cookiejar
            jar = http.cookiejar.MozillaCookieJar(job.cookies)
            jar.load(ignore_discard=True, ignore_expires=True)
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with opener.open(req, timeout=30) as r:
            if have and r.status != 206:
                have = 0  # server can't resume; start over
            total = int(r.headers.get("Content-Length") or 0) + have
            cd = r.headers.get("Content-Disposition") or ""
            m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
            name = urllib.parse.unquote(m.group(1)) if m else urllib.parse.unquote(urllib.parse.urlparse(r.url).path.rsplit("/", 1)[-1])
            name = safe_name(name)
            with open(part, "ab" if have else "wb") as f:
                done, t0, last = have, time.time(), have
                limit = int(self.settings["speed_limit_kbps"]) * 1024
                while True:
                    if self.stop_flags.get(job.id):
                        raise Cancelled(self.stop_flags[job.id])
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if limit and (done - last) / max(now - t0, 1e-3) > limit:
                        time.sleep((done - last) / limit - (now - t0))
                        now = time.time()
                    with self.lock:
                        job.downloaded, job.total = done, total
                        if now - t0 > 0.5:
                            job.speed = (done - last) / (now - t0)
                            job.eta = int((total - done) / job.speed) if total and job.speed else 0
                            t0, last = now, done
                        if total:
                            job.progress = min(99.9, done * 100.0 / total)
        final = unique_path(self.staging(job), name)
        shutil.move(part, final)
        job.filename = final
        if not job.title or job.title in job.url:
            job.title = name

    def _convert(self, job: Job):
        """Turn the downloaded file into the output the user picked (MP4, MP3, PNG...)."""
        out = (job.output or "").lower()
        src = job.filename
        if not out or out == "original" or not src or not os.path.isfile(src):
            return
        ext = os.path.splitext(src)[1].lower().lstrip(".")
        tmpdir = os.path.join(self.job_dir(job), ".parts", job.id, "convert")
        os.makedirs(tmpdir, exist_ok=True)
        with self.lock:
            job.status, job.progress, job.speed, job.eta = "converting", 0.0, 0, 0
        if out in files.IMAGE_OUT:
            if ext in (out, "jpeg" if out == "jpg" else out):
                return
            result = files.convert_image(src, out, lambda n: os.path.join(tmpdir, n))
        else:
            if ext == out and out != "mp4":
                return
            if ext == "mp4" and out == "mp4":
                info = files.probe_streams(src)
                if info["video"] in ("h264", None) and info["audio"] in ("aac", "mp3", None):
                    return  # already plays everywhere

            def prog(pct):
                with self.lock:
                    job.progress = pct

            try:
                result = files.convert_media(src, out, lambda n: os.path.join(tmpdir, n), prog,
                                             lambda: bool(self.stop_flags.get(job.id)))
            except InterruptedError:
                raise Cancelled(self.stop_flags.get(job.id) or "cancel")
        os.remove(src)  # keep only the format the user asked for
        final = unique_path(self.staging(job), os.path.basename(result))
        shutil.move(result, final)
        with self.lock:
            job.filename = final

    def _into_library(self, job: Job):
        """Move the finished file out of staging: into the chosen folder, or into the
        Library's Videos / Audio / Images / Documents."""
        if not job.filename or not os.path.isfile(job.filename):
            raise ValueError("The download finished but its file is missing")
        if job.save_dir:
            dest_dir = job.save_dir
        else:
            folder = LIB_FOLDERS.get(files.view_type(job.filename), "Documents")
            dest_dir = os.path.join(self.settings["download_dir"], folder)
        os.makedirs(dest_dir, exist_ok=True)
        final = unique_path(dest_dir, os.path.basename(job.filename))
        shutil.move(job.filename, final)
        with self.lock:
            job.filename = final

    # ---------- signed-in sites (cookies sent by the extension) ----------
    def cookie_dir(self) -> Path:
        d = data_dir() / "cookies"
        d.mkdir(exist_ok=True)
        return d

    def save_cookies(self, url: str, cookies: list) -> str:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not host:
            raise ValueError("Bad link")
        lines = ["# Netscape HTTP Cookie File"]
        for c in cookies:
            dom = str(c.get("domain", ""))
            if not dom or any(ch in dom for ch in "\t\n"):
                continue
            lines.append("\t".join([
                dom, "TRUE" if dom.startswith(".") else "FALSE", str(c.get("path", "/")),
                "TRUE" if c.get("secure") else "FALSE", str(int(c.get("expirationDate") or 0)),
                str(c.get("name", "")).replace("\t", " ").replace("\n", " "), str(c.get("value", "")).replace("\t", " ").replace("\n", " "),
            ]))
        path = self.cookie_dir() / (re.sub(r"[^a-z0-9.-]", "_", host) + ".txt")
        path.write_text("\n".join(lines) + "\n", "utf-8")
        return str(path)

    def cookie_for(self, url: str) -> str:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        best = ""
        for f in self.cookie_dir().glob("*.txt"):
            dom = f.stem
            if host == dom or host.endswith("." + dom) or dom.endswith("." + host):
                if len(dom) > len(best and Path(best).stem or ""):
                    best = str(f)
        return best

    def _run(self, jid: str):
        job = self.jobs[jid]
        try:
            path = urllib.parse.urlparse(job.url).path
            if job.kind == "file" or FILE_EXT.search(path):
                self._direct(job)
            else:
                try:
                    with yt_dlp.YoutubeDL(self._ydl_opts(job)) as ydl:
                        info = ydl.extract_info(job.url, download=True)
                        if info:
                            if info.get("title") and (not job.title or job.title in job.url):
                                job.title = info["title"]
                            reqs = info.get("requested_downloads") or []
                            if reqs and reqs[0].get("filepath"):
                                job.filename = reqs[0]["filepath"]
                except yt_dlp.utils.DownloadError as e:
                    if "Unsupported URL" not in str(e) or self.stop_flags.get(jid):
                        raise
                    self._direct(job)  # not a media page: just download the file
            self._convert(job)
            self._into_library(job)
            with self.lock:
                job.status, job.progress, job.speed, job.eta = "done", 100.0, 0, 0
                job.finished = time.time()
                if job.filename and os.path.exists(job.filename):
                    job.total = job.downloaded = os.path.getsize(job.filename)
            self.stream.enqueue(job)
        except Exception as e:  # yt-dlp wraps our Cancelled in DownloadError
            flag = self.stop_flags.get(jid)
            with self.lock:
                job.speed = 0
                if flag == "pause":
                    job.status = "paused"
                elif flag == "cancel":
                    job.status = "cancelled"
                else:
                    job.status = "error"
                    msg = str(e).replace("ERROR: ", "")
                    if "DRM" in msg:
                        msg = "This media is DRM-protected and can't be downloaded."
                    job.error = msg[:400]
        finally:
            if job.status in ("done", "cancelled"):
                parts = os.path.join(self.job_dir(job), ".parts")
                shutil.rmtree(os.path.join(parts, jid), ignore_errors=True)
                try:
                    os.rmdir(parts)  # only succeeds when empty
                except OSError:
                    pass
            with self.lock:
                self.stop_flags.pop(jid, None)
                self.active.discard(jid)
            self.wake.set()
