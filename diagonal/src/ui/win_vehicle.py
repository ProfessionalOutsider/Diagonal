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
    localize_vehicle_value,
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
class VehicleMixin:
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

        off_txt = _t(" (Offset {0} V)", f"{off:+.2f}") if abs(off) >= 0.01 else ""

        self.volt_btn.set_tooltip_text(

            _t(
                "Bordnetz: {0} V{1} • Sitzung: {2} (Klicken zum Aktualisieren)",
                f"{cal_v:.1f}", off_txt, SessionStore.voltage_summary(self.active_session),
            )

        )



        if cal_v < warn_thresh:

            self._voltage_alert_active = True

            self.alert_banner.set_title(

                _t(
                    "Warnung: Niedrige Batteriespannung ({0} V < {1} V) — Ladegerät anschließen!",
                    f"{cal_v:.1f}", f"{warn_thresh:.1f}",
                )

            )

            self.alert_banner.set_button_label(_t("Verstanden"))

            self.alert_banner.set_revealed(True)

        elif getattr(self, "_voltage_alert_active", False):

            self.alert_banner.set_revealed(False)

            self._voltage_alert_active = False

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

        if self.listen_mode:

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

        if self.listen_mode:

            self._watchdog_busy = False

            return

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

        self._voltage_alert_active = False

        self.alert_banner.set_title(_t('{0} Bitte Zündung und Adapter prüfen — Sitzung bleibt gesichert.', reason))

        self.alert_banner.set_button_label(_t("Neu verbinden"))

        self.alert_banner.set_revealed(True)

        return False
    def _on_banner_action(self, _banner):

        self._voltage_alert_active = False

        self.alert_banner.set_revealed(False)

        if self.connected_target is None:

            self.view_stack.set_visible_child_name("connection")
    def _make_vehicle_fingerprint(self, info: dict) -> str:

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

                "mil": _t('AN ({0} Fehler)', readiness['dtc_count']) if readiness["mil_on"] else _t("AUS"),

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

                info["mil"] = _t('{0} ({1} bestätigte Fehler)', _t("AN") if readiness['mil_on'] else _t("AUS"), readiness['dtc_count'])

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

        clean_info = {k: localize_vehicle_value(k, v) for k, v in info.items() if not str(k).startswith("_")}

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

        lines = [_t("=== Diagonal Werkstatt-Ticket ===")] + [f"{label:<10}: {value}" for label, value in build_vehicle_profile_rows(self.last_vehicle_info)]

        vs = SessionStore.voltage_summary(self.active_session)

        if vs != "—":

            lines.append(_t('SPANNUNG  : Min/Max {0}', vs))

        if self.active_session:

            lines.append(_t('DAUER     : {0}', localize_duration_text(SessionStore.compute_duration_text(self.active_session))))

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

            title=_t("Diagonal Diagnosebericht — Fahrzeug-Steckbrief"),

            subtitle=_t("System- &amp; Abgasstatus"),

            vehicle_info=self.last_vehicle_info,

            customer_info=self._get_customer_info(),

            workshop_info=self._effective_workshop_for_pdf(),

            sections=[ReportSection(_t("Fahrzeugdaten"), rows=rows)],

            filename_prefix="Fahrzeug-Steckbrief",

            show_vehicle_card=False,

            export_dir=exp_dir,

        )
