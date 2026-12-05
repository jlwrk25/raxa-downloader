"""What the built-in viewer can show, plus image preview/convert (e.g. PSD -> PNG)."""
from __future__ import annotations

import hashlib
import os

VIDEO = {".mp4", ".m4v", ".webm", ".mkv", ".mov"}
AUDIO = {".mp3", ".m4a", ".aac", ".opus", ".ogg", ".oga", ".wav", ".flac"}
IMAGE = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif", ".ico"}
# Images a browser can't show; we make a PNG preview of them.
CONVERT = {".psd", ".psb", ".tif", ".tiff", ".heic", ".heif", ".tga", ".dds", ".pcx", ".ppm", ".eps", ".jp2"}
PDF = {".pdf"}
TEXT = {".txt", ".md", ".csv", ".json", ".xml", ".log", ".srt", ".vtt", ".ini", ".yaml", ".yml", ".html", ".css", ".js", ".py"}


def view_type(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    for name, group in (("video", VIDEO), ("audio", AUDIO), ("image", IMAGE), ("convert", CONVERT), ("pdf", PDF), ("text", TEXT)):
        if ext in group:
            return name
    return ""


def _open_image(path: str):
    from PIL import Image

    ext = os.path.splitext(path)[1].lower()
    if ext in (".heic", ".heif"):
        try:
            import pillow_heif  # type: ignore

            pillow_heif.register_heif_opener()
        except ImportError:
            raise ValueError("HEIC support isn't installed (run setup.bat again).")
    if ext in (".psd", ".psb"):
        try:
            from psd_tools import PSDImage  # type: ignore

            return PSDImage.open(path).composite()  # all visible layers merged
        except ImportError:
            pass  # fall back to Pillow's flattened preview
    im = Image.open(path)
    im.load()
    return im


def _to_rgb(im):
    if im.mode in ("RGBA", "LA", "P"):
        return im.convert("RGBA")
    if im.mode == "CMYK" or im.mode not in ("RGB", "L"):
        return im.convert("RGB")
    return im


def preview_png(path: str, cache_dir: str, max_side: int = 4096) -> str:
    """Return the path of a cached PNG preview of an image the browser can't show."""
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:20]
    out = os.path.join(cache_dir, key + ".png")
    if not os.path.exists(out):
        os.makedirs(cache_dir, exist_ok=True)
        try:
            im = _to_rgb(_open_image(path))
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"Couldn't read this image: {e}")
        im.thumbnail((max_side, max_side))
        im.save(out, "PNG")
    return out


FORMATS = {"png": "PNG", "jpg": "JPEG", "webp": "WEBP"}


def convert_image(path: str, fmt: str, out_path_for) -> str:
    """Convert an image to png/jpg/webp at full size. out_path_for(name) picks a free path."""
    fmt = fmt.lower()
    if fmt not in FORMATS:
        raise ValueError("Unsupported format")
    try:
        im = _to_rgb(_open_image(path))
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Couldn't read this image: {e}")
    if fmt == "jpg" and im.mode != "RGB":
        bg_mode = "RGB"
        from PIL import Image

        bg = Image.new(bg_mode, im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1] if im.mode == "RGBA" else None)
        im = bg
    out = out_path_for(os.path.splitext(os.path.basename(path))[0] + "." + fmt)
    im.save(out, FORMATS[fmt], **({"quality": 92} if fmt in ("jpg", "webp") else {}))
    return out


# ---------------- media conversion (ffmpeg) ----------------
import json as _json
import shutil as _shutil
import subprocess as _sp
import sys as _sys
from pathlib import Path as _Path

AUDIO_OUT = {"mp3", "m4a", "wav", "flac", "opus"}
VIDEO_OUT = {"mp4", "mkv", "webm"}
IMAGE_OUT = {"png", "jpg", "webp"}

# What each kind of source can be turned into (first = recommended).
OUTPUTS = {
    "video": [("mp4", "MP4 (plays everywhere)"), ("original", "Keep original"), ("mkv", "MKV"), ("webm", "WebM"),
              ("mp3", "MP3 (audio only)"), ("m4a", "M4A (audio only)")],
    "audio": [("mp3", "MP3"), ("original", "Keep original"), ("m4a", "M4A"), ("wav", "WAV"), ("flac", "FLAC")],
    "image": [("original", "Keep original"), ("png", "PNG"), ("jpg", "JPG"), ("webp", "WebP")],
    "file": [("original", "Keep original")],
}


