import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib

from protocol.plugin_loader import (
    TRUST_LABELS,
    classify_install_candidates,
    compute_plugin_sha256,
    get_plugin_trust_level,
)
from protocol.router import BUS_LABELS, analyze_plugin_safety
from utils.i18n import _t


def _esc(text):
    return GLib.markup_escape_text(str(text) if text is not None else "")


class XYCorridorWidget(Gtk.Box):
    """Generisches 2D-Zielfenster-Widget für Plugins (z. B. Förderbeginn-Korridor)."""

    def __init__(self, chart_cfg: dict):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.cfg = chart_cfg
        self.point: tuple[float, float] | None = None

        self.add_css_class("card")
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hdr.set_margin_top(12)
        hdr.set_margin_start(14)
        hdr.set_margin_end(14)
        hdr.append(Gtk.Label(label=chart_cfg.get("title", "2D-Zielkorridor"), xalign=0, css_classes=["title-4"]))

        self.status_lbl = Gtk.Label(label=_t("Warte auf Live-Daten"), xalign=1)
        self.status_lbl.set_hexpand(True)
        self.status_lbl.add_css_class("dim-label")
        hdr.append(self.status_lbl)
        self.append(hdr)

        self.area = Gtk.DrawingArea()
        self.area.set_content_width(480)
        self.area.set_content_height(250)
        self.area.set_hexpand(True)
        self.area.set_margin_bottom(12)
        self.area.set_margin_start(14)
        self.area.set_margin_end(14)
        self.area.set_draw_func(self._draw)
        self.append(self.area)

    def update_point(self, x: float | None, y: float | None):
        if x is None or y is None:
            self.point = None
            self.status_lbl.set_text(_t("Keine Live-Werte"))
        else:
            self.point = (float(x), float(y))
            self.status_lbl.set_text(self._eval_status(float(x), float(y)))
        self.area.queue_draw()
        return False

    def _interp_line(self, pts: list[list[float]], x: float) -> float | None:
        if len(pts) < 2:
            return None
        pts_s = sorted(pts, key=lambda p: p[0])
        if x <= pts_s[0][0]:
            x0, y0 = pts_s[0]
            x1, y1 = pts_s[1]
            return y0 if x1 == x0 else y0 + (y1 - y0) * ((x - x0) / (x1 - x0))
        if x >= pts_s[-1][0]:
            x0, y0 = pts_s[-2]
            x1, y1 = pts_s[-1]
            return y1 if x1 == x0 else y0 + (y1 - y0) * ((x - x0) / (x1 - x0))
        for i in range(len(pts_s) - 1):
            x0, y0 = pts_s[i]
            x1, y1 = pts_s[i + 1]
            if x0 <= x <= x1:
                return y0 if x1 == x0 else y0 + (y1 - y0) * ((x - x0) / (x1 - x0))
        return None

    def _eval_status(self, x: float, y: float) -> str:
        lines = self.cfg.get("lines", [])
        early = next((l for l in lines if l.get("role") == "upper"), None)
        late = next((l for l in lines if l.get("role") == "lower"), None)
        if early and late:
            y_hi = self._interp_line(early.get("points", []), x)
            y_lo = self._interp_line(late.get("points", []), x)
            if y_hi is not None and y_lo is not None:
                if y > y_hi:
                    return _t(f"Zu früh / über Korridor ({x:.0f} / {y:.0f})")
                if y < y_lo:
                    return _t(f"Zu spät / unter Korridor ({x:.0f} / {y:.0f})")
                return _t(f"Im Soll-Korridor ({x:.0f} / {y:.0f})")
        return _t(f"X={x:.1f} • Y={y:.1f}")

    def _draw(self, area, cr, width, height):
        color = area.get_color()
        x_min, x_max = self.cfg.get("x_range", [0.0, 255.0])
        y_min, y_max = self.cfg.get("y_range", [0.0, 255.0])
        x_span = max(float(x_max) - float(x_min), 1.0)
        y_span = max(float(y_max) - float(y_min), 1.0)

        pad_l, pad_r, pad_t, pad_b = 46, 16, 16, 30
        pw = max(width - pad_l - pad_r, 20)
        ph = max(height - pad_t - pad_b, 20)

        def to_px(vx, vy):
            px = pad_l + ((vx - x_min) / x_span) * pw
            py = pad_t + ph - ((vy - y_min) / y_span) * ph
            return px, py

        cr.set_source_rgba(color.red, color.green, color.blue, 0.04)
        cr.rectangle(pad_l, pad_t, pw, ph)
        cr.fill()

        cr.set_source_rgba(color.red, color.green, color.blue, 0.12)
        cr.set_line_width(1.0)
        for i in range(5):
            gx = pad_l + (pw * i / 4.0)
            gy = pad_t + (ph * i / 4.0)
            cr.move_to(gx, pad_t); cr.line_to(gx, pad_t + ph)
            cr.move_to(pad_l, gy); cr.line_to(pad_l + pw, gy)
        cr.stroke()

        palette = {
            "upper": (0.88, 0.30, 0.25),
            "ideal": (0.18, 0.58, 0.90),
            "lower": (0.20, 0.72, 0.45),
        }
        for line in self.cfg.get("lines", []):
            pts = line.get("points", [])
            if len(pts) < 2:
                continue
            r, g, b = palette.get(line.get("role", "ideal"), (1.0, 0.45, 0.2))
            cr.set_source_rgb(r, g, b)
            cr.set_line_width(2.2)
            for idx, (vx, vy) in enumerate(pts):
                px, py = to_px(vx, vy)
                if idx == 0:
                    cr.move_to(px, py)
                else:
                    cr.line_to(px, py)
            cr.stroke()

        if self.point:
            px, py = to_px(*self.point)
            cr.set_source_rgba(1.0, 0.42, 0.21, 0.45)
            cr.set_line_width(1.0)
            cr.move_to(px, pad_t); cr.line_to(px, pad_t + ph)
            cr.move_to(pad_l, py); cr.line_to(pad_l + pw, py)
            cr.stroke()

            cr.set_source_rgb(1.0, 0.42, 0.21)
            cr.arc(px, py, 5.5, 0, 6.2832)
            cr.fill()

        cr.set_source_rgba(color.red, color.green, color.blue, 0.65)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10)
        cr.move_to(pad_l, height - 8)
        cr.show_text(self.cfg.get("x_label", "X"))
        cr.move_to(4, pad_t + 10)
        cr.show_text(self.cfg.get("y_label", "Y"))


