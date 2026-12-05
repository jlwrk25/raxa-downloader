// RaXa Downloader - finds <video>/<audio> elements on the page and reports their sources.
(() => {
  if (window.__mediaDownloaderInjected) return;
  window.__mediaDownloaderInjected = true;

  const seen = new Set();

  function scan() {
    const items = [];
    for (const el of document.querySelectorAll("video, audio")) {
      const urls = [el.currentSrc, el.src, ...[...el.querySelectorAll("source")].map(s => s.src)];
      for (const url of urls) {
        // blob: (MSE) sources can't be downloaded directly; the network sniffer or
        // "download this page" covers those.
        if (!url || !/^https?:/i.test(url) || seen.has(url)) continue;
        seen.add(url);
        let name = "";
        try { name = decodeURIComponent(new URL(url).pathname.split("/").pop() || ""); } catch {}
        items.push({
          url,
          kind: el.tagName === "AUDIO" ? "audio" : /\.m3u8/i.test(url) ? "hls" : /\.mpd/i.test(url) ? "dash" : "video",
          name: name || document.title,
          title: document.title,
          source: "page",
        });
      }
    }
    if (items.length) chrome.runtime.sendMessage({ type: "found", items }).catch(() => {});
  }

  let t;
  const later = () => { clearTimeout(t); t = setTimeout(scan, 800); };
  new MutationObserver(later).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["src"] });
  document.addEventListener("play", later, true);
  scan();
})();
