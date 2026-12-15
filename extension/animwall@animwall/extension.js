// AnimWall — GNOME Shell extension.
//
// On GNOME Wayland an application cannot put itself behind the other
// windows. This extension starts the renderer (animwall-renderer) as a
// trusted Wayland client, turns its windows into "desktop" windows (always
// below, on every workspace, hidden from Alt+Tab and the overview) and
// tells it which screens are hidden so the GPU does not work for nothing.
// It also adds an "Animated wallpaper" button to Quick Settings, keyboard
// shortcuts, live video in the overview and the parallax effect.
//
// Works on GNOME 45 to 51: mutter changed its Wayland client API in
// GNOME 49, both variants are handled (see _spawn and _placeWindow).

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {LiveBackgrounds} from './liveBackground.js';
import {Parallax} from './parallax.js';
import {AnimWallIndicator} from './quickToggle.js';

const CONFIG_NAME = 'config.json';
const APP_ID = 'app.animwall.AnimWall.desktop';
// Config fields that require restarting the renderer.
const RENDER_KEYS = ['enabled', 'video', 'fps', 'scale', 'pause_on_battery',
    'hw_decode', 'fade', 'sync_static', 'monitor_videos', 'speed',
    'random_start', 'dim', 'night_video', 'night_start', 'day_start'];
const TITLE_RE = /^animwall-(\d+)$/;
const MAX_CRASHES = 3;
const CRASH_WINDOW_US = 60 * GLib.USEC_PER_SEC;

function log(...args) {
    console.log('[AnimWall]', ...args);
}

export default class AnimWallExtension extends Extension {
    enable() {
        this._configDir = Gio.File.new_for_path(
            GLib.build_filenamev([GLib.get_user_config_dir(), 'animwall']));
        this._config = {};
        this._renderKey = null;
        this._client = null;
        this._proc = null;
        this._stdin = null;
        this._lastPause = null;
        this._crashes = [];
        this._pending = new Map();
        this._killTimeouts = new Set();
        this._cancellable = new Gio.Cancellable();
        this._gameMode = null;
        this._windows = new Map(); // screen → renderer window
        this._live = null;
        this._parallax = null;
        this._manualPause = false;

        this._indicator = new AnimWallIndicator(this);
        const quickSettings = Main.panel.statusArea.quickSettings;
        if (quickSettings.addExternalIndicator) {
            quickSettings.addExternalIndicator(this._indicator);
        } else {
            // GNOME 45
            quickSettings._indicators.insert_child_at_index(this._indicator, 0);
            quickSettings._addItems(this._indicator.quickSettingsItems);
        }

        this._addKeybindings();
        this._watchConfig();
        this._watchWindows();
        this._watchGameMode();
        this._reloadConfig();
    }

    disable() {
        this._cancellable.cancel();
        this._configMonitor?.cancel();
        this._configMonitor = null;
        for (const id of this._pending.values())
            GLib.source_remove(id);
        this._pending.clear();

        global.display.disconnectObject(this);
        global.window_manager.disconnectObject(this);
        global.workspace_manager.disconnectObject(this);
        Main.overview.disconnectObject(this);
        Main.layoutManager.disconnectObject(this);
        Main.screenShield?.disconnectObject(this);
        this._gameMode?.disconnectObject(this);
        this._gameMode = null;

        this._removeKeybindings();
        this._indicator.destroy();
        this._indicator = null;

        this._stopRenderer();
        this._live?.destroy();
        this._live = null;
        this._parallax?.destroy();
        this._parallax = null;
    }

    // ---------------------------------------------------------------- helpers