class ActionPreparationCard(Adw.PreferencesGroup):
    """Vorbereitungs-Gerüst für künftige Stellglieddiagnosen, Grundeinstellungen & Codierungen."""

    def __init__(self, actions: list[dict] | dict):
        super().__init__(
            title=_t("Vorbereitete Werkstatt-Funktionen"),
            description=_t("Sicherheitsgerüst aktiv (Schreib-/Stellgliedausführung erfordert explizite Freigabe)."),
        )
        items = [actions] if isinstance(actions, dict) else list(actions or [])
        type_labels = {
            "actuator_test": "Stellglieddiagnose",
            "basic_setting": _t("Grundeinstellung"),
            "coding": _t("Codierung"),
        }
        for act in items:
            if not isinstance(act, dict):
                continue
            atype = str(act.get("type", "actuator_test"))
            preconds = act.get("preconditions", [_t("0 km/h"), _t("Zündung EIN"), _t("≥ 11,8 V")])
            sub = _t('{0} • Vorbedingungen: {1}', type_labels.get(atype, atype), ', '.join(preconds))
            row = Adw.ActionRow(
                title=_esc(act.get("name", "Funktion")),
                subtitle=_esc(sub),
            )
            badge = Gtk.Label(label=_t("Vorbereitet"), css_classes=["dim-label"])
            row.add_suffix(badge)
            self.add(row)


