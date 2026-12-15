"""AnimWall graphical installer.

A thin layer over install.sh: the system status comes from
`install.sh --check` and the installation itself from
`install.sh --gui-backend`, whose output is shown live. The password (system
packages) is asked by pkexec.
"""

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"
LOGO = ROOT / "data" / "icons" / "app.animwall.AnimWall.svg"

CSS = """
window, .main { background: #000; color: #f2f2f2; }
.mono, .mono text { font-family: monospace; }
.title-hack { font-family: monospace; font-weight: 800; font-size: 26px;
              letter-spacing: 2px; color: #fff; }
.prompt { font-family: monospace; color: #00ff66; }
.subtitle-hack { font-family: monospace; color: #9a9a9a; }
.distro { font-family: monospace; font-size: 15px; font-weight: 700; color: #fff; }
.distro-box { border: 2px solid #00ff66; padding: 12px 14px; background: #031a0b; }
button.hack { font-family: monospace; font-weight: 800; letter-spacing: 1px;
              background: #fff; color: #000; border: 2px solid #fff;
              border-radius: 0; padding: 10px 22px; box-shadow: none; }
button.hack:hover { background: #000; color: #fff; }
button.hack:active, button.hack.done { background: #00ff66; color: #000;
              border-color: #00ff66; box-shadow: 0 0 18px alpha(#00ff66, 0.6); }
button.hack.ghost { background: #000; color: #fff; }
button.hack.ghost:hover { background: #fff; color: #000; }
button.hack.ghost:active { background: #00ff66; color: #000; border-color: #00ff66; }
button.hack:disabled { background: #222; color: #666; border-color: #333; }
.log { background: #050505; color: #00ff66; border: 1px solid #1f1f1f; }
.log text { background: #050505; color: #00ff66; }
.ok { color: #00ff66; } .bad { color: #ff4d4d; } .warn { color: #ffcc00; }
list.boxed-list { background: #0b0b0b; border: 1px solid #262626; }
"""


