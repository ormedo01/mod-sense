import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import St from 'gi://St';
import Clutter from 'gi://Clutter';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

function fmtRate(kbs) {
    const v = Number(kbs || 0);
    return v >= 1024 ? `${(v / 1024).toFixed(1)} MB/s` : `${v.toFixed(1)} KB/s`;
}

export default class ModSenseExtension extends Extension {
    enable() {
        this._indicator = new PanelMenu.Button(0.0, this.metadata.name, false);
        this._panelLbl = new St.Label({
            text: '⚡ Mod Sense',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'ms-gnome-panel-label',
        });
        this._indicator.add_child(this._panelLbl);

        this._buildMenu();
        Main.panel.addToStatusArea(this.uuid, this._indicator);

        this._refresh();
        this._timerId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 2, () => {
            this._refresh();
            return GLib.SOURCE_CONTINUE;
        });
    }

    disable() {
        if (this._timerId) {
            GLib.source_remove(this._timerId);
            this._timerId = null;
        }
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
    }

    _statePath() {
        const xdgData = GLib.get_user_data_dir();
        return GLib.build_filenamev([xdgData, 'mod-sense', 'widget_state.json']);
    }

    _ctlPath() {
        const localCtl = GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'mod-sense-ctl']);
        if (GLib.file_test(localCtl, GLib.FileTest.IS_EXECUTABLE))
            return localCtl;
        return 'mod-sense-ctl';
    }

    _runCtl(args, cb = null) {
        try {
            const proc = Gio.Subprocess.new(
                [this._ctlPath(), ...args],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
            );
            proc.communicate_utf8_async(null, null, (p, res) => {
                try {
                    const [ok, stdout] = p.communicate_utf8_finish(res);
                    if (ok && cb)
                        cb(stdout);
                } catch (_e) {}
            });
        } catch (_e) {}
    }

    _makeCard(titleText) {
        const card = new St.BoxLayout({vertical: true, style_class: 'ms-gnome-sec'});
        const top = new St.BoxLayout({vertical: false});
        const hdr = new St.Label({text: titleText, style_class: 'ms-gnome-hdr', x_expand: true});
        const val = new St.Label({text: '--', style_class: 'ms-gnome-val'});
        top.add_child(hdr);
        top.add_child(val);
        const sub = new St.Label({text: '', style_class: 'ms-gnome-muted'});
        const barBg = new St.BoxLayout({style_class: 'ms-gnome-bar-bg'});
        const barFill = new St.Widget({style_class: 'ms-gnome-bar-fill'});
        barFill.set_width(0);
        barBg.add_child(barFill);
        card.add_child(top);
        card.add_child(sub);
        card.add_child(barBg);
        return {card, val, sub, barFill};
    }

    _setBar(fillWidget, pct) {
        const p = Math.max(0, Math.min(100, Number(pct || 0)));
        fillWidget.set_width(Math.round((p / 100.0) * 280));
    }

    _buildMenu() {
        const boxItem = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        const root = new St.BoxLayout({vertical: true, style_class: 'ms-gnome-box'});

        // Mode switcher buttons
        const modeRow = new St.BoxLayout({style_class: 'ms-gnome-mode-row'});
        this._modeBtns = {};
        for (const [key, label] of [['eco', 'Eco'], ['balanced', 'Balanceado'], ['performance', 'Performance']]) {
            const btn = new St.Button({label, style_class: 'ms-gnome-mode-btn', x_expand: true});
            btn.connect('clicked', () => {
                this._runCtl(['set-mode', key], () => GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
                    this._refresh();
                    return GLib.SOURCE_REMOVE;
                }));
            });
            modeRow.add_child(btn);
            this._modeBtns[key] = btn;
        }
        root.add_child(modeRow);

        this._cpuCard = this._makeCard('CPU');
        this._ramCard = this._makeCard('RAM');
        this._gpuCard = this._makeCard('GPU');
        this._vramCard = this._makeCard('VRAM');
        this._fanCard = this._makeCard('FANS & REDE');
        this._gameCard = this._makeCard('JOGO ATIVO');

        root.add_child(this._cpuCard.card);
        root.add_child(this._ramCard.card);
        root.add_child(this._gpuCard.card);
        root.add_child(this._vramCard.card);
        root.add_child(this._fanCard.card);
        root.add_child(this._gameCard.card);

        boxItem.add_child(root);
        this._indicator.menu.addMenuItem(boxItem);

        this._indicator.menu.addAction('Abrir Widget Flutuante (--widget)', () => this._runCtl(['toggle-widget']));
        this._indicator.menu.addAction('Alternar Curva de Fans', () => this._runCtl(['toggle-fans']));
        this._indicator.menu.addAction('Abrir Mod Sense', () => this._runCtl(['open-app']));
    }

    _applyData(data) {
        if (!data)
            return;
        const pm = data.power_mode || 'balanced';
        for (const [k, btn] of Object.entries(this._modeBtns || {})) {
            btn.style_class = k === pm ? 'ms-gnome-mode-btn ms-gnome-mode-btn-active' : 'ms-gnome-mode-btn';
        }

        const cpu = data.cpu || {};
        const gpu = data.gpu || {};
        const ram = data.ram || {};
        const fans = data.fans || {};
        const net = data.network || {};
        const ag = data.active_game;

        const ct = cpu.temp_c !== null && cpu.temp_c !== undefined ? `${Math.round(cpu.temp_c)}°C` : '--';
        const cw = cpu.power_w !== null && cpu.power_w !== undefined ? `${cpu.power_w.toFixed(1)}W` : '--';
        const gp = gpu.pct !== null && gpu.pct !== undefined ? `${Math.round(gpu.pct)}%` : '--';
        const gt = gpu.temp_c !== null && gpu.temp_c !== undefined ? `${Math.round(gpu.temp_c)}°C` : '--';
        const fp = data.fps || null;
        const fpsTop = (fp && fp.cur !== null && fp.cur !== undefined) ? ` • ${Math.round(fp.cur)} FPS` : '';
        const gHead = ag ? `🎮 ${ag.name}${fpsTop} | ` : '';
        this._panelLbl.set_text(`${gHead}⚡ ${data.power_mode_label || 'Mod Sense'} | CPU ${ct} ${cw} | GPU ${gp} ${gt}`);

        const tdpS = cpu.tdp_limit_w > 0 ? `/${cpu.tdp_limit_w}W` : '';
        this._cpuCard.val.set_text(`${Math.round(cpu.pct || 0)}% • ${ct}`);
        this._cpuCard.sub.set_text(`${cw}${tdpS} • ${cpu.clock_mhz ? Math.round(cpu.clock_mhz) + ' MHz' : '--'}`);
        this._setBar(this._cpuCard.barFill, cpu.pct || 0);

        this._ramCard.val.set_text(`${Math.round(ram.pct || 0)}%`);
        this._ramCard.sub.set_text(`${(ram.used_gb || 0).toFixed(1)} / ${(ram.total_gb || 0).toFixed(0)} GB`);
        this._setBar(this._ramCard.barFill, ram.pct || 0);

        const gw = gpu.power_w !== null && gpu.power_w !== undefined ? `${Math.round(gpu.power_w)}W` : '--W';
        const glim = gpu.power_limit_w ? `/${Math.round(gpu.power_limit_w)}W` : '';
        this._gpuCard.val.set_text(`${gp} • ${gt}`);
        this._gpuCard.sub.set_text(`${gw}${glim} • ${gpu.clock_mhz ? Math.round(gpu.clock_mhz) + ' MHz' : '--'} • ${data.thermal_status || 'Normal'}`);
        this._setBar(this._gpuCard.barFill, gpu.pct || 0);

        this._vramCard.val.set_text(gpu.vram_pct !== null && gpu.vram_pct !== undefined ? `${Math.round(gpu.vram_pct)}%` : '--');
        this._vramCard.sub.set_text(
            gpu.vram_total_mb
                ? `${((gpu.vram_used_mb || 0) / 1024.0).toFixed(2)} / ${(gpu.vram_total_mb / 1024.0).toFixed(1)} GB`
                : '--'
        );
        this._setBar(this._vramCard.barFill, gpu.vram_pct || 0);

        const fanStr = (fans.items || []).map(it => `${it.name.replace('Fan ', '')}:${it.rpm}`).join(' | ') || 'Auto EC';
        this._fanCard.val.set_text(`${fans.target || 'Auto'}`);
        this._fanCard.sub.set_text(`${fanStr} • DL ${fmtRate(net.rx_kbs)} / UL ${fmtRate(net.tx_kbs)}`);

        if (ag) {
            const fpsVal = (fp && fp.cur !== null && fp.cur !== undefined)
                ? `${Math.round(fp.cur)} FPS • Méd ${Math.round(fp.avg || fp.cur)} • -1% ${Math.round(fp.low1 || fp.cur)}`
                : (ag.likely_using_igpu ? '⚠ Usando iGPU' : `PID ${ag.pid}`);
            this._gameCard.val.set_text(fpsVal);
            this._gameCard.sub.set_text(
                `🎮 ${ag.name} • CPU ${Math.round(ag.cpu_pct || 0)}% • RAM ${(ag.ram_mb / 1024).toFixed(1)}GB`
            );
        } else {
            this._gameCard.val.set_text('Ocioso');
            this._gameCard.sub.set_text('Auto Game Mode pronto');
        }
    }

    _refresh() {
        const f = Gio.File.new_for_path(this._statePath());
        if (f.query_exists(null)) {
            try {
                const [ok, bytes] = f.load_contents(null);
                if (ok) {
                    const txt = new TextDecoder().decode(bytes);
                    const data = JSON.parse(txt);
                    const age = (Date.now() / 1000.0) - Number(data.ts || 0);
                    if (age <= 4.0) {
                        this._applyData(data);
                        return;
                    }
                }
            } catch (_e) {}
        }
        this._runCtl(['status'], (out) => {
            try {
                this._applyData(JSON.parse(out));
            } catch (_e) {}
        });
    }
}
