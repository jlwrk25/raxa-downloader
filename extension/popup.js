const $ = s => document.querySelector(s);
let tab, items = [];

const fmtSize = b => !b ? "" : b < 1048576 ? (b / 1024).toFixed(0) + " KB" : b < 1073741824 ? (b / 1048576).toFixed(1) + " MB" : (b / 1073741824).toFixed(2) + " GB";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const host = u => { try { return new URL(u).hostname; } catch { return ""; } };

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2500); }

function setStatus(up) {
  $("#status").innerHTML = `<span class="dot ${up ? "on" : "off"}"></span>${up ? "App connected" : "App not running"}`;
  $("#warn").hidden = up;
}

function render() {
  // streams first (best for whole videos), then by size
  const rank = { hls: 0, dash: 1, video: 2, audio: 3 };
  items.sort((a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9) || (b.size || 0) - (a.size || 0));
  $("#count").textContent = items.length ? `${items.length} media item${items.length > 1 ? "s" : ""} found` : "Media found on this page";
  $("#list").innerHTML = items.length ? items.map((it, i) => `
    <li title="${esc(it.url)}">
      <span class="tag">${esc(it.kind)}</span>
      <div class="info"><div class="nm">${esc(it.name || it.url)}</div><div class="meta">${[fmtSize(it.size), host(it.url)].filter(Boolean).join(" · ")}</div></div>
      <button data-i="${i}">Download</button>
    </li>`).join("")
    : `<li class="empty">Nothing caught yet. Press play on the video, or use the button above.</li>`;
}

async function send(list) {
  const r = await chrome.runtime.sendMessage({ type: "download", tabId: tab.id, items: list, quality: $("#quality").value });
  toast(r.ok ? (list.length > 1 ? `Sent ${list.length} downloads to the app` : "Sent to the app") : r.error);
  if (!r.ok) setStatus(false);
}

(async () => {
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const { captureDownloads } = await chrome.storage.local.get("captureDownloads");
  $("#capture").checked = !!captureDownloads;
  const r = await chrome.runtime.sendMessage({ type: "list", tabId: tab.id });
  items = r.items || [];
  setStatus(r.appUp);
  render();
  if (!/^https?:/i.test(tab.url || "")) $("#pageBtn").disabled = true;
})();

$("#list").onclick = e => { const b = e.target.closest("button[data-i]"); if (b) send([items[+b.dataset.i]]); };
$("#pageBtn").onclick = () => send([{ url: tab.url, kind: "page", title: tab.title }]);
$("#allBtn").onclick = () => items.length ? send(items) : toast("Nothing to download yet");
$("#clearBtn").onclick = async () => { await chrome.runtime.sendMessage({ type: "clear", tabId: tab.id }); items = []; render(); };
$("#capture").onchange = e => chrome.storage.local.set({ captureDownloads: e.target.checked });
$("#appBtn").onclick = async () => {
  const r = await chrome.runtime.sendMessage({ type: "openInApp", tabId: tab.id });
  toast(r.ok ? "Opened in the app" : r.error);
  if (!r.ok) setStatus(false);
};
