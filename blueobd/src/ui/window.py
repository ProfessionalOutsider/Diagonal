import datetime
import json
import math
import os
import random
import re
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from protocol.dtc_parser import clear_obd_dtcs, read_all_dtcs, read_freeze_frame
from protocol.dummy import DummyOBD2, DummyTransport
from protocol.obd2 import OBD2
from protocol.pid_defs import (
    PID_DEFINITIONS,
    decode_calids,
    decode_ecu_name,
    decode_obd_standard,
    decode_pid_response,
    decode_vin,
    query_supported_pids,
    read_readiness_status,
)
from protocol.plugin_loader import (
    APP_VERSION,
    CODING_ENABLED_FOR_FREEZE,
    delete_user_plugin,
    execute_actuator_action,
    inspect_plugin_file,
    inspect_plugin_folder,
    load_plugins,
    plugin_matches_vin,
    prepare_action_execution,
    run_ecu_probe,
    save_inspected_plugins,
    scan_ecu_presence,
)
from protocol.router import (
    AdapterProfile,
    BusRouter,
    assess_adapter_quality,
    build_adapter_profile,
    check_plugin_compatibility,
    classify_command_hex,
    compute_link_quality,
)
from protocol.uds import KWP2000, UDS
from transport.bluetooth_rfcomm import BluetoothRFCOMM, TransportDisconnectedError
from transport.transports import (
    PROTOCOL_OPTIONS,
    create_transport,
    scan_serial_ports,
)
from transport.usb_permissions import (
    build_usb_fix_command,
    inspect_usb_serial_status,
)
from ui.adapter_check import check_adapter
from ui.csv_viewer import CSVViewerWindow
from ui.dashboard_tile import DASHBOARD_PRESETS, DashboardTile
from ui.ecu_page import EcuDiagnosticsPage
from protocol.ecu_catalog import merge_ecu_probe_config
from protocol.report_builder import (
    build_dtc_report_sections,
    build_job_summary_sections,
    build_vehicle_profile_rows,
    format_ecu_probe_report,
)
from ui.pdf_report import ReportSection, open_report_preview, write_report_pdf
from ui.plugin_widgets import PluginManagerDialog, show_plugin_install_preview
from ui.preferences_dialog import JobArchiveDialog, SettingsDialog
from ui.session_dialogs import (
    show_action_prep_dialog,
    show_log_anonymize_dialog,
    show_safety_unlock_dialog,
    show_session_finish_dialog,
    show_session_recovery_dialog,
    show_vin_prompt_dialog,
)
from utils.i18n import _t, set_language
from utils.logger import DiagnosticLogger, LoggingTransport, PrivacyLeakError
from utils.session_store import SessionStore
from utils.settings_store import SettingsStore
from utils.units import convert_value_and_unit
from utils.vin import is_valid_vin_format, normalize_vin

MAX_RECORDED_SAMPLES = 50000
BAUD_OPTIONS = ["38400", "115200", "500000", "9600"]

APP_CSS = """
.volt-badge {
    border-radius: 999px;
    padding: 4px 11px;
    font-weight: 700;
    font-size: smaller;
    border: 1px solid alpha(@window_fg_color, 0.20);
}
.volt-idle {
    background-color: alpha(@window_fg_color, 0.12);
    color: @window_fg_color;
}
.volt-ok {
    background-color: #1b6e45;
    color: #ffffff;
}
.volt-low {
    background-color: #b01824;
    color: #ffffff;
}
.conn-badge {
    border-radius: 999px;
    padding: 3px 9px;
    background-color: alpha(@window_fg_color, 0.07);
    border: 1px solid alpha(@window_fg_color, 0.14);
}
.conn-badge:hover {
    background-color: alpha(@window_fg_color, 0.12);
}
.sig-bars {
    margin-bottom: 1px;
}
.sig-bar {
    min-width: 3px;
    border-radius: 1.5px;
    background-color: alpha(@window_fg_color, 0.20);
}
.sig-bar-1 { min-height: 4px; }
.sig-bar-2 { min-height: 7px; }
.sig-bar-3 { min-height: 10px; }
.sig-bar-4 { min-height: 13px; }
.sig-good  { background-color: @success_color; }
.sig-warn  { background-color: @warning_color; }
.sig-bad   { background-color: @error_color; }
.status-strip {
    background-color: alpha(@window_fg_color, 0.035);
    border-bottom: 1px solid alpha(@window_fg_color, 0.10);
    padding: 5px 14px;
}
.ampel-dot {
    min-width: 9px;
    min-height: 9px;
    border-radius: 999px;
}
.ampel-idle  { background-color: alpha(@window_fg_color, 0.28); }
.ampel-green { background-color: @success_color; }
.ampel-amber { background-color: @warning_color; }
.ampel-red   { background-color: @error_color; }
.mode-pill {
    border-radius: 999px;
    padding: 2px 10px;
    font-size: smaller;
    font-weight: 700;
}
.mode-ro {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}
.mode-ext {
    background-color: alpha(@warning_color, 0.18);
    color: @warning_color;
}
.ecu-sidebar {
    background-color: alpha(@window_fg_color, 0.03);
    border-right: 1px solid alpha(@window_fg_color, 0.10);
}
.ecu-dot {
    min-width: 9px;
    min-height: 9px;
    border-radius: 999px;
}
.ecu-dot-green { background-color: @success_color; }
.ecu-dot-amber { background-color: @warning_color; }
.ecu-dot-red   { background-color: @error_color; }
.ecu-chip {
    border-radius: 999px;
    padding: 2px 10px;
    font-size: smaller;
    font-weight: 600;
}
.ecu-chip-blue  { background-color: alpha(@accent_color, 0.16); color: @accent_color; }
.ecu-chip-green { background-color: alpha(@success_color, 0.16); color: @success_color; }
.ecu-chip-amber { background-color: alpha(@warning_color, 0.18); color: @warning_color; }
.ecu-chip-red   { background-color: alpha(@error_color, 0.16); color: @error_color; }
"""


def _esc(text) -> str:
    return GLib.markup_escape_text(str(text) if text is not None else "")


class BlueOBDWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="BlueOBD")
        self._apply_responsive_window_defaults()
        self.connect("close-request", self._on_close_request)
        self._install_css()

        self.config_dir = os.path.join(GLib.get_user_config_dir(), "blueobd")
        self.store = SettingsStore(self.config_dir)
        self.session_store = SessionStore(self.config_dir)
        self.app_settings = self.store.load_settings()
        self.workshop_info = self.store.load_workshop()
        self._configured_lang_pref = self.app_settings.get("language", "system")
        set_language(self._configured_lang_pref)
        self._apply_theme_setting(self.app_settings.get("theme", "system"))

        self.dashboard_cfg_path = os.path.join(self.config_dir, "dashboard.json")
        self.user_plugins_dir = os.path.join(self.config_dir, "plugins")

        self.logger = DiagnosticLogger()
        self.io_lock = threading.RLock()
        self._samples_lock = threading.Lock()

        self.transport_kind = "bluetooth"
        self.raw_transport = BluetoothRFCOMM()
        self.bt = LoggingTransport(self.raw_transport, self.logger, self.io_lock)
        self.obd = None
        self.uds = None
        self.kwp = None
        self.adapter_profile: AdapterProfile | None = None
        self.bus_router: BusRouter | None = None
        self.active_proto: str = "0"

        self.connected_target: str | None = None
        self.is_demo_mode = False
        self.read_only_mode = True  # Fail-closed Standard auf jedem Start
        self.live_running = False
        self._live_session_gen = 0
        self._vehicle_loading = False
        self._plugin_running = False
        self._watchdog_busy = False
        self._watchdog_fail_streak = 0
        self._plugin_stop_event = threading.Event()
        self._closing_confirmed = False

        self.supported_pids: set[str] = set()
        self.active_tiles: list[DashboardTile] = []
        self.dropdown_pid_codes: list[str] = []
        self._preset_action_keys: list[tuple[str, str]] = []
        self._updating_dropdown = False
        self.recorded_samples: list[dict] = []
        self._live_start_mono = 0.0

        self._active_vehicle_fp = ""
        self._vehicle_responding = False
        self._vin_prompt_shown_for_conn = False
        self._custom_adapter_names: list[str] = []
        self.last_vehicle_info: dict = {}
        self.last_dtc_grouped: dict = {}
        self.last_dtc_freeze: dict = {}
        self.last_dtc_report = ""
        self.last_plugin_results: list[dict] = []
        self.last_plugin_report = ""
        self.last_voltage_v: float | None = None
        self.loaded_plugins: list[dict] = []
        self._usb_ports: list[dict] = []
        self._recent_customers_cache: list[dict] = []

        self.active_session: dict | None = None
        self.current_job_id = self.store.new_job_id()
        self.current_job_created = None

        self._setup_actions()
        self._build_shell()

        self.logger.add_listener(lambda entry: GLib.idle_add(self._append_log_entry, entry))
        self.logger.log("INFO", _t("BlueOBD bereit (Sicherheitsmodus: Nur lesend)."))
        self.view_stack.set_visible_child_name("connection")
        self._refresh_plugins_catalog()
        self._refresh_recent_customers_dropdown()
        self._sync_developer_options_ui()
        self._sync_safety_mode_ui()
        self._update_link_badge()
        self._update_status_ampel()
        self._update_session_ui()

        # Startup-Routinen: Aufbewahrungsfrist & Crash-Recovery
        GLib.idle_add(self._run_startup_session_checks)
        GLib.timeout_add_seconds(3, self._watchdog_tick)
        GLib.timeout_add_seconds(30, self._periodic_session_autosave_tick)

    def _apply_responsive_window_defaults(self):
        self.set_resizable(True)
        self.set_size_request(460, 420)
        w, h = 1040, 680
        try:
            display = Gdk.Display.get_default()
            if display:
                monitors = display.get_monitors()
                if monitors and monitors.get_n_items() > 0:
                    geom = monitors.get_item(0).get_geometry()
                    if geom.width > 0 and geom.height > 0:
                        w = min(1220, max(580, int(geom.width * 0.88)))
                        h = min(790, max(460, int(geom.height * 0.86)))
        except Exception:
            pass
        self.set_default_size(w, h)

    def _install_css(self):
        display = Gdk.Display.get_default()
        if not display:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _build_shell(self):
        toolbar_view = Adw.ToolbarView()
        header_bar = Adw.HeaderBar()

        # Oben links: Voltmeter-Pill + kompakte Verbindungstyp- & Signalbalken-Anzeige
        self.volt_btn = Gtk.Button(label="-- V")
        self.volt_btn.add_css_class("volt-badge")
        self.volt_btn.add_css_class("volt-idle")
        self.volt_btn.set_tooltip_text(_t("Bordnetzspannung (Klicken zum Aktualisieren)"))
        self.volt_btn.connect("clicked", self._on_volt_badge_clicked)
        header_bar.pack_start(self.volt_btn)

        self.conn_badge_btn = Gtk.Button()
        self.conn_badge_btn.add_css_class("conn-badge")
        self.conn_badge_btn.set_tooltip_text(_t("Verbindungstyp & Signalqualität"))
        self.conn_badge_btn.connect("clicked", lambda _b: self.view_stack.set_visible_child_name("connection"))
        conn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5, valign=Gtk.Align.CENTER)
        self.conn_type_icon = Gtk.Image.new_from_icon_name("bluetooth-disabled-symbolic")
        self.conn_type_icon.set_pixel_size(14)
        conn_box.append(self.conn_type_icon)
        bars_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, valign=Gtk.Align.END)
        bars_box.add_css_class("sig-bars")
        self.sig_bars: list[Gtk.Box] = []
        for idx in range(1, 5):
            bar = Gtk.Box(valign=Gtk.Align.END)
            bar.add_css_class("sig-bar")
            bar.add_css_class(f"sig-bar-{idx}")
            bars_box.append(bar)
            self.sig_bars.append(bar)
        conn_box.append(bars_box)
        self.conn_badge_btn.set_child(conn_box)
        header_bar.pack_start(self.conn_badge_btn)

        self.view_stack = Adw.ViewStack()
        self.view_switcher = Adw.ViewSwitcher()
        self.view_switcher.set_stack(self.view_stack)
        self.view_switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header_bar.set_title_widget(self.view_switcher)
        self.win_title = Adw.WindowTitle(title="BlueOBD", subtitle="")
        self.switcher_bar = Adw.ViewSwitcherBar()
        self.switcher_bar.set_stack(self.view_stack)
        self.switcher_bar.set_reveal(False)

        menu = Gio.Menu()
        sec_jobs = Gio.Menu()
        sec_jobs.append(_t("Aufträge & Archiv…"), "win.open-jobs")
        sec_jobs.append(_t("Aktuellen Auftrag speichern"), "win.save-job")
        sec_jobs.append(_t("Neuer Auftrag (Felder leeren)"), "win.new-job")
        menu.append_section(None, sec_jobs)

        sec_tools = Gio.Menu()
        sec_tools.append(_t("CSV-Messfahrt öffnen…"), "win.open-csv")
        sec_tools.append(_t("Plugin-Manager…"), "win.open-plugins")
        menu.append_section(None, sec_tools)

        sec_app = Gio.Menu()
        sec_app.append(_t("Einstellungen…"), "win.open-settings")
        sec_app.append(_t("Über BlueOBD"), "win.about")
        menu.append_section(None, sec_app)

        self.menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        self.menu_btn.set_menu_model(menu)
        self.menu_btn.set_tooltip_text(_t("Menü & Einstellungen"))
        header_bar.pack_end(self.menu_btn)

        # Schmale, dauerhafte Status-Ampel + Sicherheitsmodus-Leiste
        status_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        status_strip.add_css_class("status-strip")

        self.ampel_adapter_dot, self.ampel_adapter_lbl = self._make_ampel_item(_t("Adapter: Getrennt"))
        self.ampel_vehicle_dot, self.ampel_vehicle_lbl = self._make_ampel_item(_t("Fahrzeug: —"))
        self.ampel_volt_dot, self.ampel_volt_lbl = self._make_ampel_item(_t("Spannung: —"))
        for dot, lbl in (
            (self.ampel_adapter_dot, self.ampel_adapter_lbl),
            (self.ampel_vehicle_dot, self.ampel_vehicle_lbl),
            (self.ampel_volt_dot, self.ampel_volt_lbl),
        ):
            item_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            item_box.append(dot)
            item_box.append(lbl)
            status_strip.append(item_box)

        self.ampel_hint_lbl = Gtk.Label(label="", xalign=0, css_classes=["caption", "dim-label"])
        self.ampel_hint_lbl.set_hexpand(True)
        self.ampel_hint_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        status_strip.append(self.ampel_hint_lbl)

        self.safety_mode_lbl = Gtk.Label(label=_t("Nur lesend"), css_classes=["mode-pill", "mode-ro"])
        status_strip.append(self.safety_mode_lbl)

        self.safety_mode_btn = Gtk.Button(label=_t("Entsperren"), css_classes=["flat", "caption"])
        self.safety_mode_btn.set_tooltip_text(_t("Sicherheitsmodus umschalten (läuft nach neuer Verbindung automatisch ab)"))
        self.safety_mode_btn.connect("clicked", self._on_safety_mode_clicked)
        status_strip.append(self.safety_mode_btn)

        self.alert_banner = Adw.Banner()
        self.alert_banner.set_revealed(False)
        self.alert_banner.connect("button-clicked", self._on_banner_action)

        content_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content_col.append(status_strip)
        content_col.append(self.alert_banner)
        self.view_stack.set_vexpand(True)
        content_col.append(self.view_stack)

        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(content_col)
        toolbar_view.add_top_bar(header_bar)
        toolbar_view.add_bottom_bar(self.switcher_bar)
        toolbar_view.set_content(self.toast_overlay)
        self.set_content(toolbar_view)
        try:
            bp_narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1120sp"))
            bp_narrow.add_setter(self.view_switcher, "policy", Adw.ViewSwitcherPolicy.NARROW)
            self.add_breakpoint(bp_narrow)
            bp_compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
            bp_compact.add_setter(header_bar, "title-widget", self.win_title)
            bp_compact.add_setter(self.switcher_bar, "reveal", True)
            self.add_breakpoint(bp_compact)
        except Exception:
            self.view_switcher.set_policy(Adw.ViewSwitcherPolicy.NARROW)

        self._build_connection_page()
        self._build_vehicle_page()
        self._build_ecu_page()
        self._build_diagnostics_page()
        self._build_live_data_page()
        self._build_log_page()

    @staticmethod
    def _make_ampel_item(initial_text: str):
        dot = Gtk.Box(valign=Gtk.Align.CENTER)
        dot.add_css_class("ampel-dot")
        dot.add_css_class("ampel-idle")
        lbl = Gtk.Label(label=initial_text, css_classes=["caption"])
        return dot, lbl

    @staticmethod
    def _set_ampel_dot(dot: Gtk.Box, state: str):
        for cls in ("ampel-idle", "ampel-green", "ampel-amber", "ampel-red"):
            dot.remove_css_class(cls)
        dot.add_css_class(f"ampel-{state}")

    def _update_link_badge(self):
        if not hasattr(self, "conn_type_icon") or not hasattr(self, "sig_bars"):
            return
        rtt = getattr(self.bt, "avg_rtt_ms", None) if self.connected_target else None
        q = compute_link_quality(
            connected=bool(self.connected_target),
            transport_kind=self.transport_kind,
            rtt_ms=rtt,
            fail_streak=self._watchdog_fail_streak,
            is_demo=self.is_demo_mode,
        )
        self.conn_type_icon.set_from_icon_name(q["icon"])
        self.conn_badge_btn.set_tooltip_text(q["tooltip"])
        active_bars = int(q["bars"])
        lvl = q["level"]
        lvl_cls = f"sig-{lvl}" if lvl in ("good", "warn", "bad") else ""
        for idx, bar in enumerate(self.sig_bars, start=1):
            for c in ("sig-good", "sig-warn", "sig-bad"):
                bar.remove_css_class(c)
            if idx <= active_bars and lvl_cls:
                bar.add_css_class(lvl_cls)

    def _update_status_ampel(self):
        hint_parts: list[str] = []

        # 1. Adapter
        if not self.connected_target:
            self._set_ampel_dot(self.ampel_adapter_dot, "idle")
            self.ampel_adapter_lbl.set_text(_t("Adapter: Getrennt"))
        else:
            q = assess_adapter_quality(self.adapter_profile)
            tier = q.get("tier", "standard")
            if tier in ("high", "standard", "demo"):
                self._set_ampel_dot(self.ampel_adapter_dot, "green")
            elif tier == "clone":
                self._set_ampel_dot(self.ampel_adapter_dot, "amber")
                if q.get("hint"):
                    hint_parts.append(q["hint"])
            else:
                self._set_ampel_dot(self.ampel_adapter_dot, "amber")
            self.ampel_adapter_lbl.set_text(_t('Adapter: {0}', q.get('label', 'Verbunden')))

        # 2. Fahrzeug
        if not self.connected_target:
            self._set_ampel_dot(self.ampel_vehicle_dot, "idle")
            self.ampel_vehicle_lbl.set_text(_t("Fahrzeug: —"))
        elif self._vehicle_responding:
            vin_now = str(self.last_vehicle_info.get("vin") or "").strip()
            has_vin = bool(vin_now and _t("Nicht verfügbar") not in vin_now and _t("Unbekannt") not in vin_now)
            self._set_ampel_dot(self.ampel_vehicle_dot, "green")
            self.ampel_vehicle_lbl.set_text(_t('Fahrzeug: {0}…', vin_now[:8]) if has_vin else _t("Fahrzeug: Antwortet"))
        else:
            self._set_ampel_dot(self.ampel_vehicle_dot, "amber")
            self.ampel_vehicle_lbl.set_text(_t("Fahrzeug: Wartet"))
            hint_parts.append(_t("Zündung einschalten, falls Steuergerät nicht antwortet."))

        # 3. Spannung
        volt = self.last_voltage_v
        if not self.connected_target or volt is None:
            self._set_ampel_dot(self.ampel_volt_dot, "idle")
            self.ampel_volt_lbl.set_text(_t("Spannung: —"))
        else:
            green_t = float(self.app_settings.get("volt_green_v", 12.0))
            warn_t = float(self.app_settings.get("volt_warn_v", 11.0))
            if volt < warn_t:
                self._set_ampel_dot(self.ampel_volt_dot, "red")
                self.ampel_volt_lbl.set_text(_t(f"Spannung: {volt:.1f} V"))
                hint_parts.insert(0, _t("Ladegerät anschließen — Batteriespannung kritisch."))
            elif volt < green_t:
                self._set_ampel_dot(self.ampel_volt_dot, "amber")
                self.ampel_volt_lbl.set_text(_t(f"Spannung: {volt:.1f} V"))
                hint_parts.append(_t("Batteriespannung niedrig."))
            else:
                self._set_ampel_dot(self.ampel_volt_dot, "green")
                self.ampel_volt_lbl.set_text(_t(f"Spannung: {volt:.1f} V"))

        self.ampel_hint_lbl.set_text(" • ".join(hint_parts))
        self._update_link_badge()

    def _sync_safety_mode_ui(self):
        if self.read_only_mode:
            self.safety_mode_lbl.set_text(_t("Nur lesend"))
            self.safety_mode_lbl.remove_css_class("mode-ext")
            self.safety_mode_lbl.add_css_class("mode-ro")
            self.safety_mode_btn.set_label(_t("Entsperren"))
        else:
            self.safety_mode_lbl.set_text(_t("Erweitert aktiv"))
            self.safety_mode_lbl.remove_css_class("mode-ro")
            self.safety_mode_lbl.add_css_class("mode-ext")
            self.safety_mode_btn.set_label(_t("Sperren"))
        if hasattr(self, "ecu_page"):
            self.ecu_page.set_security_state(
                self.read_only_mode,
                bool(self.app_settings.get("show_experimental_plugins", False)),
            )

    def _set_read_only_mode(self, enabled: bool, silent: bool = False):
        self.read_only_mode = bool(enabled)
        self._sync_safety_mode_ui()
        if not silent:
            if self.read_only_mode:
                self.logger.log("INFO", _t("Sicherheitsmodus wieder auf 'Nur lesend' gesetzt."))
                self._toast(_t("Sicherheitsmodus: Nur lesend aktiv"))
            else:
                self.logger.log("WARN", _t("Erweiterte Funktionen manuell freigegeben (gilt bis zum nächsten Verbinden/Fahrzeugwechsel)."))
                self._toast(_t("Erweiterte Funktionen aktiv (mit Schutzprüfung)"))

    def _on_safety_mode_clicked(self, _btn):
        if not self.read_only_mode:
            self._set_read_only_mode(True)
            return
        show_safety_unlock_dialog(self, lambda: self._set_read_only_mode(False))

    def _setup_actions(self):
        actions = {
            "open-settings": lambda _a, _p: self._open_settings_dialog(),
            "open-jobs": lambda _a, _p: self._open_job_archive(),
            "save-job": lambda _a, _p: self._save_current_job(show_toast=True),
            "new-job": lambda _a, _p: self._start_new_job(),
            "open-csv": lambda _a, _p: self._open_csv_viewer(None),
            "open-plugins": lambda _a, _p: self._open_plugin_manager(),
            "about": lambda _a, _p: self._show_about_dialog(),
        }
        for name, cb in actions.items():
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

        app = self.get_application()
        if app:
            app.set_accels_for_action("win.open-settings", ["<Ctrl>comma"])
            app.set_accels_for_action("win.save-job", ["<Ctrl>s"])
            app.set_accels_for_action("win.open-csv", ["<Ctrl>o"])

    @staticmethod
    def _apply_theme_setting(theme_code: str):
        mgr = Adw.StyleManager.get_default()
        if theme_code == "dark":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif theme_code == "light":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        else:
            mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

    def _toast(self, text: str):
        self.toast_overlay.add_toast(Adw.Toast.new(text))

    def _copy_to_clipboard(self, text: str, notice: str = _t("In Zwischenablage kopiert")):
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
            self._toast(notice)

    def _effective_workshop_for_pdf(self) -> dict:
        if not self.app_settings.get("show_workshop_in_pdf", True):
            return {}
        return dict(self.workshop_info)

    def _get_tv_text(self, tv: Gtk.TextView) -> str:
        buf = tv.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()

    def _set_tv_text(self, tv: Gtk.TextView, text: str):
        tv.get_buffer().set_text(text or "")

    def _on_settings_dialog_changed(self, new_settings: dict):
        old_lang = self.app_settings.get("language", "system")
        self.app_settings = dict(new_settings)
        new_lang = self.app_settings.get("language", "system")
        if new_lang != old_lang:
            self._toast(_t("Spracheinstellung gespeichert — greift beim nächsten Start."))
        self._apply_theme_setting(self.app_settings.get("theme", "system"))
        if self.app_settings.get("dont_save_customers", False):
            self.session_store.clear_customer_history()
            self._refresh_recent_customers_dropdown()
        unit_sys = self.app_settings.get("unit_system", "metric")
        for tile in self.active_tiles:
            if hasattr(tile, "set_unit_system"):
                tile.set_unit_system(unit_sys)
        self._refresh_pid_dropdown()
        self._refresh_presets_dropdown()
        self._update_voltage_badge(self.last_voltage_v, raw_uncalibrated=False)
        self._sync_developer_options_ui()
        self._sync_safety_mode_ui()
        self._update_status_ampel()
        self._push_ecu_connection_state()

    def _on_workshop_dialog_changed(self, new_ws: dict):
        self.workshop_info = dict(new_ws)

    def _on_cleanup_sessions_requested(self, mode: str, dlg_parent):
        if mode == "retention":
            ret = self.app_settings.get("session_retention", "off")
            if ret == "off":
                self._toast(_t("Aufbewahrungsfrist steht auf 'Aus' — nichts gelöscht."))
                return
            res = self.session_store.cleanup_completed_sessions(ret)
            self._toast(_t('Bereinigt: {0} Sitzung(en), {1} Ordner entfernt.', res['deleted_records'], res['deleted_folders']))
            return

        if mode == "all":
            alert = Adw.AlertDialog(
                heading=_t("Alle abgeschlossenen Sitzungen löschen?"),
                body=_t("Entfernt alle abgeschlossenen, nicht angehefteten Sitzungen und deren verwaltete Sitzungsordner. Die laufende Sitzung bleibt unberührt."),
            )
            alert.add_response("cancel", _t("Abbrechen"))
            alert.add_response("delete", _t("Alle löschen"))
            alert.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            alert.set_default_response("cancel")

            def _do_all(_d, r):
                if r == "delete":
                    res = self.session_store.delete_all_completed_sessions()
                    self._toast(_t('Gelöscht: {0} Sitzung(en), {1} Ordner.', res['deleted_records'], res['deleted_folders']))

            alert.connect("response", _do_all)
            alert.present(dlg_parent or self)

    def _open_settings_dialog(self):
        dlg = SettingsDialog(
            self,
            self.store,
            self.app_settings,
            self.workshop_info,
            on_settings_changed=self._on_settings_dialog_changed,
            on_workshop_changed=self._on_workshop_dialog_changed,
            on_open_archive=self._open_job_archive,
            session_store=self.session_store,
            on_cleanup_sessions=self._on_cleanup_sessions_requested,
        )
        dlg.present(self)

    def _show_about_dialog(self):
        dlg = Adw.AboutDialog(
            application_name="BlueOBD",
            application_icon="org.blueobd.BlueOBD",
            version=APP_VERSION,
            developer_name="BlueOBD Project",
            license_type=Gtk.License.GPL_3_0,
            comments=(
                _t("Freie, 100 % offline nutzbare Fahrzeugdiagnose für Linux (OBD-II / CAN / UDS / KWP).\n"
                "Hinweis: Experimentelles Open-Source-Diagnosetool (Standard: Nur lesend). Nutzung auf eigene Verantwortung.")
            ),
        )
        dlg.present(self)

    def _on_close_request(self, _win):
        if not self._closing_confirmed and self.active_session and SessionStore.has_meaningful_data(self.active_session):
            self._sync_ui_into_active_session()
            self.session_store.save_active_session(self.active_session)
            dlg = Adw.AlertDialog(
                heading=_t("Laufende Diagnose-Sitzung sichern?"),
                body=_t("Es läuft noch eine Diagnose-Sitzung. Du kannst sie vor dem Beenden abschließen oder beim nächsten Start automatisch wiederherstellen."),
            )
            dlg.add_response("cancel", _t("Zurück"))
            dlg.add_response("finish", _t("Sitzung abschließen…"))
            dlg.add_response("quit_keep", _t("Sichern & Beenden"))
            dlg.set_response_appearance("quit_keep", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("quit_keep")

            def _resp(_d, r):
                if r == "finish":
                    self._open_session_finish_flow()
                elif r == "quit_keep":
                    self._closing_confirmed = True
                    self.close()

            dlg.connect("response", _resp)
            dlg.present(self)
            return True

        if self.app_settings.get("auto_save_job_on_close", True) and self._has_job_content():
            self._save_current_job(show_toast=False)
        if self.active_session:
            self._sync_ui_into_active_session()
            self.session_store.save_active_session(self.active_session)
        self.live_running = False
        self._live_session_gen += 1
        self._plugin_stop_event.set()
        if self.uds:
            self.uds.stop_tester_present()
        try:
            self.bt.close()
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Sitzungs-Lifecycle (SessionStore: Autosave, Recovery, Ordner, Abschluss)
    # ------------------------------------------------------------------
    def _run_startup_session_checks(self):
        ret = self.app_settings.get("session_retention", "off")
        if ret != "off":
            res = self.session_store.cleanup_completed_sessions(ret)
            if res["deleted_records"] > 0:
                self.logger.log("INFO", _t("Aufbewahrung ({0}): {1} abgelaufene Sitzung(en) bereinigt.", ret, res["deleted_records"]))

        recovered = self.session_store.find_recoverable_session()
        if recovered:
            show_session_recovery_dialog(
                self,
                recovered,
                on_restore=self._restore_recovered_session,
                on_discard=self._discard_recovered_session,
            )
        return False

    def _restore_recovered_session(self, sess: dict):
        self.active_session = dict(sess)
        self.active_session["status"] = "paused_disconnected"
        if sess.get("customer"):
            self._apply_customer_info(sess["customer"])
        if sess.get("work_note"):
            self._set_tv_text(self.job_work_tv, sess["work_note"])
        if sess.get("hints_note"):
            self._set_tv_text(self.job_hints_tv, sess["hints_note"])
        if sess.get("vehicle_info"):
            self._apply_vehicle_info(sess["vehicle_info"])
        if sess.get("dtcs"):
            self.last_dtc_grouped = dict(sess["dtcs"])
            self.ecu_page.set_vehicle_and_dtc_data(self.last_vehicle_info, self.last_dtc_grouped)
        self._update_session_ui()
        self._toast(_t("Unterbrochene Sitzung wiederhergestellt"))
        self.logger.log("INFO", _t("Unterbrochene Sitzung wiederhergestellt: {0}", sess.get("session_id")))

    def _discard_recovered_session(self):
        self.session_store.clear_active_session()
        self.active_session = None
        self._update_session_ui()
        self._toast(_t("Unterbrochene Sitzung verworfen"))

    def _ensure_active_session(self, adapter_name: str = ""):
        if self.active_session is None:
            self.active_session = SessionStore.new_session(
                adapter_name=adapter_name,
                transport_kind="demo" if self.is_demo_mode else self.transport_kind,
                is_demo=self.is_demo_mode,
            )
            self.logger.log("INFO", _t("Diagnose-Sitzung gestartet ({0}).", self.active_session["session_id"]))
        else:
            self.active_session["status"] = "active"
            if adapter_name:
                self.active_session["adapter_name"] = adapter_name
        self._autosave_active_session()
        self._update_session_ui()

    def _sync_ui_into_active_session(self):
        if not self.active_session:
            return
        self.active_session["customer"] = self._get_customer_info()
        self.active_session["work_note"] = self._get_tv_text(self.job_work_tv)
        self.active_session["hints_note"] = self._get_tv_text(self.job_hints_tv)
        self.active_session["vehicle_info"] = dict(self.last_vehicle_info)
        self.active_session["dtcs"] = dict(self.last_dtc_grouped)
        self.active_session["dtc_count"] = sum(len(v) for v in self.last_dtc_grouped.values())
        self.active_session["ecu_results"] = list(self.last_plugin_results)

    def _autosave_active_session(self):
        if not self.active_session:
            return
        self._sync_ui_into_active_session()
        ok, err = self.session_store.save_active_session(self.active_session)
        if not ok:
            self.logger.log("WARN", _t("Sitzungs-Autosave fehlgeschlagen: {0}", err))

    def _periodic_session_autosave_tick(self):
        if self.active_session:
            self._autosave_active_session()
            self._update_session_ui()
        return True

    def _update_session_ui(self):
        if not hasattr(self, "session_status_row"):
            return
        is_connected = bool(self.connected_target)
        self.session_new_btn.set_sensitive(is_connected)
        self.session_new_btn.set_tooltip_text(
            _t("Neue Diagnose-Sitzung für das verbundene Fahrzeug starten")
            if is_connected
            else _t("Zuerst mit einem Adapter verbinden")
        )
        if not self.active_session:
            self.session_status_row.set_title(_t("Keine aktive Sitzung"))
            self.session_status_row.set_subtitle(_t("Startet automatisch beim Verbinden (inkl. Autosave &amp; Sitzungsordner)."))
            self.session_finish_btn.set_sensitive(False)
            self.session_new_btn.set_label(_t("Sitzung starten"))
            if hasattr(self, "job_session_row"):
                self.job_session_row.set_subtitle(_t("Noch keine Sitzung aktiv — startet automatisch beim Verbinden."))
            return

        sess = self.active_session
        started = str(sess.get("started_at") or "")
        try:
            st_hm = datetime.datetime.fromisoformat(started).strftime("%H:%M")
        except Exception:
            st_hm = started
        dur = SessionStore.compute_duration_text(sess)
        volt = SessionStore.voltage_summary(sess)
        vin = str(sess.get("vin") or "").strip()
        vin_txt = _t('FIN {0}', vin) + (" ✓" if sess.get("vin_verified") else _t(" (manuell)")) if vin else _t("Ohne FIN")
        state_lbl = _t("Läuft") if is_connected else _t("Läuft (Adapter getrennt)")

        self.session_status_row.set_title(_esc(_t('{0} seit {1} • {2}', state_lbl, st_hm, dur)))
        self.session_status_row.set_subtitle(_esc(_t('{0} • Bordnetz: {1} • Autosave aktiv', vin_txt, volt)))
        self.session_finish_btn.set_sensitive(True)
        self.session_new_btn.set_label(_t("Neue Sitzung"))

        if hasattr(self, "job_session_row"):
            self.job_session_row.set_subtitle(_esc(_t('Diagnosedauer: {0} • Bordnetz: {1} • {2}', dur, volt, vin_txt)))

    def _on_new_session_clicked(self, _btn=None):
        if not self.connected_target:
            self._toast(_t("Bitte zuerst mit einem Adapter verbinden, um eine Sitzung zu starten."))
            return
        if self.active_session and SessionStore.has_meaningful_data(self.active_session):
            self._open_session_finish_flow()
            return
        self.active_session = SessionStore.new_session(
            adapter_name=str(self.connected_target or ""),
            transport_kind="demo" if self.is_demo_mode else self.transport_kind,
            is_demo=self.is_demo_mode,
        )
        self._autosave_active_session()
        self._update_session_ui()
        self._toast(_t("Neue Diagnose-Sitzung gestartet"))

    def _on_finish_session_clicked(self, _btn=None):
        if not self.active_session:
            self._toast(_t("Keine laufende Sitzung vorhanden"))
            return
        dlg = Adw.AlertDialog(
            heading=_t("Sitzung beenden?"),
            body=_t("Möchtest du die laufende Diagnose-Sitzung abschließen? Im nächsten Schritt kannst du Kundendaten ergänzen, speichern oder die Übersicht als PDF drucken."),
        )
        dlg.add_response("cancel", _t("Abbrechen"))
        dlg.add_response("continue", _t("Weiter zum Abschluss"))
        dlg.set_response_appearance("continue", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("continue")
        dlg.connect("response", lambda _d, r: self._open_session_finish_flow() if r == "continue" else None)
        dlg.present(self)

    def _open_session_finish_flow(self):
        if not self.active_session:
            self._ensure_active_session()
        self._sync_ui_into_active_session()
        recent = [] if self.app_settings.get("dont_save_customers", False) else self.session_store.get_recent_customers()
        show_session_finish_dialog(
            self,
            session=self.active_session,
            current_customer=self._get_customer_info(),
            recent_customers=recent,
            work_note=self._get_tv_text(self.job_work_tv),
            hints_note=self._get_tv_text(self.job_hints_tv),
            connected=self.connected_target is not None,
            on_action=self._handle_session_finish_result,
        )

    def _handle_session_finish_result(self, action_name: str, payload: dict):
        if action_name == "cancel":
            return

        cust = payload.get("customer") or {}
        work_note = payload.get("work_note") or ""
        hints_note = payload.get("hints_note") or ""
        disconnect_after = bool(payload.get("disconnect_after"))

        self._apply_customer_info(cust)
        self._set_tv_text(self.job_work_tv, work_note)
        self._set_tv_text(self.job_hints_tv, hints_note)

        sess = self.active_session
        dur_text = SessionStore.compute_duration_text(sess) if sess else "—"
        job_snapshot = {
            "customer": cust,
            "work_note": work_note,
            "customer_hints": hints_note,
            "hints_note": hints_note,
            "duration_text": dur_text,
            "volt_min_v": (sess or {}).get("volt_min_v"),
            "volt_max_v": (sess or {}).get("volt_max_v"),
            "vehicle_info": dict(self.last_vehicle_info),
            "dtc_report": self.last_dtc_report,
            "plugin_report": self.last_plugin_report,
        }

        if sess:
            self._sync_ui_into_active_session()
            export_root = self.store.get_default_export_dir(self.app_settings)
            vin_mode = self.app_settings.get("vin_in_names", "full")
            self.session_store.ensure_session_folders(sess, export_root, vin_name_mode=vin_mode)
            save_cust = not bool(self.app_settings.get("dont_save_customers", False))
            ok_fin, err_fin = self.session_store.finalize_session(sess, save_customer=save_cust)
            if not ok_fin:
                self.logger.log("WARN", _t("Sitzungsabschluss: {0}", err_fin))

        if action_name in ("save", "print"):
            self._save_current_job(show_toast=False, status_override="abgeschlossen")
        self._refresh_recent_customers_dropdown()

        self.active_session = None
        self._update_session_ui()

        if action_name == "print":
            self._print_job_summary_from_dict(job_snapshot, include_live_dtcs=True)
            self._toast(_t("Sitzung abgeschlossen — Druckvorschau geöffnet"))
        elif action_name == "save":
            self._toast(_t("Sitzung abgeschlossen & gespeichert"))
        else:
            self._toast(_t("Sitzung beendet"))

        if disconnect_after and self.connected_target:
            self.disconnect_adapter()

    def _build_export_target(self, category: str, slug: str, ext: str) -> tuple[str, str]:
        """Liefert (Ordner, Dateiname) innerhalb des Sitzungsordners oder Export-Root."""
        export_root = self.store.get_default_export_dir(self.app_settings)
        vin_mode = self.app_settings.get("vin_in_names", "full")
        ok, path, _err = self.session_store.build_session_export_path(
            self.active_session,
            category=category,
            kind_slug=slug,
            ext=ext,
            export_root=export_root,
            vin_name_mode=vin_mode,
        )
        if ok and path:
            return os.path.dirname(path), os.path.basename(path)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return export_root, f"blueobd_{slug}_{ts}.{ext.lstrip('.')}"

    # ------------------------------------------------------------------
    # Voltmeter Badge (mit Spannungskorrektur) & Watchdog
    # ------------------------------------------------------------------
    def _apply_voltage_offset(self, raw_volt: float | None) -> float | None:
        if raw_volt is None:
            return None
        off = float(self.app_settings.get("volt_offset_v", 0.0))
        return round(float(raw_volt) + off, 2)

    def _update_voltage_badge(self, volt: float | None, raw_uncalibrated: bool = True):
        cal_v = self._apply_voltage_offset(volt) if raw_uncalibrated else volt
        self.last_voltage_v = cal_v
        for cls in ("volt-idle", "volt-ok", "volt-low"):
            self.volt_btn.remove_css_class(cls)

        if self.connected_target is None or cal_v is None:
            self.volt_btn.set_label("-- V")
            self.volt_btn.add_css_class("volt-idle")
            self._update_status_ampel()
            self._push_ecu_connection_state()
            return

        green_thresh = float(self.app_settings.get("volt_green_v", 12.0))
        warn_thresh = float(self.app_settings.get("volt_warn_v", 11.0))
        off = float(self.app_settings.get("volt_offset_v", 0.0))

        SessionStore.record_voltage(self.active_session, cal_v)
        self.volt_btn.set_label(f"{cal_v:.1f} V")
        self.volt_btn.add_css_class("volt-low" if cal_v < green_thresh else "volt-ok")
        off_txt = _t(f" (Offset {off:+.2f} V)") if abs(off) >= 0.01 else ""
        self.volt_btn.set_tooltip_text(
            _t(f"Bordnetz: {cal_v:.1f} V{off_txt} • Sitzung: {SessionStore.voltage_summary(self.active_session)} (Klicken zum Aktualisieren)")
        )

        if cal_v < warn_thresh:
            self.alert_banner.set_title(
                _t(f"Warnung: Niedrige Batteriespannung ({cal_v:.1f} V < {warn_thresh:.1f} V) — Ladegerät anschließen!")
            )
            self.alert_banner.set_button_label(_t("Verstanden"))
            self.alert_banner.set_revealed(True)
        elif "Batteriespannung" in (self.alert_banner.get_title() or ""):
            self.alert_banner.set_revealed(False)
        self._update_status_ampel()
        self._update_session_ui()
        self._push_ecu_connection_state()

    def _on_volt_badge_clicked(self, _btn):
        if not self.connected_target:
            self._toast(_t("Kein Adapter verbunden"))
            return
        if self._plugin_running or self._vehicle_loading:
            return
        threading.Thread(target=self._read_voltage_worker, daemon=True).start()

    def _read_voltage_worker(self):
        if self.is_demo_mode:
            GLib.idle_add(self._update_voltage_badge, 13.8 + random.uniform(-0.1, 0.1))
            return
        try:
            with self.io_lock:
                raw = self.bt.send_uds("AT RV")
            volt = decode_pid_response("RV", raw)
            if volt is not None:
                self._watchdog_fail_streak = 0
                GLib.idle_add(self._update_voltage_badge, volt)
        except Exception:
            pass

    def _watchdog_tick(self):
        if not self.connected_target or self.is_demo_mode:
            return True
        self._update_link_badge()
        if self._plugin_running or self._vehicle_loading or self._watchdog_busy:
            return True
        if hasattr(self.raw_transport, "check_socket_alive") and not self.raw_transport.check_socket_alive():
            self._handle_unexpected_disconnect(_t("Verbindung zum Diagnose-Adapter abgerissen."))
            return True
        if getattr(self.raw_transport, "consecutive_timeouts", 0) >= 3:
            self._handle_unexpected_disconnect(_t("Adapter antwortet nicht mehr (mehrfacher Timeout)."))
            return True

        last_io = getattr(self.bt, "last_io_ts", 0.0)
        if time.monotonic() - last_io > 6.0 and not self.live_running:
            self._watchdog_busy = True
            threading.Thread(target=self._watchdog_poll_worker, daemon=True).start()
        return True

    def _watchdog_poll_worker(self):
        try:
            with self.io_lock:
                self.bt.polling_context = True
                try:
                    raw = self.bt.send_uds("AT RV")
                finally:
                    self.bt.polling_context = False
            timed_out = getattr(self.raw_transport, "last_timed_out", False)
            volt = decode_pid_response("RV", raw)
            if timed_out or volt is None:
                self._watchdog_fail_streak += 1
                GLib.idle_add(self._update_link_badge)
                if self._watchdog_fail_streak >= 2:
                    GLib.idle_add(self._handle_unexpected_disconnect, _t("Adapter antwortet nicht (Watchdog)."))
            else:
                self._watchdog_fail_streak = 0
                GLib.idle_add(self._update_voltage_badge, volt)
                GLib.idle_add(self._update_link_badge)
        except (TransportDisconnectedError, OSError):
            GLib.idle_add(self._handle_unexpected_disconnect, _t("Adapter-Verbindung verloren."))
        except Exception:
            self._watchdog_fail_streak += 1
            if self._watchdog_fail_streak >= 2:
                GLib.idle_add(self._handle_unexpected_disconnect, _t("Adapter antwortet nicht."))
        finally:
            self._watchdog_busy = False

    def _handle_unexpected_disconnect(self, reason: str):
        if not self.connected_target:
            return False
        self.logger.log("ERR", reason)
        self.disconnect_adapter(force=True)
        self.alert_banner.set_title(_t('{0} Bitte Zündung und Adapter prüfen — Sitzung bleibt gesichert.', reason))
        self.alert_banner.set_button_label(_t("Neu verbinden"))
        self.alert_banner.set_revealed(True)
        return False

    def _on_banner_action(self, _banner):
        self.alert_banner.set_revealed(False)
        if self.connected_target is None:
            self.view_stack.set_visible_child_name("connection")

    # ------------------------------------------------------------------
    # Auftragsdaten, Kundenhistorie & Berichte (ohne ZE-Zähler)
    # ------------------------------------------------------------------
    def _get_customer_info(self) -> dict:
        return {
            "name": self.cust_name_entry.get_text().strip(),
            "plate": self.cust_plate_entry.get_text().strip(),
            "city": self.cust_city_entry.get_text().strip(),
            "phone": self.cust_phone_entry.get_text().strip(),
            "vehicle": self.cust_vehicle_entry.get_text().strip(),
            "mileage": self.cust_km_entry.get_text().strip(),
            "order_no": self.cust_order_entry.get_text().strip(),
            "note": self.cust_note_entry.get_text().strip(),
        }

    def _apply_customer_info(self, cust: dict):
        self.cust_name_entry.set_text(str(cust.get("name", "")))
        self.cust_plate_entry.set_text(str(cust.get("plate", "")))
        self.cust_city_entry.set_text(str(cust.get("city", "")))
        self.cust_phone_entry.set_text(str(cust.get("phone", "")))
        self.cust_vehicle_entry.set_text(str(cust.get("vehicle", "")))
        self.cust_km_entry.set_text(str(cust.get("mileage", "")))
        self.cust_order_entry.set_text(str(cust.get("order_no", "")))
        self.cust_note_entry.set_text(str(cust.get("note", "")))

    def _refresh_recent_customers_dropdown(self):
        if not hasattr(self, "recent_cust_row"):
            return
        if self.app_settings.get("dont_save_customers", False):
            self._recent_customers_cache = []
        else:
            self._recent_customers_cache = self.session_store.get_recent_customers()

        labels = [_t("Letzten Kunden übernehmen…")] + [
            f"{c.get('name') or _t('Ohne Name')}" + (f" ({c.get('plate')})" if c.get("plate") else "")
            for c in self._recent_customers_cache
        ]
        self._updating_dropdown = True
        self.recent_cust_row.set_model(Gtk.StringList.new(labels))
        self.recent_cust_row.set_selected(0)
        self.recent_cust_row.set_visible(bool(self._recent_customers_cache))
        self._updating_dropdown = False

    def _on_pick_recent_customer(self, row, _pspec):
        if self._updating_dropdown:
            return
        idx = row.get_selected()
        if idx <= 0 or idx - 1 >= len(self._recent_customers_cache):
            return
        picked = self._recent_customers_cache[idx - 1]
        self._apply_customer_info(picked)
        self._autosave_active_session()
        self._updating_dropdown = True
        row.set_selected(0)
        self._updating_dropdown = False
        self._toast(_t("Kundendaten übernommen"))

    def _has_job_content(self) -> bool:
        cust = self._get_customer_info()
        return bool(
            any(cust.values())
            or self._get_tv_text(self.job_work_tv)
            or self._get_tv_text(self.job_hints_tv)
            or self.last_vehicle_info.get("vin") not in (None, "", _t("Unbekannt"), _t("Nicht verfügbar"))
            or bool(self.last_dtc_report)
        )

    def _save_current_job(self, show_toast: bool = True, status_override: str | None = None):
        cust = self._get_customer_info()
        hints = self._get_tv_text(self.job_hints_tv)
        dur_text = SessionStore.compute_duration_text(self.active_session) if self.active_session else ""
        saved = self.store.save_job({
            "id": self.current_job_id,
            "created_at": self.current_job_created,
            "status": status_override or "offen",
            "customer": cust,
            "work_note": self._get_tv_text(self.job_work_tv),
            "hints_note": hints,
            "customer_hints": hints,
            "duration_text": dur_text,
            "volt_min_v": (self.active_session or {}).get("volt_min_v"),
            "volt_max_v": (self.active_session or {}).get("volt_max_v"),
            "vehicle_info": self.last_vehicle_info,
            "dtc_report": self.last_dtc_report,
            "plugin_report": self.last_plugin_report,
        })
        self.current_job_id = saved["id"]
        self.current_job_created = saved["created_at"]
        if not self.app_settings.get("dont_save_customers", False):
            self.session_store.record_recent_customer(cust)
            self._refresh_recent_customers_dropdown()
        self._autosave_active_session()
        if show_toast:
            self._toast(_t("Auftrag gespeichert"))

    def _clear_job_customer_and_notes(self):
        for e in (
            self.cust_name_entry,
            self.cust_plate_entry,
            self.cust_city_entry,
            self.cust_phone_entry,
            self.cust_vehicle_entry,
            self.cust_km_entry,
            self.cust_order_entry,
            self.cust_note_entry,
        ):
            e.set_text("")
        self._set_tv_text(self.job_work_tv, "")
        self._set_tv_text(self.job_hints_tv, "")

    def _start_new_job(self):
        self.current_job_id = self.store.new_job_id()
        self.current_job_created = None
        self._clear_job_customer_and_notes()
        self._toast(_t("Neuer Auftrag gestartet"))

    def _load_job_into_ui(self, job: dict):
        self.current_job_id = job["id"]
        self.current_job_created = job.get("created_at")
        self._apply_customer_info(job.get("customer") or {})
        self._set_tv_text(self.job_work_tv, job.get("work_note", ""))
        self._set_tv_text(self.job_hints_tv, job.get("hints_note") or job.get("customer_hints", ""))
        if job.get("vehicle_info"):
            self._apply_vehicle_info(job["vehicle_info"])
        if job.get("dtc_report"):
            self.last_dtc_report = job["dtc_report"]
        if job.get("plugin_report"):
            self.last_plugin_report = job["plugin_report"]
        self.view_stack.set_visible_child_name("vehicle")
        self._toast(_t("Auftrag geladen"))

    def _open_job_archive(self):
        dlg = JobArchiveDialog(
            self,
            self.store,
            on_load_job=self._load_job_into_ui,
            on_print_job=self._print_job_summary_from_dict,
            on_save_current=lambda: self._save_current_job(show_toast=True),
            on_new_job=self._start_new_job,
        )
        dlg.present(self)

    def _print_job_summary_from_dict(self, job: dict, include_live_dtcs: bool = False):
        veh = job.get("vehicle_info") or {}
        sections = build_job_summary_sections(
            job,
            live_dtc_grouped=self.last_dtc_grouped,
            include_live_dtcs=include_live_dtcs,
        )
        exp_dir, _fname = self._build_export_target("ergebnisse", "bericht", "pdf")
        open_report_preview(
            self,
            title=_t("BlueOBD Gesamtbericht") if include_live_dtcs else _t("BlueOBD Auftragszusammenfassung"),
            subtitle=_t("Werkstatt- &amp; Diagnosebericht"),
            vehicle_info=veh,
            customer_info=job.get("customer") or {},
            workshop_info=self._effective_workshop_for_pdf(),
            sections=sections,
            filename_prefix="Gesamtbericht" if include_live_dtcs else "Auftrag",
            show_vehicle_card=bool(veh),
            export_dir=exp_dir,
        )

    def _on_print_job_summary(self, _btn, full_report: bool = False):
        self._print_job_summary_from_dict({
            "customer": self._get_customer_info(),
            "work_note": self._get_tv_text(self.job_work_tv),
            "customer_hints": self._get_tv_text(self.job_hints_tv),
            "duration_text": SessionStore.compute_duration_text(self.active_session) if self.active_session else "—",
            "volt_min_v": (self.active_session or {}).get("volt_min_v"),
            "volt_max_v": (self.active_session or {}).get("volt_max_v"),
            "vehicle_info": self.last_vehicle_info,
            "dtc_report": self.last_dtc_report,
            "plugin_report": self.last_plugin_report,
        }, include_live_dtcs=full_report)

    # ------------------------------------------------------------------
    # Tab 1: Verbindung (Sitzungs-Karte + Bluetooth, USB Seriell, WiFi, Demo)
    # ------------------------------------------------------------------
    def _build_connection_page(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_overlay_scrolling(False)
        clamp = Adw.Clamp(maximum_size=860)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(20)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        # Karte: Diagnose-Sitzung
        sess_group = Adw.PreferencesGroup(
            title=_t("Diagnose-Sitzung"),
            description=_t("Startet automatisch beim Verbinden und sichert laufend atomar (.bak, Rechte 0600)."),
        )
        self.session_status_row = Adw.ActionRow(
            title=_t("Keine aktive Sitzung"),
            subtitle=_t("Startet automatisch beim Verbinden."),
        )
        self.session_new_btn = Gtk.Button(label=_t("Sitzung starten"), valign=Gtk.Align.CENTER, sensitive=False, css_classes=["pill"])
        self.session_new_btn.set_tooltip_text(_t("Zuerst mit einem Adapter verbinden"))
        self.session_new_btn.connect("clicked", self._on_new_session_clicked)
        self.session_finish_btn = Gtk.Button(
            label=_t("Sitzung abschließen…"),
            valign=Gtk.Align.CENTER,
            sensitive=False,
            css_classes=["pill", "suggested-action"],
        )
        self.session_finish_btn.connect("clicked", self._on_finish_session_clicked)
        self.session_status_row.add_suffix(self.session_new_btn)
        self.session_status_row.add_suffix(self.session_finish_btn)
        sess_group.add(self.session_status_row)
        box.append(sess_group)

        mode_group = Adw.PreferencesGroup(title=_t("Schnittstelle &amp; Protokoll"))
        self.demo_row = Adw.ActionRow(
            title=_t("Demo-Modus (Entwickleroption)"),
            subtitle=_t("Virtueller Fahrzeug-Simulator zum Offline-Testen ohne physischen Adapter"),
        )
        self.demo_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.demo_switch.connect("state-set", self.on_demo_toggled)
        self.demo_row.add_suffix(self.demo_switch)
        self.demo_row.set_activatable_widget(self.demo_switch)
        self.demo_row.set_visible(bool(self.app_settings.get("developer_demo_mode", False)))
        mode_group.add(self.demo_row)

        iface_row = Adw.ActionRow(
            title=_t("Adapter-Schnittstelle"),
            subtitle=_t("Bluetooth RFCOMM (Standard), USB Seriell oder WiFi TCP."),
        )
        self.iface_codes = ["bluetooth", "usb", "wifi"]
        self.iface_dropdown = Gtk.DropDown.new_from_strings([
            _t("Bluetooth (RFCOMM)"),
            _t("USB Seriell (ttyUSB / ttyACM)"),
            _t("WiFi / TCP (Netzwerk-Adapter)"),
        ])
        self.iface_dropdown.set_valign(Gtk.Align.CENTER)
        self.iface_dropdown.connect("notify::selected", self._on_interface_changed)
        iface_row.add_suffix(self.iface_dropdown)
        mode_group.add(iface_row)

        proto_row = Adw.ActionRow(
            title=_t("OBD-Protokoll"),
            subtitle=_t("Standard ist 'Automatisch'. Unterstützt alle gängigen OBD-II-, CAN- und K-Line-Protokolle."),
        )
        self.proto_dropdown = Gtk.DropDown.new_from_strings([_t(p[0]) for p in PROTOCOL_OPTIONS])
        self.proto_dropdown.set_valign(Gtk.Align.CENTER)
        self.proto_dropdown.set_selected(0)
        proto_row.add_suffix(self.proto_dropdown)
        mode_group.add(proto_row)
        box.append(mode_group)

        # Bluetooth Bereich
        self.bt_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.adapter_label = Gtk.Label(label=_t("Gekoppelte Bluetooth-Adapter"), xalign=0, css_classes=["title-4"])
        self.bt_panel.append(self.adapter_label)
        self.adapter_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.adapter_list.add_css_class("boxed-list")
        self.list_scroll = Gtk.ScrolledWindow(min_content_height=136)
        self.list_scroll.set_overlay_scrolling(False)
        self.list_scroll.set_child(self.adapter_list)
        self.bt_panel.append(self.list_scroll)
        box.append(self.bt_panel)

        # USB Seriell Bereich
        self.usb_panel = Adw.PreferencesGroup(title=_t("USB-Seriell-Adapter"), visible=False)
        usb_port_row = Adw.ActionRow(title=_t("Serieller Port (/dev/ttyUSB* / /dev/ttyACM*)"))
        self.usb_port_dropdown = Gtk.DropDown.new_from_strings([_t("Keine USB-Ports erkannt")])
        self.usb_port_dropdown.set_valign(Gtk.Align.CENTER)
        usb_port_row.add_suffix(self.usb_port_dropdown)
        self.usb_panel.add(usb_port_row)

        usb_baud_row = Adw.ActionRow(title=_t("Baudrate (Standard 115200, ältere Adapter oft 38400)"))
        self.usb_baud_dropdown = Gtk.DropDown.new_from_strings(BAUD_OPTIONS)
        self.usb_baud_dropdown.set_valign(Gtk.Align.CENTER)
        usb_baud_row.add_suffix(self.usb_baud_dropdown)
        self.usb_panel.add(usb_baud_row)

        self.usb_perm_row = Adw.ActionRow(
            title=_t("USB-Geräteberechtigung (Gruppe dialout)"),
            subtitle=_t("Prüfe Zugriff…"),
        )
        self.usb_perm_btn = Gtk.Button(label=_t("Befehl kopieren"), valign=Gtk.Align.CENTER, css_classes=["pill"])
        self.usb_perm_btn.connect("clicked", self._on_copy_usb_fix_clicked)
        self.usb_perm_row.add_suffix(self.usb_perm_btn)
        self.usb_panel.add(self.usb_perm_row)
        box.append(self.usb_panel)

        # WiFi TCP Bereich
        self.wifi_panel = Adw.PreferencesGroup(title=_t("WiFi / TCP-Adapter"), visible=False)
        self.wifi_host_entry = Adw.EntryRow(title=_t("IP-Adresse / Hostname"))
        self.wifi_host_entry.set_text("192.168.0.10")
        self.wifi_port_entry = Adw.EntryRow(title=_t("TCP-Port"))
        self.wifi_port_entry.set_text("35000")
        self.wifi_panel.add(self.wifi_host_entry)
        self.wifi_panel.add(self.wifi_port_entry)
        box.append(self.wifi_panel)

        btn_box = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        self.scan_btn = Gtk.Button(label=_t("Scannen"))
        self.scan_btn.add_css_class("pill")
        self.scan_btn.connect("clicked", self.on_scan)

        self.connect_btn = Gtk.Button(label=_t("Verbinden"))
        self.connect_btn.add_css_class("pill")
        self.connect_btn.add_css_class("suggested-action")
        self.connect_btn.connect("clicked", self.on_connect_clicked)

        quick_csv_btn = Gtk.Button()
        quick_csv_btn.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label=_t("CSV-Messfahrt öffnen…")))
        quick_csv_btn.add_css_class("pill")
        quick_csv_btn.connect("clicked", lambda _b: self._open_csv_viewer(None))

        btn_box.append(self.scan_btn)
        btn_box.append(self.connect_btn)
        btn_box.append(quick_csv_btn)
        box.append(btn_box)

        self.status = Gtk.Label(label=_t("Bereit. Adapter auswählen oder Demo-Modus aktivieren."), xalign=0)
        self.status.set_wrap(True)
        self.status.add_css_class("dim-label")
        box.append(self.status)

        self.result_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self.result_box)

        clamp.set_child(box)
        scroll.set_child(clamp)
        self.view_stack.add_titled_with_icon(scroll, "connection", _t("Verbindung"), "network-wireless-symbolic")

    def _clear_result_box(self):
        if hasattr(self, "result_box"):
            for child in list(self.result_box):
                self.result_box.remove(child)

    def _on_interface_changed(self, dropdown, _pspec):
        self.transport_kind = self.iface_codes[dropdown.get_selected()]
        if self.is_demo_mode:
            return
        self._clear_result_box()
        self.bt_panel.set_visible(self.transport_kind == "bluetooth")
        self.usb_panel.set_visible(self.transport_kind == "usb")
        self.wifi_panel.set_visible(self.transport_kind == "wifi")
        self.scan_btn.set_visible(self.transport_kind in ("bluetooth", "usb"))
        self._update_link_badge()
        if self.transport_kind == "usb":
            self.on_scan(None)

    # ------------------------------------------------------------------
    # Tab 2: Fahrzeug & Auftrag
    # ------------------------------------------------------------------
    def _build_vehicle_page(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_overlay_scrolling(False)
        clamp = Adw.Clamp(maximum_size=940)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(20)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.append(Gtk.Label(label=_t("Fahrzeug & Auftrag"), xalign=0, css_classes=["title-3"]))
        header_box.append(Gtk.Box(hexpand=True))

        archive_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="folder-open-symbolic", label=_t("Aufträge…")))
        archive_btn.add_css_class("pill")
        archive_btn.connect("clicked", lambda _b: self._open_job_archive())
        header_box.append(archive_btn)

        self.print_vehicle_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Steckbrief (PDF)")))
        self.print_vehicle_btn.add_css_class("pill")
        self.print_vehicle_btn.set_sensitive(False)
        self.print_vehicle_btn.connect("clicked", self._on_print_vehicle)
        header_box.append(self.print_vehicle_btn)

        self.copy_vehicle_btn = Gtk.Button(label=_t("Kopieren"))
        self.copy_vehicle_btn.add_css_class("pill")
        self.copy_vehicle_btn.set_sensitive(False)
        self.copy_vehicle_btn.connect("clicked", self._on_copy_vehicle)
        header_box.append(self.copy_vehicle_btn)

        self.vehicle_btn = Gtk.Button(label=_t("Aktualisieren"))
        self.vehicle_btn.add_css_class("pill")
        self.vehicle_btn.add_css_class("suggested-action")
        self.vehicle_btn.set_sensitive(False)
        self.vehicle_btn.connect("clicked", self.on_read_vehicle)
        header_box.append(self.vehicle_btn)
        box.append(header_box)

        # 1. Technische Fahrzeugdaten zuerst (Identifikation & Diagnose-Status)
        id_group = Adw.PreferencesGroup(
            title=_t("Identifikation &amp; Schnittstelle"),
            description=_t("Live aus dem Fahrzeug ausgelesene Kernwerte (FIN, Protokoll, Bordnetz)."),
        )
        self.vin_row = Adw.ActionRow(title=_t("Fahrgestellnummer (VIN)"), subtitle=_t("Unbekannt"))
        self.vin_copy_btn = Gtk.Button(valign=Gtk.Align.CENTER, sensitive=False, css_classes=["flat"])
        self.vin_copy_btn.set_child(Adw.ButtonContent(icon_name="edit-copy-symbolic", label=_t("Kopieren")))
        self.vin_copy_btn.set_tooltip_text(_t("Reine 17-stellige FIN für Autodata / ELSA kopieren"))
        self.vin_copy_btn.connect("clicked", self._on_copy_vin_clicked)
        self.vin_row.add_suffix(self.vin_copy_btn)
        self.calib_row = Adw.ActionRow(title=_t("Kalibrierungs-ID (CALID)"), subtitle=_t("Unbekannt"))
        self.ecu_row = Adw.ActionRow(title=_t("Steuergerät / Bus-Protokoll"), subtitle=_t("Unbekannt"))
        self.obd_std_row = Adw.ActionRow(title=_t("OBD-Standard"), subtitle=_t("Unbekannt"))
        self.volt_row = Adw.ActionRow(title=_t("Bordnetzspannung (OBD-Pin 16)"), subtitle=_t("Unbekannt"))
        for r in (self.vin_row, self.calib_row, self.ecu_row, self.obd_std_row, self.volt_row):
            id_group.add(r)
        box.append(id_group)

        stat_group = Adw.PreferencesGroup(title=_t("Diagnose- &amp; Abgasstatus (Mode 01 PID 01)"))
        self.mil_row = Adw.ActionRow(title=_t("Motorkontrollleuchte (MIL)"), subtitle=_t("Unbekannt"))
        self.fuel_row = Adw.ActionRow(title=_t("Antriebsart"), subtitle=_t("Unbekannt"))
        self.readiness_row = Adw.ActionRow(title=_t("Abgas-Monitore (Readiness)"), subtitle=_t("Unbekannt"))
        self.pids_row = Adw.ActionRow(title=_t("Unterstützte Mode-01-PIDs"), subtitle=_t("Unbekannt"))
        for r in (self.mil_row, self.fuel_row, self.readiness_row, self.pids_row):
            stat_group.add(r)
        box.append(stat_group)

        # 2. Sitzung, Berichte & Arbeitsnotizen
        doc_group = Adw.PreferencesGroup(
            title=_t("Sitzung, Archiv &amp; Berichte"),
            description=_t("Die Diagnosedauer wird automatisch aus Start- und Endzeit berechnet."),
        )
        self.job_session_row = Adw.ActionRow(
            title=_t("Sitzung &amp; Berichte"),
            subtitle=_t("Noch keine Sitzung aktiv — startet automatisch beim Verbinden."),
        )
        save_job_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="document-save-symbolic", label=_t("Speichern")), valign=Gtk.Align.CENTER)
        save_job_btn.add_css_class("pill")
        save_job_btn.connect("clicked", lambda _b: self._save_current_job(show_toast=True))
        self.job_session_row.add_suffix(save_job_btn)

        sum_pdf_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Auftrag (PDF)")), valign=Gtk.Align.CENTER)
        sum_pdf_btn.add_css_class("pill")
        sum_pdf_btn.connect("clicked", lambda b: self._on_print_job_summary(b, False))
        self.job_session_row.add_suffix(sum_pdf_btn)

        full_pdf_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="document-print-symbolic", label=_t("Gesamtbericht (PDF)")), valign=Gtk.Align.CENTER)
        full_pdf_btn.add_css_class("pill")
        full_pdf_btn.add_css_class("suggested-action")
        full_pdf_btn.connect("clicked", lambda b: self._on_print_job_summary(b, True))
        self.job_session_row.add_suffix(full_pdf_btn)
        doc_group.add(self.job_session_row)
        box.append(doc_group)

        notes_grid = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        self.job_work_tv = self._make_card_textview(notes_grid, _t("Durchgeführte Arbeiten / Diagnose-Fazit"))
        self.job_hints_tv = self._make_card_textview(notes_grid, _t("Hinweise für den Kunden (gelber Block im PDF)"))
        box.append(notes_grid)

        # 3. Optionale Kunden- & Auftragsdaten ganz unten (nur lokal / für PDFs)
        cust_group = Adw.PreferencesGroup(
            title=_t("Kunden- &amp; Auftragsdaten (optional, 100 % lokal)"),
            description=_t("Erscheinen im PDF-Bericht, niemals in anonymisierten Diagnose-Logs."),
        )
        self.recent_cust_row = Adw.ComboRow(title=_t("Schnellauswahl (letzte Kunden)"))
        self.recent_cust_row.set_model(Gtk.StringList.new([_t("Letzten Kunden übernehmen…")]))
        self.recent_cust_row.connect("notify::selected", self._on_pick_recent_customer)
        self.recent_cust_row.set_visible(False)
        cust_group.add(self.recent_cust_row)

        self.cust_name_entry = Adw.EntryRow(title=_t("Kunde / Name"))
        self.cust_plate_entry = Adw.EntryRow(title=_t("Kennzeichen"))
        self.cust_city_entry = Adw.EntryRow(title=_t("Anschrift / PLZ"))
        self.cust_phone_entry = Adw.EntryRow(title=_t("Telefon"))
        self.cust_vehicle_entry = Adw.EntryRow(title=_t("Fahrzeug / Modell / Baujahr"))
        self.cust_km_entry = Adw.EntryRow(title=_t("Kilometerstand"))
        self.cust_order_entry = Adw.EntryRow(title=_t("Auftragsnummer"))
        self.cust_note_entry = Adw.EntryRow(title=_t("Kundenbeanstandung / Symptom"))
        for r in (
            self.cust_name_entry,
            self.cust_plate_entry,
            self.cust_city_entry,
            self.cust_phone_entry,
            self.cust_vehicle_entry,
            self.cust_km_entry,
            self.cust_order_entry,
            self.cust_note_entry,
        ):
            cust_group.add(r)
        box.append(cust_group)

        clamp.set_child(box)
        scroll.set_child(clamp)
        self.view_stack.add_titled_with_icon(scroll, "vehicle", _t("Fahrzeug"), "system-run-symbolic")

    def _make_card_textview(self, parent_box: Gtk.Box, heading: str) -> Gtk.TextView:
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        col.add_css_class("card")
        lbl = Gtk.Label(label=heading, xalign=0, css_classes=["heading"])
        lbl.set_margin_top(10)
        lbl.set_margin_start(12)
        lbl.set_margin_end(12)
        col.append(lbl)
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        tv.set_top_margin(6)
        tv.set_bottom_margin(10)
        tv.set_left_margin(12)
        tv.set_right_margin(12)
        sc = Gtk.ScrolledWindow(min_content_height=82)
        sc.set_overlay_scrolling(False)
        sc.set_child(tv)
        col.append(sc)
        parent_box.append(col)
        return tv

    # ------------------------------------------------------------------
    # Tab 3: Steuergeräte (EcuDiagnosticsPage)
    # ------------------------------------------------------------------
    def _build_ecu_page(self):
        self.ecu_page = EcuDiagnosticsPage(
            on_read_dtc_cb=lambda *_a: self.on_read_dtcs(None),
            on_clear_dtc_cb=lambda *_a: self.on_clear_dtcs_clicked(None),
            on_probe_ecu_cb=self._on_ecu_probe_requested,
            on_prepare_action_cb=self._on_ecu_action_requested,
            on_open_dashboard_cb=lambda *_a: self.view_stack.set_visible_child_name("livedata"),
            on_open_plugins_mgr_cb=lambda *_a: self._open_plugin_manager(),
            on_import_plugin_cb=lambda *_a: self.on_import_plugin(None),
            on_import_folder_cb=lambda *_a: self.on_import_plugin_folder(None),
            on_scan_ecus_cb=self._on_ecu_bus_scan_requested,
        )
        self.view_stack.add_titled_with_icon(self.ecu_page, "ecus", _t("Steuergeräte"), "application-x-addon-symbolic")

    def _push_ecu_connection_state(self):
        if not hasattr(self, "ecu_page"):
            return
        proto = "—"
        if self.is_demo_mode:
            proto = _t("Demo • ISO 15765-4 CAN (11/500)")
        elif self.last_vehicle_info.get("ecu") and self.last_vehicle_info["ecu"] != "Unbekannt":
            proto = self.last_vehicle_info["ecu"]
        elif self.adapter_profile:
            proto = self.adapter_profile.summary()
        self.ecu_page.set_connection_state(
            self.connected_target is not None,
            proto_label=proto,
            voltage_v=self.last_voltage_v,
            warn_v=float(self.app_settings.get("volt_green_v", 12.0)),
        )

    def _refresh_plugins_catalog(self):
        extra_dirs = self.app_settings.get("extra_plugin_dirs", [])
        self.loaded_plugins = load_plugins(builtin_dir="", user_dir=self.user_plugins_dir, extra_dirs=extra_dirs)
        self.ecu_page.set_plugins(self.loaded_plugins)
        self._sync_safety_mode_ui()

    def _open_user_plugins_folder(self):
        os.makedirs(self.user_plugins_dir, mode=0o700, exist_ok=True)
        try:
            Gtk.FileLauncher.new(Gio.File.new_for_path(self.user_plugins_dir)).launch(self, None, None)
        except Exception:
            self._toast(_t('Plugin-Ordner: {0}', self.user_plugins_dir))

    def _open_plugin_manager(self):
        def _on_delete(plugin, dlg):
            ok, msg = delete_user_plugin(plugin, self.user_plugins_dir)
            self._toast(msg)
            self.logger.log("INFO" if ok else "WARN", _t("Plugin löschen: {0}", msg))
            self._refresh_plugins_catalog()
            dlg.populate(self.loaded_plugins)

        dlg = PluginManagerDialog(
            self,
            self.loaded_plugins,
            lambda: self.on_import_plugin(None),
            _on_delete,
            on_add_folder_cb=lambda: self.on_import_plugin_folder(None),
            on_open_folder_cb=self._open_user_plugins_folder,
        )
        dlg.present(self)

    def on_import_plugin(self, _btn):
        dialog = Gtk.FileDialog(title=_t("JSON-Plugin oder ZIP-Paket importieren"))
        f_filter = Gtk.FileFilter()
        f_filter.set_name(_t("BlueOBD Plugins (*.json, *.zip)"))
        f_filter.add_pattern("*.json")
        f_filter.add_pattern("*.zip")
        dialog.set_default_filter(f_filter)
        dialog.open(self, None, self._on_import_plugin_finish)

    def on_import_plugin_folder(self, _btn=None):
        Gtk.FileDialog(title=_t("Ordner mit JSON-Plugins importieren")).select_folder(
            self, None, self._on_import_plugin_folder_finish
        )

    def _on_import_plugin_folder_finish(self, dialog, result):
        try:
            gfile = dialog.select_folder_finish(result)
            path = gfile.get_path() if gfile else None
            if not path:
                return
            ok, plugins, skipped, msg = inspect_plugin_folder(path)
            if not ok or not plugins:
                self._toast(msg)
                self.logger.log("WARN", _t("Ordner-Import: {0}", msg))
                return

            def _do_install(selected_plugins=None):
                s_ok, s_msg = save_inspected_plugins(
                    selected_plugins if selected_plugins is not None else plugins,
                    self.user_plugins_dir,
                )
                self._toast(s_msg)
                self.logger.log("INFO" if s_ok else "WARN", _t("Ordner-Import: {0}", s_msg))
                if s_ok:
                    self._refresh_plugins_catalog()

            show_plugin_install_preview(self, plugins, os.path.basename(path) or path, _do_install, warnings=skipped, existing_plugins=self.loaded_plugins)
        except GLib.Error:
            pass
        except Exception as exc:
            self._toast(_t('Ordner-Import fehlgeschlagen: {0}', exc))

    def _on_import_plugin_finish(self, dialog, result):
        try:
            gfile = dialog.open_finish(result)
            if not gfile:
                return
            path = gfile.get_path()
            ok, plugins, msg = inspect_plugin_file(path)
            if not ok or not plugins:
                self._toast(msg)
                self.logger.log("WARN", _t("Plugin-Prüfung: {0}", msg))
                return

            def _do_install(selected_plugins=None):
                s_ok, s_msg = save_inspected_plugins(
                    selected_plugins if selected_plugins is not None else plugins,
                    self.user_plugins_dir,
                )
                self._toast(s_msg)
                self.logger.log("INFO" if s_ok else "WARN", _t("Plugin-Import: {0}", s_msg))
                if s_ok:
                    self._refresh_plugins_catalog()

            show_plugin_install_preview(self, plugins, os.path.basename(path or ""), _do_install, existing_plugins=self.loaded_plugins)
        except GLib.Error:
            pass
        except Exception as exc:
            self._toast(_t('Import fehlgeschlagen: {0}', exc))

    def _set_other_bus_controls(self, enabled: bool):
        active = enabled and (self.connected_target is not None)
        for btn in (self.dtc_btn, self.clear_dtc_btn, self.vehicle_btn, self.live_btn, self.raw_send_btn):
            btn.set_sensitive(active)

    def _pick_probe_target(self, ent: dict, args: tuple) -> tuple[dict | None, dict | None]:
        explicit_plugin = args[1] if len(args) > 1 and isinstance(args[1], dict) else None
        explicit_ecu = ent.get("ecu") or ent.get("ecu_cfg") or (args[2] if len(args) > 2 and isinstance(args[2], dict) else None)
        vin = str(self.last_vehicle_info.get("vin") or "").strip()
        return merge_ecu_probe_config(
            ent,
            explicit_plugin=explicit_plugin,
            explicit_ecu=explicit_ecu,
            vin=vin,
        )

    def _on_ecu_probe_requested(self, *args):
        ent = args[0] if args and isinstance(args[0], dict) else {}
        key = str(ent.get("key") or (args[0] if args and isinstance(args[0], str) else "ecu"))
        if self._plugin_running:
            self._plugin_stop_event.set()
            self._toast(_t("Stoppe laufende Steuergeräte-Abfrage…"))
            return
        if not self.connected_target:
            self._toast(_t("Bitte zuerst Adapter verbinden (oder Demo aktivieren)."))
            return
        plugin, ecu_cfg = self._pick_probe_target(ent, args)
        if not ecu_cfg:
            self._toast(_t("Für dieses Steuergerät ist kein Abfrage-Plugin hinterlegt."))
            return
        if plugin and self.adapter_profile:
            compat, note = check_plugin_compatibility(self.adapter_profile, plugin)
            if not compat:
                self._toast(note)
                return

        def _launch():
            self._start_ecu_probe_worker(key, plugin, ecu_cfg)

        if self.live_running:
            dlg = Adw.AlertDialog(
                heading=_t("Live-Dashboard pausieren?"),
                body=_t("Das Live-Dashboard belegt den Diagnose-Bus. Für die Steuergeräte-Abfrage wird es gestoppt."),
            )
            dlg.add_response("cancel", _t("Abbrechen"))
            dlg.add_response("stop", _t("Dashboard stoppen & abfragen"))
            dlg.set_response_appearance("stop", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("stop")
            dlg.connect("response", lambda _d, r: (self._stop_live_silently(), _launch()) if r == "stop" else None)
            dlg.present(self)
            return

        _launch()

    def _stop_live_silently(self):
        self.live_running = False
        self._live_session_gen += 1
        self.live_btn.set_label(_t("Start"))
        with self._samples_lock:
            self.export_csv_btn.set_sensitive(bool(self.recorded_samples))

    def _start_ecu_probe_worker(self, key: str, plugin: dict | None, ecu_cfg: dict):
        self._plugin_running = True
        self._plugin_stop_event = threading.Event()
        self._set_other_bus_controls(False)
        self.ecu_page.set_probing(True)
        self.logger.log("INFO", _t("Steuergeräte-Abfrage gestartet: {0}", ecu_cfg.get("name", key)))

        def _worker():
            res = None
            err = None
            try:
                with self.io_lock:
                    res = run_ecu_probe(
                        self.bt,
                        ecu_cfg,
                        is_demo=self.is_demo_mode,
                        stop_event=self._plugin_stop_event,
                        router=self.bus_router,
                        default_proto=self.active_proto,
                        logger=self.logger,
                    )
            except (TransportDisconnectedError, OSError) as exc:
                err = str(exc)
                GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung verloren: {0}', exc))
            except Exception as exc:
                err = str(exc)
                self.logger.log("ERR", _t("Steuergeräte-Abfrage fehlgeschlagen: {0}", exc))
            finally:
                GLib.idle_add(self._finish_ecu_probe, key, plugin, res, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_ecu_probe(self, key: str, plugin: dict | None, res: dict | None, err: str | None):
        self._plugin_running = False
        self._set_other_bus_controls(True)
        self.ecu_page.set_probing(False)
        if err:
            self._toast(_t('Abfrage fehlgeschlagen: {0}', err))
            return False
        if res:
            self.ecu_page.set_probe_result(key, res)
            self.last_plugin_results = [r for r in self.last_plugin_results if r.get("tx_id") != res.get("tx_id")] + [res]
            self.last_plugin_report = format_ecu_probe_report(res, fallback_key=key)
            self._autosave_active_session()
            if res.get("aborted"):
                self._toast(_t("Abfrage gestoppt — CAN-Header sauber zurückgesetzt"))
            else:
                self._toast(_t('{0} aktualisiert', res.get('ecu_name', 'Steuergerät')))
        return False

    def _on_ecu_bus_scan_requested(self, candidates: list[dict] | None = None):
        if self._plugin_running:
            self._plugin_stop_event.set()
            self._toast(_t("Stoppe laufenden Bus-Scan…"))
            return
        if not self.connected_target:
            self._toast(_t("Bitte zuerst Adapter verbinden (oder Demo aktivieren)."))
            return
        entries = list(candidates or self.ecu_page.get_scan_candidates())

        def _launch():
            self._start_ecu_scan_worker(entries)

        if self.live_running:
            dlg = Adw.AlertDialog(
                heading=_t("Live-Dashboard pausieren?"),
                body=_t("Das Live-Dashboard belegt den Diagnose-Bus. Für den Steuergeräte-Scan wird es gestoppt."),
            )
            dlg.add_response("cancel", _t("Abbrechen"))
            dlg.add_response("stop", _t("Dashboard stoppen & scannen"))
            dlg.set_response_appearance("stop", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("stop")
            dlg.connect("response", lambda _d, r: (self._stop_live_silently(), _launch()) if r == "stop" else None)
            dlg.present(self)
            return

        _launch()

    def _start_ecu_scan_worker(self, entries: list[dict]):
        self._plugin_running = True
        self._plugin_stop_event = threading.Event()
        self._set_other_bus_controls(False)
        self.ecu_page.set_scanning(True)
        self.logger.log("INFO", _t("Steuergeräte Bus-Scan gestartet ({0} Kandidaten)…", len(entries)))

        def _worker():
            res = None
            err = None
            try:
                with self.io_lock:
                    res = scan_ecu_presence(
                        self.bt,
                        entries,
                        is_demo=self.is_demo_mode,
                        stop_event=self._plugin_stop_event,
                        router=self.bus_router,
                        default_proto=self.active_proto,
                        adapter_profile=self.adapter_profile,
                        logger=self.logger,
                    )
            except (TransportDisconnectedError, OSError) as exc:
                err = str(exc)
                GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung verloren: {0}', exc))
            except Exception as exc:
                err = str(exc)
                self.logger.log("ERR", _t("Bus-Scan fehlgeschlagen: {0}", exc))
            finally:
                GLib.idle_add(self._finish_ecu_bus_scan, entries, res, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_ecu_bus_scan(self, entries: list[dict], res: dict | None, err: str | None):
        self._plugin_running = False
        self._set_other_bus_controls(True)
        self.ecu_page.set_scanning(False)
        if err:
            self._toast(_t('Bus-Scan fehlgeschlagen: {0}', err))
            return False
        if res:
            self.ecu_page.set_scan_results(res)
            gw_txt = _t("Gateway 710 aktiv") if res.get("gateway_detected") else _t("Direkt-CAN (kein UDS-Gateway)")
            cnt = int(res.get("reachable_count", 0))
            if res.get("aborted"):
                self._toast(_t('Bus-Scan gestoppt — {0} Steuergerät(e) bisher erkannt', cnt))
            else:
                self._toast(_t('Bus-Scan: {0} von {1} erreichbar ({2})', cnt, len(entries), gw_txt))
        return False

    def _current_verified_vin(self) -> tuple[str, bool]:
        if self.active_session:
            vin = str(self.active_session.get("vin") or "")
            ver = bool(self.active_session.get("vin_verified", False))
            if vin:
                return vin, ver
        raw_vin = normalize_vin(str(self.last_vehicle_info.get("vin") or "").replace("(DEMO)", ""))
        if is_valid_vin_format(raw_vin):
            return raw_vin, bool(self.is_demo_mode)
        return "", False

    def _on_ecu_action_requested(self, *args):
        if not self.connected_target or self._plugin_running:
            self._toast(_t("Bitte zuerst Adapter verbinden."))
            return
        ent = next((a for a in args if isinstance(a, dict) and ("ecu" in a or "key" in a)), {})
        act = next((a for a in args if isinstance(a, dict) and ("cmd" in a or "type" in a)), {})
        ecu_cfg = ent.get("ecu") or {}
        vmin = max(11.8, float(self.app_settings.get("volt_warn_v", 11.8)))
        voff = float(self.app_settings.get("volt_offset_v", 0.0))
        exp_vin, vin_ver = self._current_verified_vin()

        def _worker():
            try:
                with self.io_lock:
                    prep = prepare_action_execution(
                        self.bt,
                        ecu_cfg,
                        act,
                        is_demo=self.is_demo_mode,
                        volt_min=vmin,
                        volt_offset_v=voff,
                        expected_vin=exp_vin,
                        vin_verified=vin_ver,
                        read_only_mode=self.read_only_mode,
                    )
            except Exception as exc:
                prep = {"ok": False, "reason": str(exc)}
            GLib.idle_add(self._show_action_prep_dialog, ecu_cfg, act, prep)

        threading.Thread(target=_worker, daemon=True).start()

    def _show_action_prep_dialog(self, ecu_cfg: dict, act: dict, prep: dict):
        show_action_prep_dialog(self, ecu_cfg, act, prep, on_run=self._run_interactive_ecu_action)
        return False

    def _run_interactive_ecu_action(self, ecu_cfg: dict, act: dict):
        if not self.connected_target or self._plugin_running:
            self._toast(_t("Aktion derzeit nicht möglich."))
            return
        self._plugin_running = True
        self._set_other_bus_controls(False)
        self._toast(_t('Stellgliedtest läuft: {0}…', act.get('name', 'Aktion')))
        vmin = max(11.8, float(self.app_settings.get("volt_warn_v", 11.8)))
        voff = float(self.app_settings.get("volt_offset_v", 0.0))
        exp_vin, vin_ver = self._current_verified_vin()

        self._plugin_stop_event.clear()

        def _worker():
            try:
                res = execute_actuator_action(
                    self.bt,
                    ecu_cfg,
                    act,
                    is_demo=self.is_demo_mode,
                    router=self.bus_router,
                    default_proto=self.active_proto,
                    volt_min=vmin,
                    volt_offset_v=voff,
                    expected_vin=exp_vin,
                    vin_verified=vin_ver,
                    read_only_mode=self.read_only_mode,
                    logger=self.logger,
                    cancel_event=self._plugin_stop_event,
                )
            except Exception as exc:
                res = {"ok": False, "positive": False, "stop_ok": False, "message": str(exc)}
            GLib.idle_add(self._finish_interactive_ecu_action, act, res)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_interactive_ecu_action(self, act: dict, res: dict):
        self._plugin_running = False
        self._set_other_bus_controls(True)
        ok = bool(res.get("ok"))
        pos_only_no_stop = bool(res.get("positive")) and not bool(res.get("stop_ok", True))
        msg = res.get("message") or ("Erfolgreich" if ok else _t("Keine Antwort / Abgelehnt"))
        self._toast(f"{act.get('name', 'Stellglied')}: {msg}")
        status_txt = (
            _t("Positiv quittiert")
            if ok
            else (_t("Ausgeführt, aber Auto-Reset nicht bestätigt") if pos_only_no_stop else _t("Abgewiesen oder blockiert"))
        )
        body_lines = [
            _t('Ergebnis: {0}', status_txt),
            _t('Hinweis: {0}', msg),
        ]
        if res.get("raw"):
            body_lines.append(_t('\nRohantwort: {0}', res['raw']))
        if res.get("stop_raw"):
            body_lines.append(_t('Auto-Reset-Antwort: {0}', res['stop_raw']))
        dlg = Adw.AlertDialog(
            heading=_t('Stellgliedtest: {0}', act.get('name', 'Aktion')),
            body="\n".join(body_lines),
        )
        dlg.add_response("ok", _t("Schließen"))
        dlg.set_default_response("ok")
        dlg.present(self)
        return False

    # ------------------------------------------------------------------
    # Tab 4: Fehler (OBD-II Mode 03/07/0A + Auto-Save)
    # ------------------------------------------------------------------
    def _build_diagnostics_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(20)
        box.set_margin_bottom(24)
        box.set_margin_start(20)
        box.set_margin_end(20)

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.append(Gtk.Label(label=_t("Fehlercodes & Bedingungen"), xalign=0, css_classes=["title-3"]))
        header_box.append(Gtk.Box(hexpand=True))

        self.print_dtc_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Bericht (PDF)")), sensitive=False)
        self.print_dtc_btn.add_css_class("pill")
        self.print_dtc_btn.connect("clicked", self._on_print_dtcs)
        header_box.append(self.print_dtc_btn)

        self.copy_dtc_btn = Gtk.Button(label=_t("Kopieren"), sensitive=False)
        self.copy_dtc_btn.add_css_class("pill")
        self.copy_dtc_btn.connect("clicked", lambda _b: self._copy_to_clipboard(self.last_dtc_report, "Fehlerbericht kopiert"))
        header_box.append(self.copy_dtc_btn)

        self.clear_dtc_btn = Gtk.Button(label=_t("Löschen"), sensitive=False)
        self.clear_dtc_btn.add_css_class("pill")
        self.clear_dtc_btn.add_css_class("destructive-action")
        self.clear_dtc_btn.connect("clicked", self.on_clear_dtcs_clicked)
        header_box.append(self.clear_dtc_btn)

        self.dtc_btn = Gtk.Button(label=_t("Auslesen"), sensitive=False)
        self.dtc_btn.add_css_class("pill")
        self.dtc_btn.add_css_class("suggested-action")
        self.dtc_btn.connect("clicked", self.on_read_dtcs)
        header_box.append(self.dtc_btn)
        box.append(header_box)

        self.dtc_spinner = Gtk.Spinner(halign=Gtk.Align.CENTER, visible=False)
        box.append(self.dtc_spinner)

        self.dtc_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.dtc_scroll.set_overlay_scrolling(False)
        self.dtc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_end=10)
        self.dtc_scroll.set_child(self.dtc_box)
        box.append(self.dtc_scroll)

        self.view_stack.add_titled_with_icon(box, "diagnostics", _t("Fehler"), "dialog-warning-symbolic")

    # ------------------------------------------------------------------
    # Tab 5: Dashboard
    # ------------------------------------------------------------------
    def _build_live_data_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.append(Gtk.Label(label=_t("Dashboard"), xalign=0, css_classes=["title-3"]))

        self.preset_dropdown = Gtk.DropDown.new_from_strings(["Presets…"])
        self.preset_dropdown.connect("notify::selected", self.on_preset_selected)
        self.preset_dropdown.set_halign(Gtk.Align.END)
        self.preset_dropdown.set_hexpand(True)
        header_box.append(self.preset_dropdown)

        self.add_pid_dropdown = Gtk.DropDown.new_from_strings([_t("+ Messwert…")])
        self.add_pid_dropdown.connect("notify::selected", self.on_add_pid)
        self.add_pid_dropdown.set_size_request(210, -1)
        header_box.append(self.add_pid_dropdown)

        open_csv_btn = Gtk.Button(child=Adw.ButtonContent(icon_name="document-open-symbolic", label=_t("CSV öffnen…")))
        open_csv_btn.add_css_class("pill")
        open_csv_btn.connect("clicked", lambda _b: self._open_csv_viewer(None))
        header_box.append(open_csv_btn)

        self.export_csv_btn = Gtk.Button(
            icon_name="document-save-symbolic",
            sensitive=False,
            tooltip_text=_t("Aufgezeichnete Messwerte als CSV speichern"),
        )
        self.export_csv_btn.add_css_class("pill")
        self.export_csv_btn.connect("clicked", self.on_export_csv)
        header_box.append(self.export_csv_btn)

        self.live_btn = Gtk.Button(label=_t("Start"), sensitive=False)
        self.live_btn.add_css_class("pill")
        self.live_btn.add_css_class("suggested-action")
        self.live_btn.connect("clicked", self.toggle_live_data)
        header_box.append(self.live_btn)
        box.append(header_box)

        self.dashboard_flow = Gtk.FlowBox(
            valign=Gtk.Align.START,
            max_children_per_line=2,
            min_children_per_line=1,
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
            row_spacing=12,
            column_spacing=12,
            margin_end=8,
        )
        dash_scroll = Gtk.ScrolledWindow(vexpand=True)
        dash_scroll.set_overlay_scrolling(False)
        dash_scroll.set_child(self.dashboard_flow)
        box.append(dash_scroll)

        self.view_stack.add_titled_with_icon(box, "livedata", _t("Dashboard"), "applications-system-symbolic")

        self._refresh_presets_dropdown()
        self._refresh_pid_dropdown()
        for code in self._load_saved_tiles():
            self.add_tile(code, save=False)

    # ------------------------------------------------------------------
    # Tab 6: Diagnose-Log (mit Community-Anonymisierungs-Dialog)
    # ------------------------------------------------------------------
    def _build_log_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_box.append(Gtk.Label(label=_t("Diagnose-Log"), xalign=0, css_classes=["title-3"]))
        header_box.append(Gtk.Box(hexpand=True))

        self.hide_poll_switch = Gtk.CheckButton(label=_t("Live-Polling ausblenden"))
        self.hide_poll_switch.set_active(bool(self.app_settings.get("hide_polling_default", True)))
        self.hide_poll_switch.connect("toggled", lambda _b: self._rebuild_log_view())
        header_box.append(self.hide_poll_switch)

        clear_btn = Gtk.Button(label=_t("Leeren"))
        clear_btn.add_css_class("pill")
        clear_btn.connect("clicked", self._on_clear_log)
        header_box.append(clear_btn)

        copy_btn = Gtk.Button(label=_t("Kopieren"))
        copy_btn.add_css_class("pill")
        copy_btn.connect("clicked", lambda _b: self._request_log_export("copy"))
        header_box.append(copy_btn)

        export_btn = Gtk.Button(label=_t("Exportieren…"))
        export_btn.add_css_class("pill")
        export_btn.add_css_class("suggested-action")
        export_btn.connect("clicked", lambda _b: self._request_log_export("save"))
        header_box.append(export_btn)
        box.append(header_box)

        self.log_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_top_margin(10)
        self.log_view.set_bottom_margin(10)
        self.log_view.set_left_margin(12)
        self.log_view.set_right_margin(12)

        log_scroll = Gtk.ScrolledWindow(vexpand=True)
        log_scroll.set_overlay_scrolling(False)
        log_scroll.set_child(self.log_view)
        log_scroll.add_css_class("card")
        box.append(log_scroll)

        cmd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.raw_cmd_entry = Gtk.Entry(
            placeholder_text=_t("Rohbefehl senden (z. B. AT I, AT RV, 01 00, 22 F1 90)…"),
            hexpand=True,
        )
        self.raw_cmd_entry.connect("activate", self._on_send_raw_cmd)

        self.raw_send_btn = Gtk.Button(label=_t("Senden"), sensitive=False)
        self.raw_send_btn.add_css_class("pill")
        self.raw_send_btn.connect("clicked", self._on_send_raw_cmd)
        cmd_box.append(self.raw_cmd_entry)
        cmd_box.append(self.raw_send_btn)
        box.append(cmd_box)

        self.view_stack.add_titled_with_icon(box, "log", _t("Log"), "utilities-terminal-symbolic")

    def _collect_known_vins_for_redaction(self) -> list[str]:
        vins: list[str] = []
        for cand in (
            self.last_vehicle_info.get("vin"),
            (self.active_session or {}).get("vin"),
        ):
            clean = normalize_vin(str(cand or "").replace("(DEMO)", ""))
            if is_valid_vin_format(clean) and clean not in vins:
                vins.append(clean)
        return vins

    def _request_log_export(self, action_kind: str):
        default_anon = bool(self.app_settings.get("redact_community_logs", True))

        def _execute(anonymize: bool):
            try:
                text, stats = self.logger.build_export_text(
                    include_polling=not self.hide_poll_switch.get_active(),
                    redact_sensitive=anonymize,
                    extra_vins=self._collect_known_vins_for_redaction(),
                    custom_adapter_names=self._custom_adapter_names,
                    return_stats=True,
                )
            except PrivacyLeakError as exc:
                dlg = Adw.AlertDialog(
                    heading=_t("Export aus Datenschutzgründen abgebrochen"),
                    body=str(exc),
                )
                dlg.add_response("ok", _t("Verstanden"))
                dlg.set_default_response("ok")
                dlg.present(self)
                return

            summary_parts = []
            if anonymize:
                if stats.get("vins") or stats.get("hex_vins"):
                    summary_parts.append(_t('{0} FIN/Hex-FIN', stats.get('vins', 0) + stats.get('hex_vins', 0)))
                if stats.get("macs"):
                    summary_parts.append(_t('{0} MAC', stats['macs']))
                if stats.get("adapters"):
                    summary_parts.append(_t('{0} Adapter', stats['adapters']))
            stat_note = (
                _t(' (anonymisiert: {0})', ', '.join(summary_parts) if summary_parts else 'geprüft')
                if anonymize
                else _t(" (Original)")
            )

            if action_kind == "copy":
                self._copy_to_clipboard(text, _t('Diagnose-Log kopiert{0}', stat_note))
                return

            slug = "log_anonym" if anonymize else "log"
            exp_dir, fname = self._build_export_target("logs", slug, "txt")
            dialog = Gtk.FileDialog(title=_t("Diagnose-Log speichern"), initial_name=fname)
            if os.path.isdir(exp_dir):
                dialog.set_initial_folder(Gio.File.new_for_path(exp_dir))
            dialog.save(self, None, lambda d, r: self._on_export_log_finish(d, r, text, stat_note))

        if not self.app_settings.get("ask_log_anonymize", True):
            _execute(default_anon)
            return

        def _on_choice(mode: str, remember: bool):
            anon = mode == "anonymize"
            if remember:
                self.app_settings["ask_log_anonymize"] = False
                self.app_settings["redact_community_logs"] = anon
                self.store.save_settings(self.app_settings)
            _execute(anon)

        show_log_anonymize_dialog(self, default_anon, _on_choice)

    def _on_export_log_finish(self, dialog, result, log_text: str, stat_note: str):
        try:
            gfile = dialog.save_finish(result)
            if not gfile:
                return
            out_path = gfile.get_path()
            if os.path.islink(out_path):
                raise OSError(_t("Export über symbolischen Link aus Sicherheitsgründen blockiert."))
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(log_text)
            if self.active_session is not None:
                self.active_session.setdefault("exports", []).append(out_path)
                self._autosave_active_session()
            self._toast(_t('Log gespeichert{0}', stat_note))
        except GLib.Error:
            pass
        except Exception as e:
            self._toast(_t('Speichern fehlgeschlagen: {0}', e))

    def _append_log_entry(self, entry):
        if self.hide_poll_switch.get_active() and entry["polling"]:
            return False
        buf = self.log_view.get_buffer()
        buf.insert(buf.get_end_iter(), DiagnosticLogger.format_entry(entry) + "\n")
        mark = buf.get_mark("end") or buf.create_mark("end", buf.get_end_iter(), False)
        buf.move_mark(mark, buf.get_end_iter())
        self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
        return False

    def _rebuild_log_view(self):
        entries = self.logger.get_entries(include_polling=not self.hide_poll_switch.get_active())
        text = "\n".join(DiagnosticLogger.format_entry(e) for e in entries)
        self.log_view.get_buffer().set_text(text + ("\n" if text else ""))

    def _on_clear_log(self, _btn):
        self.logger.clear()
        self.log_view.get_buffer().set_text("")

    def _on_send_raw_cmd(self, _widget):
        raw_txt = self.raw_cmd_entry.get_text()
        cmd = raw_txt.strip()
        if not cmd or not self.obd or self._plugin_running:
            return
        if any(ord(c) < 0x20 or ord(c) == 0x7F or c == ";" for c in raw_txt) or len(cmd) > 256:
            self._toast(_t("Ungültige Steuerzeichen oder Länge im Rohbefehl"))
            return

        level, sid, reason = classify_command_hex(cmd)
        if level == "blocked":
            self._toast(_t('Blockiert: {0}', reason))
            self.logger.log("WARN", _t("Rohbefehl blockiert ({0}): {1}", sid, reason))
            return

        if (level == "write" or sid in ("2E", "3B")) and not CODING_ENABLED_FOR_FREEZE:
            self._toast(_t("Codierungs-/Schreibbefehle (2E/3B) sind in diesem Release deaktiviert."))
            self.logger.log("WARN", _t("Codierungsbefehl im Feature-Freeze blockiert ({0}): {1}", sid, cmd))
            return

        if level in ("write", "interactive") and self.read_only_mode:
            self._toast(_t("Im Modus 'Nur lesend' sind Schreib-/Stellgliedbefehle gesperrt."))
            self.logger.log("WARN", _t("Rohbefehl im Nur-Lesend-Modus blockiert: {0}", cmd))
            return

        def _dispatch():
            self.raw_cmd_entry.set_text("")

            def _w():
                try:
                    with self.io_lock:
                        self.bt.send_uds(cmd)
                except (TransportDisconnectedError, OSError) as exc:
                    GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung verloren: {0}', exc))

            threading.Thread(target=_w, daemon=True).start()

        if level in ("write", "interactive"):
            dlg = Adw.AlertDialog(
                heading=_t("Kritischen Befehl '{0}' senden?", cmd),
                body=_t('Klassifizierung: {0} (SID {1}) — {2}', level.upper(), sid or '?', reason),
            )
            dlg.add_response("cancel", _t("Abbrechen"))
            dlg.add_response("send", _t("Trotzdem senden"))
            dlg.set_response_appearance("send", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")
            dlg.connect("response", lambda _d, r: _dispatch() if r == "send" else None)
            dlg.present(self)
            return

        _dispatch()

    # ------------------------------------------------------------------
    # Dashboard Helpers, Custom Presets & CSV Viewer
    # ------------------------------------------------------------------
    def _open_csv_viewer(self, path=None):
        exp_dir, _fn = self._build_export_target("csv", "messfahrt", "csv")
        win = CSVViewerWindow(
            self,
            csv_path=path,
            vehicle_info=self.last_vehicle_info,
            customer_info=self._get_customer_info(),
            workshop_info=self._effective_workshop_for_pdf(),
            export_dir=exp_dir,
            unit_system=self.app_settings.get("unit_system", "metric"),
            default_print_mode=self.app_settings.get("csv_print_mode", "both"),
            default_time_unit=self.app_settings.get("time_axis_unit", "s"),
        )
        win.present()

    def _load_saved_tiles(self):
        try:
            with open(self.dashboard_cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                return [c for c in data if c in PID_DEFINITIONS]
        except Exception:
            pass
        return ["RV", "0C", "05"]

    def _save_tiles(self):
        try:
            os.makedirs(self.config_dir, exist_ok=True)
            if os.path.islink(self.dashboard_cfg_path):
                return
            with open(self.dashboard_cfg_path, "w", encoding="utf-8") as f:
                json.dump([tl.pid_code for tl in self.active_tiles], f)
        except Exception:
            pass

    def _refresh_presets_dropdown(self):
        self._updating_dropdown = True
        labels = ["Presets…"]
        actions: list[tuple[str, str]] = [("noop", "")]

        for name in DASHBOARD_PRESETS:
            labels.append(name)
            actions.append(("builtin", name))

        custom = self.app_settings.get("custom_presets") or {}
        for name in custom:
            labels.append(f"★ {name}")
            actions.append(("custom", name))

        labels.append(_t("＋ Aktuelle Kacheln als Preset speichern…"))
        actions.append(("save_custom", ""))
        if custom:
            labels.append(_t("－ Eigenes Preset löschen…"))
            actions.append(("delete_custom", ""))
        labels.append(_t("Alle Kacheln leeren"))
        actions.append(("clear", ""))

        self._preset_action_keys = actions
        self.preset_dropdown.set_model(Gtk.StringList.new(labels))
        self.preset_dropdown.set_selected(0)
        self._updating_dropdown = False

    def _refresh_pid_dropdown(self):
        self._updating_dropdown = True
        labels = [_t("+ Messwert hinzufügen…")]
        codes = []
        unit_sys = self.app_settings.get("unit_system", "metric")
        sorted_items = sorted(
            PID_DEFINITIONS.items(),
            key=lambda kv: (0 if kv[0] in self.supported_pids else 1, kv[1]["cat"], kv[0]),
        )
        for code, pdef in sorted_items:
            mark = "✓ " if code in self.supported_pids else ""
            raw_unit = pdef.get("unit", "")
            try:
                _, unit = convert_value_and_unit(0.0, raw_unit, unit_sys)
            except Exception:
                unit = raw_unit
            u_str = f" ({unit})" if unit else ""
            labels.append(f"{mark}[{pdef['cat']}] {pdef['name']}{u_str}")
            codes.append(code)

        self.dropdown_pid_codes = codes
        self.add_pid_dropdown.set_model(Gtk.StringList.new(labels))
        self.add_pid_dropdown.set_selected(0)
        self._updating_dropdown = False

    def on_preset_selected(self, dropdown, _pspec):
        if self._updating_dropdown:
            return
        idx = dropdown.get_selected()
        if idx <= 0 or idx >= len(self._preset_action_keys):
            return
        kind, key = self._preset_action_keys[idx]

        self._updating_dropdown = True
        dropdown.set_selected(0)
        self._updating_dropdown = False

        if kind == "save_custom":
            self._prompt_save_custom_preset()
            return
        if kind == "delete_custom":
            self._prompt_delete_custom_preset()
            return

        codes = []
        if kind == "builtin":
            codes = DASHBOARD_PRESETS.get(key, [])
        elif kind == "custom":
            codes = (self.app_settings.get("custom_presets") or {}).get(key, [])

        for tile in list(self.active_tiles):
            self.remove_tile(tile, save=False)
        for code in codes:
            self.add_tile(code, save=False)
        self._save_tiles()

    def _prompt_save_custom_preset(self):
        if not self.active_tiles:
            self._toast(_t("Keine Kacheln zum Speichern vorhanden"))
            return
        dlg = Adw.AlertDialog(heading=_t("Eigenes Dashboard-Preset speichern"), body=_t("Gib einen Namen für die aktuelle Kachel-Auswahl ein:"))
        entry = Gtk.Entry(placeholder_text=_t("z. B. Warmfahren / Leerlauf"))
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", _t("Abbrechen"))
        dlg.add_response("save", _t("Speichern"))
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")

        def _resp(_d, r):
            if r == "save":
                name = entry.get_text().strip()[:40]
                if not name:
                    return
                custom = dict(self.app_settings.get("custom_presets") or {})
                custom[name] = [tl.pid_code for tl in self.active_tiles]
                self.app_settings["custom_presets"] = custom
                self.store.save_settings(self.app_settings)
                self._refresh_presets_dropdown()
                self._toast(_t("Preset '{0}' gespeichert", name))

        dlg.connect("response", _resp)
        dlg.present(self)

    def _prompt_delete_custom_preset(self):
        custom = dict(self.app_settings.get("custom_presets") or {})
        names = list(custom.keys())
        if not names:
            return
        dlg = Adw.AlertDialog(heading=_t("Eigenes Preset löschen"), body=_t("Wähle das zu löschende Preset:"))
        dd = Gtk.DropDown.new_from_strings(names)
        dlg.set_extra_child(dd)
        dlg.add_response("cancel", _t("Abbrechen"))
        dlg.add_response("del", _t("Löschen"))
        dlg.set_response_appearance("del", Adw.ResponseAppearance.DESTRUCTIVE)

        def _resp(_d, r):
            if r == "del":
                name = names[dd.get_selected()]
                custom.pop(name, None)
                self.app_settings["custom_presets"] = custom
                self.store.save_settings(self.app_settings)
                self._refresh_presets_dropdown()
                self._toast(_t("Preset '{0}' entfernt", name))

        dlg.connect("response", _resp)
        dlg.present(self)

    def on_add_pid(self, dropdown, _pspec):
        if self._updating_dropdown:
            return
        idx = dropdown.get_selected()
        if idx > 0 and idx - 1 < len(self.dropdown_pid_codes):
            self.add_tile(self.dropdown_pid_codes[idx - 1], save=True)
            self._updating_dropdown = True
            dropdown.set_selected(0)
            self._updating_dropdown = False

    def add_tile(self, pid_code, save=True):
        if any(tl.pid_code == pid_code for tl in self.active_tiles):
            return
        pid_def = PID_DEFINITIONS.get(pid_code)
        if not pid_def:
            return
        tile = DashboardTile(
            pid_code,
            pid_def,
            self.remove_tile,
            unit_system=self.app_settings.get("unit_system", "metric"),
        )
        self.active_tiles.append(tile)
        self.dashboard_flow.append(tile)
        if save:
            self._save_tiles()

    def remove_tile(self, tile, save=True):
        if tile in self.active_tiles:
            self.active_tiles.remove(tile)
        parent = tile.get_parent()
        if parent and parent.get_parent() == self.dashboard_flow:
            self.dashboard_flow.remove(parent)
        elif parent == self.dashboard_flow:
            self.dashboard_flow.remove(tile)
        if save:
            self._save_tiles()

    # ------------------------------------------------------------------
    # Verbindung, Transports & Demo-Modus
    # ------------------------------------------------------------------
    def _sync_developer_options_ui(self):
        dev_demo = bool(self.app_settings.get("developer_demo_mode", False))
        if hasattr(self, "demo_row"):
            self.demo_row.set_visible(dev_demo)
        if not dev_demo and hasattr(self, "demo_switch"):
            if self.demo_switch.get_active() or self.is_demo_mode:
                self.demo_switch.set_active(False)
                self.on_demo_toggled(self.demo_switch, False)

    def on_demo_toggled(self, _switch, state=None):
        if state is None:
            state = self.demo_switch.get_active()
        self.is_demo_mode = state
        self._update_link_badge()
        if state:
            if self.connected_target and self.connected_target != "DEMO":
                self.disconnect_adapter(force=True)
            self.bt_panel.set_visible(False)
            self.usb_panel.set_visible(False)
            self.wifi_panel.set_visible(False)
            self.scan_btn.set_visible(False)
            self.iface_dropdown.set_sensitive(False)
            self.proto_dropdown.set_sensitive(False)
            if not self.connected_target:
                self.connect_btn.set_label(_t("Demo starten"))
                self.status.set_text(_t("Demo-Modus aktiv — kein physischer Adapter nötig."))
        else:
            self.iface_dropdown.set_sensitive(True)
            self.proto_dropdown.set_sensitive(True)
            self._on_interface_changed(self.iface_dropdown, None)
            if self.connected_target == "DEMO":
                self.disconnect_adapter(force=True)
            else:
                self.connect_btn.set_label(_t("Verbinden"))
                self.status.set_text(_t("Bereit. Adapter auswählen und verbinden."))
                if self.transport_kind in ("bluetooth", "usb"):
                    self.on_scan(None)

    def on_scan(self, _btn):
        if self.connected_target:
            self.status.set_text(_t("Bitte zuerst bestehende Verbindung trennen."))
            return
        self._clear_result_box()
        if self.transport_kind == "usb":
            usb_info = inspect_usb_serial_status(scan_serial_ports())
            ports = usb_info["ports"]
            self._usb_ports = ports
            self._update_usb_permission_ui(usb_info)
            labels = [p.get("label") or p.get("port") or str(p) for p in ports]
            if not labels:
                self.usb_port_dropdown.set_model(Gtk.StringList.new([_t("Keine USB-Ports gefunden")]))
                self.status.set_text(_t("Keine USB-Seriell-Geräte unter /dev/ttyUSB* / /dev/ttyACM* gefunden."))
            else:
                self.usb_port_dropdown.set_model(Gtk.StringList.new(labels))
                if usb_info["denied_ports"]:
                    self.status.set_text(_t('{0} USB-Port(s) erkannt — Berechtigung fehlt (Befehl kopieren & im Terminal ausführen).', len(labels)))
                else:
                    self.status.set_text(_t('{0} serieller Port(s) bereit.', len(labels)))
            return

        self.adapter_list.remove_all()
        self.status.set_text(_t("Suche gekoppelte Bluetooth-Geräte…"))
        threading.Thread(target=self._scan_bt_worker, daemon=True).start()

    def _scan_bt_worker(self):
        try:
            bt = BluetoothRFCOMM()
            devices = bt.scan_devices()
            self.logger.log("INFO", _t("Bluetooth-Scan abgeschlossen: {0} Gerät(e).", len(devices)))
            GLib.idle_add(self._populate_bt_devices, devices, None)
        except Exception as e:
            self.logger.log("ERR", _t("Bluetooth-Scan fehlgeschlagen: {0}", e))
            GLib.idle_add(self._populate_bt_devices, [], str(e))

    def _populate_bt_devices(self, devices, error):
        if error:
            self.status.set_text(_t('Scan-Fehler: {0}', error))
            return False
        if not devices:
            self.status.set_text(_t("Keine gekoppelten Geräte gefunden."))
            return False
        first_row = None
        for d in devices:
            row = Gtk.ListBoxRow()
            rb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            rb.set_margin_top(8)
            rb.set_margin_bottom(8)
            rb.set_margin_start(12)
            rb.set_margin_end(12)
            rb.append(Gtk.Label(label=f"{d['name']} ({d['mac']})", xalign=0))
            row.set_child(rb)
            row.mac = d["mac"]
            row.dev_name = d["name"]
            self.adapter_list.append(row)
            first_row = first_row or row
        if len(devices) == 1 and first_row:
            self.adapter_list.select_row(first_row)
            self.status.set_text(_t('1 Gerät gefunden und ausgewählt: {0}.', devices[0]['name']))
        else:
            self.status.set_text(_t('{0} Gerät(e) gefunden.', len(devices)))
        return False

    def on_connect_clicked(self, _btn):
        if self.connected_target:
            self.disconnect_adapter()
        else:
            self.connect_adapter()

    def connect_adapter(self):
        if self.is_demo_mode:
            self.active_proto = "0"
            self.status.set_text(_t("Starte Fahrzeug-Simulation…"))
            self.connect_btn.set_sensitive(False)
            threading.Thread(target=self._connect_worker, args=("DEMO", "Demo-Fahrzeug", "0", {}), daemon=True).start()
            return

        proto_code = PROTOCOL_OPTIONS[self.proto_dropdown.get_selected()][1]
        self.active_proto = proto_code
        if self.transport_kind == "bluetooth":
            row = self.adapter_list.get_selected_row()
            if not row:
                self.status.set_text(_t("Bitte zuerst einen Bluetooth-Adapter aus der Liste wählen."))
                return
            target = row.mac
            dev_name = getattr(row, "dev_name", target)
            if dev_name and dev_name not in self._custom_adapter_names:
                self._custom_adapter_names.append(dev_name)
            extra = {}
        elif self.transport_kind == "usb":
            if not self._usb_ports:
                self.status.set_text(_t("Kein USB-Port gefunden. Bitte Adapter anstecken und 'Scannen' klicken."))
                return
            idx = self.usb_port_dropdown.get_selected()
            entry = self._usb_ports[idx] if idx < len(self._usb_ports) else self._usb_ports[0]
            target = entry.get("port") or entry.get("device") or ""
            baud = int(BAUD_OPTIONS[self.usb_baud_dropdown.get_selected()])
            extra = {"baudrate": baud}
            dev_name = _t('USB {0} ({1})', target, baud)
        else:
            host = self.wifi_host_entry.get_text().strip()
            try:
                tcp_port = int(self.wifi_port_entry.get_text().strip())
            except ValueError:
                self.status.set_text(_t("Ungültiger TCP-Port."))
                return
            if not host:
                self.status.set_text(_t("Bitte IP-Adresse oder Hostname eingeben."))
                return
            target = f"{host}:{tcp_port}"
            extra = {"host": host, "port": tcp_port}
            dev_name = _t('WiFi {0}', target)

        self.status.set_text(_t('Verbinde mit {0} und prüfe Adapter…', dev_name))
        self.connect_btn.set_sensitive(False)
        self.scan_btn.set_sensitive(False)
        self.demo_switch.set_sensitive(False)
        self.iface_dropdown.set_sensitive(False)
        threading.Thread(target=self._connect_worker, args=(target, dev_name, proto_code, extra), daemon=True).start()

    def _connect_worker(self, target, dev_name, proto_code, extra):
        if self.is_demo_mode:
            self.raw_transport = DummyTransport()
            self.bt = LoggingTransport(self.raw_transport, self.logger, self.io_lock)
            self.obd = DummyOBD2()
            self.uds = UDS(self.bt)
            self.kwp = KWP2000(self.bt)
            self.adapter_profile = build_adapter_profile(self.bt, dev_name=dev_name, is_demo=True, logger=self.logger)
            self.bus_router = BusRouter(self.bt, self.adapter_profile, logger=self.logger)
            self.logger.set_adapter_info(Modus="Demo-Simulation", Protokoll=_t("Simuliert (ISO 15765-4)"))
            self.supported_pids = query_supported_pids(self.bt, is_demo=True)
            GLib.idle_add(self._on_connected_ui, target, dev_name, "ok", _t("Demo-Simulation aktiv"), _t("Simulierte Live-Daten, Fehlercodes und Steuergeräte bereit."))
            return

        self.raw_transport = create_transport(self.transport_kind)
        self.bt = LoggingTransport(self.raw_transport, self.logger, self.io_lock)
        self.logger.set_adapter_info(Modus=self.transport_kind.upper(), Adapter=dev_name, Wunschprotokoll=_t('SP {0}', proto_code))
        try:
            if self.transport_kind == "usb":
                self.raw_transport.connect(target, baudrate=int(extra.get("baudrate", 38400)))
            elif self.transport_kind == "wifi":
                self.raw_transport.connect(target)
            else:
                self.bt.connect(target)

            with self.io_lock:
                level, title, detail = check_adapter(self.bt, default_proto=proto_code)
                if level in ("ok", "limited"):
                    self.bt.send_uds("AT SH 7DF")
                    self.bt.send_uds(f"AT SP {proto_code}")
                    self.adapter_profile = build_adapter_profile(self.bt, dev_name=dev_name, is_demo=False, logger=self.logger)
                    self.bus_router = BusRouter(self.bt, self.adapter_profile, logger=self.logger)

            self.logger.log("INFO", _t("Adapter-Check: [{0}] {1} — {2}", level, title, detail))
            if level in ("ok", "limited"):
                self.obd = OBD2(self.bt)
                self.uds = UDS(self.bt)
                self.kwp = KWP2000(self.bt)
                self.supported_pids = query_supported_pids(self.bt, is_demo=False)
                GLib.idle_add(self._on_connected_ui, target, dev_name, level, title, detail)
            else:
                self.bt.close()
                GLib.idle_add(self._on_connect_failed, level, title, detail)
        except PermissionError as e:
            self.logger.log("ERR", _t("USB-Berechtigungsfehler: {0}", e))
            try:
                self.bt.close()
            except Exception:
                pass
            GLib.idle_add(self._on_usb_permission_denied, str(e))
        except Exception as e:
            self.logger.log("ERR", _t("Verbindungsfehler: {0}", e))
            try:
                self.bt.close()
            except Exception:
                pass
            GLib.idle_add(self._on_connect_failed, "fail", _t("Verbindung fehlgeschlagen"), str(e))

    def _on_connected_ui(self, target, dev_name, level, title, detail):
        # Jede neue Verbindung setzt den Sicherheitsmodus automatisch auf Nur-Lesend zurück
        self._set_read_only_mode(True, silent=True)
        self.alert_banner.set_revealed(False)
        self._watchdog_fail_streak = 0
        self._vin_prompt_shown_for_conn = False
        self._vehicle_responding = bool(self.is_demo_mode)
        self.connected_target = target

        for btn in (
            self.dtc_btn,
            self.clear_dtc_btn,
            self.copy_dtc_btn,
            self.print_dtc_btn,
            self.live_btn,
            self.vehicle_btn,
            self.copy_vehicle_btn,
            self.print_vehicle_btn,
            self.raw_send_btn,
        ):
            btn.set_sensitive(True)

        self.connect_btn.set_label(_t("Demo beenden") if self.is_demo_mode else "Trennen")
        self.connect_btn.remove_css_class("suggested-action")
        self.connect_btn.add_css_class("destructive-action")
        self.connect_btn.set_sensitive(True)
        self.scan_btn.set_sensitive(False)
        self.demo_switch.set_sensitive(True)

        # Adapterqualität bewerten & bei Clone-Verdacht klar hinweisen
        qual = assess_adapter_quality(self.adapter_profile)
        detail_full = detail
        if qual.get("tier") == "clone":
            self.logger.log("WARN", _t("Adapter-Güte: {0} — {1}", qual["label"], qual["hint"]))
            detail_full = _t('{0}\nHinweis: {1}', detail, qual['hint'])
        self._show_result(level, f"{title} ({qual.get('label', '')})", detail_full)

        # Sitzung automatisch starten (bzw. wieder aktiv setzen)
        self._ensure_active_session(adapter_name=dev_name)

        volt = getattr(self.adapter_profile, "voltage_v", None)
        self._update_voltage_badge(volt if volt is not None else (13.9 if self.is_demo_mode else None))

        self._refresh_pid_dropdown()
        self._update_status_ampel()
        self._push_ecu_connection_state()
        self.status.set_text(_t("Simulation läuft.") if self.is_demo_mode else "Verbunden.")
        self.on_read_vehicle(None)
        self.view_stack.set_visible_child_name("vehicle")

        if not self.is_demo_mode:
            dlg = Adw.AlertDialog(heading=f"{'✅' if level == 'ok' else '⚠️'} {title}", body=detail_full)
            dlg.add_response("ok", _t("Zum Fahrzeug-Steckbrief"))
            dlg.set_default_response("ok")
            dlg.present(self)
        else:
            self._toast(_t("Demo-Simulation aktiv (Nur-lesend)"))
        return False

    def _update_usb_permission_ui(self, usb_info: dict):
        if usb_info.get("denied_ports"):
            self.usb_perm_row.set_subtitle(_t("Zugriff gesperrt — Terminal-Befehl kopieren (Gruppe dialout)"))
            self.usb_perm_btn.set_label(_t("Befehl kopieren"))
            self.usb_perm_btn.add_css_class("suggested-action")
        elif usb_info.get("has_udev_rule") or usb_info.get("in_dialout"):
            self.usb_perm_row.set_subtitle(_t("USB-Seriell-Berechtigung aktiv (dialout / udev)"))
            self.usb_perm_btn.set_label(_t("Erneut prüfen"))
            self.usb_perm_btn.remove_css_class("suggested-action")
        else:
            self.usb_perm_row.set_subtitle(_t("Hinweis: Für USB-Adapter ist ggf. einmalig Gruppe 'dialout' nötig"))
            self.usb_perm_btn.set_label(_t("Befehl kopieren"))
            self.usb_perm_btn.remove_css_class("suggested-action")

    def _on_copy_usb_fix_clicked(self, _btn=None):
        if self.usb_perm_btn.get_label() == "Erneut prüfen" and self.transport_kind == "usb" and not self.connected_target:
            self.on_scan(None)
            return
        cmd = build_usb_fix_command()
        self._copy_to_clipboard(cmd, _t("Befehl kopiert — im Terminal ausführen und neu anmelden"))
        self.usb_perm_row.set_subtitle(_t('Terminal-Befehl kopiert: {0}', cmd))

    def _on_usb_permission_denied(self, detail: str):
        self._on_connect_failed("fail", _t("Keine USB-Berechtigung"), detail)
        manual_cmd = build_usb_fix_command()
        dlg = Adw.AlertDialog(
            heading=_t("USB-Adapter gesperrt (fehlende Berechtigung)"),
            body=(
                _t('Linux verweigert normalen Benutzern oft den Zugriff auf /dev/ttyUSB* / /dev/ttyACM*.\n\nEinmalig im Terminal ausführen und danach neu anmelden:\n{0}', manual_cmd)
            ),
        )
        dlg.add_response("close", _t("Schließen"))
        dlg.add_response("copy", _t("Befehl kopieren"))
        dlg.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("copy")
        dlg.connect("response", lambda _d, r: self._copy_to_clipboard(manual_cmd, "Terminal-Befehl kopiert") if r == "copy" else None)
        dlg.present(self)
        return False

    def _on_connect_failed(self, level, title, detail):
        self._show_result(level, title, detail)
        self.connect_btn.set_sensitive(True)
        self.scan_btn.set_sensitive(not self.is_demo_mode)
        self.demo_switch.set_sensitive(True)
        self.iface_dropdown.set_sensitive(not self.is_demo_mode)
        self.status.set_text(detail)
        self._update_status_ampel()
        return False

    def disconnect_adapter(self, force=False):
        self._plugin_stop_event.set()
        self.live_running = False
        self._live_session_gen += 1
        self._vehicle_loading = False
        self._plugin_stop_event.set()
        self._plugin_running = False
        self.live_btn.set_label(_t("Start"))

        # Verbindungsabbruch beendet die Sitzung NICHT — nur Status & Autosave aktualisieren
        if self.active_session:
            self.active_session["status"] = "paused_disconnected"
            self._autosave_active_session()

        if self.uds:
            self.uds.stop_tester_present()
        try:
            self.bt.close()
        except Exception:
            pass

        self.obd = None
        self.uds = None
        self.kwp = None
        self.adapter_profile = None
        self.bus_router = None
        self.connected_target = None
        self._vehicle_responding = False
        self.supported_pids = set()
        self._set_read_only_mode(True, silent=True)
        self._update_voltage_badge(None, raw_uncalibrated=False)

        for tile in self.active_tiles:
            tile.reset()
        for btn in (
            self.dtc_btn,
            self.clear_dtc_btn,
            self.copy_dtc_btn,
            self.print_dtc_btn,
            self.live_btn,
            self.vehicle_btn,
            self.copy_vehicle_btn,
            self.print_vehicle_btn,
            self.raw_send_btn,
        ):
            btn.set_sensitive(False)

        self.connect_btn.set_label(_t("Demo starten") if self.is_demo_mode else _t("Verbinden"))
        self.connect_btn.remove_css_class("destructive-action")
        self.connect_btn.add_css_class("suggested-action")
        self.connect_btn.set_sensitive(True)
        self.scan_btn.set_sensitive(not self.is_demo_mode)
        self.iface_dropdown.set_sensitive(not self.is_demo_mode)

        for r in (
            self.vin_row,
            self.calib_row,
            self.ecu_row,
            self.obd_std_row,
            self.volt_row,
            self.mil_row,
            self.fuel_row,
            self.readiness_row,
            self.pids_row,
        ):
            r.set_subtitle(_t("Unbekannt"))
        if hasattr(self, "vin_copy_btn"):
            self.vin_copy_btn.set_sensitive(False)
        self._refresh_pid_dropdown()
        self._update_status_ampel()
        self._update_session_ui()
        self._push_ecu_connection_state()
        self.status.set_text(_t("Demo beendet — Sitzung bleibt gesichert.") if self.is_demo_mode else _t("Verbindung getrennt — Sitzung bleibt gesichert."))
        self.view_stack.set_visible_child_name("connection")

        if not self.is_demo_mode and not force and self.transport_kind in ("bluetooth", "usb"):
            self.on_scan(None)

    def _show_result(self, level, title, detail):
        icon = {"ok": "✅", "limited": "⚠️", "fail": "❌"}.get(level, "ℹ️")
        for child in list(self.result_box):
            self.result_box.remove(child)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.add_css_class("card")
        title_lbl = Gtk.Label(label=f"{icon} {title}", xalign=0, css_classes=["title-4"])
        title_lbl.set_margin_top(12)
        title_lbl.set_margin_start(12)
        title_lbl.set_margin_end(12)
        detail_lbl = Gtk.Label(label=detail, xalign=0, wrap=True)
        detail_lbl.set_margin_bottom(12)
        detail_lbl.set_margin_start(12)
        detail_lbl.set_margin_end(12)
        card.append(title_lbl)
        card.append(detail_lbl)
        self.result_box.append(card)

    # ------------------------------------------------------------------
    # Fahrzeug-Steckbrief, FIN-Prompt & Fahrzeugwechsel-Absicherung
    # ------------------------------------------------------------------
    @staticmethod
    def _make_vehicle_fingerprint(info: dict) -> str:
        vin_raw = normalize_vin(str(info.get("vin", "")).replace("(DEMO)", ""))
        if is_valid_vin_format(vin_raw):
            return f"VIN:{vin_raw}"
        cal = str(info.get("calib", "")).strip()
        ecu = str(info.get("ecu", "")).strip()
        if cal not in ("", _t("Unbekannt"), _t("Nicht verfügbar")):
            return f"CAL:{cal}|{ecu}"
        return ""

    def _handle_vehicle_change_if_needed(self, info: dict):
        new_fp = self._make_vehicle_fingerprint(info)
        if not new_fp:
            return
        old_fp = self._active_vehicle_fp
        self._active_vehicle_fp = new_fp
        if not old_fp or old_fp == new_fp:
            return

        # Fahrzeugwechsel: sofort Nur-Lesend aktivieren & alte Fahrzeugdaten bereinigen
        self._set_read_only_mode(True, silent=True)
        self.last_dtc_grouped = {}
        self.last_dtc_freeze = {}
        self.last_dtc_report = ""
        self.last_plugin_results = []
        self.last_plugin_report = ""
        with self._samples_lock:
            self.recorded_samples = []
        self.export_csv_btn.set_sensitive(False)
        for child in list(self.dtc_box):
            self.dtc_box.remove(child)
        for tile in self.active_tiles:
            tile.reset()
        self.ecu_page.clear_vehicle_session()
        self.logger.clear_vehicle_info()

        if self.active_session and SessionStore.has_meaningful_data(self.active_session):
            dlg = Adw.AlertDialog(
                heading=_t("Anderes Fahrzeug erkannt"),
                body=_t("Alte Fehlercodes und Messdaten wurden geleert und der Modus auf 'Nur lesend' zurückgesetzt. Möchtest du die bisherige Sitzung jetzt abschließen?"),
            )
            dlg.add_response("keep", _t("Aktuelle Sitzung weiterführen"))
            dlg.add_response("finish", _t("Alte Sitzung abschließen…"))
            dlg.set_response_appearance("finish", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("finish")
            dlg.connect("response", lambda _d, r: self._open_session_finish_flow() if r == "finish" else None)
            dlg.present(self)
        else:
            self._toast(_t("Fahrzeugwechsel erkannt — Daten bereinigt & Nur-lesend aktiv"))

    def on_read_vehicle(self, _btn):
        if not self.obd or self._vehicle_loading or self._plugin_running:
            return
        self._vehicle_loading = True
        self.vehicle_btn.set_sensitive(False)
        threading.Thread(target=self._vehicle_worker, daemon=True).start()

    def _finish_vehicle_refresh(self, info):
        self._vehicle_loading = False
        self.vehicle_btn.set_sensitive(self.connected_target is not None and not self._plugin_running)
        if info:
            self._vehicle_responding = bool(
                info.get("_responded", False)
                or self.is_demo_mode
                or info.get("vin") not in (None, "", _t("Unbekannt"), _t("Nicht verfügbar"))
                or info.get("ecu") not in (None, "", _t("Unbekannt"))
            )
            self._handle_vehicle_change_if_needed(info)
            self._apply_vehicle_info(info)

            # FIN in Sitzung übernehmen (oder bei fehlender FIN händisch abfragen)
            vin_clean = normalize_vin(str(info.get("vin", "")).replace("(DEMO)", ""))
            if is_valid_vin_format(vin_clean):
                if self.active_session is not None:
                    SessionStore.set_vehicle_vin(self.active_session, vin_clean, verified=True)
                    export_root = self.store.get_default_export_dir(self.app_settings)
                    self.session_store.ensure_session_folders(
                        self.active_session,
                        export_root,
                        vin_name_mode=self.app_settings.get("vin_in_names", "full"),
                    )
                    self._autosave_active_session()
            elif not self._vin_prompt_shown_for_conn and self.connected_target is not None:
                self._vin_prompt_shown_for_conn = True
                show_vin_prompt_dialog(
                    self,
                    on_manual_vin=self._on_manual_vin_entered,
                    on_skip_with_plate=self._on_vin_prompt_skipped,
                )

            if info.get("_volt_num") is not None:
                self._update_voltage_badge(info["_volt_num"])
            else:
                self._update_status_ampel()
            self._update_session_ui()
        return False

    def _on_manual_vin_entered(self, cleaned_vin: str, plate: str):
        if self.active_session is not None:
            # Manuell eingegebene FIN ist NICHT verifiziert (Fail-Closed!)
            SessionStore.set_vehicle_vin(self.active_session, cleaned_vin, verified=False)
            if plate and not self.cust_plate_entry.get_text().strip():
                self.cust_plate_entry.set_text(plate)
            self._sync_ui_into_active_session()
            export_root = self.store.get_default_export_dir(self.app_settings)
            self.session_store.ensure_session_folders(
                self.active_session,
                export_root,
                vin_name_mode=self.app_settings.get("vin_in_names", "full"),
            )
            self._autosave_active_session()
        info = dict(self.last_vehicle_info)
        info["vin"] = _t('{0} (manuell)', cleaned_vin)
        self._apply_vehicle_info(info)
        self._update_session_ui()
        self._toast(_t('Manuelle FIN übernommen: {0} (nur für Ordner/Bericht)', cleaned_vin))

    def _on_vin_prompt_skipped(self, plate: str):
        if plate and not self.cust_plate_entry.get_text().strip():
            self.cust_plate_entry.set_text(plate)
        if self.active_session is not None:
            self._sync_ui_into_active_session()
            export_root = self.store.get_default_export_dir(self.app_settings)
            self.session_store.ensure_session_folders(
                self.active_session,
                export_root,
                vin_name_mode=self.app_settings.get("vin_in_names", "full"),
            )
            self._autosave_active_session()
        self._update_session_ui()
        self._toast(_t("Sitzung läuft ohne FIN"))

    def _vehicle_worker(self):
        if self.is_demo_mode:
            readiness = read_readiness_status(self.bt, is_demo=True)
            info = {
                "vin": _t("TEST0000000000001 (Demo)"),
                "calib": _t("CAL-DEMO-01 (Demo)"),
                "ecu": _t("Motorsteuergerät (ECM) • ISO 15765-4 CAN (11 bit, 500 kbaud)"),
                "std": "OBD-II / EOBD",
                "volt": _t("13.9 V (Simulation)"),
                "_volt_num": 13.9,
                "_responded": True,
                "mil": _t('AN ({0} Fehler)', readiness['dtc_count']) if readiness["mil_on"] else "AUS",
                "fuel": readiness["fuel_type"],
                "readiness": readiness["monitors_ready"],
                "pids": _t('{0} Mode-01-PIDs erkannt', len(self.supported_pids)),
            }
            self.logger.set_adapter_info(VIN=info["vin"], Bus=info["ecu"])
            GLib.idle_add(self._finish_vehicle_refresh, info)
            return

        info = {
            "vin": _t("Nicht verfügbar"),
            "calib": _t("Nicht verfügbar"),
            "ecu": _t("Unbekannt"),
            "std": _t("Unbekannt"),
            "volt": _t("Unbekannt"),
            "_volt_num": None,
            "_responded": False,
            "mil": _t("Unbekannt"),
            "fuel": _t("Unbekannt"),
            "readiness": _t("Unbekannt"),
            "pids": _t('{0} Mode-01-PIDs unterstützt', len(self.supported_pids)),
        }
        try:
            with self.io_lock:
                vin_raw = self.bt.send_uds("09 02")
                vin = decode_vin(vin_raw)
                if not vin:
                    if any(
                        tok in (vin_raw or "").upper()
                        for tok in ("STOPPED", "SEARCHING", "BUS INIT")
                    ):
                        time.sleep(0.08)
                    if self.obd:
                        vin = (self.obd.read_vin() or "").strip()
                    else:
                        vin = decode_vin(self.bt.send_uds("09 02"))
                if vin:
                    info["vin"] = vin
                    info["_responded"] = True

                rv = decode_pid_response("RV", self.bt.send_uds("AT RV"))
                if rv is not None:
                    cal_rv = self._apply_voltage_offset(rv)
                    info["volt"] = f"{cal_rv:.1f} V"
                    info["_volt_num"] = rv

                calids = decode_calids(self.bt.send_uds("09 04"))
                if calids:
                    info["calib"] = ", ".join(calids)
                    info["_responded"] = True

                proto = (self.bt.send_uds("AT DP") or "").strip()
                if proto.upper().startswith("AUTO,"):
                    proto = proto[5:].strip()
                ecu_raw = self.bt.send_uds("09 0A")
                std_raw = self.bt.send_uds("01 1C")
                readiness = read_readiness_status(self.bt, is_demo=False)

            ecu_parts = []
            ecu_name = decode_ecu_name(ecu_raw)
            if ecu_name:
                ecu_parts.append(ecu_name)
                info["_responded"] = True
            if proto and proto.splitlines():
                ecu_parts.append(proto.splitlines()[0].strip())
            if ecu_parts:
                info["ecu"] = " • ".join(p for p in ecu_parts if p)

            info["std"] = decode_obd_standard(std_raw)
            if readiness:
                info["_responded"] = True
                info["mil"] = _t('{0} ({1} bestätigte Fehler)', 'AN' if readiness['mil_on'] else 'AUS', readiness['dtc_count'])
                info["fuel"] = readiness["fuel_type"]
                info["readiness"] = readiness["monitors_ready"]
        except (TransportDisconnectedError, OSError) as e:
            GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung verloren: {0}', e))
        except Exception as e:
            self.logger.log("ERR", _t("Fahrzeugdaten unvollständig: {0}", e))
        finally:
            self.logger.set_adapter_info(VIN=info["vin"], Bus=info["ecu"])
            GLib.idle_add(self._finish_vehicle_refresh, info)

    def _get_copyable_vin(self) -> str:
        raw = str(self.last_vehicle_info.get("vin") or "").strip()
        if not raw and self.active_session:
            raw = str(self.active_session.get("vin") or "").strip()
        cleaned = raw.replace("(manuell)", "").replace("(Demo)", "").replace("(demo)", "").strip()
        low = cleaned.lower()
        if not cleaned or "unbekannt" in low or _t("nicht verfügbar") in low:
            return ""
        norm = normalize_vin(cleaned)
        if is_valid_vin_format(norm):
            return norm
        return norm if len(norm) >= 11 else ""

    def _on_copy_vin_clicked(self, _btn):
        vin = self._get_copyable_vin()
        if not vin:
            self._toast(_t("Keine gültige FIN zum Kopieren vorhanden."))
            return
        self._copy_to_clipboard(vin, _t('FIN kopiert: {0}', vin))

    def _apply_vehicle_info(self, info):
        clean_info = {k: v for k, v in info.items() if not str(k).startswith("_")}
        self.last_vehicle_info = clean_info
        self.vin_row.set_subtitle(_esc(clean_info.get("vin", _t("Unbekannt"))))
        if hasattr(self, "vin_copy_btn"):
            self.vin_copy_btn.set_sensitive(bool(self._get_copyable_vin()))
        self.calib_row.set_subtitle(_esc(clean_info.get("calib", _t("Unbekannt"))))
        self.ecu_row.set_subtitle(_esc(clean_info.get("ecu", _t("Unbekannt"))))
        self.obd_std_row.set_subtitle(_esc(clean_info.get("std", _t("Unbekannt"))))
        self.volt_row.set_subtitle(_esc(clean_info.get("volt", _t("Unbekannt"))))
        self.mil_row.set_subtitle(_esc(clean_info.get("mil", _t("Unbekannt"))))
        self.fuel_row.set_subtitle(_esc(clean_info.get("fuel", _t("Unbekannt"))))
        self.readiness_row.set_subtitle(_esc(clean_info.get("readiness", _t("Unbekannt"))))
        self.pids_row.set_subtitle(_esc(clean_info.get("pids", _t("Unbekannt"))))
        self.copy_vehicle_btn.set_sensitive(bool(clean_info))
        self.print_vehicle_btn.set_sensitive(bool(clean_info))
        self.ecu_page.set_vehicle_and_dtc_data(clean_info, self.last_dtc_grouped)
        return False

    def _on_copy_vehicle(self, _btn):
        if not self.last_vehicle_info:
            return
        lines = [_t("=== BlueOBD Werkstatt-Ticket ===")] + [f"{k.upper():<10}: {v}" for k, v in self.last_vehicle_info.items()]
        vs = SessionStore.voltage_summary(self.active_session)
        if vs != "—":
            lines.append(_t('SPANNUNG  : Min/Max {0}', vs))
        if self.active_session:
            lines.append(_t('DAUER     : {0}', SessionStore.compute_duration_text(self.active_session)))
        dtc_cnt = sum(len(v) for v in self.last_dtc_grouped.values())
        lines.append(_t('FEHLER    : {0} Eintrag/Einträge', dtc_cnt))
        self._copy_to_clipboard("\n".join(lines), _t("Werkstatt-Ticket kopiert"))

    def _on_print_vehicle(self, _btn):
        if not self.last_vehicle_info:
            return
        rows = build_vehicle_profile_rows(self.last_vehicle_info)
        exp_dir, _fn = self._build_export_target("ergebnisse", "steckbrief", "pdf")
        open_report_preview(
            self,
            title=_t("BlueOBD Diagnosebericht — Fahrzeug-Steckbrief"),
            subtitle=_t("System- &amp; Abgasstatus"),
            vehicle_info=self.last_vehicle_info,
            customer_info=self._get_customer_info(),
            workshop_info=self._effective_workshop_for_pdf(),
            sections=[ReportSection("Fahrzeugdaten", rows=rows)],
            filename_prefix="Fahrzeug-Steckbrief",
            show_vehicle_card=False,
            export_dir=exp_dir,
        )

    # ------------------------------------------------------------------
    # Fehlercodes & gehärteter Auto-Export (atomar, Rechte 0600, Fehler abgefangen)
    # ------------------------------------------------------------------
    def on_read_dtcs(self, _btn):
        if not self.obd or self._plugin_running:
            return
        self.dtc_btn.set_sensitive(False)
        self.clear_dtc_btn.set_sensitive(False)
        self.dtc_spinner.set_visible(True)
        self.dtc_spinner.start()
        threading.Thread(target=self._dtc_worker, daemon=True).start()

    def _dtc_worker(self):
        try:
            with self.io_lock:
                grouped = read_all_dtcs(self.bt, is_demo=self.is_demo_mode)
                ff = read_freeze_frame(self.bt, is_demo=self.is_demo_mode) if grouped else {}
            GLib.idle_add(self._render_dtcs, grouped, ff, None)
        except (TransportDisconnectedError, OSError) as e:
            GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung verloren: {0}', e))
            GLib.idle_add(self._render_dtcs, {}, {}, str(e))
        except Exception as e:
            GLib.idle_add(self._render_dtcs, {}, {}, str(e))

    def _build_dtc_sections(self, grouped: dict, freeze_frame: dict) -> list[ReportSection]:
        return build_dtc_report_sections(grouped, freeze_frame)

    def _auto_save_dtc_report(self, grouped: dict, freeze_frame: dict):
        if not self.app_settings.get("auto_save_dtc_report", False):
            return
        fmt = self.app_settings.get("auto_save_dtc_format", "pdf")
        saved_names: list[str] = []

        if fmt in ("txt", "both"):
            out_dir, fname = self._build_export_target("ergebnisse", "fehlerbericht", "txt")
            try:
                os.makedirs(out_dir, exist_ok=True)
                txt_path = os.path.join(out_dir, fname)
                tmp_path = f"{txt_path}.tmp.{os.getpid()}"
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(self.last_dtc_report + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, txt_path)
                saved_names.append(os.path.basename(txt_path))
                if self.active_session is not None:
                    self.active_session.setdefault("exports", []).append(txt_path)
            except OSError as exc:
                self.logger.log("WARN", _t("TXT-Autosave fehlgeschlagen (Ordner prüfen): {0}", exc))
                self._toast(_t('Autosave fehlgeschlagen: {0}', exc))

        if fmt in ("pdf", "both"):
            out_dir, fname = self._build_export_target("ergebnisse", "fehlerbericht", "pdf")
            try:
                os.makedirs(out_dir, exist_ok=True)
                pdf_path = os.path.join(out_dir, fname)
                tmp_pdf = f"{pdf_path}.tmp.{os.getpid()}"
                write_report_pdf(
                    tmp_pdf,
                    title=_t("BlueOBD Fehlerbericht"),
                    subtitle=_t("OBD-II Fehlerspeicher (Mode 03 / 07 / 0A)"),
                    vehicle_info=self.last_vehicle_info,
                    customer_info=self._get_customer_info(),
                    workshop_info=self._effective_workshop_for_pdf(),
                    sections=self._build_dtc_sections(grouped, freeze_frame),
                    show_vehicle_card=bool(self.last_vehicle_info),
                )
                try:
                    os.chmod(tmp_pdf, 0o600)
                except OSError:
                    pass
                os.replace(tmp_pdf, pdf_path)
                saved_names.append(os.path.basename(pdf_path))
                if self.active_session is not None:
                    self.active_session.setdefault("exports", []).append(pdf_path)
            except Exception as exc:
                self.logger.log("WARN", _t("PDF-Autosave fehlgeschlagen: {0}", exc))
                self._toast(_t('PDF-Autosave fehlgeschlagen: {0}', exc))

        if saved_names:
            self._autosave_active_session()
            self._toast(_t('Fehlerbericht automatisch gespeichert: {0}', ', '.join(saved_names)))

    def _render_dtcs(self, grouped, freeze_frame, error):
        self.dtc_btn.set_sensitive(self.connected_target is not None and not self._plugin_running)
        self.clear_dtc_btn.set_sensitive(self.connected_target is not None and not self._plugin_running)
        self.dtc_spinner.stop()
        self.dtc_spinner.set_visible(False)

        for child in list(self.dtc_box):
            self.dtc_box.remove(child)

        if error:
            self.dtc_box.append(Gtk.Label(label=_t('Fehler beim Auslesen: {0}', error), xalign=0, wrap=True))
            return False

        self.last_dtc_grouped = grouped or {}
        self.last_dtc_freeze = freeze_frame or {}
        self.copy_dtc_btn.set_sensitive(True)
        self.print_dtc_btn.set_sensitive(True)
        self.ecu_page.set_vehicle_and_dtc_data(self.last_vehicle_info, self.last_dtc_grouped)

        if not grouped:
            self.last_dtc_report = _t("BlueOBD Fehlerbericht: Keine Fehlercodes (Mode 03/07/0A) gefunden.")
            self.dtc_box.append(Adw.StatusPage(
                icon_name="object-select-symbolic",
                title=_t("Keine Fehlercodes gespeichert"),
                description=_t("Alle Steuergeräte melden Mode 03, 07 und 0A ohne Einträge."),
            ))
            self._autosave_active_session()
            self._auto_save_dtc_report({}, {})
            return False

        report_lines = [_t('=== BlueOBD Fehlerbericht ({0}) ===', datetime.datetime.now().strftime('%Y-%m-%d %H:%M'))]
        if self.last_vehicle_info.get("vin"):
            report_lines.append(_t('VIN: {0}', self.last_vehicle_info['vin']))

        for ecu_name, items in grouped.items():
            report_lines.append(f"\n[{ecu_name}]")
            group = Adw.PreferencesGroup(title=_esc(ecu_name))
            if not items:
                group.add(Adw.ActionRow(title=_t("Keine Fehler")))
                report_lines.append(_t("  Keine Fehler"))
            else:
                for item in items:
                    row = Adw.ActionRow(
                        title=_esc(f"{item['code']}  —  {item['desc']}"),
                        subtitle=_esc(_t('Status: {0}', item['status'])),
                    )
                    row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
                    group.add(row)
                    report_lines.append(f"  - {item['code']} ({item['status']}): {item['desc']}")
            self.dtc_box.append(group)

        if freeze_frame:
            report_lines.append(_t("\n[Freeze Frame Mode 02]"))
            ff_group = Adw.PreferencesGroup(
                title=_t("Umgebungsbedingungen (Freeze Frame Mode 02)"),
                description=_t("Vom Motorsteuergerät gespeicherte Werte zum Fehlerzeitpunkt"),
            )
            for k, v in freeze_frame.items():
                ff_row = Adw.ActionRow(title=_esc(k))
                ff_row.add_suffix(Gtk.Label(label=str(v), css_classes=["title-4"]))
                ff_group.add(ff_row)
                report_lines.append(f"  {k}: {v}")
            self.dtc_box.append(ff_group)

        self.last_dtc_report = "\n".join(report_lines)
        self._autosave_active_session()
        self._auto_save_dtc_report(self.last_dtc_grouped, self.last_dtc_freeze)
        return False

    def _on_print_dtcs(self, _btn):
        exp_dir, _fn = self._build_export_target("ergebnisse", "fehlerbericht", "pdf")
        open_report_preview(
            self,
            title=_t("BlueOBD Fehlerbericht"),
            subtitle=_t("OBD-II Fehlerspeicher (Mode 03 / 07 / 0A)"),
            vehicle_info=self.last_vehicle_info,
            customer_info=self._get_customer_info(),
            workshop_info=self._effective_workshop_for_pdf(),
            sections=self._build_dtc_sections(self.last_dtc_grouped, self.last_dtc_freeze),
            filename_prefix="Fehlerbericht",
            show_vehicle_card=bool(self.last_vehicle_info),
            export_dir=exp_dir,
        )

    def on_clear_dtcs_clicked(self, _btn):
        if not self.obd or self._plugin_running:
            return
        if self.read_only_mode:
            self._toast(_t("Im Modus 'Nur lesend' sind Schreib-/Stellgliedbefehle gesperrt."))
            self.logger.log("WARN", _t("Fehlercodes löschen ist im Nur-Lesend-Modus gesperrt."))
            return
        dialog = Adw.AlertDialog(
            heading=_t("Fehlercodes löschen?"),
            body=_t("Dadurch werden alle gespeicherten OBD-II-Fehlercodes (Mode 04), Freeze-Frame-Daten und Readiness-Monitore zurückgesetzt."),
        )
        dialog.add_response("cancel", _t("Abbrechen"))
        dialog.add_response("clear", _t("Jetzt löschen"))
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", self._on_clear_dtcs_response)
        dialog.present(self)

    def _on_clear_dtcs_response(self, _dialog, response):
        if response != "clear":
            return
        self.dtc_btn.set_sensitive(False)
        self.clear_dtc_btn.set_sensitive(False)
        threading.Thread(target=self._clear_worker, daemon=True).start()

    def _clear_worker(self):
        try:
            with self.io_lock:
                ok = clear_obd_dtcs(self.bt, is_demo=self.is_demo_mode)
            GLib.idle_add(self._on_cleared, ok, None)
        except Exception as e:
            GLib.idle_add(self._on_cleared, False, str(e))

    def _on_cleared(self, ok, error):
        if error:
            self._toast(_t('Löschen fehlgeschlagen: {0}', error))
        elif ok:
            self._toast(_t("Fehlercodes gelöscht"))
        else:
            self._toast(_t("Löschbefehl ohne positive Quittung — bitte Fehlerspeicher prüfen"))
        self.on_read_dtcs(None)
        return False

    # ------------------------------------------------------------------
    # Live Dashboard & CSV-Aufzeichnung
    # ------------------------------------------------------------------
    def toggle_live_data(self, _btn):
        if self._plugin_running:
            return
        if self.live_running:
            self._stop_live_silently()
        else:
            with self._samples_lock:
                self.recorded_samples = []
            self._live_start_mono = time.monotonic()
            self._live_session_gen += 1
            gen = self._live_session_gen
            self.export_csv_btn.set_sensitive(False)
            self.live_running = True
            self.live_btn.set_label(_t("Stopp"))
            threading.Thread(target=self._live_loop, args=(gen,), daemon=True).start()

    def _read_single_pid(self, tile):
        if self.is_demo_mode:
            t_now = time.time()
            c = tile.pid_code
            if c == "RV":
                return 13.85 + math.sin(t_now * 0.8) * 0.15
            if c == "0C":
                return 840.0 + math.sin(t_now * 1.5) * 320.0 + random.uniform(-20, 20)
            if c == "05":
                return 88.0 + math.sin(t_now * 0.15) * 2.5
            if c == "0D":
                return max(0.0, 48.0 + math.sin(t_now * 0.5) * 30.0)
            if c == "42":
                return 13.7 + random.uniform(-0.1, 0.1)
            if c == "11":
                return 14.0 + abs(math.sin(t_now * 1.1)) * 24.0
            return 42.0 + math.sin(t_now) * 14.0 + random.uniform(-1.5, 1.5)

        cmd = "AT RV" if tile.pid_code == "RV" else f"01 {tile.pid_code}"
        with self.io_lock:
            self.bt.polling_context = True
            try:
                raw = self.bt.send_uds(cmd)
            finally:
                self.bt.polling_context = False
        val = decode_pid_response(tile.pid_code, raw)
        if tile.pid_code == "RV" and val is not None:
            return self._apply_voltage_offset(val)
        return val

    def _live_loop(self, session_gen: int):
        while self.live_running and self.obd and self._live_session_gen == session_gen:
            tiles = list(self.active_tiles)
            if not tiles:
                time.sleep(0.25)
                continue

            sample_row = {
                "zeit_s": f"{time.monotonic() - self._live_start_mono:.3f}",
                "timestamp": datetime.datetime.now().isoformat(timespec="milliseconds"),
            }
            for tile in tiles:
                if not self.live_running or not self.obd or self._live_session_gen != session_gen:
                    break
                try:
                    val = self._read_single_pid(tile)
                    if self._live_session_gen != session_gen:
                        break
                    sample_row[tile.pid_code] = "" if val is None else f"{val:.3f}"
                    GLib.idle_add(lambda tl=tile, v=val, g=session_gen: tl.add_value(v) if self._live_session_gen == g else False)
                    if tile.pid_code == "RV" and val is not None:
                        GLib.idle_add(lambda v=val, g=session_gen: self._update_voltage_badge(v, raw_uncalibrated=False) if self._live_session_gen == g else False)
                except (TransportDisconnectedError, OSError) as exc:
                    GLib.idle_add(self._handle_unexpected_disconnect, _t('Verbindung im Live-Betrieb verloren: {0}', exc))
                    return
                except Exception:
                    GLib.idle_add(lambda tl=tile, g=session_gen: tl.add_value(None) if self._live_session_gen == g else False)

            if len(sample_row) > 2 and self._live_session_gen == session_gen:
                with self._samples_lock:
                    if len(self.recorded_samples) >= MAX_RECORDED_SAMPLES:
                        del self.recorded_samples[:1000]
                    self.recorded_samples.append(sample_row)
                    first_sample = len(self.recorded_samples) == 1
                if first_sample:
                    GLib.idle_add(lambda: self.export_csv_btn.set_sensitive(True) and False)
            time.sleep(0.2)

    def on_export_csv(self, _btn):
        with self._samples_lock:
            has_data = bool(self.recorded_samples)
        if not has_data:
            self._toast(_t("Noch keine Messdaten aufgezeichnet"))
            return
        exp_dir, fname = self._build_export_target("csv", "messfahrt", "csv")
        dialog = Gtk.FileDialog(title=_t("Messfahrt als CSV speichern"), initial_name=fname)
        if os.path.isdir(exp_dir):
            dialog.set_initial_folder(Gio.File.new_for_path(exp_dir))
        dialog.save(self, None, self._on_export_csv_finish)

    def _on_export_csv_finish(self, dialog, result):
        try:
            gfile = dialog.save_finish(result)
            if not gfile:
                return
            out_path = gfile.get_path()
            codes = [tl.pid_code for tl in self.active_tiles]
            headers = ["zeit_s", "timestamp"] + [f"{c}_{PID_DEFINITIONS[c]['name']}" for c in codes]
            lines = [";".join(headers)]
            with self._samples_lock:
                snapshot = list(self.recorded_samples)
            for row in snapshot:
                lines.append(";".join([row.get("zeit_s", ""), row.get("timestamp", "")] + [row.get(c, "") for c in codes]))
            if os.path.islink(out_path):
                raise OSError(_t("Export über symbolischen Link aus Sicherheitsgründen blockiert."))
            with open(out_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            if self.active_session is not None:
                self.active_session.setdefault("exports", []).append(out_path)
                self._autosave_active_session()
            self._toast(_t("Messfahrt als CSV gespeichert"))
        except GLib.Error:
            pass
        except Exception as e:
            self._toast(_t('CSV-Export fehlgeschlagen: {0}', e))