def show_plugin_install_preview(
    parent,
    plugins: list[dict],
    source_name: str,
    on_confirm,
    warnings: list[str] | None = None,
    existing_plugins: list[dict] | None = None,
):
    """Info-Popup vor Plugin-Installation mit echter Sicherheitsanalyse, 'Installieren' & 'Abbrechen'."""
    dialog = Adw.Dialog(title=_t("Plugin-Installation prüfen"))
    dialog.set_content_width(620)
    dialog.set_content_height(540)

    tv = Adw.ToolbarView()
    hb = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
    cancel_btn = Gtk.Button(label=_t("Abbrechen"))
    cancel_btn.connect("clicked", lambda _b: dialog.close())
    hb.pack_start(cancel_btn)

    install_btn = Gtk.Button(label=_t("Installieren"))
    has_write = any(
        (p.get("_analysis") or analyze_plugin_safety(p)).get("effective_level") == "write"
        for p in plugins
    )
    install_btn.add_css_class("destructive-action" if has_write else "suggested-action")
    install_btn.connect("clicked", lambda _b: (dialog.close(), on_confirm(plugins)))
    hb.pack_end(install_btn)
    tv.add_top_bar(hb)

    scroll = Gtk.ScrolledWindow()
    scroll.set_overlay_scrolling(False)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    box.set_margin_top(18); box.set_margin_bottom(18)
    box.set_margin_start(18); box.set_margin_end(18)

    cand_status = classify_install_candidates(plugins, existing_plugins)
    hdr_lbl = Gtk.Label(label=_t('Quelle: {0}  •  {1} gültige(s) Plugin(s)', source_name, len(plugins)), xalign=0, css_classes=["dim-label"])
    hdr_lbl.set_wrap(True)
    box.append(hdr_lbl)
    if warnings:
        warn_grp = Adw.PreferencesGroup(title=_t('Übersprungene Dateien ({0})', len(warnings)))
        for w in warnings[:6]:
            warn_grp.add(Adw.ActionRow(title=_esc(w)))
        if len(warnings) > 6:
            warn_grp.add(Adw.ActionRow(title=_t('… und {0} weitere übersprungen', len(warnings) - 6)))
        box.append(warn_grp)
    if len(plugins) > 12:
        s_grp = Adw.PreferencesGroup(title=_t('Bulk-Import ({0} Plugins)', len(plugins)), description=_t("Alle geprüften Plugins werden eingestuft und lokal installiert."))
        for p in plugins[:40]:
            an = p.get("_analysis") or analyze_plugin_safety(p)
            icon = {"read_only": "🟢", "interactive": "🟡", "write": "🔴"}.get(an["effective_level"], "⚪")
            _st, st_txt = cand_status.get(str(p.get("id", "")), ("new", "Neu"))
            s_grp.add(Adw.ActionRow(title=_esc(_t('{0} {1} (v{2})', icon, p.get('name', 'Unbenannt'), p.get('version', '1.0'))), subtitle=_esc(f"{st_txt} • {an['badge']} • {p.get('_rel_path') or p.get('id', '')}")))
        if len(plugins) > 40:
            s_grp.add(Adw.ActionRow(title=_t('… und {0} weitere Plugins', len(plugins) - 40)))
        box.append(s_grp)
        plugins_to_render = []
    else:
        plugins_to_render = plugins
    for p in plugins_to_render:
        analysis = p.get("_analysis") or analyze_plugin_safety(p)
        eff = analysis["effective_level"]
        icon = {"read_only": "🟢", "interactive": "🟡", "write": "🔴"}.get(eff, "⚪")
        bus_txt = BUS_LABELS.get(p.get("required_bus", "hs_can"), p.get("required_bus", "HS-CAN"))

        grp = Adw.PreferencesGroup(
            title=_esc(_t('{0} (v{1})', p.get('name', 'Unbenannt'), p.get('version', '1.0'))),
            description=_esc(p.get("description", _t("Keine Beschreibung hinterlegt."))),
        )
        _st_code, st_label = cand_status.get(str(p.get("id", "")), ("new", "Neu"))
        grp.add(Adw.ActionRow(title=_t("Installationsstatus"), subtitle=_esc(st_label)))
        grp.add(Adw.ActionRow(title=_t("Autor &amp; ID"), subtitle=_esc(f"{p.get('author', _t('Unbekannt'))} • {p.get('id', '')}")))
        trust = p.get("_trust_level") or get_plugin_trust_level(p)
        t_lbl, t_desc = TRUST_LABELS.get(trust, ("Community", ""))
        sha_short = (p.get("_sha256") or compute_plugin_sha256(p))[:12]
        grp.add(Adw.ActionRow(title=_t("Benötigter Fahrzeug-Bus"), subtitle=_esc(bus_txt)))
        grp.add(Adw.ActionRow(
            title=_t("Vertrauensstufe &amp; Prüfsumme"),
            subtitle=_esc(_t('{0} ({1}) • SHA-256 {2}…', t_lbl, t_desc, sha_short)),
        ))
        grp.add(Adw.ActionRow(
            title=_t("Automatische Sicherheitsprüfung"),
            subtitle=_esc(
                _t('{0} {1} — {2} Lese-Abfrage(n), {3} Diagramm(e), {4} blockierte/kritische Befehle', icon, analysis['badge'], analysis['read_count'], analysis['chart_count'], len(analysis['write_cmds']))
            ),
        ))
        if analysis["mismatch"]:
            grp.add(Adw.ActionRow(
                title=_t("⚠️ Warnung: Abweichende Deklaration"),
                subtitle=_t("Das Plugin gibt 'read_only' an, enthält aber Befehle außerhalb der Allowlist!"),
            ))
        if analysis["write_cmds"]:
            grp.add(Adw.ActionRow(
                title=_t("Erkannte nicht-lesende Befehle"),
                subtitle=_esc(" • ".join(analysis["write_cmds"])),
            ))
        box.append(grp)

    scroll.set_child(box)
    tv.set_content(scroll)
    dialog.set_child(tv)
    dialog.present(parent)


