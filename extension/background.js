// RaXa Downloader - background service worker.
// Watches network traffic for media (video/audio files, HLS .m3u8, DASH .mpd),
// keeps a per-tab list, and sends chosen items to the desktop app.

const APP = "http://127.0.0.1:47321";

const MEDIA_EXT = /\.(mp4|m4v|webm|mkv|mov|flv|avi|wmv|3gp|mp3|m4a|aac|ogg|oga|opus|wav|flac|m3u8|mpd)(?:$|[?#])/i;
const SEGMENT_EXT = /\.(ts|m4s|cmfv|cmfa|aac\.part)(?:$|[?#])|\/(seg|segment|chunk|frag)[-_]?\d+/i;
const CAPTURE_EXT = /\.(mp4|m4v|webm|mkv|mov|avi|mp3|m4a|flac|wav|zip|rar|7z|iso|exe|msi|dmg|pdf|apk|psd|psb|tiff?|heic|ai|docx?|xlsx?|pptx?)(?:$|[?#])/i;
// Sites whose raw stream pieces are useless on their own; offer "download this page" instead.
const PAGE_ONLY_HOSTS = /(^|\.)(googlevideo\.com|youtube\.com|ytimg\.com)$/i;

function kindOf(url, ctype = "") {
  const u = url.toLowerCase(), c = ctype.toLowerCase();
  if (/\.m3u8(?:$|[?#])/.test(u) || c.includes("mpegurl")) return "hls";
  if (/\.mpd(?:$|[?#])/.test(u) || c.includes("dash+xml")) return "dash";
  if (c.startsWith("audio/") || /\.(mp3|m4a|aac|ogg|oga|opus|wav|flac)(?:$|[?#])/.test(u)) return "audio";
  return "video";
}

function cleanName(url) {
  try {
    const p = new URL(url).pathname.split("/").filter(Boolean).pop() || url;
    return decodeURIComponent(p).slice(0, 120);
  } catch { return url.slice(0, 120); }
}

// ---------- per-tab storage (session storage survives service-worker sleep) ----------
const key = tabId => "tab_" + tabId;
let writeChain = Promise.resolve();

function addItems(tabId, items) {
  if (tabId < 0 || !items.length) return;
  writeChain = writeChain.then(async () => {
    const k = key(tabId);
    const data = (await chrome.storage.session.get(k))[k] || { items: [] };
    let changed = false;
    for (const it of items) {
      const existing = data.items.find(x => x.url === it.url);
      if (existing) {
        if (it.size && !existing.size) { existing.size = it.size; changed = true; }
        continue;
      }
      data.items.push({ ...it, time: Date.now() });
      changed = true;
    }
    if (!changed) return;
    data.items = data.items.slice(-100);
    await chrome.storage.session.set({ [k]: data });
    updateBadge(tabId, data.items.length);
  }).catch(() => {});
}

function updateBadge(tabId, n) {
  chrome.action.setBadgeBackgroundColor({ tabId, color: "#2563eb" }).catch(() => {});
  chrome.action.setBadgeText({ tabId, text: n ? String(n) : "" }).catch(() => {});
}

async function clearTab(tabId) {
  await chrome.storage.session.remove(key(tabId));
  updateBadge(tabId, 0);
}

chrome.tabs.onUpdated.addListener((tabId, info) => { if (info.url) clearTab(tabId); });
chrome.tabs.onRemoved.addListener(tabId => chrome.storage.session.remove(key(tabId)));

// ---------- network sniffing ----------
chrome.webRequest.onHeadersReceived.addListener(details => {
  const { url, tabId } = details;
  if (tabId < 0 || details.statusCode >= 400) return;
  if (!/^https?:/i.test(url) || SEGMENT_EXT.test(url)) return;
  let host = "";
  try { host = new URL(url).hostname; } catch { return; }
  if (PAGE_ONLY_HOSTS.test(host)) return;

  const h = Object.fromEntries((details.responseHeaders || []).map(x => [x.name.toLowerCase(), x.value || ""]));
  const ctype = (h["content-type"] || "").split(";")[0].trim();
  if (ctype === "video/mp2t" || ctype === "video/iso.segment") return;
  const isMediaType = /^(video|audio)\//.test(ctype) || /mpegurl|dash\+xml/i.test(ctype);
  if (!isMediaType && !MEDIA_EXT.test(url)) return;
  if (/^(text\/html|image\/|application\/json)/.test(ctype)) return;

  let size = 0;
  const range = h["content-range"];
  if (range && range.includes("/")) size = parseInt(range.split("/")[1]) || 0;
  else size = parseInt(h["content-length"]) || 0;

  const kind = kindOf(url, ctype);
  // tiny direct files are usually ads/beacons/thumbnails
  if ((kind === "video" || kind === "audio") && size && size < 150 * 1024) return;

  addItems(tabId, [{ url, kind, size, name: cleanName(url), source: "network" }]);
}, { urls: ["http://*/*", "https://*/*"], types: ["media", "xmlhttprequest", "other", "object", "sub_frame"] }, ["responseHeaders"]);

// ---------- talking to the desktop app ----------
async function appUp() {
  try {
    const r = await fetch(APP + "/api/ping", { signal: AbortSignal.timeout(1500) });
    return r.ok;
  } catch { return false; }
}

async function sendToApp(items) {
  const r = await fetch(APP + "/api/downloads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "App refused the download");
  return r.json();
}

function itemForApp(it, tab, quality) {
  return {
    url: it.url,
    title: it.title || it.name || "",
    kind: it.kind || "",
    page_url: tab?.url || "",
    referer: tab?.url || "",
    user_agent: navigator.userAgent,
    quality: quality || "",
  };
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    if (msg.type === "found") {
      addItems(sender.tab?.id ?? -1, msg.items);
      return reply({ ok: true });
    }
    if (msg.type === "list") {
      const k = key(msg.tabId);
      return reply({ items: ((await chrome.storage.session.get(k))[k] || { items: [] }).items, appUp: await appUp() });
    }
    if (msg.type === "download") {
      const tab = await chrome.tabs.get(msg.tabId).catch(() => null);
      try {
        await sendToApp(msg.items.map(it => itemForApp(it, tab, msg.quality)));
        reply({ ok: true });
      } catch (e) {
        reply({ ok: false, error: (await appUp()) ? e.message : "The RaXa Downloader app isn't running. Start it and try again." });
      }
      return;
    }
    if (msg.type === "openInApp") {
      // Send the page to the app's "Get files", with this site's sign-in cookies so
      // members-only lessons work. Cookies go only to the app on this computer.
      const tab = await chrome.tabs.get(msg.tabId).catch(() => null);
      if (!tab || !/^https?:/i.test(tab.url || "")) return reply({ ok: false, error: "Open a web page first." });
      const host = new URL(tab.url).hostname.replace(/^www\./, "");
      const parts = host.split(".");
      const base = parts.length > 2 && parts[parts.length - 2].length <= 3 ? parts.slice(-3).join(".") : parts.slice(-2).join(".");
      let cookies = [];
      try { cookies = await chrome.cookies.getAll({ domain: base }); } catch {}
      try {
        const r = await fetch(APP + "/api/session", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: tab.url, cookies: cookies.map(c => ({ domain: c.domain, path: c.path, secure: c.secure, expirationDate: c.expirationDate, name: c.name, value: c.value })) }),
        });
        if (!r.ok) throw new Error();
        reply({ ok: true });
      } catch {
        reply({ ok: false, error: "The RaXa Downloader app isn't running. Start it and try again." });
      }
      return;
    }
    if (msg.type === "clear") { await clearTab(msg.tabId); return reply({ ok: true }); }
    reply({});
  })();
  return true;
});

// ---------- right-click menu ----------
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "md-link", title: "Download link with RaXa Downloader", contexts: ["link"] });
  chrome.contextMenus.create({ id: "md-media", title: "Download this media with RaXa Downloader", contexts: ["video", "audio"] });
  chrome.contextMenus.create({ id: "md-page", title: "Download video from this page", contexts: ["page"] });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  let url = info.menuItemId === "md-link" ? info.linkUrl : info.menuItemId === "md-media" ? info.srcUrl : tab?.url;
  // blob: sources can't be fetched outside the page; fall back to the page itself
  if (!url || url.startsWith("blob:")) url = tab?.url;
  if (!url) return;
  const kind = info.menuItemId === "md-page" || url === tab?.url ? "page" : kindOf(url, info.mediaType === "audio" ? "audio/" : "");
  try { await sendToApp([itemForApp({ url, kind, name: cleanName(url) }, tab)]); flash(tab?.id, "✓"); }
  catch { flash(tab?.id, "!"); }
});

function flash(tabId, text) {
  if (tabId == null) return;
  chrome.action.setBadgeText({ tabId, text }).catch(() => {});
  setTimeout(async () => {
    const k = key(tabId);
    const n = ((await chrome.storage.session.get(k))[k] || { items: [] }).items.length;
    updateBadge(tabId, n);
  }, 2000);
}

// ---------- optional: take over Chrome's own downloads (like IDM) ----------
const handBack = new Set(); // urls we gave back to Chrome; don't capture them again

chrome.downloads.onCreated.addListener(async item => {
  const { captureDownloads } = await chrome.storage.local.get("captureDownloads");
  if (!captureDownloads) return;
  const url = item.finalUrl || item.url;
  if (handBack.delete(url)) return;
  if (!/^https?:/i.test(url) || !CAPTURE_EXT.test(url + " " + (item.filename || ""))) return;
  if (!(await appUp())) return; // app closed: let Chrome handle it
  await chrome.downloads.cancel(item.id).catch(() => {});
  await chrome.downloads.erase({ id: item.id }).catch(() => {});
  try {
    await sendToApp([{ url, title: cleanName(url), kind: "file", referer: item.referrer || "", user_agent: navigator.userAgent }]);
  } catch {
    handBack.add(url); // app refused it: let Chrome download it after all
    chrome.downloads.download({ url });
  }
});
