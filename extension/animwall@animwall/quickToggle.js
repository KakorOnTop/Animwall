// "Animated wallpaper" button in Quick Settings (top-right menu).

import GObject from 'gi://GObject';

import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {QuickMenuToggle, SystemIndicator} from 'resource:///org/gnome/shell/ui/quickSettings.js';

const ICON = 'video-display-symbolic';

function videoName(path) {
    if (!path)
        return 'No video';
    return path.split('/').pop().replace(/\.[^.]+$/, '');
}

const AnimWallToggle = GObject.registerClass(
class AnimWallToggle extends QuickMenuToggle {
    constructor(ext) {
        super({
            title: 'Animated wallpaper',
            iconName: ICON,
            toggleMode: false,
        });
        this._ext = ext;

        // A click writes the config; the toggle updates when the extension
        // reloads the file (sync), so it always agrees with the app.
        this.connect('clicked', () => this._ext.setEnabled(!this.checked));

        this.menu.setHeader(ICON, 'AnimWall');
        this._pause = new PopupMenu.PopupMenuItem('Pause');
        this._pause.connect('activate', () => this._ext.togglePause());
        this.menu.addMenuItem(this._pause);
        this._next = new PopupMenu.PopupMenuItem('Next video');
        this._next.connect('activate', () => this._ext.nextVideo());
        this.menu.addMenuItem(this._next);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        const open = new PopupMenu.PopupMenuItem('Open AnimWall');
        open.connect('activate', () => this._ext.openApp());
        this.menu.addMenuItem(open);
    }

    sync(cfg, playlistActive, paused) {
        const checked = !!(cfg.enabled && cfg.video);
        const name = videoName(cfg.video);
        let subtitle = playlistActive ? 'Playlist' : name;
        if (checked && paused)
            subtitle = 'Paused';
        this.set({checked, subtitle});
        this.menu.setHeader(ICON, 'AnimWall', checked ? name : 'Off');
        this._pause.label.text = paused ? 'Resume' : 'Pause';
        this._pause.visible = checked;
        this._next.visible = checked && playlistActive;
    }
});

export const AnimWallIndicator = GObject.registerClass(
class AnimWallIndicator extends SystemIndicator {
    constructor(ext) {
        super();
        this.toggle = new AnimWallToggle(ext);
        this.quickSettingsItems.push(this.toggle);
    }

    sync(cfg, playlistActive, paused) {
        this.toggle.sync(cfg, playlistActive, paused);
    }

    destroy() {
        this.quickSettingsItems.forEach(item => item.destroy());
        super.destroy();
    }
});
