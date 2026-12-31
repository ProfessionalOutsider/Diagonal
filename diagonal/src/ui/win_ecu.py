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

from ui.win_shared import APP_CSS, BAUD_OPTIONS, MAX_RECORDED_SAMPLES, _esc
class EcuMixin:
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

        f_filter.set_name(_t("Diagonal Plugins (*.json, *.zip)"))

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

            part_numbers=self._current_part_numbers(),

        )
    def _on_ecu_probe_requested(self, *args):

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Steuergeräte-Abfragen sind pausiert."))

            return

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

        if self.listen_mode:

            return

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

                        plugin_cfg=plugin,

                        vehicle_vin=self._current_verified_vin()[0],

                        part_numbers=self._current_part_numbers(),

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

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Steuergeräte-Abfragen sind pausiert."))

            return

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

        if self.listen_mode:

            return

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
    def _current_part_numbers(self) -> list[str]:
        info = self.last_vehicle_info or (self.active_session or {}).get("vehicle_info") or {}
        raw = info.get("part_numbers") or info.get("part_number") or []
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        return [str(item).strip() for item in raw if str(item).strip()]
    def _on_ecu_action_requested(self, *args):

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Actuator- und Schreibfunktionen sind gesperrt."))

            return

        if not self.connected_target or self._plugin_running:

            self._toast(_t("Bitte zuerst Adapter verbinden."))

            return

        ent = next((a for a in args if isinstance(a, dict) and ("ecu" in a or "key" in a)), {})

        act = next((a for a in args if isinstance(a, dict) and ("cmd" in a or "type" in a)), {})

        ecu_cfg = ent.get("ecu") or {}

        plugin = ent.get("plugin") or None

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

                        plugin_cfg=plugin,

                        part_numbers=self._current_part_numbers(),

                    )

            except Exception as exc:

                prep = {"ok": False, "reason": str(exc)}

            GLib.idle_add(self._show_action_prep_dialog, ecu_cfg, act, prep, plugin)



        threading.Thread(target=_worker, daemon=True).start()
    def _show_action_prep_dialog(self, ecu_cfg: dict, act: dict, prep: dict, plugin: dict | None = None):

        show_action_prep_dialog(
            self,
            ecu_cfg,
            act,
            prep,
            on_run=lambda e, a: self._run_interactive_ecu_action(e, a, plugin),
        )

        return False
    def _run_interactive_ecu_action(self, ecu_cfg: dict, act: dict, plugin: dict | None = None):

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Actuator- und Schreibfunktionen sind gesperrt."))

            return

        if not self.connected_target or self._plugin_running:

            self._toast(_t("Aktion derzeit nicht möglich."))

            return

        if self.live_running:
            self._stop_live_silently()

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

                    plugin_cfg=plugin,

                    part_numbers=self._current_part_numbers(),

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
