import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Pango

from protocol.ecu_catalog import (
    FILTER_ALL,
    FILTER_AUTO,
    build_merged_ecu_catalog,
    compute_entry_status_meta,
)
from protocol.plugin_loader import (
    CODING_ENABLED_FOR_FREEZE,
    TRUST_LABELS,
    get_plugin_trust_level,
    is_unconfirmed_trust,
    match_plugin_to_vehicle,
    plugin_brand_label,
)
from protocol.router import BUS_LABELS, ECU_FUNCTION_TABS, analyze_plugin_safety
from protocol.report_builder import localize_vehicle_value
from ui.plugin_widgets import XYCorridorWidget
from utils.i18n import _t


def _esc(text) -> str:
    return GLib.markup_escape_text(str(text) if text is not None else "")


def _part_numbers(vehicle_info: dict) -> list[str]:
    raw = vehicle_info.get("part_numbers") or vehicle_info.get("part_number") or []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _vehicle_match(plugin_data: dict, vehicle_info: dict) -> tuple[str, str]:
    vin = str(vehicle_info.get("vin") or "").strip()
    if (
        not vin
        or "Unbekannt" in vin
        or "Nicht verfügbar" in vin
        or "(demo)" in vin.lower()
    ):
        return "match", ""
    return match_plugin_to_vehicle(
        plugin_data, vin, part_numbers=_part_numbers(vehicle_info)
    )


TAB_SAFETY_COLORS = {
    "info": "green",
    "dtc": "green",
    "live": "green",
    "actuator": "amber",
    "basic_setting": "amber",
    "coding": "red",
}