class InstallerWindow(Adw.ApplicationWindow):
    def __init__(self, app, start_mode):
        super().__init__(application=app, title="Install AnimWall")
        self.set_default_size(640, 760)
        self.proc = None
        self._keep_status = False

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.Label(label="animwall://installer", css_classes=["prompt"]))
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_top=24, margin_bottom=24, margin_start=24, margin_end=24)
        box.add_css_class("main")
        scroll.set_child(box)
        toolbar.set_content(scroll)
        self.set_content(toolbar)

        title = Gtk.Box(spacing=16)
        if LOGO.exists():
            title.append(Gtk.Image(file=str(LOGO), pixel_size=64))
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        words.append(Gtk.Label(label="ANIMWALL", xalign=0, css_classes=["title-hack"]))
        words.append(Gtk.Label(
            label="> animated wallpapers for GNOME, light on the GPU_",
            xalign=0, wrap=True, css_classes=["prompt"]))
        title.append(words)
        box.append(title)

        # Detected distribution, shown prominently.
        self.distro_box = Gtk.Box(spacing=14, css_classes=["distro-box"])
        self.distro_icon = Gtk.Image(icon_name="computer-symbolic", pixel_size=40)
        self.distro_box.append(self.distro_icon)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        texts.append(Gtk.Label(label="DETECTED SYSTEM", xalign=0, css_classes=["prompt"]))
        self.distro_label = Gtk.Label(label="…", xalign=0, wrap=True, css_classes=["distro"])
        texts.append(self.distro_label)
        self.distro_box.append(texts)
        box.append(self.distro_box)

        self.system = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                  css_classes=["boxed-list"])
        box.append(self._section("SYSTEM"))
        box.append(self.system)
        self.deps = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                css_classes=["boxed-list"])
        box.append(self._section("DEPENDENCIES"))
        box.append(self.deps)

        self.with_deps = Gtk.CheckButton(
            label="Also install missing packages (asks for your password)",
            active=True)
        box.append(self.with_deps)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.START)
        self.install_btn = Gtk.Button(label="[ INSTALL ]", css_classes=["hack"])
        self.install_btn.connect("clicked", lambda *_: self._run(remove=False))
        self.remove_btn = Gtk.Button(label="[ UNINSTALL ]", css_classes=["hack", "ghost"])
        self.remove_btn.connect("clicked", lambda *_: self._run(remove=True))
        buttons.append(self.install_btn)
        buttons.append(self.remove_btn)
        box.append(buttons)

        self.status = Gtk.Label(xalign=0, wrap=True, css_classes=["subtitle-hack"])
        box.append(self.status)

        self.logout_btn = Gtk.Button(label="[ LOG OUT NOW ]",
                                     css_classes=["hack"], visible=False,
                                     halign=Gtk.Align.START)
        self.logout_btn.connect("clicked", self._logout)
        box.append(self.logout_btn)

        expander = Gtk.Expander(label="Log", css_classes=["mono"])
        self.log = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["log"],
                                top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
        log_scroll = Gtk.ScrolledWindow(min_content_height=220, child=self.log)
        expander.set_child(log_scroll)
        self.expander = expander
        box.append(expander)

        (self.remove_btn if start_mode == "remove" else self.install_btn).grab_focus()
        self._check()

    @staticmethod
    def _section(text):
        return Gtk.Label(label=f"// {text}", xalign=0, css_classes=["prompt"])

    # ------------------------------------------------------------------ check

    def _check(self, keep_status=False):
        self._keep_status = keep_status
        for lb in (self.system, self.deps):
            lb.remove_all()
        if not keep_status:
            self.status.set_label("scanning the system…")
        proc = Gio.Subprocess.new(["bash", str(SCRIPT), "--check"],
                                  Gio.SubprocessFlags.STDOUT_PIPE)
        proc.communicate_utf8_async(None, None, self._on_check)

    def _on_check(self, proc, res):
        try:
            _, out, _ = proc.communicate_utf8_finish(res)
        except GLib.Error as e:
            self.status.set_label(f"scan failed: {e.message}")
            return
        info = {}
        missing_required = False
        for line in (out or "").splitlines():
            parts = line.split("|")
            if parts[0] == "INFO" and len(parts) == 3:
                info[parts[1]] = parts[2]
            elif parts[0] == "CHECK" and len(parts) == 5:
                _, _name, state, level, label = parts
                if state == "ok":
                    kind, text = "ok", "present"
                elif level == "required":
                    kind, text = "bad", "missing (required)"
                    missing_required = True
                else:
                    kind, text = "warn", "missing (optional)"
                self.deps.append(self._row(label, text, kind))

        self._show_distro(info)
        gnome = info.get("gnome", "missing")
        try:
            gnome_ok = int(gnome.split(".")[0]) >= 45
        except ValueError:
            gnome_ok = False
        self.system.append(self._row("Package manager", info.get("pm", "none"),
                                     "ok" if info.get("pm", "none") != "none" else "warn"))
        self.system.append(self._row("GNOME Shell", gnome, "ok" if gnome_ok else "bad"))
        session = info.get("session", "unknown")
        self.system.append(self._row("Session", session,
                                     "ok" if session == "wayland" else "bad"))
        if not self._keep_status:
            self.status.set_label(
                "required items are missing: keep the box checked"
                if missing_required else "ready to install")

    def _show_distro(self, info):
        name = info.get("distro", "unknown")
        family = info.get("family", "")
        self.distro_label.set_label(f"{name}\n{family}" if family else name)
        # The distribution's own logo (LOGO= in /etc/os-release), if the icon
        # theme has it.
        logo = info.get("logo", "")
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        for candidate in (logo, f"{logo}-symbolic", "distributor-logo"):
            if candidate and theme.has_icon(candidate):
                self.distro_icon.set_from_icon_name(candidate)
                break

    @staticmethod
    def _row(title, subtitle, kind):
        row = Adw.ActionRow(title=GLib.markup_escape_text(title),
                            subtitle=GLib.markup_escape_text(subtitle))
        icon = {"ok": "[ OK ]", "bad": "[ !! ]", "warn": "[ ?? ]"}[kind]
        row.add_prefix(Gtk.Label(label=icon, css_classes=["mono", kind]))
        return row

    # ------------------------------------------------------------ installation

    def _run(self, remove):
        if self.proc:
            return
        args = ["bash", str(SCRIPT), "--gui-backend"]
        if remove:
            args.append("--remove")
        elif not self.with_deps.get_active():
            args.append("--no-deps")
        self.log.get_buffer().set_text("")
        self.expander.set_expanded(True)
        for b in (self.install_btn, self.remove_btn):
            b.set_sensitive(False)
            b.remove_css_class("done")
        self.logout_btn.set_visible(False)
        self.status.set_label("uninstalling…" if remove else "installing…")

        self.proc = Gio.Subprocess.new(
            args, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
        stream = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line, remove)

    def _on_line(self, stream, res, remove):
        try:
            line, _ = stream.read_line_finish_utf8(res)
        except GLib.Error:
            line = None
        if line is None:
            self.proc.wait_async(None, self._on_done, remove)
            return
        if not line.startswith("RELOGIN|"):
            buf = self.log.get_buffer()
            buf.insert(buf.get_end_iter(), line + "\n")
            buf.place_cursor(buf.get_end_iter())
            self.log.scroll_to_mark(buf.get_insert(), 0, False, 0, 0)
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line, remove)

    def _on_done(self, proc, _res, remove):
        ok = proc.get_successful()
        self.proc = None
        for b in (self.install_btn, self.remove_btn):
            b.set_sensitive(True)
        done_btn = self.remove_btn if remove else self.install_btn
        if ok:
            done_btn.add_css_class("done")
            if remove:
                self.status.set_label("> AnimWall has been uninstalled.")
            else:
                self.status.set_label(
                    "> installation complete. Log out and back in so GNOME loads "
                    "the extension, then open \"AnimWall\".")
                self.logout_btn.set_visible(True)
        else:
            self.status.set_label("> failed: see the log below.")
        # Refresh the badges (packages may have been installed meanwhile).
        GLib.timeout_add(300, lambda: (self._check(keep_status=True), GLib.SOURCE_REMOVE)[1])

    def _logout(self, _btn):
        try:
            Gio.Subprocess.new(["gnome-session-quit", "--logout"], Gio.SubprocessFlags.NONE)
        except GLib.Error as e:
            self.status.set_label(f"cannot log out: {e.message}")


class InstallerApp(Adw.Application):
    def __init__(self, mode):
        super().__init__(application_id="app.animwall.Installer",
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.mode = mode

    def do_activate(self):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        InstallerWindow(self, self.mode).present()


def main():
    mode = "remove" if "--remove" in sys.argv else "install"
    return InstallerApp(mode).run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