    _later(key, ms, fn) {
        // Collapses bursts of events into a single call.
        if (this._pending.has(key))
            return;
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._pending.delete(key);
            fn();
            return GLib.SOURCE_REMOVE;
        });
        this._pending.set(key, id);
    }

    _rendererPath() {
        const candidates = [
            GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'animwall-renderer']),
            GLib.find_program_in_path('animwall-renderer'),
        ];
        return candidates.find(p => p && GLib.file_test(p, GLib.FileTest.IS_EXECUTABLE)) ?? null;
    }

    // ----------------------------------------------------------- configuration

    _watchConfig() {
        try {
            this._configDir.make_directory_with_parents(null);
        } catch (e) {
            if (!e.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.EXISTS))
                log('cannot create the config folder:', e.message);
        }
        this._configMonitor = this._configDir.monitor_directory(
            Gio.FileMonitorFlags.WATCH_MOVES, null);
        this._configMonitor.connect('changed', (_m, file, other) => {
            if (file?.get_basename() === CONFIG_NAME || other?.get_basename() === CONFIG_NAME)
                this._later('_configTimeout', 300, () => this._reloadConfig());
        });
    }

    _readConfig() {
        try {
            const [, bytes] = this._configDir.get_child(CONFIG_NAME).load_contents(null);
            const cfg = JSON.parse(new TextDecoder().decode(bytes));
            return cfg && typeof cfg === 'object' ? cfg : {};
        } catch (e) {
            if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.NOT_FOUND))
                log('unreadable config:', e.message);
            return {};
        }
    }

    _reloadConfig() {
        const cfg = this._readConfig();
        this._config = cfg;
        this._indicator.sync(cfg, this._playlistActive(), this._manualPause);
        this._syncEffects();

        const key = this._renderKeyOf(cfg);
        if (key !== this._renderKey) {
            this._renderKey = key;
            this._crashes = [];
            this._restartRenderer();
        } else {
            this._updatePause();
        }
    }

    _syncEffects() {
        // Live overview video and parallax: turned on or off on the fly,
        // without restarting the renderer.
        const running = !!(this._config.enabled && this._config.video);
        const wantLive = running && (this._config.live_overview ?? true);
        const wantParallax = running && (this._config.parallax ?? true);

        if (wantLive && !this._live) {
            try {
                this._live = new LiveBackgrounds();
            } catch (e) {
                log('live overview video unavailable:', e.message);
            }
        } else if (!wantLive && this._live) {
            this._live.destroy();
            this._live = null;
        }
        if (wantParallax && !this._parallax)
            this._parallax = new Parallax();
        else if (!wantParallax && this._parallax) {
            this._parallax.destroy();
            this._parallax = null;
        }
        for (const [index, win] of this._windows)
            this._attachEffects(index, win);
    }

    _attachEffects(index, win) {
        const actor = win?.get_compositor_private() ?? null;
        this._live?.setSource(index, actor);
        this._parallax?.setActor(index, actor);
    }

    _renderKeyOf(cfg) {
        // The playlist only requires a restart when it is in use.
        const playlist = (cfg.playlist_interval ?? 0) > 0
            ? [cfg.playlist, cfg.playlist_interval, cfg.playlist_shuffle] : null;
        return JSON.stringify([...RENDER_KEYS.map(k => cfg[k]), playlist]);
    }

    _playlistActive() {
        const cfg = this._config;
        return (cfg.playlist_interval ?? 0) > 0 && (cfg.playlist ?? []).length > 1;
    }

    // Called by the Quick Settings button.
    setEnabled(enabled) {
        const cfg = this._readConfig();
        if (enabled && !cfg.video) {
            this.openApp();
            return;
        }
        cfg.enabled = enabled;
        try {
            // replace_contents writes a temporary file then renames it: the
            // app never reads a half-written file.
            this._configDir.get_child(CONFIG_NAME).replace_contents(
                new TextEncoder().encode(JSON.stringify(cfg, null, 2)),
                null, false, Gio.FileCreateFlags.REPLACE_DESTINATION, null);
        } catch (e) {
            log('cannot write the config:', e.message);
        }
    }

    openApp() {
        Shell.AppSystem.get_default().lookup_app(APP_ID)?.activate();
    }

    nextVideo() {
        this._send('next');
    }

    // Manual pause (Quick Settings menu or Super+Alt+P), not saved: a new
    // session always starts playing.
    get manualPause() {
        return this._manualPause;
    }

    togglePause() {
        this._manualPause = !this._manualPause;
        this._indicator?.sync(this._config, this._playlistActive(), this._manualPause);
        this._updatePause();
    }

    _addKeybindings() {
        this._settings = this.getSettings();
        const modes = Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW;
        Main.wm.addKeybinding('next-video', this._settings,
            Meta.KeyBindingFlags.NONE, modes, () => this.nextVideo());
        Main.wm.addKeybinding('toggle-pause', this._settings,
            Meta.KeyBindingFlags.NONE, modes, () => this.togglePause());
    }

    _removeKeybindings() {
        Main.wm.removeKeybinding('next-video');
        Main.wm.removeKeybinding('toggle-pause');
        this._settings = null;
    }

    // ---------------------------------------------------------------- renderer

    _restartRenderer() {
        this._stopRenderer();
        if (!this._config.enabled || !this._config.video)
            return;

        const path = this._rendererPath();
        if (!path) {
            log('animwall-renderer introuvable, lancez install.sh');
            return;
        }

        // +1 in height: see _placeWindow (the window overflows 1 pixel at the top).
        const sizes = Main.layoutManager.monitors.map(m => `${m.width}x${m.height + 1}`);
        const argv = [path, '--monitors', sizes.join(',')];
        // Per-screen videos: the app stores them by connector (HDMI-1…),
        // the renderer expects screen numbers.
        const monitorManager = global.backend.get_monitor_manager();
        for (const [connector, video] of Object.entries(this._config.monitor_videos ?? {})) {
            const index = monitorManager.get_monitor_for_connector(connector);
            if (index >= 0 && video)
                argv.push('--video-for', `${index}=${video}`);
        }

        let client, proc;
        try {
            [client, proc] = this._spawn(argv);
        } catch (e) {
            log('cannot start the renderer:', e.message);
            return;
        }
        this._client = client;
        this._proc = proc;
        this._stdin = proc.get_stdin_pipe();
        this._lastPause = null;
        log(`renderer started (pid ${proc.get_identifier()}, screens ${sizes.join(', ')})`);

        proc.wait_async(null, () => {
            if (this._proc !== proc)
                return; // stopped on purpose
            this._client = this._proc = this._stdin = null;
            const now = GLib.get_monotonic_time();
            this._crashes = this._crashes.filter(t => now - t < CRASH_WINDOW_US);
            this._crashes.push(now);
            if (this._crashes.length > MAX_CRASHES) {
                log('the renderer keeps crashing, giving up (see journalctl)');
                return;
            }
            log('the renderer stopped, restarting');
            this._later('_respawnTimeout', 1000, () => this._restartRenderer());
        });

        // The renderer may already have opened its windows.
        for (const actor of global.get_window_actors())
            this._maybeAdopt(actor.meta_window);
        this._updatePause();
    }

    _spawn(argv) {
        const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.STDIN_PIPE});
        if (Meta.WaylandClient.new_subprocess) {
            // GNOME 49 and later
            const client = Meta.WaylandClient.new_subprocess(global.context, launcher, argv);
            return [client, client.get_subprocess()];
        }
        // GNOME 45 to 48
        const client = Meta.WaylandClient.new(global.context, launcher);
        return [client, client.spawnv(global.display, argv)];
    }

    _stopRenderer() {
        this._live?.clearSources();
        for (const index of this._windows.keys())
            this._parallax?.setActor(index, null);
        this._windows.clear();
        const proc = this._proc;
        this._client = this._proc = null;
        if (this._stdin) {
            try {
                this._stdin.write_all(new TextEncoder().encode('quit\n'), null);
                this._stdin.close(null);
            } catch (e) {
                // already closed
            }
            this._stdin = null;
        }
        if (proc) {
            // Give the renderer one second to stop cleanly.
            const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1000, () => {
                this._killTimeouts.delete(id);
                proc.force_exit();
                return GLib.SOURCE_REMOVE;
            });
            this._killTimeouts.add(id);
            proc.wait_async(null, () => {
                if (this._killTimeouts.delete(id))
                    GLib.source_remove(id);
            });
        }
    }

    _send(cmd) {
        if (!this._stdin)
            return;
        try {
            this._stdin.write_all(new TextEncoder().encode(`${cmd}\n`), null);
            this._stdin.flush(null);
        } catch (e) {
            log('cannot send command:', e.message);
        }
    }

    // --------------------------------------------------------- renderer windows

    _isOurs(win) {
        return !!(this._client && win && this._client.owns_window(win));
    }

    _maybeAdopt(win) {
        if (!this._isOurs(win) || win._animwallAdopted)
            return;
        win._animwallAdopted = true;
        // The title (which gives the screen) may arrive after creation.
        win.connectObject('notify::title', () => this._placeWindow(win), this);
        win.connectObject('position-changed', () => this._later(`_place${win.get_id()}`, 50,
            () => this._placeWindow(win)), this);
        win.connectObject('size-changed', () => this._later(`_place${win.get_id()}`, 50,
            () => this._placeWindow(win)), this);
        win.connectObject('unmanaged', () => {
            win.disconnectObject(this);
            for (const [index, w] of this._windows) {
                if (w === win) {
                    this._windows.delete(index);
                    this._attachEffects(index, null);
                }
            }
        }, this);
        this._placeWindow(win);
    }

    _placeWindow(win) {
        if (!this._isOurs(win))
            return;
        const m = TITLE_RE.exec(win.get_title() ?? '');
        if (!m)
            return;
        const index = Math.min(Number(m[1]), global.display.get_n_monitors() - 1);

        if (win.get_window_type() !== Meta.WindowType.DESKTOP) {
            if (win.set_type)
                win.set_type(Meta.WindowType.DESKTOP); // GNOME 49+
            else
                this._client.make_desktop(win);
        }
        if (!win.is_skip_taskbar()) {
            if (win.hide_from_window_list)
                win.hide_from_window_list(); // GNOME 49+
            else
                this._client.hide_from_window_list(win);
        }
        if (!win.is_on_all_workspaces())
            win.stick();

        // The window overflows the screen by 1 pixel at the top (hidden under
        // the top bar). If it covered the screen exactly, mutter would pick
        // it for "direct scanout" when no other window is open: it would
        // send the video straight to the screen without compositing the
        // rest, and the top bar and dock would disappear.
        const geo = global.display.get_monitor_geometry(index);
        const y = geo.y - 1;
        const height = geo.height + 1;
        const rect = win.get_frame_rect();
        if (rect.x !== geo.x || rect.y !== y ||
            rect.width !== geo.width || rect.height !== height)
            win.move_resize_frame(false, geo.x, y, geo.width, height);
        win.lower();

        if (this._windows.get(index) !== win) {
            this._windows.set(index, win);
            this._attachEffects(index, win);
        }
    }

    // --------------------------------------------------------------- auto pause

    _watchWindows() {
        const schedule = () => this._later('_pauseTimeout', 150, () => this._updatePause());
        this._schedulePause = schedule;

        global.display.connectObject(
            'window-created', (_d, win) => {
                this._maybeAdopt(win);
                schedule();
            },
            'notify::focus-window', () => this._dropFocus(),
            'restacked', schedule,
            'in-fullscreen-changed', schedule,
            this);
        global.window_manager.connectObject(
            'size-changed', schedule,
            'minimize', schedule,
            'unminimize', schedule,
            'map', schedule,
            'destroy', schedule,
            'switch-workspace', schedule,
            this);
        global.workspace_manager.connectObject(
            'active-workspace-changed', schedule, this);
        Main.overview.connectObject(
            'showing', schedule,
            'hidden', schedule,
            this);
        Main.screenShield?.connectObject('active-changed', schedule, this);
        Main.layoutManager.connectObject('monitors-changed', () => {
            this._later('_monitorsTimeout', 500, () => this._restartRenderer());
        }, this);
    }

    _watchGameMode() {
        // GameMode (Feral) counts running games. If it is not installed, the
        // proxy has no owner and ClientCount is 0.
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, null,
            'com.feralinteractive.GameMode', '/com/feralinteractive/GameMode',
            'com.feralinteractive.GameMode', this._cancellable,
            (_o, res) => {
                try {
                    this._gameMode = Gio.DBusProxy.new_for_bus_finish(res);
                } catch (e) {
                    return; // cancelled (extension disabled) or no bus
                }
                this._gameMode.connectObject(
                    'g-properties-changed', this._schedulePause,
                    'g-signal', this._schedulePause,
                    'notify::g-name-owner', this._schedulePause,
                    this);
                this._schedulePause();
            });
    }

    _dropFocus() {
        // With no other window, mutter focuses the "desktop" window: the top
        // bar would then show "python3 — animwall-0".
        if (this._isOurs(global.display.focus_window))
            global.display.unset_input_focus(global.get_current_time());
    }

    _gameRunning() {
        if (!(this._config.pause_gamemode ?? true) || !this._gameMode?.g_name_owner)
            return false;
        const count = this._gameMode.get_cached_property('ClientCount');
        return (count?.unpack() ?? 0) > 0;
    }

    _pauseAppOpen() {
        // Steam game, video call…: pause while the app is open, even
        // minimized (a call keeps going in the background).
        const patterns = (this._config.pause_apps ?? [])
            .map(p => String(p).trim().toLowerCase()).filter(Boolean);
        if (!patterns.length)
            return false;
        const tracker = Shell.WindowTracker.get_default();
        for (const actor of global.get_window_actors()) {
            const win = actor.meta_window;
            if (!win || this._isOurs(win))
                continue;
            const ids = [
                win.get_wm_class(),
                win.get_wm_class_instance(),
                win.get_gtk_application_id(),
                win.get_sandboxed_app_id(),
                tracker.get_window_app(win)?.get_id(),
            ].filter(Boolean).map(s => s.toLowerCase());
            if (patterns.some(p => ids.some(id => id.includes(p))))
                return true;
        }
        return false;
    }

    _coveredMonitors() {
        // Screens where the wallpaper is not visible: their video pauses.
        const n = global.display.get_n_monitors();
        const all = new Set(Array.from({length: n}, (_, i) => i));

        if (Main.screenShield?.active || this._manualPause)
            return all;
        // Overview: the video is copied there live, so it must play
        // (otherwise the still image shows and decoding is useless).
        if (Main.overview.visible) {
            const live = this._live && (this._config.live_overview ?? true);
            return live && !this._gameRunning() && !this._pauseAppOpen()
                ? new Set() : all;
        }
        if (this._gameRunning() || this._pauseAppOpen())
            return all;

        const mode = this._config.pause_mode ?? 'maximized';
        const covered = new Set();
        if (mode === 'never')
            return covered;

        const workspace = global.workspace_manager.get_active_workspace();
        for (const actor of global.get_window_actors()) {
            const win = actor.meta_window;
            if (!win || this._isOurs(win) || win.minimized || win.is_hidden())
                continue;
            if (win.get_window_type() !== Meta.WindowType.NORMAL)
                continue;
            if (!win.located_on_workspace(workspace))
                continue;
            if (win.is_fullscreen() || (mode === 'maximized' && win.is_maximized()))
                covered.add(win.get_monitor());
        }
        return covered;
    }

    _updatePause() {
        if (!this._proc)
            return;
        const covered = this._coveredMonitors();
        this._parallax?.setCovered(Main.overview.visible
            ? new Set(Array.from({length: global.display.get_n_monitors()}, (_, i) => i))
            : covered);
        const cmd = `covered ${[...covered].sort().join(',')}`;
        if (cmd === this._lastPause)
            return;
        this._lastPause = cmd;
        this._send(cmd);
    }
}
