"""ffmpeg/ffprobe/yt-dlp helpers: info, thumbnails, still frames,
optimization, downloads.

Everything is asynchronous (Gio.Subprocess) so the UI never blocks.
"""

import hashlib
import json
import os
import shutil
from pathlib import Path

from gi.repository import Gio, GLib

from .config import CACHE_DIR, DATA_DIR, LIBRARY_DIR, THUMB_DIR

# Codecs that common GPUs decode in hardware (VA-API). The others
# (VP9, AV1 on older cards…) are decoded by the CPU.
HW_FRIENDLY_CODECS = {"h264", "hevc"}


def _key(path: str) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}:{st.st_size}:{int(st.st_mtime)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _run(argv, callback, stdout=False):
    """Runs argv; callback(ok: bool, output: str)."""
    flags = Gio.SubprocessFlags.STDERR_PIPE
    if stdout:
        flags |= Gio.SubprocessFlags.STDOUT_PIPE
    try:
        proc = Gio.Subprocess.new(argv, flags)
    except GLib.Error as e:
        callback(False, e.message)
        return None

    def done(p, res):
        try:
            _, out, err = p.communicate_utf8_finish(res)
        except GLib.Error as e:
            callback(False, e.message)
            return
        ok = p.get_successful()
        callback(ok, out if stdout and ok else (err or ""))

    proc.communicate_utf8_async(None, None, done)
    return proc


def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def have_ytdlp() -> bool:
    return bool(shutil.which("yt-dlp"))


def download(url: str, max_h: int, callback):
    """Downloads the video behind a link (YouTube…) with yt-dlp, without sound.

    Prefers H.264 (hardware-decoded by almost every card), at most as tall
    as the screen. callback(ok, path_or_message).
    """
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    fmt = (f"bv*[vcodec^=avc1][height<={max_h}]/bv*[height<={max_h}]"
           f"/b[height<={max_h}]/bv*/b")

    def done(ok, text):
        if not ok:
            lines = [line for line in (text or "").strip().splitlines() if line]
            callback(False, lines[-1] if lines else "yt-dlp failed")
            return
        lines = [line for line in text.strip().splitlines() if line]
        path = lines[-1] if lines else ""
        if path and Path(path).is_file():
            callback(True, path)
        else:
            callback(False, "downloaded file not found")

    _run(["yt-dlp", "--no-playlist", "--no-warnings", "-f", fmt,
          "-o", str(LIBRARY_DIR / "%(title).80B [%(id)s].%(ext)s"),
          "--print", "after_move:filepath", "--", url], done, stdout=True)


def needs_optimizing(info: dict, screen_w: int, screen_h: int, fps: int) -> bool:
    """True if the video would cost the GPU more than needed."""
    return (info["codec"] not in HW_FRIENDLY_CODECS
            or info["width"] > screen_w * 1.1 or info["height"] > screen_h * 1.1
            or info["fps"] > fps + 1)


def probe(path: str, callback):
    """callback(info | None) with info = {codec, width, height, fps}."""

    def done(ok, out):
        if not ok:
            callback(None)
            return
        try:
            stream = json.loads(out)["streams"][0]
            num, _, den = stream.get("avg_frame_rate", "0/1").partition("/")
            fps = float(num) / float(den or 1) if float(den or 1) else 0.0
            callback({
                "codec": stream.get("codec_name", "?"),
                "width": int(stream.get("width", 0)),
                "height": int(stream.get("height", 0)),
                "fps": round(fps, 2),
            })
        except (ValueError, KeyError, IndexError, ZeroDivisionError):
            callback(None)

    _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
          "-show_entries", "stream=codec_name,width,height,avg_frame_rate",
          "-of", "json", path], done, stdout=True)


def thumbnail(path: str, callback):
    """callback(thumbnail_path | None)."""
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        out = THUMB_DIR / f"{_key(path)}-v2.jpg"
    except OSError:
        callback(None)
        return
    if out.exists():
        callback(str(out))
        return
    _grab_frame(path, out, ["-vf", "thumbnail=60,scale=360:-2"], callback)


def still_frame(path: str, callback):
    """Full-size image for the static GNOME background. callback(path | None)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        out = DATA_DIR / f"still-{_key(path)}.jpg"
    except OSError:
        callback(None)
        return
    if out.exists():
        callback(str(out))
        return
    # Delete older still frames so they do not pile up on disk.
    for pattern in ("still-*.jpg", "fond-fixe-*.jpg"):
        for old in DATA_DIR.glob(pattern):
            old.unlink(missing_ok=True)
    _grab_frame(path, out, ["-vf", "thumbnail=60", "-q:v", "2"], callback)


def _grab_frame(path: str, out: Path, options: list, callback):
    """Extracts a representative frame to out. callback(path | None).

    Many videos start with a fade or a plain screen: we jump to 10% of the
    duration, then the "thumbnail" filter picks the most typical of the
    following frames.
    """

    def extract(start):
        _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", path,
              *options, "-frames:v", "1", str(out)],
             lambda ok, _err: callback(str(out) if ok and out.exists() else None))

    def got_duration(ok, text):
        try:
            duration = float(text.strip()) if ok else 0.0
        except ValueError:
            duration = 0.0
        extract(duration * 0.1)

    _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
          "-of", "csv=p=0", path], got_duration, stdout=True)


def _vaapi_device():
    for dev in sorted(Path("/dev/dri").glob("renderD*")):
        if os.access(dev, os.R_OK | os.W_OK):
            return str(dev)
    return None


def optimize(path: str, max_w: int, max_h: int, fps: int, callback):
    """Re-encodes to H.264 without audio, at screen size and the chosen fps.

    This is the most effective way to save GPU: the video becomes hardware
    decodable, smaller, and has fewer frames.
    callback(ok, path_or_message). Tries the VA-API encoder, then x264.
    """
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    stem = Path(path).stem.removesuffix("-optimized").removesuffix("-optimise")
    out = LIBRARY_DIR / f"{stem}-{max_h}p{fps}-optimized.mp4"
    tmp = CACHE_DIR / f"encoding-{os.getpid()}.mp4"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    scale = (f"fps={fps},scale=w='min(iw,{max_w})':h='min(ih,{max_h})'"
             ":force_original_aspect_ratio=decrease:force_divisible_by=2")
    common_out = ["-an", "-sn", "-g", str(fps * 2), "-movflags", "+faststart", str(tmp)]

    def finish(ok, err):
        if ok and tmp.exists():
            os.replace(tmp, out)
            callback(True, str(out))
        else:
            tmp.unlink(missing_ok=True)
            lines = (err or "").strip().splitlines()
            callback(False, lines[-1] if lines else "ffmpeg failed")

    def software():
        _run(["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", scale + ",format=yuv420p",
              "-c:v", "libx264", "-preset", "slow", "-crf", "22",
              "-profile:v", "high"] + common_out, finish)

    dev = _vaapi_device()
    if not dev:
        software()
        return

    def after_hw(ok, err):
        if ok and tmp.exists():
            finish(True, "")
        else:
            software()

    _run(["ffmpeg", "-v", "error", "-y", "-vaapi_device", dev, "-i", path,
          "-vf", scale + ",format=nv12,hwupload",
          "-c:v", "h264_vaapi", "-qp", "22"] + common_out, after_hw)
