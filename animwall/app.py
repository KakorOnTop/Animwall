"""AnimWall app: pick the video and tune GPU savings."""

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from . import config, media  # noqa: E402

EXT_STATE_ACTIVE = 1
EXT_STATE_ERROR = 3
EXT_STATE_OUT_OF_DATE = 4

SCALE_CHOICES = [("cover", "Fill (crop)"), ("contain", "Fit (black bars)"),
                 ("fill", "Stretch")]
SPEED_CHOICES = [(0.25, "0.25× (slow motion)"), (0.5, "0.5×"), (0.75, "0.75×"),
                 (1.0, "1× (normal)"), (1.5, "1.5×"), (2.0, "2×")]
PAUSE_CHOICES = [("maximized", "A maximized or fullscreen window"),
                 ("fullscreen", "A fullscreen window"),
                 ("never", "Never")]


def list_videos(cfg):
    seen, videos = set(), []
    candidates = []
    if config.LIBRARY_DIR.is_dir():
        candidates += sorted(config.LIBRARY_DIR.iterdir())
    candidates += [Path(p) for p in cfg["extra_videos"]]
    for p in candidates:
        p = p.resolve()
        if p in seen or not p.is_file() or p.suffix.lower() not in config.VIDEO_EXTENSIONS:
            continue
        seen.add(p)
        videos.append(str(p))
    return videos


