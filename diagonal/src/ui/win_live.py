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
from utils.atomic import atomic_output_path
from utils.i18n import _t, set_language
from utils.logger import DiagnosticLogger, LoggingTransport, PrivacyLeakError
from utils.session_store import SessionStore
from utils.settings_store import SettingsStore
from utils.units import convert_value_and_unit
from utils.vin import is_valid_vin_format, normalize_vin

from ui.win_shared import APP_CSS, BAUD_OPTIONS, MAX_RECORDED_SAMPLES, _esc
class LiveDataMixin:
    def _build_live_data_page(self):

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        box.set_margin_top(20)

        box.set_margin_bottom(20)

        box.set_margin_start(20)

        box.set_margin_end(20)



        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        header_box.append(Gtk.Label(label=_t("Dashboard"), xalign=0, css_classes=["title-3"]))



        self.preset_dropdown = Gtk.DropDown.new_from_strings([_t("Presets…")])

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

        labels = [_t("Presets…")]

        actions: list[tuple[str, str]] = [("noop", "")]



        for name in DASHBOARD_PRESETS:

            labels.append(_t(name))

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

            labels.append(f"{mark}[{_t(pdef['cat'])}] {_t(pdef['name'])}{u_str}")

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
    def toggle_live_data(self, _btn):

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Live-Polling ist pausiert."))

            return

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

        if self.listen_mode:

            return None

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

            if self._plugin_running:
                return None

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

        while self.live_running and self.obd and not self._plugin_running and not self.listen_mode and self._live_session_gen == session_gen:

            tiles = list(self.active_tiles)

            if not tiles:

                time.sleep(0.25)

                continue



            sample_row = {

                "zeit_s": f"{time.monotonic() - self._live_start_mono:.3f}",

                "timestamp": datetime.datetime.now().isoformat(timespec="milliseconds"),

            }

            for tile in tiles:

                if not self.live_running or not self.obd or self._plugin_running or self.listen_mode or self._live_session_gen != session_gen:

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

            with atomic_output_path(out_path) as tmp_path:

                with open(tmp_path, "w", encoding="utf-8") as f:

                    f.write("\n".join(lines) + "\n")

            if self.active_session is not None:

                self.active_session.setdefault("exports", []).append(out_path)

                self._autosave_active_session()

            self._toast(_t("Messfahrt als CSV gespeichert"))

        except GLib.Error:

            pass

        except Exception as e:

            self._toast(_t('CSV-Export fehlgeschlagen: {0}', e))
