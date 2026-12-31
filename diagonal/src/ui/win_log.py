import datetime
import json
import math
import os
import random
import re
import threading
import time

from collections import deque
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from protocol.bus_monitor import (
    CANFrame,
    MAX_MONITOR_FRAMES,
    build_monitor_export_filename,
    format_can_frame_line,
    write_candump_log,
    write_pcap_socketcan,
)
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
    show_bus_monitor_start_dialog,
    show_bus_monitor_stop_dialog,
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
class LogMixin:
    def _build_log_page(self):
        self._monitor_frames: deque[CANFrame] = deque(maxlen=MAX_MONITOR_FRAMES)
        self._monitor_pending_lines: list[str] = []
        self._monitor_lock = threading.Lock()
        self._monitor_stop_event = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._monitor_timer_id: int | None = None
        self._monitor_started_at = 0.0
        self._monitor_stats = {
            "frames": 0,
            "buffer_full": 0,
            "errors": 0,
            "csm_confirmed": None,
            "filter_label": "",
            "last_status": "",
        }
        self._monitor_running = False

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

        self.bus_monitor_btn = Gtk.Button(label=_t("Bus-Monitor"))
        self.bus_monitor_btn.add_css_class("pill")
        self.bus_monitor_btn.add_css_class("bus-monitor-button")
        self.bus_monitor_btn.connect("clicked", self._on_bus_monitor_clicked)
        header_box.append(self.bus_monitor_btn)
        box.append(header_box)

        self.monitor_strip = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            visible=False,
            css_classes=["monitor-strip"],
        )
        self.monitor_csm_lbl = Gtk.Label(label="", xalign=0, css_classes=["caption"])
        self.monitor_filter_lbl = Gtk.Label(label="", xalign=0, css_classes=["caption", "dim-label"])
        self.monitor_stats_lbl = Gtk.Label(label="", xalign=1, hexpand=True, css_classes=["caption", "monospace"])
        self.monitor_strip.append(self.monitor_csm_lbl)
        self.monitor_strip.append(self.monitor_filter_lbl)
        self.monitor_strip.append(self.monitor_stats_lbl)
        box.append(self.monitor_strip)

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
            placeholder_text=_t("Rohbefehl senden (z. B. 01 0C, 22 F1 90)…"),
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

    def _on_bus_monitor_clicked(self, _btn=None):
        if self.listen_mode:
            snap = self._current_monitor_stats_snapshot()
            show_bus_monitor_stop_dialog(self, snap, self._on_bus_monitor_stop_choice)
            return
        if self._plugin_running:
            self._toast(_t("Aktive Diagnoseabfrage zuerst stoppen."))
            return
        if not self.connected_target:
            self._toast(_t("Bus-Monitor kann nur mit verbundenem Adapter gestartet werden."))
            return
        show_bus_monitor_start_dialog(self, self._activate_bus_monitor)

    def _current_monitor_stats_snapshot(self) -> dict:
        with self._monitor_lock:
            snap = dict(self._monitor_stats)
        if self._monitor_started_at > 0:
            snap["duration_s"] = max(0.0, time.monotonic() - self._monitor_started_at)
        else:
            snap["duration_s"] = 0.0
        return snap

    def _activate_bus_monitor(self, mask_hex: str, filter_hex: str, preset_key: str):
        if self.active_session:
            self._sync_ui_into_active_session()
            ok, _err = self.session_store.save_active_session(self.active_session)
            if not ok:
                self._toast(_t("Sitzung konnte nicht gespeichert werden; Bus-Monitor nicht gestartet."))
                return

        self._set_read_only_mode(True, silent=True)
        self.listen_mode = True
        self.bt.set_listen_mode(True)
        self._plugin_stop_event.set()
        if self.uds:
            self.uds.stop_tester_present()
        if self.live_running:
            self._stop_live_silently()
        else:
            self.live_running = False
            self._live_session_gen += 1

        filter_label = (
            _t("Filter: {0} / {1}", mask_hex, filter_hex)
            if mask_hex and filter_hex
            else _t("Filter: Ungefiltert")
        )
        with self._monitor_lock:
            self._monitor_frames.clear()
            self._monitor_pending_lines.clear()
            self._monitor_stats = {
                "frames": 0,
                "buffer_full": 0,
                "errors": 0,
                "csm_confirmed": None,
                "filter_label": filter_label,
                "last_status": "",
            }
        self._monitor_started_at = time.monotonic()
        self._monitor_stop_event.clear()
        self._monitor_running = True

        self.log_view.get_buffer().set_text(_t("=== Bus-Monitor gestartet (passiv, NICHT anonymisiert) ===\n"))
        self.monitor_strip.set_visible(True)
        self._update_monitor_strip()
        self._sync_safety_mode_ui()

        if self._monitor_timer_id is None:
            self._monitor_timer_id = GLib.timeout_add(150, self._flush_monitor_ui)

        def _on_event(kind: str, payload):
            if kind == "meta" and isinstance(payload, dict):
                with self._monitor_lock:
                    self._monitor_stats["csm_confirmed"] = bool(payload.get("csm_confirmed"))
                    if payload.get("demo"):
                        self._monitor_pending_lines.append(_t("[INFO] Demo-Bus-Monitor aktiv (simulierte Frames)."))
                    elif payload.get("csm_confirmed"):
                        self._monitor_pending_lines.append(_t("[INFO] AT CSM 1 bestätigt (Hardware-Silent-Mode aktiv)."))
                    else:
                        self._monitor_pending_lines.append(_t("[WARN] AT CSM 1 nicht bestätigt — Adapter sendet evtl. CAN-ACK."))
            elif kind == "frame" and isinstance(payload, CANFrame):
                with self._monitor_lock:
                    self._monitor_frames.append(payload)
                    self._monitor_stats["frames"] += 1
                    if len(self._monitor_pending_lines) < 400:
                        self._monitor_pending_lines.append(format_can_frame_line(payload))
            elif kind == "status" and isinstance(payload, str):
                with self._monitor_lock:
                    self._monitor_stats["last_status"] = payload
                    if payload == "BUFFER FULL":
                        self._monitor_stats["buffer_full"] += 1
                    elif payload in ("CAN ERROR", "BUS ERROR", "DATA ERROR", "RX ERROR", "FRAME ERROR"):
                        self._monitor_stats["errors"] += 1
                    if len(self._monitor_pending_lines) < 400:
                        self._monitor_pending_lines.append(f"[STAT] {payload}")

        def _worker():
            err_msg = None
            disconnected = False
            try:
                self.bt.monitor_stream(
                    self._monitor_stop_event,
                    _on_event,
                    mask=mask_hex,
                    can_filter=filter_hex,
                )
            except (TransportDisconnectedError, OSError) as exc:
                disconnected = True
                err_msg = str(exc)
            except Exception as exc:
                err_msg = str(exc)
            finally:
                GLib.idle_add(self._on_monitor_thread_finished, err_msg, disconnected)

        self._monitor_thread = threading.Thread(target=_worker, daemon=True)
        self._monitor_thread.start()
        self.logger.log("INFO", _t("Bus-Monitor gestartet (passiv, {0}).", filter_label))
        self._toast(_t("Bus-Monitor aktiv"))

    def _on_monitor_thread_finished(self, err_msg: str | None, disconnected: bool):
        self._monitor_running = False
        self._flush_monitor_ui()
        if err_msg:
            self.logger.log("ERR", _t("Bus-Monitor beendet mit Fehler: {0}", err_msg))
            if disconnected:
                self._exit_bus_monitor()
                self._handle_unexpected_disconnect(_t("Verbindung verloren: {0}", err_msg))
                return False
            self._toast(_t("Bus-Monitor Fehler: {0}", err_msg))
        return False

    def _update_monitor_strip(self):
        snap = self._current_monitor_stats_snapshot()
        csm = snap.get("csm_confirmed")
        self.monitor_csm_lbl.remove_css_class("success")
        self.monitor_csm_lbl.remove_css_class("warning")
        if csm is True:
            self.monitor_csm_lbl.set_text(_t("● Silent-Mode bestätigt (AT CSM 1)"))
            self.monitor_csm_lbl.add_css_class("success")
        elif csm is False:
            self.monitor_csm_lbl.set_text(_t("▲ Silent-Mode nicht bestätigt (evtl. CAN-ACK)"))
            self.monitor_csm_lbl.add_css_class("warning")
        else:
            self.monitor_csm_lbl.set_text(_t("… Prüfe Silent-Mode (AT CSM 1)"))
        self.monitor_filter_lbl.set_text(str(snap.get("filter_label") or ""))
        self.monitor_stats_lbl.set_text(
            _t(
                "Frames: {0}  •  BUFFER FULL: {1}  •  {2} s",
                snap.get("frames", 0),
                snap.get("buffer_full", 0),
                f"{snap.get('duration_s', 0.0):.1f}",
            )
        )

    def _flush_monitor_ui(self):
        if not self.listen_mode:
            self._monitor_timer_id = None
            return False
        with self._monitor_lock:
            pending = self._monitor_pending_lines[:]
            self._monitor_pending_lines.clear()
        if pending:
            buf = self.log_view.get_buffer()
            buf.insert(buf.get_end_iter(), "\n".join(pending) + "\n")
            if buf.get_line_count() > 1200:
                end_cut = buf.get_iter_at_line(buf.get_line_count() - 800)[1]
                buf.delete(buf.get_start_iter(), end_cut)
            mark = buf.get_mark("end") or buf.create_mark("end", buf.get_end_iter(), False)
            buf.move_mark(mark, buf.get_end_iter())
            self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
        self._update_monitor_strip()
        return True

    def _stop_monitor_worker(self):
        self._monitor_stop_event.set()
        thr = self._monitor_thread
        if thr and thr.is_alive():
            thr.join(timeout=2.5)
        self._monitor_thread = None
        self._monitor_running = False

    def _exit_bus_monitor(self):
        self._stop_monitor_worker()
        if self._monitor_timer_id is not None:
            GLib.source_remove(self._monitor_timer_id)
            self._monitor_timer_id = None
        self.monitor_strip.set_visible(False)
        if not self.listen_mode:
            return
        self.listen_mode = False
        self.bt.set_listen_mode(False)
        self._sync_safety_mode_ui()
        self._rebuild_log_view()
        self.logger.log("INFO", _t("Bus-Monitor beendet."))

    def _on_bus_monitor_stop_choice(self, choice: str):
        if choice == "skip":
            self._exit_bus_monitor()
            return
        if choice not in ("pcap", "candump"):
            return

        # Stream stoppen & Adapter sauber zurücksetzen, bevor der Dateidialog öffnet
        self._stop_monitor_worker()
        with self._monitor_lock:
            frames = list(self._monitor_frames)
        if not frames:
            self._toast(_t("Keine CAN-Frames aufgezeichnet."))
            self._exit_bus_monitor()
            return

        ext = "pcap" if choice == "pcap" else "log"
        fname = build_monitor_export_filename(ext)
        exp_dir, _default_fn = self._build_export_target("logs", "bus_monitor", ext, anonymize=False)
        title = _t("Bus-Monitor als .pcap speichern (nicht anonymisiert)") if ext == "pcap" else _t("Bus-Monitor als candump-.log speichern (nicht anonymisiert)")
        dialog = Gtk.FileDialog(title=title, initial_name=fname)
        if os.path.isdir(exp_dir):
            dialog.set_initial_folder(Gio.File.new_for_path(exp_dir))
        dialog.save(
            self,
            None,
            lambda d, r: self._on_export_monitor_finish(d, r, frames, ext),
        )

    def _on_export_monitor_finish(self, dialog, result, frames: list[CANFrame], ext: str):
        try:
            gfile = dialog.save_finish(result)
            if not gfile:
                return
            out_path = gfile.get_path()
            if os.path.islink(out_path):
                raise OSError(_t("Export über symbolischen Link aus Sicherheitsgründen blockiert."))
            if ext == "pcap":
                write_pcap_socketcan(out_path, frames)
            else:
                write_candump_log(out_path, frames)
            if self.active_session is not None:
                self.active_session.setdefault("exports", []).append(out_path)
                self._autosave_active_session()
            self._toast(_t("Bus-Monitor gespeichert ({0} Frames, nicht anonymisiert)", len(frames)))
            self._exit_bus_monitor()
        except GLib.Error:
            pass
        except Exception as e:
            self._toast(_t("Speichern fehlgeschlagen: {0}", e))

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
    def _request_log_export(self, action_kind: str, forced_anonymize: bool | None = None, on_saved=None):

        default_anon = bool(self.app_settings.get("redact_community_logs", True)) if forced_anonymize is None else forced_anonymize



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

            exp_dir, fname = self._build_export_target("logs", slug, "txt", anonymize=anonymize)

            dialog = Gtk.FileDialog(title=_t("Diagnose-Log speichern"), initial_name=fname)

            if os.path.isdir(exp_dir):

                dialog.set_initial_folder(Gio.File.new_for_path(exp_dir))

            dialog.save(self, None, lambda d, r: self._on_export_log_finish(d, r, text, stat_note, on_saved=on_saved))



        if forced_anonymize is not None:

            _execute(default_anon)

            return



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
    def _on_export_log_finish(self, dialog, result, log_text: str, stat_note: str, on_saved=None):

        try:

            gfile = dialog.save_finish(result)

            if not gfile:

                return

            out_path = gfile.get_path()

            if os.path.islink(out_path):

                raise OSError(_t("Export über symbolischen Link aus Sicherheitsgründen blockiert."))

            with atomic_output_path(out_path) as tmp_path:

                with open(tmp_path, "w", encoding="utf-8") as f:

                    f.write(log_text)

            if self.active_session is not None:

                self.active_session.setdefault("exports", []).append(out_path)

                self._autosave_active_session()

            self._toast(_t('Log gespeichert{0}', stat_note))

            if on_saved:

                on_saved()

        except GLib.Error:

            pass

        except Exception as e:

            self._toast(_t('Speichern fehlgeschlagen: {0}', e))
    def _append_log_entry(self, entry):
        if getattr(self, "listen_mode", False):
            return False
        if self.hide_poll_switch.get_active() and entry["polling"]:
            return False
        buf = self.log_view.get_buffer()
        buf.insert(buf.get_end_iter(), DiagnosticLogger.format_entry(entry) + "\n")
        mark = buf.get_mark("end") or buf.create_mark("end", buf.get_end_iter(), False)
        buf.move_mark(mark, buf.get_end_iter())
        self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
        return False

    def _rebuild_log_view(self):
        if getattr(self, "listen_mode", False):
            return
        entries = self.logger.get_entries(include_polling=not self.hide_poll_switch.get_active())
        text = "\n".join(DiagnosticLogger.format_entry(e) for e in entries)
        self.log_view.get_buffer().set_text(text + ("\n" if text else ""))

    def _on_clear_log(self, _btn):
        if getattr(self, "listen_mode", False):
            with self._monitor_lock:
                self._monitor_frames.clear()
                self._monitor_pending_lines.clear()
                self._monitor_stats["frames"] = 0
                self._monitor_stats["buffer_full"] = 0
                self._monitor_stats["errors"] = 0
            self.log_view.get_buffer().set_text("")
            self._update_monitor_strip()
            return
        self.logger.clear()
        self.log_view.get_buffer().set_text("")

    def _on_send_raw_cmd(self, _widget):

        raw_txt = self.raw_cmd_entry.get_text()

        cmd = raw_txt.strip()

        if self.listen_mode:

            self._toast(_t("Bus-Monitor aktiv: Rohbefehle sind gesperrt."))

            return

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

        if level == "interactive":

            message = _t("Interaktive Rohbefehle sind gesperrt. Nutze die geführte Stellgliedaktion mit Rücksetzbefehl.")

            self._toast(message)

            self.logger.log("WARN", message)

            return



        def _dispatch():

            self.raw_cmd_entry.set_text("")



            def _w():

                try:

                    with self.io_lock:

                        if level == "interactive":
                            exp_vin, vin_ver = self._current_verified_vin()
                            prep = prepare_action_execution(
                                self.bt,
                                {},
                                {"type": "actuator_test", "cmd": cmd},
                                is_demo=self.is_demo_mode,
                                volt_min=max(11.8, float(self.app_settings.get("volt_warn_v", 11.8))),
                                volt_offset_v=float(self.app_settings.get("volt_offset_v", 0.0)),
                                expected_vin=exp_vin,
                                vin_verified=vin_ver,
                                read_only_mode=self.read_only_mode,
                            )
                            if not prep.get("ok"):
                                raise PermissionError(prep.get("reason") or _t("Befehl blockiert: {0}", "Fail-Closed"))

                        self.bt.send_uds(cmd)

                except PermissionError as exc:

                    GLib.idle_add(self._toast, _t("Blockiert: {0}", str(exc)))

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