class PluginManagerDialog(Adw.Dialog):
    """Plugin-Manager zum Hinzufügen, Inspizieren und Löschen von JSON-Modulen."""

    def __init__(self, parent_win, plugins: list[dict], on_add_cb, on_delete_cb, on_add_folder_cb=None, on_open_folder_cb=None):
        super().__init__(title=_t("Plugin-Manager"))
        self.parent_win = parent_win
        self.on_add_cb = on_add_cb
        self.on_delete_cb = on_delete_cb
        self.on_add_folder_cb = on_add_folder_cb
        self.on_open_folder_cb = on_open_folder_cb
        self.set_content_width(660)
        self.set_content_height(540)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        add_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="document-open-symbolic", label=_t("Datei / ZIP…")))
        add_btn.add_css_class("suggested-action")
        add_btn.set_tooltip_text(_t("Einzelne .json-Datei oder .zip-Archiv importieren"))
        add_btn.connect("clicked", lambda _b: (self.close(), self.on_add_cb()))
        hb.pack_start(add_btn)
        if self.on_add_folder_cb:
            dir_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="folder-new-symbolic", label=_t("Ordner…")))
            dir_btn.set_tooltip_text(_t("Ganzen Ordner voller JSON-Plugins rekursiv importieren"))
            dir_btn.connect("clicked", lambda _b: (self.close(), self.on_add_folder_cb()))
            hb.pack_start(dir_btn)
        if self.on_open_folder_cb:
            open_dir_btn = Gtk.Button(icon_name="folder-open-symbolic")
            open_dir_btn.set_tooltip_text(_t("Lokalen Plugin-Ordner öffnen"))
            open_dir_btn.connect("clicked", lambda _b: self.on_open_folder_cb())
            hb.pack_end(open_dir_btn)
        tv.add_top_bar(hb)

        scroll = Gtk.ScrolledWindow()
        scroll.set_overlay_scrolling(False)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.body.set_margin_top(18); self.body.set_margin_bottom(18)
        self.body.set_margin_start(18); self.body.set_margin_end(18)
        scroll.set_child(self.body)
        tv.set_content(scroll)
        self.set_child(tv)

        self.populate(plugins)

    def populate(self, plugins: list[dict]):
        for child in list(self.body):
            self.body.remove(child)

        imported = [p for p in plugins if p.get("_source") == "Importiert"]
        folder_plugins = [p for p in plugins if p.get("_source") == "Ordner"]
        builtin = [p for p in plugins if p.get("_source") not in ("Importiert", "Ordner")]

        if imported:
            imp_grp = Adw.PreferencesGroup(title=_t('Importierte Plugins ({0})', len(imported)))
            for p in imported:
                imp_grp.add(self._make_row(p, deletable=True))
            self.body.append(imp_grp)
        else:
            empty_grp = Adw.PreferencesGroup(title=_t("Importierte Plugins"))
            empty_grp.add(Adw.ActionRow(
                title=_t("Noch keine eigenen Plugins installiert"),
                subtitle=_t("Über 'Datei / ZIP…' oder 'Ordner…' kannst du Pakete und ganze Ordner vorab prüfen und installieren."),
            ))
            self.body.append(empty_grp)

        if folder_plugins:
            fld_grp = Adw.PreferencesGroup(title=_t('Zusätzliche Ordner-Plugins ({0})', len(folder_plugins)))
            for p in folder_plugins:
                fld_grp.add(self._make_row(p, deletable=False))
            self.body.append(fld_grp)

        if builtin:
            std_grp = Adw.PreferencesGroup(title=_t("Integrierte Standard-Plugins"))
            for p in builtin:
                std_grp.add(self._make_row(p, deletable=False))
            self.body.append(std_grp)

    def _make_row(self, p: dict, deletable: bool):
        analysis = p.get("_analysis") or analyze_plugin_safety(p)
        trust = p.get("_trust_level") or get_plugin_trust_level(p)
        t_lbl, _td = TRUST_LABELS.get(trust, ("Community", ""))
        bus = BUS_LABELS.get(p.get("required_bus", "hs_can"), "HS-CAN")
        row = Adw.ActionRow(
            title=_esc(_t('{0} (v{1})', p['name'], p.get('version', '1.0'))),
            subtitle=_esc(_t('{0} • {1} • {2} • {3} ECU(s)', analysis['badge'], t_lbl, bus, len(p.get('ecus', [])))),
        )
        info_btn = Gtk.Button(icon_name="dialog-information-symbolic")
        info_btn.add_css_class("flat")
        info_btn.set_valign(Gtk.Align.CENTER)
        info_btn.set_tooltip_text(_t("Plugin-Details anzeigen"))
        info_btn.connect("clicked", lambda _b, pl=p: self._show_info(pl))
        row.add_suffix(info_btn)

        if deletable:
            del_btn = Gtk.Button(icon_name="user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("destructive-action")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text(_t("Plugin löschen"))
            del_btn.connect("clicked", lambda _b, pl=p: self._confirm_delete(pl))
            row.add_suffix(del_btn)
        return row

    def _show_info(self, p: dict):
        analysis = p.get("_analysis") or analyze_plugin_safety(p)
        trust = p.get("_trust_level") or get_plugin_trust_level(p)
        t_lbl, t_desc = TRUST_LABELS.get(trust, ("Community", ""))
        sha_short = (p.get("_sha256") or compute_plugin_sha256(p))[:16]
        ecus_txt = "\n".join(
            f"• {e.get('name')} ({e.get('tx_id', '?')} / {e.get('rx_id', '?')})"
            for e in p.get("ecus", [])
        )
        body = (
            _t('Autor: {0} | ID: {1}\nSicherheit: {2} | Vertrauen: {3} ({4})\nSHA-256: {5}…\nBus: {6}\n\n{7}\n\nSteuergeräte:\n{8}', p.get('author', 'Unbekannt'), p.get('id'), analysis['badge'], t_lbl, t_desc, sha_short, BUS_LABELS.get(p.get('required_bus', 'hs_can'), 'HS-CAN'), p.get('description', ''), ecus_txt)
        )
        dlg = Adw.AlertDialog(heading=p.get("name", "Plugin"), body=body)
        dlg.add_response("ok", _t("Schließen"))
        dlg.set_default_response("ok")
        dlg.present(self.parent_win)

    def _confirm_delete(self, p: dict):
        dlg = Adw.AlertDialog(
            heading=_t("Plugin '{0}' löschen?", p.get('name')),
            body=_t("Die lokale JSON-Datei wird aus deinem Diagonal-Konfigurationsordner entfernt."),
        )
        dlg.add_response("cancel", _t("Abbrechen"))
        dlg.add_response("del", _t("Löschen"))
        dlg.set_response_appearance("del", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", lambda _d, r: self.on_delete_cb(p, self) if r == "del" else None)
        dlg.present(self.parent_win)