class VideoCard(Gtk.FlowBoxChild):
    def __init__(self, window, path):
        super().__init__()
        self.path = path
        self.window = window

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("card")
        box.set_margin_top(4)
        box.set_margin_bottom(4)

        overlay = Gtk.Overlay()
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER)
        self.picture.set_size_request(240, 135)
        self.picture.add_css_class("thumb")
        overlay.set_child(self.picture)

        self.check = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self.check.add_css_class("current-badge")
        self.check.set_halign(Gtk.Align.END)
        self.check.set_valign(Gtk.Align.START)
        self.check.set_margin_top(8)
        self.check.set_margin_end(8)
        self.check.set_visible(False)
        overlay.add_overlay(self.check)
        box.append(overlay)

        row = Gtk.Box(spacing=6)
        row.set_margin_start(10)
        row.set_margin_end(6)
        row.set_margin_bottom(8)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        name = Gtk.Label(label=Path(path).stem, xalign=0,
                         ellipsize=3, max_width_chars=22)  # 3 = Pango END
        name.add_css_class("heading")
        self.info = Gtk.Label(label="…", xalign=0, ellipsize=3)
        self.info.add_css_class("caption")
        self.info.add_css_class("dim-label")
        labels.append(name)
        labels.append(self.info)
        row.append(labels)

        menu = Gio.Menu()
        menu.append("Optimize for GPU", f"win.optimize('{self._escape(path)}')")
        menu.append("Remove from list", f"win.remove('{self._escape(path)}')")
        more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu,
                              valign=Gtk.Align.CENTER)
        more.add_css_class("flat")
        row.append(more)
        box.append(row)
        self.set_child(box)

        # Animated preview while the mouse hovers the card.
        self._thumb = None
        self._preview = None
        hover = Gtk.EventControllerMotion()
        hover.connect("enter", self._on_enter)
        hover.connect("leave", self._on_leave)
        self.add_controller(hover)

        media.thumbnail(path, self._on_thumb)
        media.probe(path, self._on_probe)

    def _on_enter(self, *_):
        if self._preview is None:
            self._preview = Gtk.MediaFile.new_for_filename(self.path)
            self._preview.set_muted(True)
            self._preview.set_loop(True)
        self.picture.set_paintable(self._preview)
        self._preview.play()

    def _on_leave(self, *_):
        if self._preview is not None:
            self._preview.pause()
            # Free the decoder: only one preview plays at a time.
            self._preview.set_file(None)
            self._preview = None
        if self._thumb:
            self.picture.set_filename(self._thumb)
        else:
            self.picture.set_paintable(None)

    @staticmethod
    def _escape(s):
        return s.replace("\\", "\\\\").replace("'", "\\'")

    def set_current(self, current):
        self.check.set_visible(current)

    def _on_thumb(self, thumb):
        self._thumb = thumb
        if thumb and self._preview is None:
            self.picture.set_filename(thumb)

    def _on_probe(self, info):
        if not info:
            self.info.set_label("unknown format")
            return
        text = f"{info['width']}×{info['height']} · {info['fps']:g} fps · {info['codec']}"
        w, h = self.window.screen_size()
        heavy = info["codec"] not in media.HW_FRIENDLY_CODECS
        too_big = info["width"] > w * 1.1 or info["height"] > h * 1.1
        too_fast = info["fps"] > self.window.cfg["fps"] + 1
        if heavy:
            text += " · ⚠ CPU decoding"
        elif too_big or too_fast:
            text += " · can be optimized"
        self.info.set_label(text)
        if heavy or too_big or too_fast:
            self.info.set_tooltip_text(
                "Use \"Optimize for GPU\": the video will be re-encoded to H.264 "
                "at your screen size and chosen frame rate, decodable by the "
                "graphics card's video chip.")


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="AnimWall")
        self.set_default_size(860, 720)
        self.cfg = config.load()
        self.cards = []
        self._busy = set()
        self._syncing = False
        self._interval = int(self.cfg["playlist_interval"]) or 15

        for name, cb in (("optimize", self._on_optimize), ("remove", self._on_remove)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", cb)
            self.add_action(action)

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add a video")
        add.connect("clicked", self._on_add)
        header.pack_start(add)
        link = Gtk.Button(icon_name="insert-link-symbolic",
                          tooltip_text="Add from a link (YouTube…)")
        link.connect("clicked", self._on_add_link)
        header.pack_start(link)
        view.add_top_bar(header)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self._on_banner_button)
        view.add_top_bar(self.banner)

        page = Adw.PreferencesPage()
        view.set_content(page)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        # --- Current wallpaper
        group = Adw.PreferencesGroup(title="Animated wallpaper")
        self.enabled_row = Adw.SwitchRow(title="Enabled",
                                         subtitle="No video selected")
        self.enabled_row.set_active(self.cfg["enabled"])
        self.enabled_row.connect("notify::active", self._on_enabled)
        group.add(self.enabled_row)
        page.add(group)

        # --- Library
        lib = Adw.PreferencesGroup(title="Library",
                                   description="Click a video to use it.")
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                homogeneous=True, max_children_per_line=4,
                                min_children_per_line=2, row_spacing=12,
                                column_spacing=12)
        self.flow.connect("child-activated", self._on_card_activated)
        self.empty = Adw.StatusPage(icon_name="video-x-generic-symbolic",
                                    title="No videos",
                                    description="Add a video with the + button")
        self.empty.add_css_class("compact")
        lib.add(self.flow)
        lib.add(self.empty)
        page.add(lib)

        # --- Playlist
        pl = Adw.PreferencesGroup(
            title="Playlist",
            description="Cycles through the videos of the library with a fade. "
                        "The switch waits until the desktop is visible.")
        self.playlist_row = Adw.SwitchRow(title="Change video automatically")
        self.playlist_row.set_active(self.cfg["playlist_interval"] > 0)
        self.playlist_row.connect("notify::active", self._on_playlist_changed)
        pl.add(self.playlist_row)
        self.interval_row = Adw.SpinRow.new_with_range(1, 240, 1)
        self.interval_row.set_title("Every (minutes)")
        self.interval_row.set_value(self._interval)
        self.interval_row.connect("notify::value", self._on_playlist_changed)
        pl.add(self.interval_row)
        shuffle = self._switch("Shuffle", "", "playlist_shuffle")
        pl.add(shuffle)
        self.playlist_row.bind_property("active", self.interval_row, "sensitive",
                                        GObject.BindingFlags.SYNC_CREATE)
        self.playlist_row.bind_property("active", shuffle, "sensitive",
                                        GObject.BindingFlags.SYNC_CREATE)
        page.add(pl)

        # --- One video per screen (only with several screens)
        self.screens = Adw.PreferencesGroup(
            title="Screens",
            description="Each screen can show its own video. A video shared by "
                        "several screens is decoded only once.")
        self.screen_rows = []
        page.add(self.screens)
        monitors = Gdk.Display.get_default().get_monitors()
        monitors.connect("items-changed", lambda *_: self._build_screens())

        # --- GPU savings
        eco = Adw.PreferencesGroup(
            title="GPU savings",
            description="The video is decoded by the dedicated video chip and "
                        "pauses as soon as it is not visible.")
        self.fps_row = Adw.SpinRow.new_with_range(5, 60, 1)
        self.fps_row.set_title("Maximum frames per second")
        self.fps_row.set_subtitle("24 to 30 is plenty for a wallpaper")
        self.fps_row.set_value(self.cfg["fps"])
        self.fps_row.connect("notify::value", lambda r, _p: self._set("fps", int(r.get_value())))
        eco.add(self.fps_row)

        eco.add(self._combo("Pause when", PAUSE_CHOICES, "pause_mode"))
        eco.add(self._switch("Pause on battery", "Laptops: stops the animation when unplugged",
                             "pause_on_battery"))
        apps = Adw.EntryRow(title="Pause while these apps are open",
                            show_apply_button=True)
        apps.set_text(", ".join(self.cfg["pause_apps"]))
        apps.set_tooltip_text(
            "Comma-separated parts of app names. \"steam_app_\" = every Steam "
            "game; \"zoom\", \"teams\", \"discord\"… for calls.")
        apps.connect("apply", self._on_pause_apps)
        eco.add(apps)
        eco.add(self._switch("Pause during games (GameMode)",
                             "For games started with gamemoderun", "pause_gamemode"))
        eco.add(self._switch("Hardware decoding (VA-API)",
                             "Turn off only if you see display glitches", "hw_decode"))
        page.add(eco)

        # --- Extras
        fun = Adw.PreferencesGroup(title="Extras")
        fun.add(self._combo("Playback speed", SPEED_CHOICES, "speed"))
        fun.add(self._switch("Random start",
                             "Each video starts at a random moment instead of "
                             "the beginning", "random_start"))
        dim = Adw.SpinRow.new_with_range(0, 80, 5)
        dim.set_title("Darken the wallpaper (%)")
        dim.set_subtitle("Makes desktop icons and widgets easier to read")
        dim.set_value(self.cfg["dim"])
        dim.connect("notify::value", lambda r, _p: self._set("dim", int(r.get_value())))
        fun.add(dim)
        page.add(fun)

        # --- Day and night
        self.night = Adw.PreferencesGroup(
            title="Day and night",
            description="Show another video in the evening, with a fade.")
        page.add(self.night)
        self.night_rows = []

        # --- Keyboard shortcuts
        keys = Adw.PreferencesGroup(title="Keyboard shortcuts")
        for title, accel in (("Next video", "<Super><Alt>n"),
                             ("Pause or resume", "<Super><Alt>p")):
            row = Adw.ActionRow(title=title)
            row.add_suffix(Gtk.ShortcutLabel(accelerator=accel, valign=Gtk.Align.CENTER))
            keys.add(row)
        page.add(keys)

        # --- Display
        disp = Adw.PreferencesGroup(title="Display")
        disp.add(self._combo("Scaling", SCALE_CHOICES, "scale"))
        disp.add(self._switch(
            "Matching still image",
            "Sets a frame of the video as the GNOME background (lock screen, "
            "overview when live video is off)", "sync_static"))
        disp.add(self._switch("Fade", "The video fades in at startup and "
                              "between two videos", "fade"))
        disp.add(self._switch("Live video in the overview",
                              "Otherwise the overview shows the still image and "
                              "the video pauses there", "live_overview"))
        disp.add(self._switch("Parallax effect",
                              "The background follows the mouse slightly and "
                              "slides when you switch workspaces", "parallax"))
        page.add(disp)

        # Drop video files anywhere on the window to add them.
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)

        self._load_css()
        self.refresh_library()
        self._watch_extension()
        self._watch_config()

    # ------------------------------------------------------------------ helpers

    def _load_css(self):
        css = Gtk.CssProvider()
        css.load_from_string("""
            .thumb { border-radius: 12px 12px 0 0; background: alpha(black, 0.4); }
            .current-badge { background: @accent_bg_color; color: @accent_fg_color;
                             border-radius: 999px; padding: 4px; }
        """)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def screen_size(self):
        w, h = 1920, 1080
        monitors = Gdk.Display.get_default().get_monitors()
        best = 0
        for i in range(monitors.get_n_items()):
            m = monitors.get_item(i)
            g, s = m.get_geometry(), m.get_scale()
            pw, ph = int(g.width * s), int(g.height * s)
            if pw * ph > best:
                best, w, h = pw * ph, pw, ph
        return w, h

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=4))

    def _save(self):
        config.save(self.cfg)

    def _set(self, key, value):
        if self.cfg.get(key) == value:
            return
        self.cfg[key] = value
        self._save()

    def _switch(self, title, subtitle, key):
        row = Adw.SwitchRow(title=title, subtitle=subtitle)
        row.set_active(bool(self.cfg[key]))
        row.connect("notify::active", lambda r, _p: self._set(key, r.get_active()))
        return row

    def _combo(self, title, choices, key):
        row = Adw.ComboRow(title=title,
                           model=Gtk.StringList.new([label for _, label in choices]))
        values = [v for v, _ in choices]
        if self.cfg[key] in values:
            row.set_selected(values.index(self.cfg[key]))
        row.connect("notify::selected",
                    lambda r, _p: self._set(key, values[r.get_selected()]))
        return row

    # ------------------------------------------------------------------ library

    def refresh_library(self):
        for card in self.cards:
            self.flow.remove(card)
        videos = list_videos(self.cfg)
        self.cards = [VideoCard(self, p) for p in videos]
        # The playlist is the whole library.
        if self.cfg["playlist"] != videos:
            self.cfg["playlist"] = videos
            self._save()
        for card in self.cards:
            self.flow.append(card)
        self.empty.set_visible(not self.cards)
        self.flow.set_visible(bool(self.cards))
        self._update_current()
        self._build_screens()
        self._build_night()

    def _update_current(self):
        for card in self.cards:
            card.set_current(card.path == self.cfg["video"])
        video = self.cfg["video"]
        self.enabled_row.set_subtitle(Path(video).name if video else "No video selected")

    def _on_card_activated(self, _flow, card):
        self.cfg["video"] = card.path
        self._update_current()
        if self.enabled_row.get_active():
            self._save()
            self._apply_static()
        else:
            # Turning it on saves the config and applies the still image.
            self.enabled_row.set_active(True)

    def _on_add(self, _btn):
        dialog = Gtk.FileDialog(title="Choose a video")
        filt = Gtk.FileFilter(name="Videos")
        filt.add_mime_type("video/*")
        filt.add_mime_type("image/gif")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog.set_filters(filters)
        videos = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or Path.home())
        dialog.set_initial_folder(Gio.File.new_for_path(str(videos)))
        dialog.open_multiple(self, None, self._on_add_done)

    def _on_add_done(self, dialog, res):
        try:
            files = dialog.open_multiple_finish(res)
        except GLib.Error:
            return
        for i in range(files.get_n_items()):
            path = files.get_item(i).get_path()
            if path and path not in self.cfg["extra_videos"]:
                self.cfg["extra_videos"].append(path)
        self._save()
        self.refresh_library()

    def _on_drop(self, _target, value, _x, _y):
        added = 0
        for f in value.get_files():
            path = f.get_path()
            if (path and Path(path).suffix.lower() in config.VIDEO_EXTENSIONS
                    and path not in self.cfg["extra_videos"]):
                self.cfg["extra_videos"].append(path)
                added += 1
        if not added:
            self.toast("No new video in what you dropped")
            return False
        self._save()
        self.refresh_library()
        self.toast(f"{added} video{'s' if added > 1 else ''} added")
        return True

    def _on_remove(self, _action, param):
        path = param.unpack()
        if path in self.cfg["extra_videos"]:
            self.cfg["extra_videos"].remove(path)
        elif Path(path).parent == config.LIBRARY_DIR.resolve():
            # File created by AnimWall (optimized or downloaded): delete it.
            Path(path).unlink(missing_ok=True)
        if self.cfg["video"] == path:
            self.cfg["video"] = ""
            self.cfg["enabled"] = False
            self.enabled_row.set_active(False)
        self._save()
        self.refresh_library()

    def _on_optimize(self, _action, param):
        path = param.unpack()
        if path in self._busy:
            return
        if not media.have_ffmpeg():
            self.toast("ffmpeg is required to optimize")
            return
        self._busy.add(path)
        w, h = self.screen_size()
        fps = int(self.cfg["fps"])
        self.toast(f"Optimizing \"{Path(path).stem}\" to {h}p {fps} fps…")

        def done(ok, result):
            self._busy.discard(path)
            if not ok:
                self.toast(f"Optimization failed: {result}")
                return
            self.toast("Optimized video added to the library")
            if self.cfg["video"] == path:
                self.cfg["video"] = result
                self._save()
                self._apply_static()
            self.refresh_library()

        media.optimize(path, w, h, fps, done)

    # ----------------------------------------------------------------- playlist

    def _on_playlist_changed(self, *_):
        self._interval = int(self.interval_row.get_value())
        self._set("playlist_interval",
                  self._interval if self.playlist_row.get_active() else 0)

    # ------------------------------------------------------------------ screens

    def _build_screens(self):
        for row in self.screen_rows:
            self.screens.remove(row)
        self.screen_rows = []
        monitors = Gdk.Display.get_default().get_monitors()
        n = monitors.get_n_items()
        self.screens.set_visible(n > 1)
        if n < 2:
            return
        videos = [card.path for card in self.cards]
        labels = ["Main video"] + [Path(v).stem for v in videos]
        for i in range(n):
            monitor = monitors.get_item(i)
            connector = monitor.get_connector() or f"screen-{i}"
            g = monitor.get_geometry()
            title = monitor.get_description() or connector
            row = Adw.ComboRow(title=title,
                               subtitle=f"{connector} · {g.width}×{g.height}",
                               model=Gtk.StringList.new(labels))
            current = self.cfg["monitor_videos"].get(connector)
            if current in videos:
                row.set_selected(videos.index(current) + 1)
            row.connect("notify::selected", self._on_screen_video, connector, videos)
            self.screens.add(row)
            self.screen_rows.append(row)

    # ------------------------------------------------------------ day / night

    def _build_night(self):
        for row in self.night_rows:
            self.night.remove(row)
        videos = [card.path for card in self.cards]
        video_row = Adw.ComboRow(title="Night video",
                                 model=Gtk.StringList.new(
                                     ["None"] + [Path(v).stem for v in videos]))
        if self.cfg["night_video"] in videos:
            video_row.set_selected(videos.index(self.cfg["night_video"]) + 1)
        video_row.connect("notify::selected", lambda r, _p: self._set(
            "night_video", videos[r.get_selected() - 1] if r.get_selected() else ""))

        rows = [video_row]
        for key, title in (("night_start", "Night starts at (hour)"),
                           ("day_start", "Day starts at (hour)")):
            row = Adw.SpinRow.new_with_range(0, 23, 1)
            row.set_title(title)
            row.set_value(self.cfg[key])
            row.connect("notify::value",
                        lambda r, _p, k=key: self._set(k, int(r.get_value())))
            video_row.bind_property("selected", row, "sensitive",
                                    GObject.BindingFlags.SYNC_CREATE,
                                    lambda _b, v: v > 0)
            rows.append(row)
        for row in rows:
            self.night.add(row)
        self.night_rows = rows

    def _on_screen_video(self, row, _pspec, connector, videos):
        mapping = dict(self.cfg["monitor_videos"])
        selected = row.get_selected()
        if selected == 0:
            mapping.pop(connector, None)
        else:
            mapping[connector] = videos[selected - 1]
        self._set("monitor_videos", mapping)

    # -------------------------------------------------------------------- pause

    def _on_pause_apps(self, row):
        apps = [a.strip() for a in row.get_text().split(",") if a.strip()]
        self._set("pause_apps", apps)
        row.set_text(", ".join(apps))
        self.toast("Apps saved")

    # ------------------------------------------------------------ add from link

    def _on_add_link(self, _btn):
        if not media.have_ytdlp():
            self.toast("Install yt-dlp with your package manager first")
            return
        dialog = Adw.AlertDialog(
            heading="Add from a link",
            body="YouTube or any site supported by yt-dlp. The video is "
                 "downloaded without sound, then optimized for your graphics "
                 "card if needed.")
        entry = Gtk.Entry(placeholder_text="https://…", activates_default=True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("add", "Download")
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("add")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_link_response, entry)
        dialog.present(self)
        entry.grab_focus()

    def _on_link_response(self, _dialog, response, entry):
        url = entry.get_text().strip()
        if response != "add" or not url:
            return
        if not url.startswith(("http://", "https://")):
            self.toast("That is not a link (http:// or https://)")
            return
        w, h = self.screen_size()
        fps = int(self.cfg["fps"])
        progress = Adw.Toast(title="Downloading the video…", timeout=0)
        self.toasts.add_toast(progress)

        def downloaded(ok, result):
            if not ok:
                progress.dismiss()
                self.toast(f"Download failed: {result}")
                return
            self.refresh_library()
            media.probe(result, lambda info: probed(result, info))

        def probed(path, info):
            if not (info and media.needs_optimizing(info, w, h, fps)
                    and media.have_ffmpeg()):
                progress.dismiss()
                self.toast("Video added to the library")
                return
            progress.set_title("Optimizing for your graphics card…")
            media.optimize(path, w, h, fps, lambda ok, res: optimized(path, ok, res))

        def optimized(original, ok, result):
            progress.dismiss()
            if ok:
                # Keep only the optimized version.
                Path(original).unlink(missing_ok=True)
                self.toast("Video downloaded and optimized")
            else:
                self.toast(f"Video added, but optimization failed: {result}")
            self.refresh_library()

        media.download(url, h, downloaded)

    # ---------------------------------------------------- config changed elsewhere

    def _watch_config(self):
        # The Quick Settings button can turn the wallpaper on or off.
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self._config_monitor = Gio.File.new_for_path(str(config.CONFIG_DIR)).monitor_directory(
            Gio.FileMonitorFlags.WATCH_MOVES, None)
        self._config_monitor.connect("changed", self._on_config_file_changed)

    def _on_config_file_changed(self, _monitor, file, other, _event):
        names = {f.get_basename() for f in (file, other) if f}
        if config.CONFIG_FILE.name not in names:
            return
        enabled = config.load()["enabled"]
        if enabled != self.cfg["enabled"]:
            self.cfg["enabled"] = enabled
            self._syncing = True
            self.enabled_row.set_active(enabled)
            self._syncing = False

    # --------------------------------------------------------------- activation

    def _on_enabled(self, row, _pspec):
        if self._syncing:
            return
        active = row.get_active()
        if active and not self.cfg["video"]:
            self.toast("Pick a video from the library first")
            row.set_active(False)
            return
        self._set("enabled", active)
        if active:
            self._apply_static()
        else:
            self._restore_static()

    def _bg_settings(self):
        source = Gio.SettingsSchemaSource.get_default()
        if source and source.lookup("org.gnome.desktop.background", True):
            return Gio.Settings(schema_id="org.gnome.desktop.background")
        return None

    def _apply_static(self):
        settings = self._bg_settings()
        if not (settings and self.cfg["sync_static"] and self.cfg["video"]
                and media.have_ffmpeg()):
            return

        def done(image):
            if not image:
                return
            if self.cfg["previous_background"] is None:
                current = settings.get_string("picture-uri")
                if "/animwall/" not in current:
                    self.cfg["previous_background"] = {
                        "picture-uri": current,
                        "picture-uri-dark": settings.get_string("picture-uri-dark"),
                    }
                    self._save()
            uri = GLib.filename_to_uri(image, None)
            settings.set_string("picture-uri", uri)
            settings.set_string("picture-uri-dark", uri)

        media.still_frame(self.cfg["video"], done)

    def _restore_static(self):
        settings = self._bg_settings()
        prev = self.cfg["previous_background"]
        if settings and prev:
            for key, value in prev.items():
                settings.set_string(key, value)
            self.cfg["previous_background"] = None
            self._save()

    # ---------------------------------------------------------- GNOME extension

    def _watch_extension(self):
        try:
            self.shell = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
                "org.gnome.Shell.Extensions", "/org/gnome/Shell/Extensions",
                "org.gnome.Shell.Extensions", None)
            self.shell.connect("g-signal", lambda *_: self._check_extension())
        except GLib.Error:
            self.shell = None
        self._check_extension()

    def _check_extension(self):
        self._banner_action = None
        if self.shell is None:
            self._banner("AnimWall needs GNOME Shell (extension).", None)
            return
        try:
            info = self.shell.call_sync("GetExtensionInfo",
                                        GLib.Variant("(s)", (config.EXTENSION_UUID,)),
                                        Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        except GLib.Error:
            info = {}
        installed = (Path(GLib.get_user_data_dir()) / "gnome-shell/extensions"
                     / config.EXTENSION_UUID).is_dir()
        state = int(info.get("state", 0)) if info else 0

        if not info:
            if installed:
                self._banner("Extension installed: log out and back in so GNOME "
                             "loads it.", None)
            else:
                self._banner("The AnimWall GNOME extension is not installed "
                             "(run install.sh).", None)
        elif state == EXT_STATE_ACTIVE:
            self.banner.set_revealed(False)
        elif state in (EXT_STATE_ERROR, EXT_STATE_OUT_OF_DATE):
            self._banner(f"Extension error: {info.get('error', 'GNOME version')}",
                         None)
        else:
            self._banner("The AnimWall extension is disabled.", "Enable")
            self._banner_action = "enable"

    def _banner(self, text, button):
        self.banner.set_title(text)
        self.banner.set_button_label(button)
        self.banner.set_revealed(True)

    def _on_banner_button(self, _banner):
        if self._banner_action == "enable" and self.shell:
            try:
                self.shell.call_sync("EnableExtension",
                                     GLib.Variant("(s)", (config.EXTENSION_UUID,)),
                                     Gio.DBusCallFlags.NONE, 5000, None)
            except GLib.Error as e:
                self.toast(f"Could not enable: {e.message}")
            self._check_extension()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=config.APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        Gtk.Window.set_default_icon_name(config.APP_ID)
        win = self.props.active_window or MainWindow(self)
        win.present()


def main():
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
