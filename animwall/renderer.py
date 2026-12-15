"""Renderer: plays the videos and shows them as the wallpaper.

Started by the GNOME Shell extension (which puts its windows behind
everything else). It can also be started by hand for testing: it then opens
as a normal window.

What keeps the GPU load down:
  * VA-API hardware decoding (dedicated video block, not the 3D units);
  * zero-copy DMABuf up to GTK, then "graphics offload": the video is handed
    as-is to the compositor, which can put it on a hardware plane without
    compositing it again;
  * one playback per video, shared by the screens that show it;
  * capped frame rate (videorate);
  * no audio at all (neither decoded nor played);
  * per-screen pause as soon as a window covers it, on battery, during a
    game or a call.

Commands read from standard input (one per line):
  covered 0,2   hidden screens (empty list: none), the others play
  pause / play  all screens
  next          next video of the playlist
  quit
"""

import argparse
import os
import random
import signal
import sys
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_foreign("cairo")
import cairo  # noqa: E402
from gi.repository import Gdk, Gio, GLib, Gst, Gtk  # noqa: E402

from . import config, media  # noqa: E402

# playbin: enable video only (no audio, no subtitles).
PLAY_FLAG_VIDEO = 1 << 0
PLAY_FLAG_DEINTERLACE = 1 << 9

FIT = {
    "cover": Gtk.ContentFit.COVER,
    "contain": Gtk.ContentFit.CONTAIN,
    "fill": Gtk.ContentFit.FILL,
}

HW_DECODER_PREFIXES = ("va", "vaapi", "nv", "v4l2")

FADE_IN_MS = 1200
FADE_SWITCH_MS = 700


def log(*args):
    print("[animwall-renderer]", *args, file=sys.stderr, flush=True)


def fade(widgets, start, end, duration_ms, done=None):
    """Animates the widgets' opacity from start to end."""
    if not widgets:
        if done:
            done()
        return
    t0 = GLib.get_monotonic_time()

    def step():
        t = min(1.0, (GLib.get_monotonic_time() - t0) / (duration_ms * 1000))
        t = t * t * (3 - 2 * t)  # smooth start and end
        for w in widgets:
            w.set_opacity(start + (end - start) * t)
        if t >= 1.0:
            if done:
                done()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    for w in widgets:
        w.set_opacity(start)
    GLib.timeout_add(16, step)


