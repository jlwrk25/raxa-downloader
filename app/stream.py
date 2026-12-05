"""Send to RaXa Stream: upload finished downloads to a "RaXa Stream" folder in the user's own Google Drive.

Google sign-in uses the desktop loopback flow with PKCE and only the drive.file scope
(the app can see only the files it creates). The refresh token is kept in the app's
local data folder (stream.json) and is never printed or logged.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import mimetypes
import os
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "RaXa Stream"
FOLDER_MIME = "application/vnd.google-apps.folder"
CHUNK = 8 * 1024 * 1024  # multiple of 256 KB, as Drive asks

# Endpoints (module level so tests can point them at a mock server)
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com"

EXTRA_TYPES = {".mkv": "video/x-matroska", ".webm": "video/webm", ".m4a": "audio/mp4", ".opus": "audio/ogg",
               ".flac": "audio/flac", ".heic": "image/heic", ".webp": "image/webp", ".avif": "image/avif"}


def mime_of(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return EXTRA_TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


class StreamError(Exception):
    pass


def _request(method: str, url: str, body: bytes | None = None, headers: dict | None = None, timeout: int = 60):
    """One HTTP(S) request. Returns (status, headers, body bytes). No redirects followed."""
    u = urlparse(url)
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(u.hostname, u.port, timeout=timeout)
    try:
        path = u.path + ("?" + u.query if u.query else "")
        conn.request(method, path or "/", body=body, headers=headers or {})
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    except OSError as e:
        raise StreamError("No internet connection.") from e
    finally:
        conn.close()


class Stream:
    def __init__(self, data_dir: Path, client_id: str, client_secret: str = ""):
        self.file = data_dir / "stream.json"
        self.client_id = client_id or ""
        self.client_secret = client_secret or ""
        self.lock = threading.RLock()
        self.state = {"enabled": False, "refresh_token": "", "email": "", "folder_id": ""}
        self._access = ("", 0.0)
        self.signing_in = False
        self.error = ""
        self.queue: list = []          # jobs waiting to upload
        self.wake = threading.Event()
        try:
            self.state.update(json.loads(self.file.read_text("utf-8")))
        except (OSError, ValueError):
            pass
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------- state ----------
    def _save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), "utf-8")
        os.replace(tmp, self.file)

    @property
    def connected(self) -> bool:
        return bool(self.state.get("refresh_token"))

    @property
    def on(self) -> bool:
        return bool(self.state.get("enabled")) and self.connected

    def info(self) -> dict:
        return {"available": bool(self.client_id), "enabled": self.on, "connected": self.connected,
                "email": self.state.get("email", ""), "signing_in": self.signing_in, "error": self.error}

    def set_enabled(self, on: bool) -> dict:
        with self.lock:
            if not on:
                self.state["enabled"] = False
                self._save()
                return self.info()
            if not self.client_id:
                raise ValueError("Send to RaXa Stream is not set up in this build.")
            if self.connected:
                self.state["enabled"] = True
                self._save()
                return self.info()
            if not self.signing_in:
                self.signing_in, self.error = True, ""
                threading.Thread(target=self._sign_in, daemon=True).start()
            return self.info()

    def sign_out(self) -> dict:
        with self.lock:
            tok = self.state.get("refresh_token", "")
            self.state = {"enabled": False, "refresh_token": "", "email": "", "folder_id": ""}
            self._access = ("", 0.0)
            self._save()
        if tok:
            try:
                _request("POST", REVOKE_URL, urlencode({"token": tok}).encode(),
                         {"Content-Type": "application/x-www-form-urlencoded"}, timeout=10)
            except StreamError:
                pass
        return self.info()

    # ---------- Google sign-in (loopback + PKCE) ----------
    def _sign_in(self, open_browser=webbrowser.open, wait: int = 300):
        try:
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            st = secrets.token_urlsafe(16)
            got: dict = {}

            class H(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_GET(self):
                    q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    if "code" not in q and "error" not in q:
                        self.send_response(404); self.end_headers(); return
                    got.update(q)
                    ok = "code" in q and q.get("state") == st
                    msg = ("You're signed in. You can close this tab and go back to RaXa Downloader."
                           if ok else "Sign-in was cancelled. You can close this tab.")
                    page = ("<!doctype html><meta charset=utf-8><title>RaXa Downloader</title>"
                            "<body style=\"font-family:system-ui;background:#f6f7fa;color:#0b1a3a;display:grid;"
                            "place-items:center;height:100vh;margin:0\"><div style=\"background:#fff;padding:28px 32px;"
                            "border-radius:14px;border:1px solid #e3e7f0;max-width:420px;text-align:center\">"
                            f"<h2 style=\"margin:0 0 8px;color:#1e40af\">RaXa Stream</h2><p>{msg}</p></div>").encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.end_headers()
                    self.wfile.write(page)

            srv = HTTPServer(("127.0.0.1", 0), H)
            srv.timeout = 1
            redirect = f"http://127.0.0.1:{srv.server_port}"
            open_browser(AUTH_URL + "?" + urlencode({
                "client_id": self.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
                "code_challenge": challenge, "code_challenge_method": "S256", "state": st,
                "access_type": "offline", "prompt": "consent"}))
            end = time.time() + wait
            try:
                while not got and time.time() < end:
                    srv.handle_request()
            finally:
                srv.server_close()
            if not got:
                raise StreamError("Sign-in timed out. Turn the switch on to try again.")
            if "code" not in got or got.get("state") != st:
                raise StreamError("Sign-in was cancelled.")
            form = {"code": got["code"], "client_id": self.client_id, "redirect_uri": redirect,
                    "grant_type": "authorization_code", "code_verifier": verifier}
            if self.client_secret:
                form["client_secret"] = self.client_secret
            tok = self._token(form)
            if not tok.get("refresh_token"):
                raise StreamError("Google did not allow offline access. Please try again.")
            with self.lock:
                self.state.update(refresh_token=tok["refresh_token"], enabled=True, folder_id="")
                self._access = (tok.get("access_token", ""), time.time() + int(tok.get("expires_in", 3600)) - 60)
                self._save()
            try:
                about = self._json("GET", "/drive/v3/about?fields=user(emailAddress)")
                with self.lock:
                    self.state["email"] = (about.get("user") or {}).get("emailAddress", "")
                    self._save()
            except StreamError:
                pass
            self.error = ""
        except StreamError as e:
            self.error = str(e)
        except Exception:
            self.error = "Sign-in failed. Please try again."
        finally:
            self.signing_in = False

    def _token(self, form: dict) -> dict:
        code, _, body = _request("POST", TOKEN_URL, urlencode(form).encode(),
                                 {"Content-Type": "application/x-www-form-urlencoded"})
        try:
            d = json.loads(body or b"{}")
        except ValueError:
            d = {}
        if code != 200:
            if d.get("error") == "invalid_grant":
                raise StreamError("Your Google sign-in expired. Sign in again.")
            raise StreamError("Google sign-in failed (" + str(d.get("error") or code) + ").")
        return d

    def _access_token(self) -> str:
        with self.lock:
            tok, exp = self._access
            if tok and time.time() < exp:
                return tok
            rt = self.state.get("refresh_token")
        if not rt:
            raise StreamError("Not signed in to Google.")
        form = {"client_id": self.client_id, "refresh_token": rt, "grant_type": "refresh_token"}
        if self.client_secret:
            form["client_secret"] = self.client_secret
        try:
            d = self._token(form)
        except StreamError as e:
            if "expired" in str(e):
                with self.lock:
                    self.state.update(refresh_token="", enabled=False)
                    self._save()
            raise
        with self.lock:
            self._access = (d["access_token"], time.time() + int(d.get("expires_in", 3600)) - 60)
        return d["access_token"]

    # ---------- Drive ----------
    def _call(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
        h = {"Authorization": "Bearer " + self._access_token(), **(headers or {})}
        url = path if path.startswith("http") else API + path
        return _request(method, url, body, h, timeout=120)

    def _json(self, method: str, path: str, data: dict | None = None) -> dict:
        body = json.dumps(data).encode() if data is not None else None
        code, _, raw = self._call(method, path, body, {"Content-Type": "application/json; charset=UTF-8"} if body else None)
        if code >= 300:
            raise StreamError(f"Google Drive error {code}.")
        return json.loads(raw or b"{}")

    def folder_id(self) -> str:
        with self.lock:
            fid = self.state.get("folder_id")
        if fid:
            return fid
        q = f"name='{FOLDER}' and mimeType='{FOLDER_MIME}' and trashed=false"
        found = self._json("GET", "/drive/v3/files?" + urlencode({"q": q, "fields": "files(id)", "spaces": "drive", "pageSize": 1}))
        files = found.get("files") or []
        fid = files[0]["id"] if files else self._json("POST", "/drive/v3/files?fields=id",
                                                        {"name": FOLDER, "mimeType": FOLDER_MIME, "parents": ["root"]})["id"]
        with self.lock:
            self.state["folder_id"] = fid
            self._save()
        return fid

    def upload(self, path: str, progress=None) -> str:
        """Resumable upload of one file into the RaXa Stream folder. Returns the Drive file id."""
        size = os.path.getsize(path)
        mime = mime_of(path)
        meta = {"name": os.path.basename(path), "mimeType": mime, "parents": [self.folder_id()]}
        code, h, _ = self._call("POST", "/upload/drive/v3/files?uploadType=resumable&fields=id",
                                json.dumps(meta).encode(),
                                {"Content-Type": "application/json; charset=UTF-8",
                                 "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
        if code == 404 or code == 403:
            with self.lock:   # folder was deleted: find or make it again next time
                self.state["folder_id"] = ""
        if code != 200 or not h.get("location"):
            raise StreamError(f"Google Drive refused the upload ({code}).")
        session = h["location"]
        sent = 0
        with open(path, "rb") as f:
            while True:
                f.seek(sent)
                chunk = f.read(CHUNK)
                end = sent + len(chunk) - 1
                rng = f"bytes {sent}-{end}/{size}" if size else "bytes */0"
                for attempt in range(4):
                    try:
                        code, h, raw = self._call("PUT", session, chunk, {"Content-Range": rng, "Content-Length": str(len(chunk))})
                    except StreamError:
                        code, h, raw = 0, {}, b""
                    if code and code < 500:
                        break
                    time.sleep(2 ** attempt)
                if code in (200, 201):
                    if progress:
                        progress(100.0)
                    return (json.loads(raw or b"{}")).get("id", "")
                if code != 308:
                    raise StreamError(f"Upload stopped ({code or 'no connection'}).")
                r = h.get("range", "")
                sent = int(r.rsplit("-", 1)[1]) + 1 if r else 0
                if progress and size:
                    progress(sent * 100.0 / size)

    # ---------- queue ----------
    def enqueue(self, job):
        if not self.on or not job.filename or not os.path.isfile(job.filename):
            return
        job.stream, job.stream_error = "waiting", ""
        with self.lock:
            if job not in self.queue:
                self.queue.append(job)
        self.wake.set()

    def _worker(self):
        while True:
            self.wake.wait(5)
            self.wake.clear()
            while True:
                with self.lock:
                    job = self.queue.pop(0) if self.queue else None
                if not job:
                    break
                try:
                    if not os.path.isfile(job.filename):
                        raise StreamError("The file was moved or deleted.")
                    job.stream = "sending"
                    self.upload(job.filename, lambda p: setattr(job, "stream_progress", p))
                    job.stream = "sent"
                except StreamError as e:
                    job.stream, job.stream_error = "failed", str(e)
                except Exception:
                    job.stream, job.stream_error = "failed", "Upload failed."
