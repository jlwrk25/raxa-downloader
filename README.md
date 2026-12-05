# RaXa Downloader (was Media Downloader)

A free, open-source download manager for Windows (an IDM alternative) with a Chrome
extension that spots videos, audio and streams on any page. Downloads are done by
[yt-dlp](https://github.com/yt-dlp/yt-dlp), so it works on direct files, HLS (`.m3u8`)
and DASH (`.mpd`) streams, and YouTube plus 1000+ other sites.

## 1. Install the app (once)

1. Double-click **`setup.bat`**. It installs Python if needed, yt-dlp, the app
   window, and ffmpeg (used to join HD video + audio and to make mp3s), then puts a
   **RaXa Downloader** shortcut on your desktop.
2. Start the app from that shortcut (or `Start Media Downloader.bat`).

Your Library is `Downloads\MediaDownloader` (change it in ⚙ Settings).

## 2. Add the Chrome extension (once)

1. Open `chrome://extensions` in Chrome.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and choose the **`extension`** folder in here.
4. Pin the blue ⬇ icon to your toolbar.

## 3. Use it

The app has three tabs.

### ⬇ Get files
1. Paste a link (a lesson page, a video, a playlist, or any file) and press **Get files**.
2. The app lists every video, audio, picture and document it finds on that page,
   including videos embedded from YouTube, Vimeo, Wistia, Loom and similar players.
3. Tick the ones you want. For each one pick a **Format / quality** (e.g. 1080p) and
   **Save as**:
   - Videos: **MP4 (plays everywhere)**, keep original, MKV, WebM, or **MP3** for just the sound.
     MP4 is converted to H.264 when needed, so older players and TVs can play it.
   - Audio: MP3, M4A, WAV, FLAC or keep original.
   - Pictures: PNG, JPG, WebP or keep original (PSD/TIFF/HEIC default to PNG).
4. **Save to**: the Library (sorted automatically) or any folder you choose.
5. Press **Download**. Progress shows underneath, including the conversion step.

**Members-only pages** (courses you sign in to): open the lesson in Chrome, sign in,
click the extension's ⬇ icon and press **Open this page in the app**. The app opens
Get files for that page using your sign-in for that site. Your sign-in is stored
only on this computer (`%APPDATA%\MediaDownloader\cookies`). Delete that folder to forget it.

### 📚 Library
Your files on the left, sorted into **Videos, Audio, Images and Documents**, with a
search box. The viewer is on the right:
- **Video player** for videos, **audio player** for music (no blank video box),
  **image viewer** for pictures. PSD/TIFF/HEIC show as a PNG preview and
  **Convert to…** saves a PNG, JPG or WebP copy.
- PDFs and text files open too; anything else gets **Open externally**.
- Speed control, full screen (F or double-click), remembers where you stopped, and the
  next video/song plays automatically.

Keys: Space pause · ←/→ 5s · ↑/↓ volume · M mute · F full screen · N/P next/previous.

### ⏬ Downloads
Every download with Pause / Resume / Cancel. If you close the app mid-download, it
shows as Paused next time; press Resume.

### From Chrome
- Click the ⬇ icon on a page with a video: the number shows how much media it caught.
  Press **Download** next to one, or **Download video from this page**.
- **Right-click** a link, a video, or the page → *Download … with RaXa Downloader*.
- Optional, IDM-style: tick *Send Chrome's file downloads to the app*.

## Settings

Library folder (default `Downloads\MediaDownloader`), how many downloads run at once, parallel connections per stream (the speed boost for HLS/DASH),
and a speed limit.

## If a site stops working

Sites change often. Run **`Update yt-dlp.bat`**, restart the app, and try again.

## Plans

- **Free:** 5 downloads a day (any 24 hours), plus the Library, player and converter.
- **Unlimited:** ₱300 a month. 3 months ₱810 (10% off), 6 months ₱1,530 (15% off), 1 year ₱2,880 (20% off).
  Tap **Upgrade** in the app.

## Limits

- DRM-protected media (Netflix, Disney+, Spotify, most paid streaming) can't be
  downloaded and the app doesn't try. You'll see "This media is DRM-protected".
- Members-only pages need the extension's **Open this page in the app** button (see above).
- Only download what you have the right to. Respect each site's terms.

## How it fits together

```
Chrome extension ──(http://127.0.0.1:47321)──▶ app (Python) ──▶ yt-dlp + ffmpeg ──▶ your Downloads folder
```

- `app/main.py` starts a small local service on `127.0.0.1:47321` and opens the window.
- `app/manager.py` is the download queue (yt-dlp, pause/resume, progress, settings).
- `app/server.py` is the local API. It only listens on your own PC and refuses calls
  from ordinary websites, so a site can't add downloads behind your back.
- `app/static/index.html` is the app's screen, including the player/viewer.
- `app/scan.py` is Get files: finds every file and embedded video on a page.
- `app/files.py` is the viewer's file types and the converter (ffmpeg for audio/video, Pillow for images).
- `extension/` is the Chrome extension (Manifest V3): `background.js` watches network
  requests for media, `content.js` reads `<video>`/`<audio>` tags, `popup.*` is the menu.

Settings and the download list are saved in `%APPDATA%\MediaDownloader\`.

Run without a window (e.g. at Windows startup): `.venv\Scripts\pythonw.exe app\main.py --headless`.
