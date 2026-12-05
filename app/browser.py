"""RaXa Browser - a very simple browser window that finds media.

It opens a website in its own window with a small RaXa bar on top:
back, forward, reload, the address, how much media the page has, and a
"Grab link" button. Grab link sends the page to Get files in the main app.
"""
from __future__ import annotations

import webbrowser

_mgr = None

# The RaXa bar, added to every page the browser opens. It lives in a shadow root so the
# site's own styles can't change it, and it only talks to the app through Grab link.
BAR_JS = r"""
(function () {
  if (document.getElementById('raxa-bar-host')) return;
  var host = document.createElement('div');
  host.id = 'raxa-bar-host';
  host.style.cssText = 'position:fixed;top:0;left:0;right:0;height:56px;z-index:2147483647;';
  var root = host.attachShadow({mode: 'open'});
  root.innerHTML = `
  <style>
    *{box-sizing:border-box;font-family:Inter,"Segoe UI",system-ui,sans-serif}
    .bar{height:56px;display:flex;align-items:center;gap:6px;padding:0 12px;background:#fff;border-bottom:1px solid #e3e7f0;box-shadow:0 4px 14px rgba(11,26,58,.06)}
    button{border:0;background:none;cursor:pointer;color:#0b1a3a}
    .nb{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;color:#6a7489}
    .nb:hover{background:#eef2fb;color:#0b1a3a}
    .nb svg{width:18px;height:18px}
    form{flex:1;display:flex;min-width:0}
    input{flex:1;min-width:0;height:38px;border:1px solid #d9dfeb;border-radius:999px;padding:0 16px;font-size:14px;color:#0b1a3a;outline:none;background:#f8f9fc}
    input:focus{border-color:#1e40af;background:#fff}
    .found{font-size:13px;color:#1e40af;background:#e8eefc;border-radius:999px;padding:6px 12px;white-space:nowrap}
    .found.none{color:#6a7489;background:#f1f3f8}
    .grab{height:38px;padding:0 18px;border-radius:999px;background:#1e40af;color:#fff;font-weight:600;font-size:14px;white-space:nowrap}
    .grab:hover{background:#1e3a8a}
    .toast{position:fixed;top:64px;right:14px;background:#0b1a3a;color:#fff;padding:9px 14px;border-radius:10px;font-size:13px;opacity:0;transition:opacity .2s;pointer-events:none}
    .toast.on{opacity:1}
  </style>
  <div class="bar">
    <button class="nb" id="b" title="Back"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg></button>
    <button class="nb" id="f" title="Forward"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18l6-6-6-6"/></svg></button>
    <button class="nb" id="r" title="Reload"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 4v5h-5"/></svg></button>
    <form id="go"><input id="u" spellcheck="false" placeholder="Type a website and press Enter"></form>
    <span class="found none" id="n">No media yet</span>
    <button class="grab" id="g">Grab link</button>
  </div>
  <div class="toast" id="t"></div>`;
  (document.body || document.documentElement).appendChild(host);
  document.documentElement.style.setProperty('margin-top', '56px', 'important');
  var $ = function (id) { return root.getElementById(id); };
  var local = /^https?:\/\/(127\.0\.0\.1|localhost)[:\/]/.test(location.href);
  $('u').value = local ? '' : location.href;
  if (local) setTimeout(function () { $('u').focus(); }, 50);
  $('b').onclick = function () { history.back(); };
  $('f').onclick = function () { history.forward(); };
  $('r').onclick = function () { location.reload(); };
  $('go').onsubmit = function (e) {
    e.preventDefault();
    var v = $('u').value.trim(); if (!v) return;
    if (!/^https?:\/\//i.test(v)) v = 'https://' + v;
    location.href = v;
  };
  function toast(msg) { var t = $('t'); t.textContent = msg; t.classList.add('on'); setTimeout(function () { t.classList.remove('on'); }, 2200); }
  function count() {
    var n = document.querySelectorAll('video, audio').length;
    try { performance.getEntriesByType('resource').forEach(function (r) { if (/\.(mp4|m4v|webm|mov|m3u8|mpd|mp3|m4a|aac|wav|flac|ogg|opus)(\?|$)/i.test(r.name)) n++; }); } catch (e) {}
    n += document.querySelectorAll('iframe[src*="youtube"], iframe[src*="vimeo"], iframe[src*="wistia"], iframe[src*="loom"]').length;
    var el = $('n');
    if (local) { el.textContent = 'Open a website'; el.className = 'found none'; return; }
    el.textContent = n ? (n + ' media found') : 'No media yet';
    el.className = n ? 'found' : 'found none';
  }
  count(); setInterval(count, 2000);
  $('g').onclick = function () {
    if (local) { toast('Open a website first'); $('u').focus(); return; }
    var send = function () { window.pywebview.api.grab(location.href).then(function () { toast('Sent to Get files'); }); };
    if (window.pywebview && window.pywebview.api && window.pywebview.api.grab) send();
    else window.addEventListener('pywebviewready', send, {once: true});
  };
})();
"""


class _Api:
    """What the RaXa bar may ask the app: only "grab this page's link"."""

    def grab(self, url):
        url = str(url or "")
        if not url.startswith(("http://", "https://")):
            return False
        with _mgr.lock:
            _mgr.pending_url = url  # the main window picks this up and opens Get files
        return True


def open_site(mgr, url: str, start_url: str):
    """Open the RaXa Browser at url (or the start page when url is empty)."""
    global _mgr
    _mgr = mgr
    url = (url or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        import webview

        if not webview.windows:  # no app window (headless or browser mode)
            raise RuntimeError("no window")
        win = webview.create_window("RaXa Browser", url or start_url, js_api=_Api(), width=1180, height=800, min_size=(700, 480))

        def inject(*_):
            try:
                win.evaluate_js(BAR_JS)
            except Exception as e:  # page closed while loading
                print("RaXa bar:", e)

        win.events.loaded += inject
        return True
    except Exception:
        webbrowser.open(url or start_url)  # fallback: the normal web browser (+ the Chrome extension)
        return False