class Player:
    """One video (or a playlist) shown on one or more screens."""

    def __init__(self, renderer, videos, start, main=False):
        self.r = renderer
        self.videos = videos
        self.index = videos.index(start) if start in videos else 0
        self.main = main
        self.monitors = []  # indices of the screens showing this player
        self.layers = []    # widgets whose opacity does the fades
        self.windows = []
        self.playing = False
        self.prerolled = False
        self.switching = False
        self.switch_pending = False
        self.shown = False
        self.rate = min(4.0, max(0.1, float(renderer.cfg["speed"]) or 1.0))
        self.first_load = True
        self._build()

    @property
    def video(self):
        return self.videos[self.index]

    # ---------------------------------------------------------- pipeline

    def _build(self):
        fps = int(self.r.cfg["fps"]) or 30
        sink_bin = Gst.parse_bin_from_description(
            f"videorate drop-only=true max-rate={fps} ! "
            "gtk4paintablesink name=sink sync=true",
            True,
        )
        self.sink = sink_bin.get_by_name("sink")
        self.paintable = self.sink.get_property("paintable")
        if self.r.stats:
            self.sink.get_static_pad("sink").add_probe(
                Gst.PadProbeType.BUFFER, self.r.count_frame)

        self.pipeline = Gst.ElementFactory.make("playbin3", None) or \
            Gst.ElementFactory.make("playbin", None)
        self.pipeline.set_property("uri", Gst.filename_to_uri(self.video))
        self.pipeline.set_property("flags", PLAY_FLAG_VIDEO | PLAY_FLAG_DEINTERLACE)
        self.pipeline.set_property("video-sink", sink_bin)
        self.pipeline.connect("element-setup", self._on_element_setup)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)

    def start(self):
        self.pipeline.set_state(Gst.State.PAUSED)
        if self.main and self.r.cfg["playlist_interval"] > 0:
            GLib.timeout_add_seconds(int(self.r.cfg["playlist_interval"] * 60),
                                     self._on_timer)

    @property
    def opacity(self):
        """Final opacity of the video: below 1 when "dim" darkens it."""
        return 1.0 - min(80, max(0, int(self.r.cfg["dim"]))) / 100

    def _seek(self, position, flush):
        flags = Gst.SeekFlags.SEGMENT
        if flush:
            flags |= Gst.SeekFlags.FLUSH
        self.pipeline.seek(self.rate, Gst.Format.TIME, flags,
                           Gst.SeekType.SET, position, Gst.SeekType.NONE, -1)

    def _start_position(self):
        # Random start: avoids always seeing the same intro.
        if not self.r.cfg["random_start"]:
            return 0
        ok, duration = self.pipeline.query_duration(Gst.Format.TIME)
        if not ok or duration <= 0:
            return 0
        return int(random.uniform(0, 0.9) * duration)

    def stop(self):
        self.pipeline.set_state(Gst.State.NULL)

    @staticmethod
    def _on_element_setup(_playbin, element):
        factory = element.get_factory()
        if factory and factory.list_is_type(Gst.ELEMENT_FACTORY_TYPE_DECODER):
            log("decoder:", factory.get_name())

    def _on_bus_message(self, _bus, msg):
        t = msg.type
        if t == Gst.MessageType.ASYNC_DONE and msg.src == self.pipeline \
                and not self.prerolled:
            self.prerolled = True
            # "Segment" seek (done while paused, before playing): at the end
            # we get SEGMENT_DONE instead of EOS, which lets us loop without
            # a gap or a black frame.
            # The seek also applies the playback speed (rate).
            self._seek(self._start_position(), flush=True)
            self.first_load = False
            self.update_state()
            self._reveal()
        elif t == Gst.MessageType.SEGMENT_DONE:
            self._seek(0, flush=False)
        elif t == Gst.MessageType.EOS:
            self._seek(0, flush=True)
        elif t == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            log(f"GStreamer error ({Path(self.video).name}):", err.message, dbg or "")
            if len(self.videos) > 1:
                # An unreadable video in the playlist: skip to the next one.
                self.videos.pop(self.index)
                self.index %= len(self.videos)
                self._load_current()
            else:
                self.r.app.quit()

    # ------------------------------------------------------------- state

    def update_state(self):
        if not self.prerolled or self.switching:
            return  # applied as soon as the first frame is ready
        visible = any(i not in self.r.covered for i in self.monitors)
        should_play = visible and not (
            self.r.on_battery and self.r.cfg["pause_on_battery"])
        if should_play and self.switch_pending:
            self.switch_pending = False
            self.next()
            return
        if should_play == self.playing:
            return
        self.playing = should_play
        # While paused the last frame stays on screen: no more decoding,
        # and nothing left for the compositor to redraw.
        self.pipeline.set_state(Gst.State.PLAYING if should_play else Gst.State.PAUSED)
        log(f"{Path(self.video).name}:", "playing" if should_play else "paused")

    def _reveal(self):
        if self.shown:
            if self.switching:
                self.switching = False
                self.update_state()
                fade(self.layers, 0.0, self.opacity, FADE_SWITCH_MS)
            return
        self.shown = True
        if self.r.cfg["fade"]:
            # The window is transparent: we start from the GNOME background
            # (the matching still image) and the video fades in over it.
            fade(self.layers, 0.0, self.opacity, FADE_IN_MS,
                 lambda: self.r.make_opaque(self.windows))
        else:
            for w in self.layers:
                w.set_opacity(self.opacity)
            self.r.make_opaque(self.windows)

    # ---------------------------------------------------------- playlist

    def _on_timer(self):
        if self.playing:
            self.next()
        else:
            # Hidden screen: switch when it resumes, without decoding for nothing.
            self.switch_pending = True
        return GLib.SOURCE_CONTINUE

    def next(self):
        if len(self.videos) < 2 or self.switching:
            return
        if self.r.cfg["playlist_shuffle"]:
            self.index = random.choice(
                [i for i in range(len(self.videos)) if i != self.index])
        else:
            self.index = (self.index + 1) % len(self.videos)
        self.switching = True
        fade(self.layers, self.opacity, 0.0, FADE_SWITCH_MS, self._load_current)

    def switch_to(self, videos, start):
        """Replaces the video list (day/night change) with a fade."""
        self.videos = videos
        target = videos.index(start) if start in videos else 0
        if self.switching:
            self.index = target
            return
        if videos[target] == self.video and self.prerolled:
            self.index = target
            return
        self.index = target
        self.switching = True
        fade(self.layers, self.opacity, 0.0, FADE_SWITCH_MS, self._load_current)

    def _load_current(self):
        self.switching = True
        self.prerolled = False
        self.playing = False
        self.pipeline.set_state(Gst.State.READY)
        self.pipeline.set_property("uri", Gst.filename_to_uri(self.video))
        self.pipeline.set_state(Gst.State.PAUSED)
        log("next video:", Path(self.video).name)
        if self.main:
            self.r.sync_static(self.video)


