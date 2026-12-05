"""RaXa Downloader - entry point.

Starts the local download service and opens the window. If the app is already
running, it just opens the window again.
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import server
from manager import Manager

URL = f"http://127.0.0.1:{server.PORT}/"


def already_running() -> bool:
    try:
        with urllib.request.urlopen(URL + "api/ping", timeout=1) as r:
            return b"MediaDownloader" in r.read()
    except Exception:
        return False


def main():
    if sys.stdout is None or sys.stderr is None:  # started with pythonw (no console)
        from manager import data_dir
        log = open(data_dir() / "app.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
    ap = argparse.ArgumentParser()
    ap.add_argument("--headless", action="store_true", help="run the service without opening a window")
    ap.add_argument("--browser", action="store_true", help="open the UI in your web browser instead of an app window")
    args = ap.parse_args()

    if already_running():
        if not args.headless:
            webbrowser.open(URL)
        return

    try:
        mgr = Manager()
        httpd = server.serve(mgr)
    except OSError as e:
        print(f"Port {server.PORT} is busy: {e}", file=sys.stderr)
        sys.exit(1)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"RaXa Downloader running at {URL}")

    if args.headless:
        while True:
            time.sleep(3600)

    if not args.browser:
        try:
            import webview  # pywebview: native app window (optional)

            webview.create_window("RaXa Downloader", URL, width=1100, height=720, min_size=(760, 480))
            webview.start()
            mgr.save()
            return  # window closed: quit (unfinished downloads resume next time)
        except Exception as e:  # pywebview missing or no WebView2: use the browser
            print("App window unavailable, using browser:", e)

    webbrowser.open(URL)
    print("Close this window to quit.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
