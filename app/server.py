"""Local HTTP API + UI. Listens on 127.0.0.1 only.

Only the app's own UI and browser extensions may call the API: requests that come
from ordinary web pages (any other Origin) are refused, so a website can't queue
downloads behind your back.
"""
from __future__ import annotations

import json
import mimetypes
import re
import os
import threading
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import browser
import files
import scan
from manager import Manager, data_dir, unique_path

VERSION = "2.0.0"
MEDIA_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/webm",
    ".mov": "video/mp4", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".opus": "audio/ogg", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac",
    ".pdf": "application/pdf", ".svg": "image/svg+xml", ".avif": "image/avif", ".webp": "image/webp",
}
PORT = 47321
BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
STATIC = BASE / "static"


def make_handler(mgr: Manager):
    class H(BaseHTTPRequestHandler):
        server_version = "MediaDownloader/" + VERSION

        def log_message(self, *a):
            pass

        # ---- security ----
        def _origin_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            if host not in ("127.0.0.1", "localhost"):
                return False  # blocks DNS-rebinding
            origin = self.headers.get("Origin")
            if not origin:
                # e.g. <video src> embedded by some other website: refuse
                return self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin")
            if origin.startswith(("chrome-extension://", "moz-extension://", "extension://")):
                return True
            o = urlparse(origin)
            return o.hostname in ("127.0.0.1", "localhost") and o.port == PORT

        def _cors(self):
            origin = self.headers.get("Origin")
            if origin and self._origin_ok():
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send(self, code: int, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ValueError("Request too large")
            raw = self.rfile.read(n) if n else b"{}"
            return json.loads(raw or b"{}")

        # ---- routes ----
        def do_OPTIONS(self):
            if not self._origin_ok():
                return self._send(403, {"error": "forbidden"})
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self):
            if not self._origin_ok():
                return self._send(403, {"error": "forbidden"})
            path = urlparse(self.path).path
            if path == "/api/ping":
                return self._send(200, {"app": "MediaDownloader", "version": VERSION})
            if path == "/api/downloads":
                jobs = mgr.list()
                for j in jobs:
                    j["view"] = files.view_type(j["filename"]) if j["status"] == "done" else ""
                return self._send(200, {"jobs": jobs})
            if path == "/api/settings":
                return self._send(200, mgr.settings)
            if path == "/api/stream":
                return self._send(200, mgr.stream.info())
            if path == "/api/plan":
                return self._send(200, mgr.plan_info())
            if path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if path.startswith("/api/media/"):
                return self._media(path.rsplit("/", 1)[-1])
            if path.startswith("/api/preview/"):
                return self._preview(mgr.media_path(path.rsplit("/", 1)[-1]))
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if path == "/api/file":
                return self._media(fp=self._lib_path(q.get("p", "")) or "")
            if path == "/api/file-preview":
                return self._preview(self._lib_path(q.get("p", "")))
            if path == "/api/cover":
                return self._cover(self._lib_path(q.get("p", "")))
            if path == "/api/thumb":
                fp = self._lib_path(q.get("p", ""))
                jpg = fp and thumb_image(fp)
                if not jpg:
                    return self._send(404, {"error": "no thumbnail"})
                return self._send(200, open(jpg, "rb").read(), "image/jpeg")
            if path == "/api/playlists":
                return self._send(200, {"playlists": playlists_load()})
            if path == "/api/library":
                return self._send(200, library(mgr))
            if path == "/api/pending":
                with mgr.lock:
                    url, mgr.pending_url = getattr(mgr, "pending_url", ""), ""
                return self._send(200, {"url": url})
            if path in ("/fonts/Inter-Regular.woff2", "/fonts/Inter-Medium.woff2", "/fonts/Inter-SemiBold.woff2"):
                return self._send(200, (STATIC / path.lstrip("/")).read_bytes(), "font/woff2")
            if path == "/start":
                return self._send(200, (STATIC / "start.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/panda.webp":
                return self._send(200, (STATIC / "panda.webp").read_bytes(), "image/webp")
            if path == "/raxa-downloader-logo.png":
                return self._send(200, (STATIC / "raxa-downloader-logo.png").read_bytes(), "image/png")
            if path == "/icon.png":
                return self._send(200, (STATIC / "icon.png").read_bytes(), "image/png")
            self._send(404, {"error": "not found"})

        def _lib_path(self, rel: str) -> str | None:
            """A file inside the Library folder (never outside it)."""
            if not safe_rel(rel):
                return None
            root = os.path.realpath(mgr.settings["download_dir"])
            fp = os.path.realpath(os.path.join(root, rel))
            if not fp.startswith(root + os.sep) or not os.path.isfile(fp):
                return None
            return fp

        def _preview(self, fp):
            if not fp:
                return self._send(404, {"error": "File not found. It may have been moved or deleted."})
            try:
                png = files.preview_png(fp, str(data_dir() / "previews"))
            except ValueError as e:
                return self._send(415, {"error": str(e)})
            return self._send(200, open(png, "rb").read(), "image/png")

        def _cover(self, fp):
            """Cover art of a song: a picture next to it with the same name, or the one inside the file."""
            png = fp and cover_image(fp)
            if not png:
                return self._send(404, {"error": "no cover"})
            ext = os.path.splitext(png)[1].lower()
            return self._send(200, open(png, "rb").read(), {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg"))

        def _media(self, jid: str = "", fp: str | None = None):
            """Stream a file to the player, with Range support so seeking works."""
            fp = fp or (mgr.media_path(jid) if jid else None)
            if not fp:
                return self._send(404, {"error": "File not found. It may have been moved or deleted."})
            size = os.path.getsize(fp)
            ext = os.path.splitext(fp)[1].lower()
            if files.view_type(fp) == "text":
                ctype = "text/plain; charset=utf-8"
            else:
                ctype = MEDIA_TYPES.get(ext) or mimetypes.guess_type(fp)[0] or "application/octet-stream"
            start, end = 0, size - 1
            rng = self.headers.get("Range", "")
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m and size:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                elif m.group(2):  # suffix range: last N bytes
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            length = end - start + 1 if size else 0
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            if ext != ".pdf":  # downloaded files must never run scripts in the app's page
                self.send_header("Content-Security-Policy", "sandbox")
            self.send_header("Content-Length", str(length))
            if m:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                with open(fp, "rb") as f:
                    f.seek(start)
                    left = length
                    while left > 0:
                        chunk = f.read(min(256 * 1024, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # player seeked or closed; normal

        do_HEAD = do_GET

        def do_POST(self):
            if not self._origin_ok():
                return self._send(403, {"error": "forbidden"})
            parts = urlparse(self.path).path.strip("/").split("/")
            try:
                body = self._body()
                if parts == ["api", "downloads"]:
                    items = body.get("items") or [body]
                    mgr.check_quota(len(items))
                    jobs = [mgr.add(str(i.get("url", "")), **{k: str(v) for k, v in i.items() if k != "url" and v is not None}) for i in items]
                    return self._send(201, {"ok": True, "ids": [j.id for j in jobs]})
                if parts == ["api", "license"]:
                    return self._send(200, mgr.set_license(str(body.get("key", ""))))
                if parts == ["api", "buy"]:
                    # Upgrade: open the RaXa page in the normal browser to pay with PayMongo
                    import webbrowser
                    from manager import BUY_PERIODS
                    period = body.get("period") if body.get("period") in BUY_PERIODS else "month"
                    webbrowser.open(mgr.plan_info()["buy"] + period)
                    return self._send(200, {"ok": True})
                if parts == ["api", "settings"]:
                    mgr.update_settings(body)
                    return self._send(200, mgr.settings)
                if parts == ["api", "stream"]:
                    return self._send(200, mgr.stream.set_enabled(bool(body.get("on"))))
                if parts == ["api", "stream", "open"]:
                    import webbrowser
                    webbrowser.open("https://www.raxa1.app/stream/")
                    return self._send(200, {"ok": True})
                if parts == ["api", "stream", "signout"]:
                    return self._send(200, mgr.stream.sign_out())
                if parts == ["api", "stream", "retry"]:
                    job = mgr.jobs.get(str(body.get("id", "")))
                    if not job or job.status != "done":
                        raise ValueError("File not found. It may have been moved or deleted.")
                    if not mgr.stream.on:
                        raise ValueError("Turn on Send to RaXa Stream in Settings first.")
                    mgr.stream.enqueue(job)
                    return self._send(200, {"ok": True})
                if parts == ["api", "clear-finished"]:
                    mgr.clear_finished()
                    return self._send(200, {"ok": True})
                if parts == ["api", "quit"]:
                    mgr.save()
                    self._send(200, {"ok": True})
                    threading.Timer(0.3, lambda: os._exit(0)).start()
                    return
                if parts == ["api", "convert"]:
                    fp = mgr.media_path(str(body.get("id", "")))
                    if not fp:
                        raise ValueError("File not found. It may have been moved or deleted.")
                    out = files.convert_image(fp, str(body.get("format", "png")), lambda n: unique_path(os.path.dirname(fp), n))
                    job = mgr.add_done_file(out)
                    return self._send(200, {"ok": True, "id": job.id, "filename": out})
                if parts == ["api", "scan"]:
                    url = str(body.get("url", "")).strip()
                    return self._send(200, {**scan.scan(url, mgr.cookie_for(url) or None), "signed_in": bool(mgr.cookie_for(url))})
                if parts == ["api", "session"]:
                    # From the extension: the page the user is on + their sign-in cookies for that site.
                    url = str(body.get("url", ""))
                    if not url.startswith(("http://", "https://")):
                        raise ValueError("Bad link")
                    if body.get("cookies"):
                        mgr.save_cookies(url, list(body["cookies"]))
                    with mgr.lock:
                        mgr.pending_url = url
                    return self._send(200, {"ok": True})
                if parts == ["api", "browse"]:
                    # open the RaXa Browser (a simple window with a Grab link button)
                    browser.open_site(mgr, str(body.get("url", "")), f"http://127.0.0.1:{PORT}/start")
                    return self._send(200, {"ok": True})
                if parts == ["api", "playlists"]:
                    return self._send(200, {"playlists": playlists_save(body.get("playlists") if isinstance(body, dict) else None)})
                if parts == ["api", "pick-folder"]:
                    return self._send(200, {"path": pick_folder()})
                if parts[:2] == ["api", "lib"] and len(parts) == 3:
                    fp = self._lib_path(str(body.get("p", "")))
                    if not fp:
                        raise ValueError("File not found. It may have been moved or deleted.")
                    act = parts[2]
                    if act == "open":
                        open_path(fp)
                    elif act == "folder":
                        open_path(fp, select=True)
                    elif act == "delete":
                        os.remove(fp)
                    elif act == "convert":
                        out = files.convert_image(fp, str(body.get("format", "png")), lambda n: unique_path(os.path.dirname(fp), n))
                        return self._send(200, {"ok": True, "p": os.path.relpath(out, os.path.realpath(mgr.settings["download_dir"]))})
                    else:
                        return self._send(404, {"error": "not found"})
                    return self._send(200, {"ok": True})
                if parts == ["api", "open-file"]:
                    mgr.open_file(str(body.get("id", "")))
                    return self._send(200, {"ok": True})
                if parts == ["api", "open-folder"]:
                    mgr.open_folder(body.get("id"))
                    return self._send(200, {"ok": True})
                if len(parts) == 4 and parts[:2] == ["api", "downloads"]:
                    jid, action = parts[2], parts[3]
                    fn = {"pause": mgr.pause, "resume": mgr.resume, "cancel": mgr.cancel, "remove": mgr.remove}.get(action)
                    if fn:
                        fn(jid)
                        return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})
            except ValueError as e:
                self._send(400, {"error": str(e)})
            except Exception as e:
                self._send(500, {"error": str(e)})

    return H


def library(mgr: Manager) -> dict:
    """Everything in the Library folder, grouped for the left-hand file list."""
    root = os.path.realpath(mgr.settings["download_dir"])
    groups: dict[str, list] = {"Videos": [], "Audio": [], "Images": [], "Documents": []}
    if os.path.isdir(root):
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if dirpath.count(os.sep) - root.count(os.sep) > 3:
                continue
            for n in filenames:
                if n.startswith(".") or n.endswith((".part", ".ytdl", ".tmp")) or ".converting." in n:
                    continue
                fp = os.path.join(dirpath, n)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                view = files.view_type(n)
                g = {"video": "Videos", "audio": "Audio", "image": "Images", "convert": "Images"}.get(view, "Documents")
                groups[g].append({"p": os.path.relpath(fp, root), "name": n, "size": st.st_size, "mtime": st.st_mtime, "view": view})
    for g in groups.values():
        g.sort(key=lambda f: f["mtime"], reverse=True)
    return {"root": root, "groups": groups}


def safe_rel(rel: str) -> bool:
    """A plain relative path: no drive, no leading slash, no '..'."""
    if not rel or "\x00" in rel or os.path.isabs(rel) or os.path.splitdrive(rel)[0] or rel[0] in "/\\":
        return False
    return ".." not in re.split(r"[\\/]+", rel)


# ---------- playlists (saved in the app's data folder as playlists.json) ----------
_pl_lock = threading.Lock()


def _pl_file() -> Path:
    return data_dir() / "playlists.json"


def playlists_load() -> list:
    try:
        data = json.loads(_pl_file().read_text("utf-8"))
    except Exception:
        return []
    return _pl_clean(data.get("playlists") if isinstance(data, dict) else data)


def _pl_clean(lists) -> list:
    if not isinstance(lists, list):
        raise ValueError("Bad playlists")
    out = []
    for pl in lists[:500]:
        if not isinstance(pl, dict):
            continue
        name = str(pl.get("name", "")).strip()[:80] or "Playlist"
        pid = re.sub(r"[^A-Za-z0-9_-]", "", str(pl.get("id", "")))[:40] or os.urandom(6).hex()
        items = [str(p)[:1000] for p in (pl.get("items") or [])[:5000] if isinstance(p, str) and safe_rel(p)]
        out.append({"id": pid, "name": name, "items": items})
    return out


def playlists_save(lists) -> list:
    clean = _pl_clean(lists)
    with _pl_lock:
        f = _pl_file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"playlists": clean}, indent=1), "utf-8")
        os.replace(tmp, f)
    return clean


# ---------- song covers ----------
def _ffmpeg() -> str | None:
    import shutil
    here = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for cand in (here / "ffmpeg", here / "ffmpeg" / "bin", here / "DevTool" / "ffmpeg"):
        if (cand / exe).exists():
            return str(cand / exe)
    return shutil.which("ffmpeg")


def cover_image(fp: str) -> str | None:
    if files.view_type(fp) != "audio":
        return None
    stem = os.path.splitext(fp)[0]
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        if os.path.isfile(stem + ext):
            return stem + ext
    import hashlib
    import subprocess
    st = os.stat(fp)
    key = hashlib.sha1(f"{fp}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:20]
    d = data_dir() / "covers"
    out, none = d / (key + ".jpg"), d / (key + ".none")
    if out.exists():
        return str(out)
    if none.exists():
        return None
    d.mkdir(parents=True, exist_ok=True)
    ff = _ffmpeg()
    if ff:
        try:
            subprocess.run([ff, "-v", "error", "-y", "-i", fp, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale='min(800,iw)':-2", str(out)],
                           timeout=15, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass
    if out.exists() and out.stat().st_size > 0:
        return str(out)
    out.unlink(missing_ok=True)
    none.write_text("")
    return None


# ---------- Library thumbnails (small JPGs, cached in the app's data folder by path + size + time) ----------
_thumb_slots = threading.Semaphore(2)   # at most two made at once, so a long list never stalls the app


def thumb_image(fp: str) -> str | None:
    """Video: one frame at about 10% of its length. Song: its cover art. Photo: the photo, scaled down."""
    import hashlib
    import subprocess
    view = files.view_type(fp)
    if view not in ("video", "audio", "image", "convert"):
        return None
    st = os.stat(fp)
    key = hashlib.sha1(f"{fp}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:20]
    d = data_dir() / "thumbs"
    out, none = d / (key + ".jpg"), d / (key + ".none")
    if out.exists():
        return str(out)
    if none.exists():
        return None
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (key + f".{threading.get_ident()}.tmp.jpg")
    with _thumb_slots:
        if out.exists():
            return str(out)
        try:
            if view == "video":
                ff = _ffmpeg()
                if ff:
                    nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    at = 3.0
                    probe = os.path.join(os.path.dirname(ff), "ffprobe.exe" if sys.platform == "win32" else "ffprobe")
                    if os.path.isfile(probe):
                        r = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", fp],
                                           capture_output=True, text=True, timeout=10, creationflags=nw)
                        try:
                            at = max(0.0, float(r.stdout.strip()) * 0.1)
                        except ValueError:
                            pass
                    for ss in (at, 0.0):
                        subprocess.run([ff, "-v", "error", "-y", "-ss", f"{ss:.2f}", "-i", fp, "-frames:v", "1",
                                        "-vf", "scale=320:-2", "-q:v", "5", str(tmp)],
                                       timeout=20, capture_output=True, creationflags=nw)
                        if tmp.exists() and tmp.stat().st_size > 0:
                            break
            else:
                src = cover_image(fp) if view == "audio" else fp
                if src:
                    im = files._to_rgb(files._open_image(src))
                    if im.mode != "RGB":
                        from PIL import Image
                        bg = Image.new("RGB", im.size, (255, 255, 255))
                        bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
                        im = bg
                    im.thumbnail((320, 320))
                    im.save(tmp, "JPEG", quality=80)
        except Exception:
            pass
        if tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, out)
            return str(out)
        tmp.unlink(missing_ok=True)
        none.write_text("")
        return None


def open_path(fp: str, select: bool = False):
    import subprocess
    if sys.platform == "win32":
        if select:
            subprocess.Popen(["explorer", "/select,", fp])
        else:
            os.startfile(fp)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", os.path.dirname(fp) if select else fp])


_pick_lock = threading.Lock()


def pick_folder() -> str:
    """Show Windows' folder picker on top of everything. Returns '' if cancelled."""
    with _pick_lock:
        try:
            import tkinter
            from tkinter import filedialog
        except ImportError:
            raise ValueError("Folder picker isn't available. Type the folder in Settings instead.")
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            return filedialog.askdirectory(parent=root, title="Save downloads to…", mustexist=False) or ""
        finally:
            root.destroy()


def serve(mgr: Manager, port: int = PORT) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(mgr))
    httpd.daemon_threads = True
    return httpd
