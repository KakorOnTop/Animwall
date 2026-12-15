"""Configuration shared by the app, the renderer and the GNOME extension.

The JSON file is the single source of truth: the app writes it, the GNOME
extension watches it and restarts the renderer when it changes.
"""

import json
import os
from pathlib import Path

APP_ID = "app.animwall.AnimWall"
EXTENSION_UUID = "animwall@animwall"

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "animwall"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "animwall"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "animwall"
CONFIG_FILE = CONFIG_DIR / "config.json"
LIBRARY_DIR = DATA_DIR / "library"
THUMB_DIR = CACHE_DIR / "thumbnails"
# Folder name used by older (French) versions, migrated on first load.
OLD_LIBRARY_DIR = DATA_DIR / "bibliotheque"

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".gif"}

DEFAULTS = {
    "enabled": False,
    "video": "",
    # Maximum frames per second shown (fewer = less GPU work).
    "fps": 30,
    # "cover" (fill and crop), "contain" (black bars), "fill" (stretch).
    "scale": "cover",
    # When to pause: "never", "fullscreen", "maximized".
    "pause_mode": "maximized",
    "pause_on_battery": True,
    "hw_decode": True,
    # Also set a still frame of the video as the GNOME background (lock screen).
    "sync_static": True,
    # Original GNOME background, restored when AnimWall is turned off.
    "previous_background": None,
    # Videos added by the user from outside the library folder.
    "extra_videos": [],
    # Playlist: the whole library, kept up to date by the app.
    "playlist": [],
    # Minutes between two videos (0: always keep the same one).
    "playlist_interval": 0,
    "playlist_shuffle": False,
    # Fade when the video appears and between two videos.
    "fade": True,
    # Live video in the Activities overview (otherwise: still frame).
    "live_overview": True,
    # The background moves slightly with the mouse and workspaces.
    "parallax": True,
    # Per-screen video, by connector name (e.g. {"HDMI-1": "…"}).
    "monitor_videos": {},
    # Pause while one of these apps is open (part of the app name,
    # case-insensitive).
    "pause_apps": ["steam_app_", "zoom", "obs"],
    # Pause while games started with GameMode (Feral) are running.
    "pause_gamemode": True,
    # Playback speed (0.25 = slow motion, 2 = twice as fast).
    "speed": 1.0,
    # Start each video at a random position instead of the beginning.
    "random_start": False,
    # Darken the wallpaper, in percent (0-80): easier to read desktop icons.
    "dim": 0,
    # Video shown at night (empty: none), between night_start and day_start.
    "night_video": "",
    "night_start": 20,
    "day_start": 7,
}


def _migrate_library(cfg: dict) -> dict:
    """Moves the old "bibliotheque" folder to "library" and fixes the paths."""
    old, new = str(OLD_LIBRARY_DIR), str(LIBRARY_DIR)
    if OLD_LIBRARY_DIR.is_dir() and not LIBRARY_DIR.exists():
        try:
            OLD_LIBRARY_DIR.rename(LIBRARY_DIR)
        except OSError:
            return cfg

    def fix(value):
        if isinstance(value, str) and value.startswith(old + os.sep):
            return new + value[len(old):]
        if isinstance(value, list):
            return [fix(v) for v in value]
        if isinstance(value, dict):
            return {k: fix(v) for k, v in value.items()}
        return value

    return {k: fix(v) for k, v in cfg.items()} if LIBRARY_DIR.exists() else cfg


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return _migrate_library(cfg)


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    # Atomic replace: the extension never reads a half-written file.
    os.replace(tmp, CONFIG_FILE)
