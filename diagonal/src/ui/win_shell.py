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
from utils.i18n import _t, localize_duration_text, set_language
from utils.logger import DiagnosticLogger, LoggingTransport, PrivacyLeakError
from utils.session_store import SessionStore
from utils.settings_store import SettingsStore
from utils.units import convert_value_and_unit
from utils.vin import is_valid_vin_format, normalize_vin

from ui.win_shared import APP_CSS, BAUD_OPTIONS, MAX_RECORDED_SAMPLES, _esc
class ShellMixin:
    def _toast(self, text: str):

        self.toast_overlay.add_toast(Adw.Toast.new(text))
    def _copy_to_clipboard(self, text: str, notice: str = _t("In Zwischenablage kopiert")):

        display = Gdk.Display.get_default()

        if display:

            display.get_clipboard().set(text)

            self._toast(notice)
    def _make_ampel_item(self, initial_text: str):

        dot = Gtk.Box(valign=Gtk.Align.CENTER)

        dot.add_css_class("ampel-dot")

        dot.add_css_class("ampel-idle")

        lbl = Gtk.Label(label=initial_text, css_classes=["caption"])

        return dot, lbl
    def _set_ampel_dot(self, dot: Gtk.Box, state: str):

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

            self.ampel_adapter_lbl.set_text(_t('Adapter: {0}', q.get('label') or _t("Verbunden")))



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

                self.ampel_volt_lbl.set_text(_t("Spannung: {0} V", f"{volt:.1f}"))

                hint_parts.insert(0, _t("Ladegerät anschließen — Batteriespannung kritisch."))

            elif volt < green_t:

                self._set_ampel_dot(self.ampel_volt_dot, "amber")

                self.ampel_volt_lbl.set_text(_t("Spannung: {0} V", f"{volt:.1f}"))

                hint_parts.append(_t("Batteriespannung niedrig."))

            else:

                self._set_ampel_dot(self.ampel_volt_dot, "green")

                self.ampel_volt_lbl.set_text(_t("Spannung: {0} V", f"{volt:.1f}"))



        self.ampel_hint_lbl.set_text(" • ".join(hint_parts))

        self._update_link_badge()
    def _sync_safety_mode_ui(self):
        listen = getattr(self, "listen_mode", False)
        if listen:
            self.safety_mode_lbl.set_text(_t("Bus-Monitor (Passiv)"))
            self.safety_mode_lbl.remove_css_class("mode-ext")
            self.safety_mode_lbl.add_css_class("mode-ro")
            self.safety_mode_btn.set_label(_t("Monitor beenden"))
        elif self.read_only_mode:
            self.safety_mode_lbl.set_text(_t("Nur lesend"))
            self.safety_mode_lbl.remove_css_class("mode-ext")
            self.safety_mode_lbl.add_css_class("mode-ro")
            self.safety_mode_btn.set_label(_t("Entsperren"))
        else:
            self.safety_mode_lbl.set_text(_t("Erweitert aktiv"))
            self.safety_mode_lbl.remove_css_class("mode-ro")
            self.safety_mode_lbl.add_css_class("mode-ext")
            self.safety_mode_btn.set_label(_t("Sperren"))

        if hasattr(self, "bus_monitor_btn"):
            self.bus_monitor_btn.set_label(_t("Bus-Monitor beenden") if listen else _t("Bus-Monitor"))
            self.bus_monitor_btn.remove_css_class("suggested-action")
            self.bus_monitor_btn.remove_css_class("destructive-action")
            self.bus_monitor_btn.remove_css_class("bus-monitor-active")
            if listen:
                self.bus_monitor_btn.add_css_class("bus-monitor-active")
        if hasattr(self, "raw_cmd_entry"):
            self.raw_cmd_entry.set_sensitive(not listen)
        if hasattr(self, "raw_send_btn"):
            self.raw_send_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)
        if hasattr(self, "live_btn"):
            self.live_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)
        if hasattr(self, "dtc_btn"):
            self.dtc_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)
        if hasattr(self, "clear_dtc_btn"):
            self.clear_dtc_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)
        if hasattr(self, "ecu_page"):
            self.ecu_page.set_listen_mode(listen)
            self.ecu_page.set_security_state(
                self.read_only_mode,
                bool(self.app_settings.get("show_experimental_plugins", False)),
            )

    def _set_read_only_mode(self, enabled: bool, silent: bool = False):

        if getattr(self, "listen_mode", False) and not enabled:

            enabled = True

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

        if getattr(self, "listen_mode", False):

            self._on_bus_monitor_clicked()

            return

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
    def _apply_theme_setting(self, theme_code: str):

        mgr = Adw.StyleManager.get_default()

        if theme_code == "dark":

            mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

        elif theme_code == "light":

            mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

        else:

            mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)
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

            application_name="Diagonal",

            application_icon="io.github.ProfessionalOutsider.Diagonal",

            version=APP_VERSION,

            developer_name="Diagonal Project",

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

                    self._open_session_finish_flow(close_after_finish=True)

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

        dur = localize_duration_text(SessionStore.compute_duration_text(sess))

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
    def _open_session_finish_flow(self, close_after_finish: bool = False):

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

            on_action=lambda action, payload: self._handle_session_finish_result(action, payload, close_after_finish),

        )
    def _handle_session_finish_result(self, action_name: str, payload: dict, close_after_finish: bool = False):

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

        if close_after_finish and action_name == "end_only":

            self._closing_confirmed = True

            self.close()
    def _build_export_target(self, category: str, slug: str, ext: str, anonymize: bool = False) -> tuple[str, str]:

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

            anonymize=anonymize,

        )

        if ok and path:

            return os.path.dirname(path), os.path.basename(path)

        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        return export_root, f"diagonal_{slug}_{ts}.{ext.lstrip('.')}"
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

            title=_t("Diagonal Gesamtbericht") if include_live_dtcs else _t("Diagonal Auftragszusammenfassung"),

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