class EcuDiagnosticsPage(Gtk.Box):
    """
    Aufgeräumte Steuergeräte-Ansicht über volle Fensterbreite:
    Oben suchbares Steuergeräte-Dropdown, Marken-Filter, sicherer Bus-Scan & Abfragen;
    darunter farbcodierte Funktions-Tabs ohne horizontale Scrollbar-Überlappung.
    """

    def __init__(
        self,
        on_read_dtc_cb,
        on_clear_dtc_cb,
        on_probe_ecu_cb,
        on_prepare_action_cb,
        on_open_dashboard_cb,
        on_open_plugins_mgr_cb,
        on_import_plugin_cb,
        on_import_folder_cb=None,
        on_scan_ecus_cb=None,
    ):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.on_read_dtc_cb = on_read_dtc_cb
        self.on_clear_dtc_cb = on_clear_dtc_cb
        self.on_probe_ecu_cb = on_probe_ecu_cb
        self.on_prepare_action_cb = on_prepare_action_cb
        self.on_open_dashboard_cb = on_open_dashboard_cb
        self.on_open_plugins_mgr_cb = on_open_plugins_mgr_cb
        self.on_import_plugin_cb = on_import_plugin_cb
        self.on_import_folder_cb = on_import_folder_cb
        self.on_scan_ecus_cb = on_scan_ecus_cb

        self.plugins: list[dict] = []
        self.vehicle_info: dict = {}
        self.dtc_grouped: dict = {}
        self.probe_results_by_key: dict[str, dict] = {}
        self.scan_statuses_by_key: dict[str, dict] = {}
        self.gateway_detected: bool | None = None
        self.ecu_entries: list[dict] = []
        self._dropdown_by_label: dict[str, dict] = {}
        self._brand_filter_codes: list[str] = [FILTER_AUTO, FILTER_ALL]
        self._brand_filter_code: str = FILTER_AUTO
        self._updating_brand_dd = False
        self.selected_key: str = "ecm_builtin"
        self.connected: bool = False
        self.probing: bool = False
        self.scanning: bool = False
        self.read_only_mode: bool = True
        self.listen_mode: bool = False
        self.show_experimental: bool = False
        self._building_list = False

        self.set_margin_top(12); self.set_margin_bottom(12)
        self.set_margin_start(16); self.set_margin_end(16)

        # ---------- 1. Obere Steuerleiste: Dropdown + Filter + Bus-Scan + Abfragen + Plugins ----------
        ctrl_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["card"])
        ctrl_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl_inner.set_margin_top(10); ctrl_inner.set_margin_bottom(10)
        ctrl_inner.set_margin_start(12); ctrl_inner.set_margin_end(12)

        self.brand_dropdown = Gtk.DropDown.new_from_strings(["Auto-Filter", _t("Alle Marken")])
        self.brand_dropdown.set_tooltip_text(_t("Offline: nur Basis-Module (kein Mischmasch); oder gezielt eine Marke wählen"))
        self.brand_dropdown.connect("notify::selected", self._on_brand_filter_changed)
        ctrl_inner.append(self.brand_dropdown)

        self.ecu_dropdown = Gtk.DropDown.new_from_strings([_t("Motor (ECM)")])
        self.ecu_dropdown.set_hexpand(True)
        self.ecu_dropdown.set_enable_search(True)
        self.ecu_dropdown.set_search_match_mode(Gtk.StringFilterMatchMode.SUBSTRING)
        self.ecu_dropdown.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        self.ecu_dropdown.set_tooltip_text(_t("Steuergerät auswählen oder Namen/Adresse suchen"))

        btn_factory = Gtk.SignalListItemFactory()
        btn_factory.connect("setup", self._on_dd_btn_setup)
        btn_factory.connect("bind", self._on_dd_btn_bind)
        self.ecu_dropdown.set_factory(btn_factory)

        list_factory = Gtk.SignalListItemFactory()
        list_factory.connect("setup", self._on_dd_list_setup)
        list_factory.connect("bind", self._on_dd_list_bind)
        self.ecu_dropdown.set_list_factory(list_factory)
        self.ecu_dropdown.connect("notify::selected", self._on_dropdown_selected)
        ctrl_inner.append(self.ecu_dropdown)

        self.scan_btn = Gtk.Button()
        self.scan_btn.set_child(Adw.ButtonContent(icon_name="system-search-symbolic", label=_t("Bus-Scan")))
        self.scan_btn.add_css_class("pill")
        self.scan_btn.set_tooltip_text(_t("Prüft lesend, welche Steuergeräte im Auto antworten (Gateway & Adress-Ping)"))
        self.scan_btn.set_sensitive(False)
        self.scan_btn.connect("clicked", self._on_scan_clicked)
        ctrl_inner.append(self.scan_btn)

        self.probe_btn = Gtk.Button(label=_t("Abfragen"))
        self.probe_btn.add_css_class("pill")
        self.probe_btn.add_css_class("suggested-action")
        self.probe_btn.set_tooltip_text(_t("Identifikation & Fehlercodes des gewählten Steuergeräts auslesen"))
        self.probe_btn.set_sensitive(False)
        self.probe_btn.connect("clicked", self._on_probe_clicked)
        ctrl_inner.append(self.probe_btn)

        plg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        for icon_n, tip, cb in (
            ("application-x-addon-symbolic", _t("Plugin-Manager öffnen"), self.on_open_plugins_mgr_cb),
            ("list-add-symbolic", _t("JSON-Plugin / ZIP importieren"), self.on_import_plugin_cb),
        ):
            b = Gtk.Button(icon_name=icon_n, tooltip_text=tip, css_classes=["flat"])
            b.connect("clicked", lambda _b, fn=cb: fn())
            plg_box.append(b)
        if self.on_import_folder_cb:
            fb = Gtk.Button(icon_name="folder-new-symbolic", tooltip_text=_t("Ordner voller JSON-Plugins importieren"), css_classes=["flat"])
            fb.connect("clicked", lambda _b: self.on_import_folder_cb())
            plg_box.append(fb)
        ctrl_inner.append(plg_box)

        ctrl_card.append(ctrl_inner)
        self.append(ctrl_card)

        # ---------- 2. Ausgewähltes Steuergerät + Chips ----------
        head_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head_box.set_margin_start(4); head_box.set_margin_end(4)
        title_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.ecu_title_lbl = Gtk.Label(label=_t("Motor (ECM)"), xalign=0, css_classes=["title-2"])
        self.ecu_title_lbl.set_hexpand(True)
        self.ecu_title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_line.append(self.ecu_title_lbl)

        self.vin_filter_lbl = Gtk.Label(label="", xalign=1, css_classes=["dim-label", "caption"])
        self.vin_filter_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_line.append(self.vin_filter_lbl)
        head_box.append(title_line)

        self.chips_box = Gtk.FlowBox()
        self.chips_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.chips_box.set_max_children_per_line(6)
        self.chips_box.set_row_spacing(6)
        self.chips_box.set_column_spacing(6)
        self.chips_box.set_homogeneous(False)
        head_box.append(self.chips_box)
        self.append(head_box)

        # ---------- 3. Funktions-Tabs + kompakte Legende (ohne Scrollbar-Overlap) ----------
        tab_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tab_bar.set_margin_start(2); tab_bar.set_margin_end(2)
        tab_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        tab_strip.add_css_class("linked")
        visible_tabs = [(k, l) for k, l in ECU_FUNCTION_TABS if k != "coding" or CODING_ENABLED_FOR_FREEZE]
        self.tab_buttons: dict[str, Gtk.ToggleButton] = {}
        first_tb = None
        for key, lbl in visible_tabs:
            tb = Gtk.ToggleButton(css_classes=["flat"])
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            inner.append(Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["ecu-dot", f"ecu-dot-{TAB_SAFETY_COLORS[key]}"]))
            inner.append(Gtk.Label(label=_t(lbl)))
            tb.set_child(inner)
            if first_tb is None:
                first_tb = tb
                tb.set_active(True)
            else:
                tb.set_group(first_tb)
            tb.connect("toggled", self._on_tab_toggled, key)
            tab_strip.append(tb)
            self.tab_buttons[key] = tb
        tab_bar.append(tab_strip)

        sp = Gtk.Box(); sp.set_hexpand(True)
        tab_bar.append(sp)

        legend = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        for col_cls, txt in (("green", "lesend"), ("amber", _t("Rückfrage")), ("red", "Backup")):
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            item.append(Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["ecu-dot", f"ecu-dot-{col_cls}"]))
            item.append(Gtk.Label(label=txt, css_classes=["dim-label", "caption"]))
            legend.append(item)
        tab_bar.append(legend)
        self.append(tab_bar)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # ---------- 4. Scrollbarer Tab-Inhalt ----------
        self.func_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.tab_containers: dict[str, Gtk.Box] = {}
        for key, _lbl in visible_tabs:
            c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            c.set_margin_top(8); c.set_margin_bottom(14)
            c.set_margin_start(4); c.set_margin_end(6)
            self.func_stack.add_named(c, key)
            self.tab_containers[key] = c

        detail_scroll = Gtk.ScrolledWindow()
        detail_scroll.set_vexpand(True)
        detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        detail_scroll.set_overlay_scrolling(True)
        detail_scroll.set_child(self.func_stack)
        self.append(detail_scroll)

        # ---------- 5. Statusleiste unten ----------
        self.status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, css_classes=["card"])
        self.status_bar.set_margin_top(2)
        sb_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sb_inner.set_hexpand(True)
        sb_inner.set_margin_top(8); sb_inner.set_margin_bottom(8)
        sb_inner.set_margin_start(12); sb_inner.set_margin_end(12)

        self.sb_conn_lbl = Gtk.Label(label=_t("Nicht verbunden"), xalign=0, css_classes=["caption"])
        self.sb_proto_lbl = Gtk.Label(label=_t("Protokoll: —"), xalign=0, css_classes=["dim-label", "caption"])
        self.sb_proto_lbl.set_hexpand(True)
        self.sb_proto_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.sb_proto_lbl.set_single_line_mode(True)
        self.sb_volt_lbl = Gtk.Label(label=_t("Bordnetz: —"), xalign=1, css_classes=["caption", "numeric"])
        self.sb_volt_chip = Gtk.Label(label="", css_classes=["ecu-chip", "ecu-chip-amber"], visible=False)

        sb_inner.append(self.sb_conn_lbl)
        sb_inner.append(self.sb_proto_lbl)
        sb_inner.append(self.sb_volt_lbl)
        sb_inner.append(self.sb_volt_chip)
        self.status_bar.append(sb_inner)
        self.append(self.status_bar)

        self._refresh_brand_filter_options()
        self._rebuild_catalog()

    def _refresh_brand_filter_options(self):
        brands = sorted({plugin_brand_label(p) for p in self.plugins if plugin_brand_label(p)})
        codes = [FILTER_AUTO] + brands + [FILTER_ALL]
        labels = ["Auto-Filter"] + brands + [_t("Alle Marken")]
        self._brand_filter_codes = codes
        if self._brand_filter_code not in codes:
            self._brand_filter_code = FILTER_AUTO
        sel_idx = codes.index(self._brand_filter_code)
        self._updating_brand_dd = True
        self.brand_dropdown.set_model(Gtk.StringList.new(labels))
        self.brand_dropdown.set_selected(sel_idx)
        self._updating_brand_dd = False

    def _on_brand_filter_changed(self, dd, _pspec):
        if self._updating_brand_dd:
            return
        idx = dd.get_selected()
        if 0 <= idx < len(self._brand_filter_codes):
            self._brand_filter_code = self._brand_filter_codes[idx]
            self._rebuild_catalog()

    # ---------- DropDown Factories ----------
    @staticmethod
    def _on_dd_btn_setup(_factory, list_item):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        t_lbl = Gtk.Label(xalign=0, css_classes=["heading"])
        t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        t_lbl.set_hexpand(True)
        a_lbl = Gtk.Label(xalign=1, css_classes=["dim-label", "caption", "numeric"])
        box.append(t_lbl)
        box.append(a_lbl)
        list_item.set_child(box)

    def _on_dd_btn_bind(self, _factory, list_item):
        item = list_item.get_item()
        box = list_item.get_child()
        if not item or not box:
            return
        ent = self._dropdown_by_label.get(item.get_string())
        t_lbl = box.get_first_child()
        a_lbl = box.get_last_child()
        if ent:
            t_lbl.set_text(f"{ent['status_icon']} {_t(str(ent['name']))}")
            a_lbl.set_text(ent["addr"])
        else:
            t_lbl.set_text(item.get_string())
            a_lbl.set_text("")

    @staticmethod
    def _on_dd_list_setup(_factory, list_item):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4); box.set_margin_bottom(4)
        t_lbl = Gtk.Label(xalign=0, css_classes=["heading"])
        t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        s_lbl = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"])
        s_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(t_lbl)
        box.append(s_lbl)
        list_item.set_child(box)

    def _on_dd_list_bind(self, _factory, list_item):
        item = list_item.get_item()
        box = list_item.get_child()
        if not item or not box:
            return
        ent = self._dropdown_by_label.get(item.get_string())
        t_lbl = box.get_first_child()
        s_lbl = box.get_last_child()
        if ent:
            t_lbl.set_text(f"{ent['status_icon']} {_t(str(ent['name']))}")
            s_lbl.set_text(ent["dropdown_sub"])
        else:
            t_lbl.set_text(item.get_string())
            s_lbl.set_text("")

    def _on_tab_toggled(self, btn, tab_key: str):
        if btn.get_active():
            self.func_stack.set_visible_child_name(tab_key)

    def set_plugins(self, plugins: list[dict]):
        self.plugins = list(plugins or [])
        self._refresh_brand_filter_options()
        self._rebuild_catalog()

    def set_vehicle_and_dtc_data(self, vehicle_info: dict | None, dtc_grouped: dict | None):
        self.vehicle_info = dict(vehicle_info or {})
        self.dtc_grouped = dict(dtc_grouped or {})
        self._rebuild_catalog()

    def set_probe_result(self, key: str, result: dict):
        self.probe_results_by_key[key] = result
        if result and not result.get("unreachable") and not result.get("aborted"):
            self.scan_statuses_by_key[key] = {"status": "reachable", "detail": _t("Abgefragt & erreichbar")}
        self._rebuild_catalog()

    def set_scan_results(self, scan_res: dict | None):
        if not scan_res:
            self.scan_statuses_by_key = {}
            self.gateway_detected = None
        else:
            self.gateway_detected = scan_res.get("gateway_detected")
            for k, v in (scan_res.get("statuses") or {}).items():
                self.scan_statuses_by_key[k] = v
        self._rebuild_catalog()

    def clear_vehicle_session(self):
        self.vehicle_info = {}
        self.dtc_grouped = {}
        self.probe_results_by_key = {}
        self.scan_statuses_by_key = {}
        self.gateway_detected = None
        self._rebuild_catalog()

    def _sync_action_buttons(self):
        ent = self._current_entry()
        if self.scanning:
            self.scan_btn.set_child(Adw.ButtonContent(icon_name="process-stop-symbolic", label=_t("Stoppen")))
            self.scan_btn.add_css_class("destructive-action")
            self.scan_btn.set_sensitive(True)
            self.probe_btn.set_sensitive(False)
            return
        self.scan_btn.set_child(Adw.ButtonContent(icon_name="system-search-symbolic", label=_t("Bus-Scan")))
        self.scan_btn.remove_css_class("destructive-action")
        self.scan_btn.set_sensitive(self.connected and not self.probing and not self.listen_mode)

        if self.probing:
            self.probe_btn.set_label(_t("Stoppen"))
            self.probe_btn.remove_css_class("suggested-action")
            self.probe_btn.add_css_class("destructive-action")
            self.probe_btn.set_sensitive(True)
        else:
            self.probe_btn.set_label(_t("Abfragen"))
            self.probe_btn.remove_css_class("destructive-action")
            self.probe_btn.add_css_class("suggested-action")
            self.probe_btn.set_sensitive(self.connected and bool(ent and ent["ecus"]) and not self.listen_mode)

    def set_listen_mode(self, enabled: bool):
        self.listen_mode = bool(enabled)
        self._sync_action_buttons()

    def set_security_state(self, read_only_mode: bool, show_experimental: bool = False):
        self.read_only_mode = bool(read_only_mode)
        self.show_experimental = bool(show_experimental)
        self._render_selected_ecu()

    def set_probing(self, probing: bool):
        self.probing = bool(probing)
        self._sync_action_buttons()

    def set_scanning(self, scanning: bool):
        self.scanning = bool(scanning)
        self._sync_action_buttons()

    def set_connection_state(self, connected: bool, proto_label: str = "—", voltage_v: float | None = None, warn_v: float = 11.8):
        prev = self.connected
        self.connected = connected
        self.sb_conn_lbl.set_text(_t("Verbunden") if connected else _t("Nicht verbunden"))
        self.sb_proto_lbl.set_text(proto_label or "OBD-II / UDS")
        if voltage_v is not None:
            self.sb_volt_lbl.set_text(_t("Bordnetz {0} V", f"{voltage_v:.1f}"))
            if voltage_v < warn_v:
                self.sb_volt_chip.set_text(_t("niedrig"))
                self.sb_volt_chip.set_visible(True)
            else:
                self.sb_volt_chip.set_visible(False)
        else:
            self.sb_volt_lbl.set_text(_t("Bordnetz: —"))
            self.sb_volt_chip.set_visible(False)
        if prev != connected:
            self._rebuild_catalog()
        else:
            self._render_selected_ecu()

    def _status_meta(self, ent: dict) -> tuple[str, str, int]:
        return compute_entry_status_meta(
            ent,
            self.scan_statuses_by_key,
            self.probe_results_by_key,
            self.connected,
        )

    def _rebuild_catalog(self):
        entries, filter_label = build_merged_ecu_catalog(
            plugins=self.plugins,
            vehicle_info=self.vehicle_info,
            dtc_grouped=self.dtc_grouped,
            scan_statuses_by_key=self.scan_statuses_by_key,
            probe_results_by_key=self.probe_results_by_key,
            connected=self.connected,
            filter_mode=self._brand_filter_code,
            part_numbers=_part_numbers(self.vehicle_info),
        )
        self.vin_filter_lbl.set_text(filter_label)
        self.ecu_entries = entries

        labels: list[str] = []
        by_lbl: dict[str, dict] = {}
        seen: dict[str, int] = {}
        for ent in entries:
            base = f"{_t(str(ent['name']))} ({ent['addr']}) • {_t(str(ent['brand']))}"
            cnt = seen.get(base, 0) + 1
            seen[base] = cnt
            lbl = base if cnt == 1 else f"{base} #{cnt}"
            labels.append(lbl)
            by_lbl[lbl] = ent
        self._dropdown_by_label = by_lbl

        sel_idx = 0
        for i, ent in enumerate(entries):
            if ent["key"] == self.selected_key:
                sel_idx = i
                break
        if entries:
            self.selected_key = entries[sel_idx]["key"]

        self._building_list = True
        self.ecu_dropdown.set_model(Gtk.StringList.new(labels or [_t("Motor (ECM)")]))
        if labels:
            self.ecu_dropdown.set_selected(sel_idx)
        self._building_list = False
        self._render_selected_ecu()

    def _on_dropdown_selected(self, dd, _pspec):
        if self._building_list:
            return
        item = dd.get_selected_item()
        if not item:
            return
        ent = self._dropdown_by_label.get(item.get_string())
        if ent:
            self.selected_key = ent["key"]
            self._render_selected_ecu()

    def _current_entry(self) -> dict | None:
        return next((e for e in self.ecu_entries if e["key"] == self.selected_key), self.ecu_entries[0] if self.ecu_entries else None)

    def get_scan_candidates(self) -> list[dict]:
        return list(self.ecu_entries)

    def _on_scan_clicked(self, _btn):
        if self.on_scan_ecus_cb:
            self.on_scan_ecus_cb(self.get_scan_candidates())

    def _on_probe_clicked(self, _btn):
        ent = self._current_entry()
        if ent:
            plugin = ent["plugins"][0] if ent.get("plugins") else None
            ecu_cfg = ent["ecus"][0] if ent.get("ecus") else None
            self.on_probe_ecu_cb(ent, plugin, ecu_cfg)

    def _render_selected_ecu(self):
        ent = self._current_entry()
        if not ent:
            return
        self.ecu_title_lbl.set_text(_t(str(ent["name"])))
        self._sync_action_buttons()

        for c in list(self.chips_box):
            self.chips_box.remove(c)

        self.chips_box.append(Gtk.Label(label=_t('{0} • OBD/UDS', ent['addr']), css_classes=["ecu-chip", "ecu-chip-blue"]))

        st = self.scan_statuses_by_key.get(ent["key"])
        if st:
            cls = {"reachable": "ecu-chip-green", "bus_unsupported": "ecu-chip-amber", "unreachable": "ecu-chip-amber"}.get(st.get("status"), "ecu-chip-blue")
            self.chips_box.append(Gtk.Label(label=f"{ent['status_icon']} {_t(str(st.get('detail', ent['status_text'])))}", css_classes=["ecu-chip", cls]))
        if self.gateway_detected is True:
            self.chips_box.append(Gtk.Label(label=_t("Gateway 710 erkannt"), css_classes=["ecu-chip", "ecu-chip-green"]))
        elif self.gateway_detected is False and st:
            self.chips_box.append(Gtk.Label(label=_t("Direkt-Bus (kein Gateway)"), css_classes=["ecu-chip", "ecu-chip-blue"]))

        plugins = []
        seen_pid = set()
        for p in ent["plugins"]:
            pid = p.get("id") or id(p)
            if pid not in seen_pid:
                seen_pid.add(pid)
                plugins.append(p)
        for p in plugins[:2]:
            an = p.get("_analysis") or analyze_plugin_safety(p)
            trust = get_plugin_trust_level(p)
            t_lbl = TRUST_LABELS.get(trust, ("Community", ""))[0]
            c_cls = {"green": "ecu-chip-green", "yellow": "ecu-chip-amber", "red": "ecu-chip-red"}.get(an["color"], "ecu-chip-blue")
            m_status, _m_reason = _vehicle_match(p, self.vehicle_info)
            m_tag = _t(" • ⚠️ Abgleich unklar") if m_status == "unclear" else (_t(" • ❌ Abweichung") if m_status == "mismatch" else "")
            chip = Gtk.Label(label=_t('Plugin: {0} • {1}{2}', p.get('name', ''), t_lbl, m_tag), css_classes=["ecu-chip", c_cls])
            chip.set_ellipsize(Pango.EllipsizeMode.END)
            self.chips_box.append(chip)
        if len(plugins) > 2:
            self.chips_box.append(Gtk.Label(label=_t('+{0} weitere', len(plugins) - 2), css_classes=["ecu-chip", "ecu-chip-blue"]))

        probe_res = self.probe_results_by_key.get(ent["key"])
        self._populate_info_tab(ent, probe_res)
        self._populate_dtc_tab(ent, probe_res)
        self._populate_live_tab(ent)
        self._populate_actions_tab(ent, "actuator", _t("Stellglieder"), ("actuator_test",))
        self._populate_actions_tab(ent, "basic_setting", _t("Grundeinstellung"), ("basic_setting",))
        if "coding" in self.tab_containers:
            self._populate_actions_tab(ent, "coding", _t("Codierung"), ("coding",))

    @staticmethod
    def _clear_box(box: Gtk.Box):
        for c in list(box):
            box.remove(c)

    def _populate_info_tab(self, ent: dict, probe_res: dict | None):
        box = self.tab_containers["info"]
        self._clear_box(box)

        id_grp = Adw.PreferencesGroup(title=_t("Identifikation"))
        if ent.get("is_builtin"):
            rows = [
                ("vin", _t("Fahrgestellnummer (VIN)"), self.vehicle_info.get("vin", _t("Unbekannt"))),
                ("calib", _t("Kalibrier-ID (CALID)"), self.vehicle_info.get("calib", _t("Unbekannt"))),
                ("ecu", _t("Steuergerät / Bus"), self.vehicle_info.get("ecu", _t("Unbekannt"))),
                ("std", _t("OBD-Standard"), self.vehicle_info.get("std", _t("Unbekannt"))),
                ("mil", _t("MIL / Abgas-Status"), self.vehicle_info.get("mil", _t("Unbekannt"))),
            ]
            for key, title, val in rows:
                r = Adw.ActionRow(title=_esc(title))
                lbl = Gtk.Label(label=localize_vehicle_value(key, val), xalign=1, css_classes=["numeric"])
                lbl.set_selectable(True)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.set_max_width_chars(38)
                r.add_suffix(lbl)
                id_grp.add(r)

        if probe_res and probe_res.get("dids"):
            for d in probe_res["dids"]:
                r = Adw.ActionRow(title=_esc(_t(str(d["name"]))), subtitle=_esc(_t('ID {0}', d['did'])))
                lbl = Gtk.Label(label=_t(str(d["value"])), css_classes=["title-4" if d["ok"] else "dim-label"])
                lbl.set_selectable(True)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                lbl.set_max_width_chars(38)
                r.add_suffix(lbl)
                id_grp.add(r)
        elif ent["ecus"] and not ent.get("is_builtin"):
            id_grp.add(Adw.ActionRow(
                title=_t("Noch nicht abgefragt"),
                subtitle=_t("Klicke oben rechts auf 'Abfragen', um Identifikationsdaten über den BusRouter zu lesen."),
            ))
        box.append(id_grp)

        if not self.plugins:
            empty_grp = Adw.PreferencesGroup(
                title=_t("Keine Community-Plugins installiert"),
                description=_t("Diagonal startet bewusst ohne vorinstallierte Fremd-Plugins. Standard-OBD/UDS (Motor/ECM) funktioniert lesend direkt; Fahrzeug-Plugins kannst du gezielt über den Plugin-Manager importieren."),
            )
            imp_row = Adw.ActionRow(
                title=_t("Plugin oder Paket hinzufügen"),
                subtitle=_t("Unterstützt geprüfte JSON-Plugins, ZIP-Pakete oder ganze Ordner (mit SHA-256-Vorschau)."),
            )
            imp_btn = Gtk.Button(label=_t("Plugin importieren…"), valign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
            imp_btn.connect("clicked", lambda _b: self.on_import_plugin_cb())
            mgr_btn = Gtk.Button(label=_t("Manager"), valign=Gtk.Align.CENTER, css_classes=["pill"])
            mgr_btn.connect("clicked", lambda _b: self.on_open_plugins_mgr_cb())
            imp_row.add_suffix(imp_btn)
            imp_row.add_suffix(mgr_btn)
            empty_grp.add(imp_row)
            box.append(empty_grp)

        rule_grp = Adw.PreferencesGroup(title=_t("Schreibfunktionen &amp; Sicherheitsregeln"))
        rule_grp.add(Adw.ActionRow(
            title=_t("Schutzkonzept aktiv"),
            subtitle=_t("Stellglieder, Grundeinstellung und Codierung nur bei Spannung ≥ 11,8 V, 0 km/h, verifizierter FIN und expliziter Freigabe."),
        ))
        box.append(rule_grp)

    def _populate_dtc_tab(self, ent: dict, probe_res: dict | None):
        box = self.tab_containers["dtc"]
        self._clear_box(box)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        read_btn = Gtk.Button(label=_t("Fehler lesen"))
        read_btn.add_css_class("pill"); read_btn.add_css_class("suggested-action")
        read_btn.set_sensitive(self.connected)
        read_btn.connect("clicked", lambda _b: self.on_read_dtc_cb())
        hdr.append(read_btn)

        clr_btn = Gtk.Button(label=_t("Fehler löschen (Mode 04)"))
        clr_btn.add_css_class("pill"); clr_btn.add_css_class("destructive-action")
        clr_btn.set_sensitive(self.connected)
        clr_btn.connect("clicked", lambda _b: self.on_clear_dtc_cb())
        hdr.append(clr_btn)
        box.append(hdr)

        dtcs = list(ent.get("dtcs") or [])
        if probe_res and probe_res.get("dtcs"):
            for ud in probe_res["dtcs"]:
                dtcs.append({"code": ud["code"], "desc": "ECU-Fehlercode", "status": ud.get("status", "")})

        grp = Adw.PreferencesGroup(title=_t("Fehlerspeicher"))
        if not dtcs:
            note = (probe_res or {}).get("dtc_note") or _t("Keine Fehlercodes für dieses Steuergerät bekannt.")
            grp.add(Adw.ActionRow(title=_t("Keine Fehler"), subtitle=_esc(note)))
        else:
            for item in dtcs:
                grp.add(Adw.ActionRow(
                    title=_esc(f"{item['code']}  —  {item.get('desc', 'Fehlercode')}"),
                    subtitle=_esc(item.get("status", "")),
                ))
        box.append(grp)

    def _populate_live_tab(self, ent: dict):
        box = self.tab_containers["live"]
        self._clear_box(box)

        grp = Adw.PreferencesGroup(
            title=_t("Live-Messwerte &amp; Diagramme"),
            description=_t("Echtzeit-Kurven, eigene Presets und CSV-Aufzeichnung stehen im Live-Dashboard bereit."),
        )
        open_row = Adw.ActionRow(title=_t("Live-Dashboard öffnen"), subtitle=_t("Zeigt Echtzeit-Messwerte und zeichnet CSV-Fahrten auf."))
        btn = Gtk.Button(label=_t("Zum Dashboard"), valign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        btn.connect("clicked", lambda _b: self.on_open_dashboard_cb())
        open_row.add_suffix(btn)
        grp.add(open_row)
        box.append(grp)

        seen_charts: set[tuple[str, str, str]] = set()
        for p in ent["plugins"]:
            for ch in (p.get("charts") or ([] if not p.get("graph") else [p["graph"]])):
                ckey = (str(ch.get("title", "")), str(ch.get("x_label", "")), str(ch.get("y_label", "")))
                if ckey not in seen_charts:
                    seen_charts.add(ckey)
                    box.append(XYCorridorWidget(ch))

    def _populate_actions_tab(self, ent: dict, tab_key: str, title: str, action_types: tuple[str, ...]):
        box = self.tab_containers[tab_key]
        self._clear_box(box)

        if tab_key == "coding" and not CODING_ENABLED_FOR_FREEZE:
            box.append(Adw.StatusPage(
                icon_name="changes-prevent-symbolic",
                title=_t("Codierung im Feature-Freeze deaktiviert"),
                description=_t("Schreib-/Codierfunktionen (2E/3B) bleiben deaktiviert, bis Backup, Rücklesen und 1-Klick-Wiederherstellung am echten Fahrzeug verifiziert sind."),
            ))
            return

        matched: list[tuple[dict, dict, str, dict]] = []
        hidden_experimental = 0
        hidden_mismatch = 0
        seen_acts: set[tuple[str, str]] = set()
        for idx, p in enumerate(ent["plugins"]):
            ecu_cfg = ent["ecus"][idx] if idx < len(ent["ecus"]) else (ent["ecus"][0] if ent["ecus"] else {"name": ent["name"], "protocol": "uds"})
            trust = get_plugin_trust_level(p)
            match_status, _match_reason = _vehicle_match(p, self.vehicle_info)
            if match_status != "match":
                hidden_mismatch += 1
                continue
            combined_acts = list(p.get("actions") or []) + list(ecu_cfg.get("actions") or [])
            for act in combined_acts:
                if isinstance(act, dict) and str(act.get("type", "")).lower() in action_types:
                    if is_unconfirmed_trust(trust) and not self.show_experimental:
                        hidden_experimental += 1
                        continue
                    akey = (str(act.get("name", "")), str(act.get("cmd", act.get("routine_id", ""))))
                    if akey not in seen_acts:
                        seen_acts.add(akey)
                        matched.append((ecu_cfg, act, trust, p))

        if not matched:
            if hidden_mismatch:
                desc = _t("Aktion(en) mit abweichendem oder ungeklärtem Fahrzeugabgleich wurden ausgeblendet.")
            elif hidden_experimental:
                desc = _t('{0} nicht unabhängig verifizierte oder experimentelle Aktion(en) ausgeblendet — aktivierbar unter Einstellungen → Design, Einheiten & Entwickler → Entwickleroptionen („Experimentelle Stellglied-Plugins anzeigen“).', hidden_experimental)
            else:
                desc = _t("Installierte Plugins definieren für dieses Steuergerät aktuell keine aktiven Routinen.")
            box.append(Adw.StatusPage(
                icon_name="security-high-symbolic",
                title=_t('Keine {0}-Befehle geladen', title),
                description=desc,
            ))
            return

        ro_hint = _t(" 🔒 Sicherheitsmodus 'Nur lesend' aktiv (oben rechts über 'Entsperren' freigeben).") if self.read_only_mode else ""
        grp = Adw.PreferencesGroup(
            title=_t('{0} (mit Schutzprüfung)', title),
            description=_t('Prüft verifizierte FIN, Spannung (≥ 11,8 V) und Stillstand (0 km/h).{0}', ro_hint),
        )
        for ecu_cfg, act, trust, plugin in matched:
            pre = act.get("preconditions", [_t("0 km/h"), _t("Zündung EIN"), _t("≥ 11,8 V")])
            t_prefix = _t("⚠️ [Experimentell] ") if trust == "experimental" else ""
            if is_unconfirmed_trust(trust) and trust != "experimental":
                t_prefix = _t("⚠️ [Selbst deklariert] ")
            row = Adw.ActionRow(
                title=_esc(f"{t_prefix}{act.get('name', title)}"),
                subtitle=_esc(_t('Vorbedingungen: {0}', ', '.join(pre))),
            )
            chk_btn = Gtk.Button(label=_t("Prüfen & Vorbereiten"), valign=Gtk.Align.CENTER, css_classes=["pill"])
            chk_btn.set_sensitive(self.connected and not self.read_only_mode)
            chk_btn.connect("clicked", lambda _b, e={"key": ent["key"], "ecu": ecu_cfg, "plugin": plugin}, a=act: self.on_prepare_action_cb(e, a))
            row.add_suffix(chk_btn)
            grp.add(row)
        box.append(grp)