class Renderer:
    def __init__(self, cfg: dict, sizes: list, sizes_from_shell: bool,
                 monitor_videos: dict, stats=False):
        self.cfg = cfg
        self.stats = stats
        self.frames = 0
        self.sizes = sizes
        self.sizes_from_shell = sizes_from_shell
        self.monitor_videos = monitor_videos
        self.windows = []
        self.players = []
        self.covered = set()  # hidden screens (window on top, lock screen…)
        self.on_battery = False

        self.app = Gtk.Application(
            application_id=None, flags=Gio.ApplicationFlags.NON_UNIQUE
        )
        self.app.connect("activate", self._on_activate)

    # ---------------------------------------------------------------- video

    def _create_players(self):
        if not self.cfg["hw_decode"]:
            registry = Gst.Registry.get()
            for feat in registry.get_feature_list(Gst.ElementFactory):
                name = feat.get_name()
                if name.startswith(HW_DECODER_PREFIXES) and "dec" in name:
                    feat.set_rank(Gst.Rank.NONE)

        main_videos, main_start = self._main_videos()

        main = None
        by_video = {}
        player_for_monitor = []
        for i in range(len(self.sizes)):
            own = self.monitor_videos.get(i)
            if own and Path(own).is_file():
                player = by_video.get(own)
                if player is None:
                    player = by_video[own] = Player(self, [own], own)
            else:
                if main is None:
                    main = Player(self, main_videos, main_start, main=True)
                player = main
            player.monitors.append(i)
            player_for_monitor.append(player)
        self.players = [p for p in [main, *by_video.values()] if p]
        return player_for_monitor

    def _is_night(self):
        night = self.cfg["night_video"]
        if not (night and Path(night).is_file()):
            return False
        hour = GLib.DateTime.new_now_local().get_hour()
        day_start, night_start = int(self.cfg["day_start"]), int(self.cfg["night_start"])
        if day_start == night_start:
            return False
        if day_start < night_start:
            return not (day_start <= hour < night_start)
        return night_start <= hour < day_start

    def _main_videos(self):
        """Video list of the main player: night video, playlist or single video."""
        if self._is_night():
            night = self.cfg["night_video"]
            return [night], night
        if self.cfg["playlist_interval"] > 0:
            playlist = [p for p in self.cfg["playlist"] if Path(p).is_file()]
            if len(playlist) > 1:
                return playlist, self.cfg["video"]
        return [self.cfg["video"]], self.cfg["video"]

    def _check_day_night(self):
        night = self._is_night()
        if night != self._night:
            self._night = night
            log("night video" if night else "day video")
            videos, start = self._main_videos()
            for p in self.players:
                if p.main:
                    p.switch_to(videos, start)
        return GLib.SOURCE_CONTINUE

    def count_frame(self, _pad, _info):
        self.frames += 1
        return Gst.PadProbeReturn.OK

    def _print_stats(self):
        usage = os.times()
        log(f"{self.frames / 5:.1f} frames/s shown (all screens), "
            f"total CPU {usage.user + usage.system:.1f}s")
        self.frames = 0
        return GLib.SOURCE_CONTINUE

    def update_state(self):
        for p in self.players:
            p.update_state()

    def sync_static(self, video):
        """Sets a frame of the new video as the GNOME background."""
        if not (self.cfg["sync_static"] and self.sizes_from_shell
                and media.have_ffmpeg()):
            return
        source = Gio.SettingsSchemaSource.get_default()
        if not (source and source.lookup("org.gnome.desktop.background", True)):
            return
        settings = Gio.Settings(schema_id="org.gnome.desktop.background")

        def done(image):
            if image:
                uri = GLib.filename_to_uri(image, None)
                settings.set_string("picture-uri", uri)
                settings.set_string("picture-uri-dark", uri)

        media.still_frame(video, done)

    # ------------------------------------------------------------- windows

    def _on_activate(self, app):
        player_for_monitor = self._create_players()
        fit = FIT.get(self.cfg["scale"], Gtk.ContentFit.COVER)
        fade_in = bool(self.cfg["fade"])

        css = Gtk.CssProvider()
        css.load_from_string("""
            window.animwall { background: transparent; }
            window.animwall.opaque { background: black; }
        """)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        for i, (width, height) in enumerate(self.sizes):
            player = player_for_monitor[i]
            win = Gtk.ApplicationWindow(application=app)
            win.set_title(f"animwall-{i}")
            win.set_decorated(False)
            win.add_css_class("animwall")
            if not fade_in or self.cfg["dim"] > 0:
                win.add_css_class("opaque")
            win.set_default_size(width, height)

            picture = Gtk.Picture(paintable=player.paintable, content_fit=fit)
            picture.set_can_shrink(True)
            # Lets the compositor show the DMABuf buffer directly.
            offload = Gtk.GraphicsOffload(child=picture)
            if hasattr(offload, "set_black_background"):  # GTK 4.16+
                offload.set_black_background(True)
            offload.set_opacity(0.0 if fade_in else 1.0)
            # Otherwise GTK limits itself to the work area (screen minus the
            # top bar) and leaves an empty strip at the bottom.
            if self.sizes_from_shell:
                offload.set_size_request(width, height)
            win.set_child(offload)
            player.layers.append(offload)
            player.windows.append(win)

            win.connect("realize", self._make_click_through)
            win.connect("notify::default-width", self._make_click_through)
            win.present()
            self.windows.append(win)

        if self.stats:
            GLib.timeout_add_seconds(5, self._print_stats)
        self._watch_battery()
        self._watch_stdin()
        for p in self.players:
            p.start()
        if self.cfg["night_video"]:
            self._night = self._is_night()
            GLib.timeout_add_seconds(60, self._check_day_night)

    @staticmethod
    def make_opaque(windows):
        # After the fade-in: opaque black background, so the compositor no
        # longer has to blend the window with the GNOME background.
        for win in windows:
            win.add_css_class("opaque")

    @staticmethod
    def _make_click_through(win, *_):
        # Empty input region: clicks go through the window, like on a real
        # wallpaper.
        surface = win.get_surface()
        if surface is not None:
            surface.set_input_region(cairo.Region())

    # ------------------------------------------------------ external signals

    def _watch_battery(self):
        try:
            self.upower = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, None,
                "org.freedesktop.UPower", "/org/freedesktop/UPower",
                "org.freedesktop.UPower", None,
            )
        except GLib.Error:
            return
        self.upower.connect("g-properties-changed", lambda *_: self._read_battery())
        self._read_battery()

    def _read_battery(self):
        value = self.upower.get_cached_property("OnBattery")
        self.on_battery = bool(value and value.unpack())
        self.update_state()

    def _watch_stdin(self):
        if sys.stdin is None or sys.stdin.isatty():
            return
        channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
        GLib.io_add_watch(channel, GLib.PRIORITY_DEFAULT,
                          GLib.IOCondition.IN | GLib.IOCondition.HUP,
                          self._on_stdin)

    def _on_stdin(self, channel, condition):
        if condition & GLib.IOCondition.HUP:
            # The extension is gone: stop too.
            self.app.quit()
            return False
        line = sys.stdin.readline()
        if not line:
            self.app.quit()
            return False
        cmd, _, arg = line.strip().partition(" ")
        if cmd == "covered":
            self.covered = {int(v) for v in arg.split(",") if v.strip().isdigit()}
        elif cmd == "pause":
            self.covered = set(range(len(self.sizes)))
        elif cmd == "play":
            self.covered = set()
        elif cmd == "next":
            for p in self.players:
                if p.main:
                    p.next()
        elif cmd == "quit":
            self.app.quit()
            return False
        self.update_state()
        return True

    def run(self):
        try:
            from gi.repository import GLibUnix
            add_signal = GLibUnix.signal_add
        except ImportError:
            add_signal = GLib.unix_signal_add
        add_signal(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._quit)
        add_signal(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._quit)
        self.app.hold()
        status = self.app.run([sys.argv[0]])
        for p in self.players:
            p.stop()
        return status

    def _quit(self):
        self.app.quit()
        return GLib.SOURCE_REMOVE


