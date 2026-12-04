import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Slider} from 'resource:///org/gnome/shell/ui/slider.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const MIN_WATTS = 15;
const MAX_WATTS = 130;
const DEFAULT_WATTS = 55;
const APPLY_DELAY_MS = 350;

function findCommand(name, fallback) {
    return GLib.find_program_in_path(name) ?? fallback;
}

export default class GorgonHaloPowerExtension extends Extension {
    enable() {
        this._timeoutId = 0;
        this._updating = false;
        this._watts = DEFAULT_WATTS;
        this._active = true;

        this._gui = findCommand('gorgonhalopower', '/usr/local/bin/gorgonhalopower');
        this._ctl = findCommand('gorgonhalopowerctl', '/usr/local/bin/gorgonhalopowerctl');

        this._indicator = new PanelMenu.Button(0.0, 'Gorgon Halo Power', false);

        let iconName = 'ro.solitarium.GorgonHaloPower';
        try {
            if (!St.IconTheme.get_default().has_icon(iconName))
                iconName = 'applications-system-symbolic';
        } catch {
            // Keep the installed app icon.
        }
        this._indicator.add_child(new St.Icon({
            icon_name: iconName,
            style_class: 'system-status-icon',
        }));

        this._buildMenu();
        Main.panel.addToStatusArea(this.uuid, this._indicator);
        this._refresh();
    }

    disable() {
        this._active = false;
        if (this._timeoutId) {
            GLib.source_remove(this._timeoutId);
            this._timeoutId = 0;
        }
        this._indicator?.destroy();
        this._indicator = null;
        this._menu = null;
        this._slider = null;
        this._label = null;
    }

    _buildMenu() {
        this._menu = this._indicator.menu;

        const sliderItem = new PopupMenu.PopupBaseMenuItem({
            activate: false,
            style_class: 'gorgon-power-item',
        });
        const box = new St.BoxLayout({
            vertical: true,
            x_expand: true,
            style_class: 'gorgon-power-box',
        });
        this._label = new St.Label({
            text: `Power limit: ${this._watts} W`,
            style_class: 'gorgon-power-label',
        });
        this._slider = new Slider(this._wattsToSlider(this._watts));
        this._slider.accessible_name = 'Power limit';
        this._slider.connect('notify::value', () => this._onSliderChanged());
        this._slider.connect('drag-end', () => this._applyNow());
        box.add_child(this._label);
        box.add_child(this._slider);
        sliderItem.add_child(box);
        this._menu.addMenuItem(sliderItem);

        this._menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const open = new PopupMenu.PopupMenuItem('Open');
        open.connect('activate', () => this._spawn(this._gui));
        this._menu.addMenuItem(open);

        const close = new PopupMenu.PopupMenuItem('Close');
        close.connect('activate', () => this._spawn(this._ctl, 'close'));
        this._menu.addMenuItem(close);

        this._menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen)
                this._refresh();
        });
    }

    _wattsToSlider(watts) {
        return (watts - MIN_WATTS) / (MAX_WATTS - MIN_WATTS);
    }

    _sliderToWatts(value) {
        return Math.round(MIN_WATTS + value * (MAX_WATTS - MIN_WATTS));
    }

    _onSliderChanged() {
        if (this._updating || !this._label)
            return;
        this._watts = this._sliderToWatts(this._slider.value);
        this._label.text = `Power limit: ${this._watts} W`;

        if (this._timeoutId)
            GLib.source_remove(this._timeoutId);
        this._timeoutId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, APPLY_DELAY_MS, () => {
            this._timeoutId = 0;
            this._applyNow();
            return GLib.SOURCE_REMOVE;
        });
    }

    _applyNow() {
        if (this._timeoutId) {
            GLib.source_remove(this._timeoutId);
            this._timeoutId = 0;
        }
        this._spawn(this._ctl, 'set-watts', String(this._watts));
    }

    _refresh() {
        if (!this._active)
            return;
        try {
            const proc = Gio.Subprocess.new(
                [this._ctl, 'watts'],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
            );
            proc.communicate_utf8_async(null, null, (p, result) => {
                try {
                    const [, stdout] = p.communicate_utf8_finish(result);
                    const watts = parseInt(stdout.trim(), 10);
                    if (Number.isFinite(watts))
                        this._setWatts(watts);
                } catch {
                    // Leave the last known value in place.
                }
            });
        } catch {
            // The daemon or CLI may not be installed yet.
        }
    }

    _setWatts(watts) {
        this._updating = true;
        this._watts = Math.max(MIN_WATTS, Math.min(MAX_WATTS, watts));
        if (this._slider)
            this._slider.value = this._wattsToSlider(this._watts);
        if (this._label)
            this._label.text = `Power limit: ${this._watts} W`;
        this._updating = false;
    }

    _spawn(...args) {
        try {
            Gio.Subprocess.new(args, Gio.SubprocessFlags.NONE);
        } catch (e) {
            logError(e);
        }
    }
}
