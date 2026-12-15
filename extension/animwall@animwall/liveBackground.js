// Live video in the Activities overview.
//
// GNOME draws the overview backgrounds (workspace previews, backdrop) with
// BackgroundManagers. We hook the creation of their actors to add a copy
// (Clutter.Clone) of the renderer window: no extra video is decoded, the
// compositor simply reuses the frame already on screen.
//
// The desktop background itself is left alone (the video window is already
// on top of it): only backgrounds inside the overview get a copy, so the
// video is never drawn twice.

import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Background from 'resource:///org/gnome/shell/ui/background.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

// GNOME 48 moved the GLSL snippet hook enum.
const FRAGMENT_HOOK = Shell.SnippetHook?.FRAGMENT ?? Cogl.SnippetHook.FRAGMENT;

// Rounds the corners like the workspace previews.
const RoundedCornersEffect = GObject.registerClass(
class RoundedCornersEffect extends Shell.GLSLEffect {
    vfunc_build_pipeline() {
        this.add_glsl_snippet(FRAGMENT_HOOK,
            'uniform vec2 size;\nuniform float radius;',
            `vec2 p = cogl_tex_coord0_in.xy * size;
             vec2 q = min(p, size - p);
             if (radius > 0.0 && q.x < radius && q.y < radius) {
                 float d = length(vec2(radius) - q);
                 cogl_color_out *= clamp(radius - d + 0.5, 0.0, 1.0);
             }`,
            false);
    }

    setShape(width, height, radius) {
        this.set_uniform_float(this.get_uniform_location('size'), 2, [width, height]);
        this.set_uniform_float(this.get_uniform_location('radius'), 1, [radius]);
        this.queue_repaint();
    }
});

class LiveCopy {
    constructor(manager, backgroundActor, monitorIndex) {
        this._manager = manager;
        this._bg = backgroundActor;
        this.monitorIndex = monitorIndex;

        // Container the size of the background, clipping what overflows.
        this._box = new Clutter.Actor({clip_to_allocation: true});
        this._box.add_constraint(new Clutter.BindConstraint({
            source: backgroundActor,
            coordinate: Clutter.BindCoordinate.SIZE,
        }));
        this._clone = new Clutter.Clone();
        this._box.add_child(this._clone);
        this._effect = new RoundedCornersEffect();
        this._box.add_effect(this._effect);
        backgroundActor.add_child(this._box);

        this._box.connect('notify::allocation', () => this._layout());
        backgroundActor.content?.connectObject?.(
            'notify::rounded-clip-radius', () => this._layout(), this);
        backgroundActor.connect('destroy', () => this._destroy());
        this.setSource(manager.sourceFor(monitorIndex));
    }

    setSource(windowActor) {
        this._clone.source = windowActor ?? null;
        this._box.visible = !!windowActor;
        this._layout();
    }

    _layout() {
        const {width, height} = this._box;
        const source = this._clone.source;
        if (!source || !width || !height)
            return;
        // The renderer window overflows by 1 pixel at the top (see
        // extension.js): shift the copy by as much, at the preview's scale.
        const geo = global.display.get_monitor_geometry(this.monitorIndex);
        const k = height / geo.height;
        this._clone.set_position(0, -k * (source.height - geo.height));
        this._clone.set_size(width, k * source.height);
        const radius = this._bg.content?.rounded_clip_radius ?? 0;
        this._effect.setShape(width, height, radius);
    }

    destroy() {
        this._bg.content?.disconnectObject?.(this);
        this._box.destroy();
        this._destroy();
    }

    _destroy() {
        this._bg._animwallCopy = null;
        this._manager.forget(this);
    }
}

export class LiveBackgrounds {
    constructor() {
        this._copies = new Set();
        this._watched = new Set(); // watched backgrounds (notify::mapped)
        this._sources = new Map(); // screen → renderer window actor
        this._original = Background.BackgroundManager.prototype._createBackgroundActor;

        const self = this;
        Background.BackgroundManager.prototype._createBackgroundActor = function (...args) {
            const actor = self._original.apply(this, args);
            try {
                self._watch(actor, this._monitorIndex);
            } catch (e) {
                console.error('[AnimWall] cannot add the live copy:', e);
            }
            return actor;
        };

        // Backgrounds that already exist (overview built at startup).
        this._walk(Main.layoutManager.overviewGroup);
    }

    destroy() {
        Background.BackgroundManager.prototype._createBackgroundActor = this._original;
        for (const actor of this._watched)
            actor.disconnectObject(this);
        this._watched.clear();
        for (const copy of [...this._copies])
            copy.destroy();
        this._copies.clear();
        this._sources.clear();
    }

    sourceFor(monitorIndex) {
        return this._sources.get(monitorIndex) ?? null;
    }

    setSource(monitorIndex, windowActor) {
        if (windowActor)
            this._sources.set(monitorIndex, windowActor);
        else
            this._sources.delete(monitorIndex);
        for (const copy of this._copies) {
            if (copy.monitorIndex === monitorIndex)
                copy.setSource(windowActor);
        }
    }

    clearSources() {
        for (const index of [...this._sources.keys()])
            this.setSource(index, null);
    }

    forget(copy) {
        this._copies.delete(copy);
    }

    _walk(actor) {
        for (const child of actor.get_children()) {
            if (child instanceof Meta.BackgroundActor)
                this._watch(child, child.monitor);
            else
                this._walk(child);
        }
    }

    _watch(actor, monitorIndex) {
        // The actor has no parent yet when created: wait until it is shown
        // to know whether it belongs to the overview.
        const check = () => {
            if (actor._animwallCopy || !actor.mapped)
                return;
            if (!Main.layoutManager.overviewGroup.contains(actor))
                return;
            actor._animwallCopy = new LiveCopy(this, actor, monitorIndex);
            this._copies.add(actor._animwallCopy);
        };
        this._watched.add(actor);
        actor.connectObject(
            'notify::mapped', check,
            'destroy', () => this._watched.delete(actor),
            this);
        check();
    }
}