def main():
    parser = argparse.ArgumentParser(description="AnimWall renderer")
    parser.add_argument("--monitors", default="",
                        help="size of each screen, e.g. 1920x1080,1280x1024")
    parser.add_argument("--video-for", action="append", default=[], metavar="N=PATH",
                        help="video for screen N only (repeatable)")
    parser.add_argument("--video", help="ignore the config and play this file")
    parser.add_argument("--stats", action="store_true",
                        help="print frames/s and CPU time every 5 s")
    args = parser.parse_args()

    Gst.init(None)
    cfg = config.load()
    if args.video:
        cfg["video"] = os.path.abspath(args.video)
        cfg["playlist_interval"] = 0
    if not cfg["video"] or not Path(cfg["video"]).is_file():
        log("no valid video configured:", cfg["video"] or "(empty)")
        return 1

    # The wallpaper never takes priority over the rest of the system.
    try:
        os.nice(10)
    except OSError:
        pass
    sizes = []
    for item in filter(None, args.monitors.split(",")):
        try:
            w, h = (int(v) for v in item.lower().split("x"))
            sizes.append((w, h))
        except ValueError:
            parser.error(f"invalid screen size: {item}")
    monitor_videos = {}
    for item in args.video_for:
        index, sep, path = item.partition("=")
        if not sep or not index.isdigit():
            parser.error(f"invalid --video-for: {item}")
        monitor_videos[int(index)] = path
    return Renderer(cfg, sizes or [(1280, 720)], bool(sizes), monitor_videos,
                    args.stats).run()


if __name__ == "__main__":
    sys.exit(main())
