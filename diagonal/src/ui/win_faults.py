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
    check_state_change_safety,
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
    localize_report_text,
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
from utils.atomic import atomic_output_path
from utils.i18n import _t, set_language
from utils.logger import DiagnosticLogger, LoggingTransport, PrivacyLeakError
from utils.session_store import SessionStore
from utils.settings_store import SettingsStore
from utils.units import convert_value_and_unit
from utils.vin import is_valid_vin_format, normalize_vin

from ui.win_shared import APP_CSS, BAUD_OPTIONS, MAX_RECORDED_SAMPLES, _esc
class FaultsMixin:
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
    def on_read_dtcs(self, _btn):

        if self.listen_mode:
            self._toast(_t("Bus-Monitor aktiv: Abfragen sind während des Mitschnitts pausiert."))
            return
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

                with atomic_output_path(txt_path) as tmp_path:

                    with open(tmp_path, "w", encoding="utf-8") as f:

                        f.write(self.last_dtc_report + "\n")

                        f.flush()

                        os.fsync(f.fileno())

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

                write_report_pdf(

                    pdf_path,

                    title=_t("Diagonal Fehlerbericht"),

                    subtitle=_t("OBD-II Fehlerspeicher (Mode 03 / 07 / 0A)"),

                    vehicle_info=self.last_vehicle_info,

                    customer_info=self._get_customer_info(),

                    workshop_info=self._effective_workshop_for_pdf(),

                    sections=self._build_dtc_sections(grouped, freeze_frame),

                    show_vehicle_card=bool(self.last_vehicle_info),

                )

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

        self.dtc_btn.set_sensitive(self.connected_target is not None and not self._plugin_running and not self.listen_mode)

        self.clear_dtc_btn.set_sensitive(self.connected_target is not None and not self._plugin_running and not self.listen_mode)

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

            self.last_dtc_report = _t("Diagonal Fehlerbericht: Keine Fehlercodes (Mode 03/07/0A) gefunden.")

            self.dtc_box.append(Adw.StatusPage(

                icon_name="object-select-symbolic",

                title=_t("Keine Fehlercodes gespeichert"),

                description=_t("Alle Steuergeräte melden Mode 03, 07 und 0A ohne Einträge."),

            ))

            self._autosave_active_session()

            self._auto_save_dtc_report({}, {})

            return False



        report_lines = [_t('=== Diagonal Fehlerbericht ({0}) ===', datetime.datetime.now().strftime('%Y-%m-%d %H:%M'))]

        if self.last_vehicle_info.get("vin"):

            report_lines.append(_t('VIN: {0}', self.last_vehicle_info['vin']))



        for ecu_name, items in grouped.items():

            report_lines.append(f"\n[{_t(ecu_name)}]")

            group = Adw.PreferencesGroup(title=_esc(_t(ecu_name)))

            if not items:

                group.add(Adw.ActionRow(title=_t("Keine Fehler")))

                report_lines.append(_t("  Keine Fehler"))

            else:

                for item in items:

                    row = Adw.ActionRow(

                        title=_esc(f"{item['code']}  —  {_t(str(item['desc']))}"),

                        subtitle=_esc(_t('Status: {0}', _t(str(item['status'])))),

                    )

                    row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))

                    group.add(row)

                    report_lines.append(f"  - {item['code']} ({_t(str(item['status']))}): {_t(str(item['desc']))}")

            self.dtc_box.append(group)



        if freeze_frame:

            report_lines.append(_t("\n[Freeze Frame Mode 02]"))

            ff_group = Adw.PreferencesGroup(

                title=_t("Umgebungsbedingungen (Freeze Frame Mode 02)"),

                description=_t("Vom Motorsteuergerät gespeicherte Werte zum Fehlerzeitpunkt"),

            )

            for k, v in freeze_frame.items():

                ff_row = Adw.ActionRow(title=_esc(_t(str(k))))

                ff_row.add_suffix(Gtk.Label(label=str(v), css_classes=["title-4"]))

                ff_group.add(ff_row)

                report_lines.append(f"  {_t(str(k))}: {v}")

            self.dtc_box.append(ff_group)



        self.last_dtc_report = localize_report_text("\n".join(report_lines))

        self._autosave_active_session()

        self._auto_save_dtc_report(self.last_dtc_grouped, self.last_dtc_freeze)

        return False
    def _on_print_dtcs(self, _btn):

        exp_dir, _fn = self._build_export_target("ergebnisse", "fehlerbericht", "pdf")

        open_report_preview(

            self,

            title=_t("Diagonal Fehlerbericht"),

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

                exp_vin, vin_ver = self._current_verified_vin()
                safety_ok, safety_info = check_state_change_safety(
                    self.bt,
                    exp_vin,
                    vin_ver,
                    self.read_only_mode,
                    volt_min=max(11.8, float(self.app_settings.get("volt_warn_v", 11.8))),
                    volt_offset_v=float(self.app_settings.get("volt_offset_v", 0.0)),
                    is_demo=self.is_demo_mode,
                )
                if not safety_ok:
                    raise PermissionError(safety_info.get("reason", _t("Fehlercodes löschen ist nicht freigegeben.")))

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
