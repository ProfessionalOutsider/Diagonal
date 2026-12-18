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
class ConnectionMixin:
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

        self._set_adapter_placeholder(_t("Noch nicht gescannt — Bluetooth-Adapter koppeln und „Scannen“ klicken."))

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

        self._set_adapter_placeholder(_t("Suche gekoppelte Bluetooth-Geräte…"))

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
    def _set_adapter_placeholder(self, text: str):
        first = self.adapter_list.get_row_at_index(0)
        if first is not None and getattr(first, "is_placeholder", False):
            self.adapter_list.remove(first)
        if self.adapter_list.get_row_at_index(0) is None:
            row = Gtk.ListBoxRow(sensitive=False)
            row.is_placeholder = True
            lbl = Gtk.Label(label=text, xalign=0, wrap=True, css_classes=["dim-label"])
            lbl.set_margin_top(12)
            lbl.set_margin_bottom(12)
            lbl.set_margin_start(12)
            lbl.set_margin_end(12)
            row.set_child(lbl)
            self.adapter_list.append(row)

    def _populate_bt_devices(self, devices, error):

        if error:

            self.status.set_text(_t('Scan-Fehler: {0}', error))

            self._set_adapter_placeholder(_t("Keine Adapter verfügbar."))

            return False

        if not devices:

            self.status.set_text(_t("Keine gekoppelten Geräte gefunden."))

            self._set_adapter_placeholder(_t("Keine gekoppelten Geräte gefunden."))

            return False

        first = self.adapter_list.get_row_at_index(0)
        if first is not None and getattr(first, "is_placeholder", False):
            self.adapter_list.remove(first)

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
