// Parallax effect: the wallpaper moves slightly with the mouse and slides
// when you switch workspaces, as if it were further away than the windows.
//
// The video window is scaled up a little (MARGIN on each side) then shifted
// with a Clutter translation. Nothing is recomputed by the renderer: only
// the compositor moves the image. When the mouse does not move, there is
// no animation and therefore no work.

import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';

const MARGIN = 0.02;          // 2% overflow on each side
const POINTER_SHARE = 0.55;   // share of the overflow given to the mouse
const WORKSPACE_SHARE = 0.45; // share given to the workspace
const POLL_MS = 50;
const FOLLOW_MS = 700;

export class Parallax {
    constructor() {
        this._actors = new Map(); // screen → renderer window actor
        this._last = new Map();
        this._paused = new Set();
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, POLL_MS, () => {
            this._update();
            return GLib.SOURCE_CONTINUE;
        });
        global.workspace_manager.connectObject(
            'active-workspace-changed', () => this._update(), this);
    }

    destroy() {
        GLib.source_remove(this._timer);
        global.workspace_manager.disconnectObject(this);
        for (const index of [...this._actors.keys()])
            this.setActor(index, null);
    }

    setActor(index, actor) {
        const old = this._actors.get(index);
        if (old === actor)
            return;
        if (old) {
            old.remove_transition?.('translation-x');
            old.remove_transition?.('translation-y');
            old.set({scale_x: 1, scale_y: 1, translation_x: 0, translation_y: 0});
            this._actors.delete(index);
            this._last.delete(index);
        }
        if (actor) {
            actor.set_pivot_point(0.5, 0.5);
            actor.set_scale(1 + 2 * MARGIN, 1 + 2 * MARGIN);
            this._actors.set(index, actor);
            this._update();
        }
    }

    // Hidden screens: no point animating what nobody sees.
    setCovered(covered) {
        this._paused = covered;
    }

    _update() {
        if (!this._actors.size)
            return;
        const [px, py] = global.get_pointer();
        const wm = global.workspace_manager;
        const n = wm.get_n_workspaces();
        const ws = n > 1 ? (wm.get_active_workspace_index() / (n - 1)) * 2 - 1 : 0;

        for (const [index, actor] of this._actors) {
            if (this._paused.has(index))
                continue;
            const geo = global.display.get_monitor_geometry(index);
            const nx = clamp((px - geo.x - geo.width / 2) / (geo.width / 2));
            const ny = clamp((py - geo.y - geo.height / 2) / (geo.height / 2));
            // The background moves away from the mouse: it looks further away.
            const tx = -(nx * POINTER_SHARE + ws * WORKSPACE_SHARE) * MARGIN * geo.width;
            const ty = -ny * POINTER_SHARE * MARGIN * geo.height;

            const last = this._last.get(index);
            if (last && Math.abs(last[0] - tx) < 0.5 && Math.abs(last[1] - ty) < 0.5)
                continue;
            this._last.set(index, [tx, ty]);
            actor.ease({
                translation_x: tx,
                translation_y: ty,
                duration: FOLLOW_MS,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD,
            });
        }
    }
}

function clamp(v) {
    return Math.max(-1, Math.min(1, v));
}
