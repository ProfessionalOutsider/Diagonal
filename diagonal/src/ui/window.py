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
from utils.window_layout import half_screen_window_size

from ui.win_connection import ConnectionMixin
from ui.win_ecu import EcuMixin
from ui.win_faults import FaultsMixin
from ui.win_live import LiveDataMixin
from ui.win_log import LogMixin
from ui.win_shell import ShellMixin
from ui.win_shared import APP_CSS, BAUD_OPTIONS, MAX_RECORDED_SAMPLES, _esc
from ui.win_vehicle import VehicleMixin


class DiagonalWindow(
    ShellMixin,
    ConnectionMixin,
    VehicleMixin,
    FaultsMixin,
    LiveDataMixin,
    LogMixin,
    EcuMixin,
    Adw.ApplicationWindow,
):
    def __init__(self, app):

        super().__init__(application=app, title="Diagonal")

        self._apply_responsive_window_defaults()

        self.connect("close-request", self._on_close_request)

        self._install_css()



        self.config_dir = os.path.join(GLib.get_user_config_dir(), "diagonal")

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
        self.listen_mode = False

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

        self.logger.log("INFO", _t("Diagonal bereit (Sicherheitsmodus: Nur lesend)."))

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

        w, h = 1040, 680
        min_w, min_h = 460, 420

        try:

            display = Gdk.Display.get_default()

            if display:

                monitors = display.get_monitors()

                if monitors and monitors.get_n_items() > 0:

                    geom = monitors.get_item(0).get_geometry()

                    if geom.width > 0 and geom.height > 0:

                        w, h = half_screen_window_size(geom.width, geom.height)
                        min_w = min(min_w, w)
                        min_h = min(min_h, h)

        except Exception:

            pass

        self.set_size_request(min_w, min_h)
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

        self.win_title = Adw.WindowTitle(title="Diagonal", subtitle="")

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

        sec_app.append(_t("Über Diagonal"), "win.about")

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
        self._voltage_alert_active = False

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