def ffmpeg_dir() -> str | None:
    here = _Path(_sys.executable).parent if getattr(_sys, "frozen", False) else _Path(__file__).resolve().parent.parent
    exe = "ffmpeg.exe" if _sys.platform == "win32" else "ffmpeg"
    for cand in (here / "ffmpeg" / "bin", here / "ffmpeg"):
        if (cand / exe).exists():
            return str(cand)
    found = _shutil.which("ffmpeg")
    return os.path.dirname(found) if found else None


def _tool(name: str) -> str:
    d = ffmpeg_dir()
    if not d:
        raise ValueError("ffmpeg isn't installed, so files can't be converted. Run setup.bat again.")
    return os.path.join(d, name + (".exe" if _sys.platform == "win32" else ""))


_NOWINDOW = 0x08000000 if _sys.platform == "win32" else 0  # don't flash a console window


def probe_streams(path: str) -> dict:
    out = _sp.run([_tool("ffprobe"), "-v", "error", "-show_entries", "stream=codec_type,codec_name:format=duration",
                   "-of", "json", path], capture_output=True, text=True, creationflags=_NOWINDOW)
    data = _json.loads(out.stdout or "{}")
    v = next((s["codec_name"] for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s["codec_name"] for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    return {"video": v, "audio": a, "duration": float(data.get("format", {}).get("duration") or 0)}


def convert_media(src: str, output: str, out_path_for, on_progress=None, should_stop=None) -> str:
    """Convert a downloaded audio/video file. Copies streams when possible (fast),
    re-encodes when needed (e.g. VP9/AV1 -> H.264 so older players can play the MP4)."""
    output = output.lower()
    info = probe_streams(src)
    if output in AUDIO_OUT and not info["audio"]:
        raise ValueError("This file has no sound to save as " + output.upper())
    args = ["-i", src, "-map_metadata", "0"]
    if output in AUDIO_OUT:
        args += ["-vn"] + {
            "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
            "m4a": ["-c:a", "copy"] if info["audio"] == "aac" else ["-c:a", "aac", "-b:a", "192k"],
            "wav": ["-c:a", "pcm_s16le"],
            "flac": ["-c:a", "flac"],
            "opus": ["-c:a", "copy"] if info["audio"] == "opus" else ["-c:a", "libopus", "-b:a", "160k"],
        }[output]
    elif output == "mp4":
        v_ok = info["video"] in ("h264", None)
        a_ok = info["audio"] in ("aac", "mp3", None)
        args += ["-c:v", "copy"] if v_ok else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
        args += ["-c:a", "copy"] if a_ok else ["-c:a", "aac", "-b:a", "192k"]
        args += ["-movflags", "+faststart"]
    elif output == "webm":
        v_ok = info["video"] in ("vp9", "vp8", "av1", None)
        a_ok = info["audio"] in ("opus", "vorbis", None)
        args += ["-c:v", "copy"] if v_ok else ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-row-mt", "1"]
        args += ["-c:a", "copy"] if a_ok else ["-c:a", "libopus", "-b:a", "160k"]
    elif output == "mkv":
        args += ["-c", "copy"]
    else:
        raise ValueError("Unsupported output format")
    dst = out_path_for(os.path.splitext(os.path.basename(src))[0] + "." + output)
    tmp = dst + ".converting." + output
    cmd = [_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args, "-progress", "pipe:1", "-nostats", tmp]
    p = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.PIPE, text=True, creationflags=_NOWINDOW)
    try:
        for line in p.stdout:  # type: ignore[union-attr]
            if should_stop and should_stop():
                p.kill()
                raise InterruptedError()
            if line.startswith("out_time_us=") and info["duration"] and on_progress:
                try:
                    on_progress(min(99.9, int(line.split("=")[1]) / 1e6 / info["duration"] * 100))
                except ValueError:
                    pass
        p.wait()
        if p.returncode != 0:
            raise ValueError("Conversion failed: " + (p.stderr.read() or "").strip()[-300:])  # type: ignore[union-attr]
        os.replace(tmp, dst)
        return dst
    finally:
        if p.poll() is None:
            p.kill()
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
