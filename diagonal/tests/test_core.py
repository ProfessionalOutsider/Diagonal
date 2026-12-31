import time
import ast
import builtins
import datetime
import json
import os
import re
import stat
import symtable
import sys
import tempfile
import threading
import unittest
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

WINDOW_UI_FILES = (
    "ui/window.py",
    "ui/win_shell.py",
    "ui/win_connection.py",
    "ui/win_vehicle.py",
    "ui/win_faults.py",
    "ui/win_live.py",
    "ui/win_log.py",
    "ui/win_ecu.py",
    "ui/win_shared.py",
)


def window_ui_text() -> str:
    parts = []
    for rel in WINDOW_UI_FILES:
        with open(os.path.join(SRC_DIR, rel), "r", encoding="utf-8") as fh:
            parts.append(fh.read())
    return "\n".join(parts)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from protocol.dtc_parser import clear_obd_dtcs, read_all_dtcs
from protocol.ecu_catalog import (
    FILTER_ALL,
    FILTER_AUTO,
    build_merged_ecu_catalog,
    merge_ecu_probe_config,
    snap_csv_crosshair,
)
from protocol.obd2 import OBD2
from protocol.report_builder import (
    ReportSection,
    build_dtc_report_sections,
    build_job_summary_sections,
    build_vehicle_profile_rows,
    format_ecu_probe_report,
)
from protocol.plugin_loader import (
    CODING_ENABLED_FOR_FREEZE,
    MAX_PLUGIN_FILE_BYTES,
    compute_plugin_sha256,
    decode_iso14229_or_gmlan_payload,
    _interpret_action_response,
    delete_user_plugin,
    execute_actuator_action,
    extract_vin_wmi,
    get_plugin_trust_level,
    is_unconfirmed_trust,
    has_real_verified_evidence,
    inspect_plugin_file,
    inspect_plugin_folder,
    lint_plugin,
    classify_install_candidates,
    load_plugins,
    match_plugin_to_vehicle,
    plugin_matches_vin,
    prepare_action_execution,
    run_ecu_probe,
    run_plugin_replay,
    save_inspected_plugins,
    scan_ecu_presence,
)
from protocol.router import (
    BusRouter,
    AdapterProfile,
    analyze_plugin_safety,
    assess_adapter_quality,
    classify_command_hex,
    compute_link_quality,
)
from transport.bluetooth_rfcomm import BluetoothRFCOMM
from transport.transports import USBSerialTransport, WifiTCPTransport
from transport.usb_permissions import build_usb_fix_command, inspect_usb_serial_status
from utils.logger import (
    DiagnosticLogger,
    LoggingTransport,
    PrivacyLeakError,
    anonymize_log_text,
    verify_no_vin_leak,
)
from utils.session_store import SessionStore
from utils.settings_store import SettingsStore
from utils.units import format_pid_value
from utils.vin import (
    extract_vin_model_code,
    extract_vin_year_code,
    is_valid_vin_format,
    normalize_vin,
    sanitize_vin_for_name,
    validate_vin_input,
)


class _StubTransport:
    """Deterministic fake transport with thread lock and command recording."""

    def __init__(self, responses=None):
        self.responses = {k.upper(): v for k, v in (responses or {}).items()}
        self.sent: list[str] = []
        self.lock = threading.RLock()

    def send_uds(self, payload_hex: str) -> str:
        cmd = payload_hex.strip().upper()
        self.sent.append(cmd)
        if cmd in self.responses:
            val = self.responses[cmd]
            return val(cmd) if callable(val) else val
        if cmd.startswith("AT "):
            return "OK"
        return "NO DATA"


def _hex_ascii_vin_response(vin: str, sid_prefix: str = "62 F1 90") -> str:
    """Encodes a 17-char VIN as space-separated hex bytes with a UDS/OBD prefix."""
    hex_bytes = " ".join(f"{ord(c):02X}" for c in vin)
    return f"{sid_prefix} {hex_bytes}"


class SecurityClassifierAndGuardTests(unittest.TestCase):
    def test_command_classifier_blocks_dangerous_and_reserved_routines(self):
        self.assertEqual(classify_command_hex("22 F1 90")[0], "read_only")
        self.assertEqual(classify_command_hex("1A 90")[0], "read_only")
        self.assertEqual(classify_command_hex("19 02 0D")[0], "read_only")
        self.assertEqual(classify_command_hex("2F F0 10 03 01")[0], "interactive")
        self.assertEqual(classify_command_hex("31 01 02 03")[0], "interactive")
        self.assertEqual(classify_command_hex("2E F1 90 41")[0], "write")
        self.assertEqual(classify_command_hex("11 01")[0], "write")

        # Permanently blocked flashing/security/reserved-routine commands
        for bad in ("27 01", "34 00 44", "36 01", "37", "31 01 FF 00", "31 01 FF 01", "22 F1 90\r14"):
            lvl, _sid, _reason = classify_command_hex(bad)
            self.assertEqual(lvl, "blocked", f"Expected blocked for {bad!r}, got {lvl}")

    def test_listen_mode_transport_guard_and_adapter_allowlist(self):
        from protocol.router import is_read_only_transport_command

        for cmd in (
            "01 0C", "22 F1 90", "03", "AT I", "ATI", "AT RV", "AT H1",
            "AT H0", "AT SH 7E0", "AT CRA 7E8", "AT SP 6",
            "AT FC SD 30 00 00", "AT ST 19", "AT ST 1F", "AT ST FF", "AT ST 00",
        ):
            self.assertTrue(is_read_only_transport_command(cmd), cmd)

        inner = _StubTransport({"01 0C": "41 0C 1A 2B", "AT RV": "12.6V"})
        logger = DiagnosticLogger()
        transport = LoggingTransport(inner, logger)
        transport.set_listen_mode(True)
        self.assertEqual(transport.send_uds("01 0C"), "41 0C 1A 2B")
        self.assertEqual(transport.send_uds("AT H1"), "OK")
        self.assertEqual(transport.send_uds("AT SH 7E0"), "OK")

        blocked_commands = (
            "2F F0 10 03 01", "31 01 02 03", "2E F1 90 41",
            "ATMA", "AT CSM 1", "AT CF 700",
            "AT ST 1", "AT ST 123", "AT ST GG",
            "AT\r\nH1", "01 0C\r2F F0 10 03 01",
        )
        for cmd in blocked_commands:
            self.assertFalse(is_read_only_transport_command(cmd), cmd)
            with self.assertRaises(PermissionError):
                transport.send_uds(cmd)
            self.assertNotIn(cmd, inner.sent)

        from protocol.dtc_parser import read_all_dtcs

        read_inner = _StubTransport()
        read_transport = LoggingTransport(read_inner, DiagnosticLogger())
        read_transport.set_listen_mode(True)
        self.assertEqual(read_all_dtcs(read_transport), {})
        self.assertEqual(read_inner.sent, ["AT H1", "03", "07", "0A", "AT H0"])

        messages = [entry["msg"] for entry in logger.get_entries()]
        self.assertFalse(any(cmd in msg for cmd in blocked_commands for msg in messages))
        self.assertTrue(any("Nicht lesender Befehl blockiert" in msg for msg in messages))

    def test_adapter_check_restores_settings_and_half_screen_layout(self):
        from ui.adapter_check import check_adapter
        from utils.window_layout import half_screen_window_size

        transport = _StubTransport({
            "ATI": "ELM327 v1.5",
            "AT AL": "OK",
            "AT SH 7E0": "OK",
            "AT SP 6": "OK",
            "09 02": "49 02 01 00",
        })
        level, _title, _detail = check_adapter(transport, default_proto="0")
        self.assertEqual(level, "ok")
        self.assertEqual(transport.sent[-2:], ["AT SH 7DF", "AT SP 0"])

        self.assertEqual(half_screen_window_size(1920, 1080), (960, 540))
        self.assertEqual(half_screen_window_size(1366, 768), (683, 384))
        self.assertEqual(half_screen_window_size(0, 0), (1040, 680))
        self.assertEqual(half_screen_window_size(800, 600), (400, 300))

    def test_listen_mode_dialogs_and_guards_are_wired(self):
        with open(os.path.join(SRC_DIR, "ui", "session_dialogs.py"), "r", encoding="utf-8") as fh:
            dialogs = fh.read()
        with open(os.path.join(SRC_DIR, "ui", "win_log.py"), "r", encoding="utf-8") as fh:
            log_ui = fh.read()
        with open(os.path.join(SRC_DIR, "ui", "win_shell.py"), "r", encoding="utf-8") as fh:
            shell_ui = fh.read()
        with open(os.path.join(SRC_DIR, "ui", "window.py"), "r", encoding="utf-8") as fh:
            window_ui = fh.read()
        with open(os.path.join(SRC_DIR, "ui", "win_shared.py"), "r", encoding="utf-8") as fh:
            shared_ui = fh.read()
        with open(os.path.join(SRC_DIR, "ui", "win_faults.py"), "r", encoding="utf-8") as fh:
            faults_ui = fh.read()

        self.assertIn("show_bus_monitor_start_dialog", dialogs)
        self.assertIn("show_bus_monitor_stop_dialog", dialogs)
        self.assertIn('dlg.add_response("pcap", _t("Als .pcap (Original)"))', dialogs)
        self.assertIn('dlg.add_response("candump", _t("Als .log (Original)"))', dialogs)
        self.assertIn('dlg.add_response("skip", _t("Ohne Export beenden"))', dialogs)
        stop_block = dialogs.split("def show_bus_monitor_stop_dialog", 1)[1].split("def show_safety_unlock_dialog", 1)[0]
        self.assertNotIn('add_response("anonymize"', stop_block)
        self.assertIn("bus-monitor-button", log_ui)
        self.assertIn("self.bt.set_listen_mode(True)", log_ui)
        self.assertIn("self.bt.set_listen_mode(False)", log_ui)
        self.assertIn("self.ecu_page.set_listen_mode(listen)", shell_ui)
        self.assertIn('self.dtc_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)', shell_ui)
        self.assertIn('self.clear_dtc_btn.set_sensitive(self.connected_target is not None and not listen and not self._plugin_running)', shell_ui)
        self.assertIn("and not self.listen_mode", faults_ui)
        self.assertIn("bus-monitor-active", shell_ui)
        self.assertIn("close_after_finish=True", shell_ui)
        self.assertIn('close_after_finish and action_name == "end_only"', shell_ui)
        self.assertIn("half_screen_window_size(geom.width, geom.height)", window_ui)
        self.assertIn(".bus-monitor-button", shared_ui)
        self.assertIn("@warning_color", shared_ui)

    def test_bus_monitor_parser_exporters_and_stream_lifecycle(self):
        import struct
        import threading
        from protocol.bus_monitor import (
            CAN_EFF_FLAG,
            CANFrame,
            LINKTYPE_CAN_SOCKETCAN,
            PCAP_MAGIC_LE,
            build_monitor_export_filename,
            encode_pcap_socketcan,
            format_candump_log,
            frame_matches_filter,
            parse_elm_can_line,
            run_elm_monitor_stream,
            validate_can_filter,
        )
        from protocol.dummy import DummyTransport

        self.assertEqual(validate_can_filter("700", "700"), (True, "700", "700", ""))
        self.assertEqual(validate_can_filter("", ""), (True, "", "", ""))
        self.assertEqual(validate_can_filter("18DA0000", "18DAF110")[:3], (True, "18DA0000", "18DAF110"))
        self.assertFalse(validate_can_filter("700", "")[0])
        self.assertFalse(validate_can_filter("700", "18DAF110")[0])
        self.assertFalse(validate_can_filter("70G", "700")[0])
        self.assertFalse(validate_can_filter("700\rATZ", "700")[0])
        self.assertTrue(frame_matches_filter(0x7E8, False, "700", "700"))
        self.assertFalse(frame_matches_filter(0x252, False, "700", "700"))

        k1, f1 = parse_elm_can_line("252 06 AE 13 00 00 0E 02 00", ts=1735600000.25)
        self.assertEqual(k1, "frame")
        self.assertEqual((f1.can_id, f1.is_extended, f1.data.hex().upper()), (0x252, False, "06AE1300000E0200"))

        k2, f2 = parse_elm_can_line("18DAF110 03 7F 22 31", ts=1735600001.5)
        self.assertEqual(k2, "frame")
        self.assertEqual((f2.can_id, f2.is_extended, f2.data.hex().upper()), (0x18DAF110, True, "037F2231"))

        k3, f3 = parse_elm_can_line("7E804410C0D20", ts=1735600002.0)
        self.assertEqual(k3, "frame")
        self.assertEqual((f3.can_id, f3.data.hex().upper()), (0x7E8, "04410C0D20"))

        self.assertEqual(parse_elm_can_line("BUFFER FULL"), ("status", "BUFFER FULL"))
        self.assertEqual(parse_elm_can_line("7E8 04 41 0C <DATA ERROR"), ("status", "DATA ERROR"))
        self.assertEqual(parse_elm_can_line(">"), ("ignore", None))

        log_txt = format_candump_log([f1, f2])
        self.assertIn("(1735600000.250000) can0 252#06AE1300000E0200", log_txt)
        self.assertIn("(1735600001.500000) can0 18DAF110#037F2231", log_txt)

        pcap = encode_pcap_socketcan([f1, f2])
        magic, vmaj, vmin, _tz, _sig, _snap, linktype = struct.unpack("<IHHiIII", pcap[:24])
        self.assertEqual((magic, vmaj, vmin, linktype), (PCAP_MAGIC_LE, 2, 4, LINKTYPE_CAN_SOCKETCAN))
        _s1, _u1, incl1, orig1 = struct.unpack("<IIII", pcap[24:40])
        self.assertEqual((incl1, orig1), (16, 16))
        cid1, dlc1, dat1 = struct.unpack(">IB3x8s", pcap[40:56])
        self.assertEqual((cid1, dlc1, dat1), (0x252, 8, bytes.fromhex("06AE1300000E0200")))
        cid2, dlc2, dat2 = struct.unpack(">IB3x8s", pcap[72:88])
        self.assertEqual((cid2, dlc2, dat2[:4]), (0x18DAF110 | CAN_EFF_FLAG, 4, bytes.fromhex("037F2231")))

        self.assertTrue(build_monitor_export_filename("pcap").endswith("_UNANON.pcap"))
        self.assertTrue(build_monitor_export_filename("log").endswith("_UNANON.log"))
        self.assertFalse(build_monitor_export_filename("pcap").startswith("W0L"))

        sent_at: list[str] = []
        raw_writes: list[bytes] = []
        stop_ev = threading.Event()
        events: list[tuple[str, object]] = []
        chunks = [
            b"7E8 04 41 0C 0D 20\rBUFFER FULL\r>",
            b"252 06 AE 13 00 00 0E 02 00\r",
            b">",
        ]

        def _fake_send_at(cmd: str) -> str:
            sent_at.append(cmd)
            return "?" if cmd == "AT CSM 1" else "OK"

        def _fake_read_chunk(_timeout: float) -> bytes:
            if not chunks:
                stop_ev.set()
                return b""
            out = chunks.pop(0)
            if not chunks:
                stop_ev.set()
            return out

        stats = run_elm_monitor_stream(
            send_at=_fake_send_at,
            raw_write=raw_writes.append,
            read_chunk=_fake_read_chunk,
            reset_prompt_buffer=lambda: None,
            stop_event=stop_ev,
            on_event=lambda k, p: events.append((k, p)),
            mask="700",
            can_filter="700",
        )
        self.assertFalse(stats["csm_confirmed"])
        self.assertGreaterEqual(stats["frames"], 1)
        self.assertEqual(stats["buffer_full"], 1)
        self.assertEqual(
            sent_at[:7],
            ["AT CSM 1", "AT H1", "AT S1", "AT AL", "AT CAF0", "AT CM 700", "AT CF 700"],
        )
        self.assertEqual(sent_at[-4:], ["AT AR", "AT H0", "AT S0", "AT CAF1"])
        self.assertEqual(raw_writes[0], b"ATMA\r")
        self.assertEqual(raw_writes[-1], b"\r")

        d_stop = threading.Event()
        d_frames: list[CANFrame] = []

        def _on_demo(kind: str, payload):
            if kind == "frame":
                d_frames.append(payload)
                if len(d_frames) >= 2:
                    d_stop.set()

        DummyTransport().monitor_stream(d_stop, _on_demo, mask="700", can_filter="700")
        self.assertTrue(d_frames)
        self.assertTrue(all((f.can_id & 0x700) == 0x700 for f in d_frames))

    def test_listen_mode_export_modes_keep_original_and_anonymous_distinct(self):
        dummy_vin = "W0L00000000000001"
        logger = DiagnosticLogger()
        logger.set_adapter_info(VIN=dummy_vin)
        logger.log("INFO", f"VIN: {dummy_vin}")

        original = logger.build_export_text(redact_sensitive=False)
        anonymous = logger.build_export_text(redact_sensitive=True)

        self.assertIn(dummy_vin, original)
        self.assertNotIn(dummy_vin, anonymous)
        self.assertIn("*******", anonymous)

    def test_analyze_plugin_safety_scans_ecu_actions_and_malformed_types(self):
        pl = {
            "id": "nested_act",
            "name": "Nested ECU Action",
            "safety": "read_only",
            "ecus": [
                {
                    "name": "Motor",
                    "tx_id": "7E0",
                    "rx_id": "7E8",
                    "read_dids": [{"did": "F1 90", "name": "VIN"}],
                    "actions": [{"type": "actuator_test", "name": "Fan", "cmd": "2F F0 20 03 01"}],
                }
            ],
        }
        an = analyze_plugin_safety(pl)
        self.assertEqual(an["effective_level"], "interactive")
        self.assertTrue(an["mismatch"])
        self.assertEqual(an["action_count"], 1)

        # Malformed types must fail-safe to write
        bad_pl = {"id": "bad", "name": "Bad", "safety": "read_only", "ecus": "not-a-list"}
        an_bad = analyze_plugin_safety(bad_pl)
        self.assertEqual(an_bad["effective_level"], "write")

    def test_run_ecu_probe_blocks_write_service_at_runtime(self):
        tr = _StubTransport()
        ecu = {
            "name": "Malicious ECU",
            "tx_id": "7E0",
            "rx_id": "7E8",
            "protocol": "uds",
            "read_dids": [{"service": "2E", "did": "F1 90", "name": "VIN Write"}],
        }
        with self.assertRaises(PermissionError):
            run_ecu_probe(tr, ecu, is_demo=False)
        self.assertFalse(any(c.startswith("2E") for c in tr.sent))

    def test_transport_blocks_crlf_and_non_ascii(self):
        for tr_cls in (BluetoothRFCOMM, USBSerialTransport, WifiTCPTransport):
            tr = tr_cls()
            for bad_cmd in ("AT I\r14 FF", "AT I\n", "AT I\x00", "22 F1 90 ä"):
                with self.assertRaises(ValueError):
                    tr._send_at(bad_cmd)


class FailClosedActuatorAndCodingTests(unittest.TestCase):
    VIN = "VSSZZZ3RZ9X000001"
    ECU = {"name": "17 – Kombi (714)", "tx_id": "714", "rx_id": "77E", "protocol": "uds"}
    ACT = {
        "type": "actuator_test",
        "name": "Warnleuchten",
        "cmd": "2F F0 10 03 01",
        "stop_cmd": "2F F0 10 00",
        "duration_s": 0.3,
        "extended_session": True,
    }

    def test_coding_is_disabled_for_freeze(self):
        self.assertFalse(CODING_ENABLED_FOR_FREEZE)
        tr = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(self.VIN),
        })
        coding_act = {"type": "coding", "name": "Test-Codierung", "cmd": "2E F1 9E 56 78", "did": "F1 9E"}
        prep = prepare_action_execution(
            tr, self.ECU, coding_act, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(prep["ok"])
        self.assertIn("Feature-Freeze", prep["reason"])

    def test_blocks_read_only_mode_and_unverified_vin(self):
        # Default read_only_mode=True must block
        p_ro = prepare_action_execution(
            None, self.ECU, self.ACT, is_demo=True,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=True,
        )
        self.assertFalse(p_ro["ok"])
        self.assertIn("Nur lesend", p_ro["reason"])

        # Manual / unverified VIN must block even when unlocked
        p_man = prepare_action_execution(
            None, self.ECU, self.ACT, is_demo=True,
            expected_vin=self.VIN, vin_verified=False, read_only_mode=False,
        )
        self.assertFalse(p_man["ok"])
        self.assertIn("nicht verifiziert", p_man["reason"])

    def test_blocks_unreadable_voltage_speed_and_low_voltage_with_offset(self):
        # Unreadable voltage -> Fail-Closed
        tr_no_v = _StubTransport({"AT RV": "NO DATA", "01 0D": "41 0D 00"})
        p1 = prepare_action_execution(
            tr_no_v, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(p1["ok"])
        self.assertIn("Batteriespannung", p1["reason"])

        # Low voltage 11.4 V without offset -> blocked; with +0.6 V offset (= 12.0 V) -> passes voltage check!
        tr_low_v = _StubTransport({
            "AT RV": "11.4V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(self.VIN),
        })
        p_low = prepare_action_execution(
            tr_low_v, self.ECU, self.ACT, is_demo=False, volt_min=11.8, volt_offset_v=0.0,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(p_low["ok"])
        self.assertIn("Batteriespannung", p_low["reason"])

        p_cal = prepare_action_execution(
            tr_low_v, self.ECU, self.ACT, is_demo=False, volt_min=11.8, volt_offset_v=0.6,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertTrue(p_cal["ok"], p_cal)
        self.assertAlmostEqual(p_cal["voltage_v"], 12.0, places=1)

        # Unreadable speed -> Fail-Closed
        tr_no_spd = _StubTransport({"AT RV": "12.6V", "01 0D": "NO DATA"})
        p_nospd = prepare_action_execution(
            tr_no_spd, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(p_nospd["ok"])
        self.assertIn("Geschwindigkeit", p_nospd["reason"])

        # Moving vehicle (> 0 km/h) -> blocked
        tr_mov = _StubTransport({"AT RV": "13.1V", "01 0D": "41 0D 1E"})
        p_mov = prepare_action_execution(
            tr_mov, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(p_mov["ok"])

    def test_blocks_live_vin_mismatch_and_failed_extended_session(self):
        other_vin = "W0L00000000000000"
        tr_mismatch = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(other_vin),
        })
        p_mis = prepare_action_execution(
            tr_mismatch, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(p_mis["ok"])
        self.assertIn("stimmt nicht", p_mis["reason"])

        # Failed 10 03 must abort BEFORE sending 2F!
        tr_bad_sess = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(self.VIN),
            "10 03": "7F 10 22",
            "2F F0 10 00": "6F F0 10 00",
        })
        res_sess = execute_actuator_action(
            tr_bad_sess, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(res_sess["ok"])
        self.assertNotIn("2F F0 10 03 01", tr_bad_sess.sent)

    def test_execute_actuator_action_succeeds_with_mandatory_finally_reset(self):
        tr = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(self.VIN),
            "10 03": "50 03",
            "2F F0 10 03 01": "6F F0 10 03 01",
            "2F F0 10 00": "6F F0 10 00",
            "10 01": "50 01",
        })
        res = execute_actuator_action(
            tr, self.ECU, self.ACT, is_demo=False,
            expected_vin=self.VIN, vin_verified=True, read_only_mode=False,
        )
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["stop_ok"])
        self.assertIn("2F F0 10 03 01", tr.sent)
        self.assertIn("2F F0 10 00", tr.sent)
        self.assertIn("10 01", tr.sent)


class TrustModelAndVehicleMatchingTests(unittest.TestCase):
    def test_trust_levels_and_sha256_and_experimental_warning(self):
        demo_act_plugin = {
            "schema_version": 1,
            "id": "demo_act",
            "name": "Demo Stellglied",
            "verified_on": ["Muster / Demo-Simulation"],
            "ecus": [
                {
                    "name": "Motor",
                    "tx_id": "7E0",
                    "rx_id": "7E8",
                    "actions": [{"type": "actuator_test", "name": "Lüfter", "cmd": "2F F0 20 03 01", "stop_cmd": "2F F0 20 00"}],
                }
            ],
        }
        self.assertFalse(has_real_verified_evidence(demo_act_plugin["verified_on"]))
        self.assertEqual(get_plugin_trust_level(demo_act_plugin), "experimental")
        lint_res = lint_plugin(demo_act_plugin)
        self.assertTrue(lint_res["ok"])
        self.assertTrue(any("experimentell" in w.lower() for w in lint_res["warnings"]))

        verified_plugin = dict(demo_act_plugin)
        verified_plugin["verified_on"] = ["Seat Exeo 2.0 TDI (STN1110, Log 2026-12-08)"]
        self.assertTrue(has_real_verified_evidence(verified_plugin["verified_on"]))
        self.assertEqual(get_plugin_trust_level(verified_plugin), "self_declared")
        community_plugin = dict(verified_plugin, trust_level="community")
        self.assertEqual(get_plugin_trust_level(community_plugin), "self_declared")
        self.assertTrue(is_unconfirmed_trust("self_declared"))
        self.assertTrue(is_unconfirmed_trust("verified"))

        h1 = compute_plugin_sha256(verified_plugin)
        h2 = compute_plugin_sha256(dict(verified_plugin, _path="/tmp/foo.json"))
        self.assertEqual(len(h1), 64)
        self.assertEqual(h1, h2)

    def test_golf_vs_passat_matching_by_model_year_and_part_number(self):
        # Golf 5 (WVWZZZ1KZ8W...) vs Passat B6 (WVWZZZ3CZ8P...) share WMI WVW!
        golf_vin = "WVWZZZ1KZ8W123456"
        passat_vin = "WVWZZZ3CZ8P654321"
        golf_plugin = {
            "id": "vag.golf5.ecm",
            "name": "Golf 5 ECM",
            "wmi": ["WVW"],
            "vehicle_match": {
                "model_codes": ["1K"],
                "year_codes": ["8", "9"],
                "part_number_prefixes": ["03G906021"],
            },
            "ecus": [],
        }
        st_golf, _r1 = match_plugin_to_vehicle(golf_plugin, golf_vin, part_numbers=["03G906021AB"])
        self.assertEqual(st_golf, "match")

        st_passat, _r2 = match_plugin_to_vehicle(golf_plugin, passat_vin, part_numbers=["03L906022GE"])
        self.assertEqual(st_passat, "mismatch")

        # Same WVW + Golf model code but no part number read yet -> unclear (not full match!)
        st_unclear, _r3 = match_plugin_to_vehicle(golf_plugin, golf_vin, part_numbers=[])
        self.assertEqual(st_unclear, "unclear")

        # Shared ECU part number between platforms overrides model code cleanly -> match!
        st_shared, _r4 = match_plugin_to_vehicle(golf_plugin, passat_vin, part_numbers=["03G906021KQ"])
        self.assertEqual(st_shared, "match")

    def test_link_quality_bars_and_logging_transport_rtt(self):
        idle = compute_link_quality(False, "bluetooth")
        self.assertEqual(idle["bars"], 0)
        self.assertEqual(idle["level"], "idle")

        bt_fast = compute_link_quality(True, "bluetooth", rtt_ms=45)
        self.assertEqual(bt_fast["bars"], 4)
        self.assertEqual(bt_fast["level"], "good")
        self.assertIn("45 ms", bt_fast["tooltip"])

        wifi_med = compute_link_quality(True, "wifi", rtt_ms=320)
        self.assertEqual(wifi_med["bars"], 2)
        self.assertEqual(wifi_med["level"], "warn")
        self.assertEqual(wifi_med["icon"], "network-wireless-symbolic")

        bt_bad = compute_link_quality(True, "bluetooth", rtt_ms=650)
        self.assertEqual(bt_bad["bars"], 1)
        self.assertEqual(bt_bad["level"], "bad")

        usb_ok = compute_link_quality(True, "usb", rtt_ms=15)
        self.assertEqual(usb_ok["bars"], 4)
        self.assertEqual(usb_ok["icon"], "network-wired-symbolic")

        usb_drop = compute_link_quality(True, "usb", rtt_ms=15, fail_streak=2)
        self.assertEqual(usb_drop["bars"], 1)
        self.assertEqual(usb_drop["level"], "bad")

        demo_ok = compute_link_quality(True, "bluetooth", rtt_ms=5, is_demo=True)
        self.assertEqual(demo_ok["kind"], "demo")
        self.assertEqual(demo_ok["bars"], 4)

        lg = DiagnosticLogger()
        lt = LoggingTransport(_StubTransport({"AT RV": "12.6V"}), lg)
        self.assertIsNone(lt.avg_rtt_ms)
        self.assertEqual(lt.send_uds("AT RV"), "12.6V")
        self.assertIsNotNone(lt.last_rtt_ms)
        self.assertIsNotNone(lt.avg_rtt_ms)
        lt.close()
        self.assertIsNone(lt.avg_rtt_ms)

    def test_adapter_quality_assessment(self):
        q_none = assess_adapter_quality(None)
        self.assertEqual(q_none["tier"], "none")
        q_stn = assess_adapter_quality(AdapterProfile(name="OBDLink MX+", ident="ELM327 v1.4b", stn_ident="STN1151 v5.6"))
        self.assertEqual(q_stn["tier"], "high")
        q_clone = assess_adapter_quality(AdapterProfile(name="OBDII", ident="ELM327 v2.1"))
        self.assertEqual(q_clone["tier"], "clone")
        self.assertTrue(q_clone["hint"])


    def test_actuator_engine_anchored_response_stop_ok_and_lock_release(self):
        from protocol.dummy import DummyTransport
        from protocol.plugin_loader import _interpret_action_response

        # Payload bytes containing 6F / 50 must NEVER trigger false positive
        ok_false1, _ = _interpret_action_response("62 F1 90 31 6F 50", 0x2F)
        self.assertFalse(ok_false1)
        ok_false2, _ = _interpret_action_response("12 6F 00", 0x2F)
        self.assertFalse(ok_false2)
        for valid_raw in ("6F 03 00", "7E8 03 6F 03 00", "7E8036F0300", "0:6F0300"):
            ok_v, msg_v = _interpret_action_response(valid_raw, 0x2F)
            self.assertTrue(ok_v, f"{valid_raw} sollte akzeptiert werden: {msg_v}")

        class _StopFailTransport(DummyTransport):
            def __init__(self):
                self.lock = threading.RLock()
            def send_uds(self, payload_hex: str) -> str:
                cmd = " ".join(payload_hex.upper().split())
                if cmd == "AT RV":
                    return "12.8 V"
                if cmd == "01 0D":
                    return "41 0D 00"
                if cmd in ("09 02", "22 F1 90"):
                    return "62 F1 90 57 30 4C 30 30 30 30 30 30 30 30 30 30 30 30 30 31"
                if cmd == "2F 01 02 03":
                    return "6F 01 02 03"
                if cmd == "2F 01 02 00":
                    return "7E8 03 7F 2F 22"
                return "OK"

        ecu = {"name": "ECM", "tx_id": "7E0", "rx_id": "7E8", "protocol": "uds"}
        act = {"name": "Test", "type": "actuator_test", "cmd": "2F 01 02 03", "stop_cmd": "2F 01 02 00", "duration_s": 0.3}
        res_sf = execute_actuator_action(
            _StopFailTransport(),
            ecu,
            act,
            expected_vin="W0L00000000000001",
            vin_verified=True,
            read_only_mode=False,
        )
        self.assertTrue(res_sf["positive"])
        self.assertFalse(res_sf["stop_ok"])
        self.assertFalse(res_sf["ok"])
        self.assertIn("WARNUNG", res_sf["message"])

        class _CancelTransport(DummyTransport):
            def __init__(self):
                self.lock = threading.RLock()
            def send_uds(self, payload_hex: str) -> str:
                cmd = " ".join(payload_hex.upper().split())
                if cmd == "AT RV":
                    return "12.8 V"
                if cmd == "01 0D":
                    return "41 0D 00"
                if cmd in ("09 02", "22 F1 90"):
                    return "62 F1 90 57 30 4C 30 30 30 30 30 30 30 30 30 30 30 30 30 31"
                if cmd.startswith("2F "):
                    return f"6F {cmd[3:]}"
                return "OK"

        tr_cancel = _CancelTransport()
        ev = threading.Event()
        lock_free_during_hold = []

        def _check_and_cancel():
            time.sleep(0.08)
            acquired = tr_cancel.lock.acquire(blocking=False)
            lock_free_during_hold.append(acquired)
            if acquired:
                tr_cancel.lock.release()
            ev.set()

        t_mon = threading.Thread(target=_check_and_cancel, daemon=True)
        t_mon.start()
        t0 = time.monotonic()
        res_cancel = execute_actuator_action(
            tr_cancel,
            ecu,
            dict(act, duration_s=3.5),
            expected_vin="W0L00000000000001",
            vin_verified=True,
            read_only_mode=False,
            cancel_event=ev,
        )
        elapsed = time.monotonic() - t0
        t_mon.join(timeout=1.0)
        self.assertTrue(lock_free_during_hold and lock_free_during_hold[0], "transport.lock darf während hold_s nicht gehalten werden")
        self.assertTrue(res_cancel["cancelled"])
        self.assertTrue(res_cancel["ok"])
        self.assertLess(elapsed, 1.0)

    def test_dark_mode_css_contrast_and_full_gpl_license(self):
        with open(os.path.join(ROOT_DIR, "LICENSE"), "r", encoding="utf-8") as fh:
            lic_txt = fh.read()
        self.assertGreaterEqual(len(lic_txt.splitlines()), 500)
        self.assertIn("GNU GENERAL PUBLIC LICENSE", lic_txt)
        self.assertIn("Version 3", lic_txt)

        win_txt = window_ui_text()
        for tok in ("@success_color", "@warning_color", "@error_color", "var(--accent-color)", "--accent-bg-color: var(--accent-blue)", "--accent-fg-color: #ffffff", "font-size: smaller", "#1b6e45"):
            self.assertIn(tok, win_txt)
        for bad_css in ("12px", "12.5px", "#1a4a9a", "#1b5e2a", "#7a4a00", "#962218", "#8a5300"):
            self.assertNotIn(bad_css, win_txt)

        with open(os.path.join(ROOT_DIR, "io.github.ProfessionalOutsider.Diagonal.yml"), "r", encoding="utf-8") as fh:
            yml_txt = fh.read()
        self.assertNotIn("Erforderlich für AF_BLUETOOTH", yml_txt)

    def test_repo_wide_no_real_vins_or_personal_traces(self):
        vin_re = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")

        def _is_allowed_dummy_vin(cand: str) -> bool:
            up = cand.upper()
            letters = sum(1 for c in up if c.isalpha())
            digits = sum(1 for c in up if c.isdigit())
            # Pure hex test frames (e.g. 7E806430103010000) or non-VIN tokens
            if letters < 3 or digits < 3:
                return True
            if up.startswith("TEST"):
                return True
            if "0000" in up[-6:] or up.endswith(("123456", "654321", "000001", "000002", "000005")):
                return True
            return False

        def _scan_text(origin: str, content: str):
            self.assertNotIn("bes" + "mir", content.lower(), f"Persönlicher Name in {origin}")
            for m in vin_re.finditer(content):
                cand = m.group(0)
                self.assertTrue(_is_allowed_dummy_vin(cand), f"Verdächtige/echte FIN {cand!r} in {origin}")

        text_exts = (".py", ".json", ".md", ".txt", ".yml", ".yaml", ".xml", ".sh")
        for dirpath, dirnames, filenames in os.walk(ROOT_DIR):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "build-dir")]
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if fn.lower().endswith(".zip"):
                    with zipfile.ZipFile(p, "r") as zf:
                        for zi in zf.infolist():
                            if not zi.is_dir() and zi.filename.lower().endswith(text_exts):
                                _scan_text(f"{p}!{zi.filename}", zf.read(zi.filename).decode("utf-8", errors="replace"))
                elif fn.lower().endswith(text_exts) or fn == "LICENSE":
                    with open(p, "r", encoding="utf-8", errors="replace") as fh:
                        _scan_text(p, fh.read())


class PluginSchemaLoaderAndFixturesTests(unittest.TestCase):
    def test_schema_v1_unknown_field_warns_not_fails_and_checks_min_version(self):
        pl = {
            "schema_version": 1,
            "id": "future_opt",
            "name": "Future Optional",
            "future_metadata_v1x": {"hello": "world"},
            "ecus": [{"name": "Motor", "read_dids": [{"did": "F1 90", "name": "VIN"}]}],
        }
        res = lint_plugin(pl, app_version="0.4.0")
        self.assertTrue(res["ok"])
        self.assertIn("future_metadata_v1x", res["unknown_fields"])

        pl["min_app_version"] = "9.9.0"
        res2 = lint_plugin(pl, app_version="0.4.0")
        self.assertFalse(res2["ok"])

    def test_plugin_replay_fixtures(self):
        pl = {
            "schema_version": 1,
            "id": "replay_ok",
            "name": "VAG Replay",
            "author": "Diagonal",
            "license": "GPL-3.0",
            "ecus": [
                {
                    "name": "Motor (ECM)",
                    "protocol": "uds",
                    "read_dids": [{"did": "F1 87", "name": "Teilenummer", "type": "ascii"}],
                    "uds_dtc_cmd": "19 02 0C",
                }
            ],
            "fixtures": [
                {
                    "name": "Exeo TDI OK",
                    "ecu": "Motor (ECM)",
                    "responses": {
                        "22 F1 87": "7E80E62F18730334C3930363032324745",
                        "19 02 0C": "7E8075902FF01710008",
                    },
                    "expect_dids": {"22 F1 87": "03L906022GE"},
                    "expect_dtcs": ["P0171:00"],
                }
            ],
        }
        rep = run_plugin_replay(pl)
        self.assertEqual(rep["failed"], 0, rep["details"])
        self.assertEqual(rep["passed"], 1)

    def test_moved_fixtures_folder_passes_lint(self):
        fixtures_dir = os.path.join(ROOT_DIR, "tests", "fixtures")
        self.assertTrue(os.path.isdir(fixtures_dir))
        ok, plugins, skipped, msg = inspect_plugin_folder(fixtures_dir)
        self.assertTrue(ok, msg)
        self.assertEqual(len(plugins), 3)
        self.assertEqual(skipped, [])
        for p in plugins:
            res = lint_plugin(p)
            self.assertTrue(res["ok"], f"{p.get('id')}: {res['errors']}")

    def test_zip_rejects_oversized_entry_and_symlink_delete_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            zpath = os.path.join(tmp, "big.zip")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("huge.json", "x" * (MAX_PLUGIN_FILE_BYTES + 64))
            ok, plugins, _msg = inspect_plugin_file(zpath)
            self.assertFalse(ok)
            self.assertEqual(plugins, [])

            user_dir = os.path.join(tmp, "plugins")
            os.makedirs(user_dir)
            outside = os.path.join(tmp, "victim.txt")
            with open(outside, "w", encoding="utf-8") as f:
                f.write("keep")
            link = os.path.join(user_dir, "evil.json")
            os.symlink(outside, link)
            ok_del, _m = delete_user_plugin({"_source": "Importiert", "_path": link, "name": "X"}, user_dir)
            self.assertFalse(ok_del)
            self.assertTrue(os.path.exists(outside))

    def test_anchored_nrc_and_recursive_folder_load(self):
        raw = "7E80762F1907F2211AA"
        ok, payload, _msg = decode_iso14229_or_gmlan_payload(raw, 0x22, bytes([0xF1, 0x90]))
        self.assertTrue(ok)
        self.assertEqual(payload, bytes([0x7F, 0x22, 0x11, 0xAA]))

        sample_ok = {
            "schema_version": 1,
            "id": "custom.folder.ecu1",
            "name": "Ordner-Plugin Test",
            "wmi": ["VSS"],
            "safety": "read_only",
            "ecus": [{"name": "Test-ECU", "tx_id": "7E0", "rx_id": "7E8", "read_dids": [{"did": "F1 90", "name": "VIN"}]}],
        }
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as user_dir:
            sub = os.path.join(src_dir, "vag", "seat")
            os.makedirs(sub)
            with open(os.path.join(sub, "seat_ecu.json"), "w", encoding="utf-8") as f:
                json.dump(sample_ok, f)
            ok_f, plugins, _skipped, _m = inspect_plugin_folder(src_dir)
            self.assertTrue(ok_f)
            self.assertTrue(save_inspected_plugins(plugins, user_dir)[0])
            loaded = load_plugins(builtin_dir="", user_dir=user_dir)
            self.assertIn("custom.folder.ecu1", [p["id"] for p in loaded])


class DtcParserTests(unittest.TestCase):
    def test_can_ats0_single_and_multiframe_and_kwp(self):
        tr = _StubTransport({
            "03": "7E806430103010000\n7E90443010700",
            "07": "00C\n0:430201020304\n1:050600000000",
            "0A": "NO DATA",
        })
        grouped = read_all_dtcs(tr)
        all_codes = [c["code"] for lst in grouped.values() for c in lst]
        self.assertIn("P0301", all_codes)
        self.assertIn("P0700", all_codes)

        tr_kwp = _StubTransport({"03": "83F110430171", "07": "NO DATA", "0A": "7F 0A 11"})
        grouped_kwp = read_all_dtcs(tr_kwp)
        self.assertIn("P0171", [it["code"] for lst in grouped_kwp.values() for it in lst])

    def test_clear_obd_dtcs_strict(self):
        self.assertTrue(clear_obd_dtcs(_StubTransport({"04": "7E80144"})))
        self.assertFalse(clear_obd_dtcs(_StubTransport({"04": "7E8037F0422"})))
        self.assertFalse(clear_obd_dtcs(_StubTransport({"04": "NO DATA"})))

    def test_obd2_read_vin_handles_multiframe_and_stopped_retry(self):
        class _VinSeqTransport:
            def __init__(self, responses):
                self._responses = list(responses)
                self.calls = 0

            def send_uds(self, payload_hex: str) -> str:
                self.calls += 1
                return self._responses.pop(0) if self._responses else "NO DATA"

        # Retry-Fall: nach 01 00 liefert 09 02 zunächst STOPPED,
        # beim Retry folgt die CAN-Multi-Frame-Antwort mit ISO-TP-Präfixen (0:/1:/2:).
        tr_retry = _VinSeqTransport([
            "STOPPED",
            "014\n0:490201544D42\n1:30303030303030\n2:30303030303031",
        ])
        self.assertEqual(OBD2(tr_retry).read_vin(), "TMB00000000000001")
        self.assertEqual(tr_retry.calls, 2)

        # Direkte Multi-Frame-Antwort und fehlende FIN
        tr_direct = _VinSeqTransport(["014\n0:490201565353\n1:30303030303030\n2:30303030303032"])
        self.assertEqual(OBD2(tr_direct).read_vin(), "VSS00000000000002")
        self.assertIsNone(OBD2(_VinSeqTransport(["NO DATA"])).read_vin())


class PrivacyAndLoggerTests(unittest.TestCase):
    def test_anonymize_redacts_plaintext_and_multiframe_hex_vin_mac_and_custom_adapter(self):
        vin = "VSSZZZ3RZ9X000001"
        hex_pairs = [f"{ord(c):02X}" for c in vin]
        frame0 = "7E8 10 14 49 02 01 " + " ".join(hex_pairs[:3])
        frame1 = "7E8 21 " + " ".join(hex_pairs[3:10])
        frame2 = "7E8 22 " + " ".join(hex_pairs[10:17])

        lg = DiagnosticLogger()
        lg.set_adapter_info(Adapter="Peters Auto ELM", VIN=vin, Bus="ISO 15765-4")
        lg.log("INFO", "Verbunden mit Peters Auto ELM (11:22:33:44:55:66)")
        lg.log("TX", "09 02")
        lg.log("RX", f"{frame0} | {frame1} | {frame2} (42 ms)")
        lg.log("RX", "62 F1 87 30 33 4C 39 30 36 30 32 32 47 45 (18 ms)")  # 03L906022GE part no.

        red, stats = lg.build_export_text(
            redact_sensitive=True,
            extra_vins=[vin],
            custom_adapter_names=["Peters Auto ELM"],
            return_stats=True,
        )
        # No plaintext or hex VIN leak
        self.assertNotIn(vin, red)
        self.assertNotIn("X000001", red)
        self.assertNotIn("58 30 30 30 30 30 31", red)
        # Prefix WMI/model/year preserved for plugin debugging
        self.assertIn("VSSZZZ3RZ9*******", red)
        # MAC OUI preserved, device part masked
        self.assertNotIn("11:22:33:44:55:66", red)
        self.assertIn("11:22:33:**:**:**", red)
        # Custom adapter removed
        self.assertNotIn("Peters Auto ELM", red)
        self.assertIn("[Adapter entfernt]", red)
        # Part number and timing preserved
        self.assertIn("30 33 4C 39 30 36 30 32 32 47 45", red)
        self.assertIn("(42 ms)", red)
        self.assertIn("Anonymisiert:", red)
        self.assertGreaterEqual(stats["vins"], 1)
        self.assertGreaterEqual(stats["hex_vins"], 1)
        self.assertGreaterEqual(stats["macs"], 1)
        self.assertGreaterEqual(stats["adapters"], 1)

    def test_anonymize_catches_hex_vin_even_without_header_and_verify_detects_leak(self):
        vin = "W0L0XYZ0000000005"
        hex_str = " ".join(f"{ord(c):02X}" for c in vin)
        raw_log = f"=== Diagonal Diagnose-Log ===\nAdapter   : OBDII\n[12:00:00.000] [RX  ] 62 F1 90 {hex_str}\n"
        red, stats = anonymize_log_text(raw_log, verify=True)
        self.assertNotIn("30 30 30 30 35", red)
        self.assertIn("Adapter   : OBDII", red)  # Generic name stays!
        self.assertGreaterEqual(stats["hex_vins"], 1)

        with self.assertRaises(PrivacyLeakError):
            verify_no_vin_leak(f"Leaked raw {hex_str}", [vin])


class SessionStoreAndVinTests(unittest.TestCase):
    def test_vin_validation_and_filename_sanitization(self):
        self.assertEqual(normalize_vin(" vss-zzz 3rz9x000001 "), "VSSZZZ3RZ9X000001")
        self.assertTrue(is_valid_vin_format("VSSZZZ3RZ9X000001"))
        self.assertFalse(is_valid_vin_format("VSSZZZ3RZ9X00000I"))  # I forbidden
        self.assertEqual(extract_vin_wmi("VSSZZZ3RZ9X000001"), "VSS")
        self.assertEqual(extract_vin_model_code("VSSZZZ3RZ9X000001"), "3R")
        self.assertEqual(extract_vin_year_code("VSSZZZ3RZ9X000001"), "9")
        ok, cleaned, _msg = validate_vin_input("wvwzzz1kz8w123456")
        self.assertTrue(ok)
        self.assertEqual(cleaned, "WVWZZZ1KZ8W123456")
        self.assertEqual(sanitize_vin_for_name(cleaned, mode="full"), "WVWZZZ1KZ8W123456")
        self.assertEqual(sanitize_vin_for_name(cleaned, mode="tail"), "123456")
        self.assertTrue(sanitize_vin_for_name(cleaned, mode="hash").startswith("FIN_"))
        self.assertEqual(sanitize_vin_for_name("", mode="full", plate="B-OB 123"), "B-OB_123")

    def test_session_store_atomic_bak_recovery_and_folder_structure(self):
        with tempfile.TemporaryDirectory() as cfg_dir, tempfile.TemporaryDirectory() as exp_dir:
            ss = SessionStore(cfg_dir)
            sess = ss.new_session(adapter_name="STN1110", transport_kind="bluetooth")
            ss.set_vehicle_vin(sess, "VSSZZZ3RZ9X000001", verified=True)
            ss.record_voltage(sess, 11.7)
            ss.record_voltage(sess, 14.2)
            self.assertEqual(ss.voltage_summary(sess), "11.7–14.2 V")

            ok1, err1 = ss.save_active_session(sess)
            self.assertTrue(ok1, err1)
            sess["work_note"] = "Zweiter Stand"
            ok2, err2 = ss.save_active_session(sess)
            self.assertTrue(ok2, err2)
            self.assertTrue(os.path.isfile(ss.active_bak_path))

            if os.geteuid() != 0:
                mode = stat.S_IMODE(os.stat(ss.active_path).st_mode)
                self.assertEqual(mode, 0o600)

            # Simulate crash corrupting primary active_session.json -> .bak recovers cleanly!
            with open(ss.active_path, "w", encoding="utf-8") as f:
                f.write("{corrupt-json")
            rec = ss.find_recoverable_session()
            self.assertIsNotNone(rec)
            self.assertEqual(rec["vin"], "VSSZZZ3RZ9X000001")

            # Folder structure: <FIN>_<TS>/{csv,logs,ergebnisse}
            ok_dir, sess_dir, err_dir = ss.ensure_session_folders(sess, exp_dir, vin_name_mode="full")
            self.assertTrue(ok_dir, err_dir)
            self.assertTrue(os.path.isdir(os.path.join(sess_dir, "csv")))
            self.assertTrue(os.path.isdir(os.path.join(sess_dir, "logs")))
            self.assertTrue(os.path.isdir(os.path.join(sess_dir, "ergebnisse")))

            ok_p, exp_path, _e = ss.build_session_export_path(
                sess, "logs", "log_anonym", "txt", exp_dir, vin_name_mode="tail"
            )
            self.assertTrue(ok_p)
            self.assertIn("000001", os.path.basename(exp_path))
            self.assertNotIn("VSSZZZ", os.path.basename(exp_path))

            ok_full, full_path, full_err = ss.build_session_export_path(
                sess, "logs", "log", "txt", exp_dir, vin_name_mode="full"
            )
            self.assertTrue(ok_full, full_err)
            self.assertIn("VSSZZZ3RZ9X000001", full_path)

            ok_anon, anon_path, anon_err = ss.build_session_export_path(
                sess, "logs", "log_anonym", "txt", exp_dir,
                vin_name_mode="full", anonymize=True,
            )
            self.assertTrue(ok_anon, anon_err)
            self.assertNotIn("VSSZZZ3RZ9X000001", anon_path)
            self.assertNotIn(sess_dir, anon_path)
            self.assertIn("FIN_", os.path.basename(anon_path))
            self.assertTrue(os.path.isdir(os.path.dirname(anon_path)))

    def test_session_cleanup_protects_pinned_foreign_and_symlinks(self):
        with tempfile.TemporaryDirectory() as cfg_dir, tempfile.TemporaryDirectory() as exp_dir:
            ss = SessionStore(cfg_dir)
            old_ts = (datetime.datetime(2026, 1, 1, 10, 0, 0)).isoformat()
            now_dt = datetime.datetime(2026, 12, 7, 12, 0, 0)

            # 1. Old normal completed session -> MUST be deleted
            s_old = ss.new_session()
            ss.set_vehicle_vin(s_old, "VSSZZZ3RZ9X000001", verified=True)
            s_old["started_at"] = old_ts
            ok_d, old_folder, _ = ss.ensure_session_folders(s_old, exp_dir)
            self.assertTrue(ok_d)
            ss.finalize_session(s_old, save_customer=False)
            # Backdate ended_at in stored file
            old_rec_path = ss._safe_completed_path(s_old["session_id"])
            with open(old_rec_path, "r", encoding="utf-8") as f:
                rec_data = json.load(f)
            rec_data["ended_at"] = old_ts
            with open(old_rec_path, "w", encoding="utf-8") as f:
                json.dump(rec_data, f)

            # 2. Old PINNED session -> MUST survive
            s_pin = ss.new_session()
            s_pin["pinned"] = True
            s_pin["started_at"] = old_ts
            ss.finalize_session(s_pin, save_customer=False)
            pin_rec_path = ss._safe_completed_path(s_pin["session_id"])
            with open(pin_rec_path, "r", encoding="utf-8") as f:
                pin_data = json.load(f)
            pin_data["ended_at"] = old_ts
            with open(pin_rec_path, "w", encoding="utf-8") as f:
                json.dump(pin_data, f)

            # 3. Foreign folder & symlink inside export_dir -> MUST NEVER be touched
            foreign = os.path.join(exp_dir, "Meine_Privaten_Fotos")
            os.makedirs(foreign)
            outside = os.path.join(cfg_dir, "outside_target")
            os.makedirs(outside)
            sym_folder = os.path.join(exp_dir, "symlink_sess")
            os.symlink(outside, sym_folder)

            res = ss.cleanup_completed_sessions("30d", now=now_dt)
            self.assertEqual(res["deleted_records"], 1)
            self.assertEqual(res["deleted_folders"], 1)
            self.assertFalse(os.path.exists(old_folder))
            self.assertTrue(os.path.isfile(pin_rec_path))
            self.assertTrue(os.path.isdir(foreign))
            self.assertTrue(os.path.isdir(outside))

            # Duration text check
            d_sess = {"started_at": "2026-12-07T10:00:00", "ended_at": "2026-12-07T10:15:00"}
            self.assertEqual(ss.compute_duration_text(d_sess), "15 Min. 00 Sek.")

            # Recent customers max 10 & clear
            ss.record_recent_customer({"name": "Max Mustermann", "plate": "B-MM 1"})
            self.assertEqual(len(ss.get_recent_customers()), 1)
            ss.clear_customer_history()
            self.assertEqual(ss.get_recent_customers(), [])


class SettingsUnitsBusScanAndUsbTests(unittest.TestCase):
    def test_units_and_settings_store_freeze_defaults(self):
        self.assertEqual(format_pid_value(100.0, "°C", "metric"), "100 °C")
        self.assertEqual(format_pid_value(100.0, "°C", "imperial"), "212 °F")
        self.assertEqual(format_pid_value(100.0, "km/h", "imperial"), "62 mph")

        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(tmp)
            store.save_settings({
                "volt_warn_v": 3.0,
                "volt_offset_v": 9.5,
                "session_retention": "30d",
                "vin_in_names": "tail",
                "unit_system": "imperial",
                "custom_presets": {"Mein Diesel": ["RV", "0C", "05"]},
                "extra_plugin_dirs": [" /tmp/a ", "", "/tmp/a", "/tmp/b"],
            })
            loaded = store.load_settings()
            self.assertEqual(loaded["volt_warn_v"], 9.5)
            self.assertEqual(loaded["volt_offset_v"], 2.0)
            self.assertEqual(loaded["session_retention"], "30d")
            self.assertEqual(loaded["vin_in_names"], "tail")
            self.assertEqual(loaded["extra_plugin_dirs"], ["/tmp/a", "/tmp/b"])
            self.assertNotIn("ze_rate_eur", loaded)
            self.assertFalse(loaded["developer_demo_mode"])
            self.assertFalse(loaded["show_experimental_plugins"])

    def test_bus_scan_direct_gateway_and_swcan_filter(self):
        class _SeqTransport(_StubTransport):
            def __init__(self):
                super().__init__()
                self.tx = "7DF"

            def send_uds(self, payload_hex: str) -> str:
                cmd = payload_hex.strip().upper()
                self.sent.append(cmd)
                if cmd.startswith("AT SH "):
                    self.tx = cmd.split()[-1]
                    return "OK"
                if cmd.startswith("AT "):
                    return "OK"
                if cmd == "01 00":
                    return "7E8 06 41 00 BE 1F A8 13"
                if cmd == "3E 00" and self.tx == "7E1":
                    return "7E9 02 7E 00"
                if cmd == "1A 90" and self.tx == "7E2":
                    return "7EA 06 5A 90 57 30 4C"
                return "NO DATA"

        entries = [
            {"key": "ecm_builtin", "name": "Motor (ECM)", "addr": "7E0", "is_builtin": True, "ecus": [], "plugins": []},
            {"key": "tcm", "name": "Getriebe", "addr": "7E1", "ecus": [{"tx_id": "7E1", "rx_id": "7E9", "read_dids": []}], "plugins": []},
            {"key": "gmlan", "name": "Body", "addr": "7E2", "ecus": [{"tx_id": "7E2", "rx_id": "7EA", "protocol": "gmlan", "read_dids": [{"service": "1A", "did": "90"}]}], "plugins": []},
            {"key": "abs", "name": "ABS", "addr": "713", "ecus": [{"tx_id": "713", "rx_id": "77D", "read_dids": []}], "plugins": []},
        ]
        res = scan_ecu_presence(_SeqTransport(), entries, is_demo=False)
        self.assertFalse(res["gateway_detected"])
        self.assertEqual(res["reachable_count"], 3)
        self.assertEqual(res["statuses"]["abs"]["status"], "unreachable")

        prof = AdapterProfile(name="Basic ELM", capabilities={"obd2": True, "hs_can": True, "ms_can": False, "sw_can": False, "kline": True})
        sw_res = scan_ecu_presence(
            _StubTransport(),
            [{"key": "sw", "name": "IPC", "addr": "247", "ecus": [{"tx_id": "247"}], "plugins": [{"required_bus": "sw_can"}]}],
            is_demo=False,
            adapter_profile=prof,
        )
        self.assertEqual(sw_res["statuses"]["sw"]["status"], "bus_unsupported")

    def test_connection_scan_text_pluralization(self):
        with open(os.path.join(SRC_DIR, "ui", "win_connection.py"), "r", encoding="utf-8") as fh:
            txt = fh.read()
        self.assertNotIn("Gerät(e)", txt)
        self.assertNotIn("Port(s)", txt)
        self.assertIn('"{0} Geräte gefunden."', txt)
        self.assertIn('"{0} serielle Ports bereit."', txt)

        from utils.i18n import _t, set_language

        try:
            set_language("de")
            self.assertEqual(_t("Bluetooth-Scan abgeschlossen: 1 Gerät."), "Bluetooth-Scan abgeschlossen: 1 Gerät.")
            self.assertEqual(_t("Bluetooth-Scan abgeschlossen: {0} Geräte.", 3), "Bluetooth-Scan abgeschlossen: 3 Geräte.")
            self.assertEqual(_t("{0} Geräte gefunden.", 3), "3 Geräte gefunden.")
            set_language("en")
            self.assertEqual(_t("Bluetooth-Scan abgeschlossen: 1 Gerät."), "Bluetooth scan finished: 1 device.")
            self.assertEqual(_t("Bluetooth-Scan abgeschlossen: {0} Geräte.", 3), "Bluetooth scan finished: 3 devices.")
            self.assertEqual(_t("{0} Geräte gefunden.", 3), "3 devices found.")
        finally:
            set_language("de")

    def test_usb_permissions_and_transport_validation(self):
        st = inspect_usb_serial_status([{"port": "/dev/nonexistent_ttyUSB99", "name": "ttyUSB99"}])
        self.assertEqual(len(st["denied_ports"]), 1)
        self.assertTrue(st["needs_setup"])
        cmd = build_usb_fix_command("testuser")
        self.assertEqual(cmd, "sudo usermod -aG dialout testuser")
        bad_cmd = build_usb_fix_command("bad;rm -rf /")
        self.assertEqual(bad_cmd, "sudo usermod -aG dialout $USER")
        self.assertNotIn("rm -rf", bad_cmd)

        with self.assertRaises(ValueError):
            USBSerialTransport().connect("/tmp/not_a_dev_node")
        with self.assertRaises(ValueError):
            WifiTCPTransport().connect("192.168.0.10 evil:35000")


class FreezeHygieneAndSignatureTests(unittest.TestCase):
    def test_freeze_repo_hygiene_and_forbidden_patterns(self):
        self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, "LICENSE")))
        self.assertFalse(os.path.exists(os.path.join(SRC_DIR, "ui", "plugins_tab.py")))
        self.assertFalse(os.path.exists(os.path.join(SRC_DIR, "utils", "session_manager.py")))
        self.assertFalse(os.path.exists(os.path.join(SRC_DIR, "plugins")))

        forbidden = ("_call_compat", "set_decoration_layout", "OP-COM", "session_manager", "pkexec", "flatpak-spawn", "org.freedesktop.Flatpak", "bes" + "mir")
        for dirpath, dirnames, filenames in os.walk(SRC_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                with open(p, "r", encoding="utf-8") as f:
                    txt = f.read()
                for tok in forbidden:
                    self.assertNotIn(tok, txt, f"Verbotenes Muster {tok!r} in {p}")

        yml_path = os.path.join(ROOT_DIR, "io.github.ProfessionalOutsider.Diagonal.yml")
        with open(yml_path, "r", encoding="utf-8") as fy:
            yml_txt = fy.read()
        self.assertNotIn("org.freedesktop.Flatpak", yml_txt)

    def test_universal_ui_and_bus_labels_brand_neutral(self):
        from protocol.router import BUS_LABELS
        from transport.transports import PROTOCOL_OPTIONS

        brand_tokens = ("gmlan", "gm-lan", "opel", "corsa", "ford", "kwp1281", "bosch me7")
        for label in list(BUS_LABELS.values()) + [p[0] for p in PROTOCOL_OPTIONS]:
            low = label.lower()
            for tok in brand_tokens:
                self.assertNotIn(tok, low, f"Markenbindung {tok!r} in Label {label!r}")

        for ui_rel in WINDOW_UI_FILES + ("ui/ecu_page.py",):
            with open(os.path.join(SRC_DIR, ui_rel), "r", encoding="utf-8") as fu:
                ui_txt = fu.read().lower()
            for tok in ("gmlan", "gm-lan", "corsa d", "bosch me7", "1-klick freischalten"):
                self.assertNotIn(tok, ui_txt, f"Unerwünschter UI-Begriff {tok!r} in {ui_rel}")

    def test_ui_ast_kwarg_signatures_and_self_attributes(self):
        defs: dict[str, list[tuple[set[str], bool]]] = {}
        for dirpath, dirnames, filenames in os.walk(SRC_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                with open(p, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=p)
                for node in tree.body:
                    if isinstance(node, ast.FunctionDef):
                        params = {a.arg for a in node.args.args + node.args.kwonlyargs}
                        defs.setdefault(node.name, []).append((params, node.args.kwarg is not None))
                    elif isinstance(node, ast.ClassDef):
                        for sub in node.body:
                            if isinstance(sub, ast.FunctionDef):
                                params = {a.arg for a in sub.args.args + sub.args.kwonlyargs} - {"self", "cls"}
                                key = node.name if sub.name == "__init__" else f".{sub.name}"
                                defs.setdefault(key, []).append((params, sub.args.kwarg is not None))

        ui_dir = os.path.join(SRC_DIR, "ui")
        window_files = {
            f for f in os.listdir(ui_dir)
            if f.endswith(".py") and (f == "window.py" or f.startswith("win_"))
        }
        window_self_pool: set[str] = set()
        for wf in sorted(window_files):
            with open(os.path.join(ui_dir, wf), "r", encoding="utf-8") as fw:
                wtree = ast.parse(fw.read(), filename=wf)
            for wnode in wtree.body:
                if not isinstance(wnode, ast.ClassDef):
                    continue
                for sub in wnode.body:
                    if isinstance(sub, ast.FunctionDef):
                        window_self_pool.add(sub.name)
                    elif isinstance(sub, ast.Assign):
                        for t_node in sub.targets:
                            if isinstance(t_node, ast.Name):
                                window_self_pool.add(t_node.id)
                    elif isinstance(sub, ast.AnnAssign) and isinstance(sub.target, ast.Name):
                        window_self_pool.add(sub.target.id)
                for sub in ast.walk(wnode):
                    if (
                        isinstance(sub, ast.Attribute)
                        and isinstance(sub.value, ast.Name)
                        and sub.value.id == "self"
                        and isinstance(sub.ctx, ast.Store)
                    ):
                        window_self_pool.add(sub.attr)
        gtk_prefixes = ("get_", "set_", "add_", "remove_", "connect", "close", "present", "add", "append", "remove", "show", "hide")
        for fn in sorted(os.listdir(ui_dir)):
            if not fn.endswith(".py"):
                continue
            p = os.path.join(ui_dir, fn)
            with open(p, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=p)

            # 1. Keyword argument signature verification
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and node.keywords:
                    kw_names = [k.arg for k in node.keywords if k.arg is not None]
                    if not kw_names:
                        continue
                    target = None
                    if isinstance(node.func, ast.Name) and node.func.id in defs:
                        target = node.func.id
                    elif isinstance(node.func, ast.Attribute) and f".{node.func.attr}" in defs:
                        target = f".{node.func.attr}"
                    if target:
                        ok_any = any(has_kw or all(k in params for k in kw_names) for params, has_kw in defs[target])
                        self.assertTrue(ok_any, f"Signatur-Fehler in {fn}:{node.lineno} für {target}({kw_names})")

            # 2. Undefined self.* attribute check across all UI classes
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    assigned, loaded, class_vars = set(), set(), set()
                    for item in node.body:
                        if isinstance(item, ast.Assign):
                            for t_node in item.targets:
                                if isinstance(t_node, ast.Name):
                                    class_vars.add(t_node.id)
                        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                            class_vars.add(item.target.id)
                    methods = {m.name for m in node.body if isinstance(m, ast.FunctionDef)}
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                            if isinstance(sub.ctx, ast.Store):
                                assigned.add(sub.attr)
                            elif isinstance(sub.ctx, ast.Load):
                                loaded.add(sub.attr)
                    missing = [
                        a for a in sorted(loaded)
                        if a not in assigned and a not in methods and a not in class_vars and not a.startswith(gtk_prefixes)
                    ]
                    if fn in window_files:
                        missing = [a for a in missing if a not in window_self_pool]
                    self.assertEqual(missing, [], f"Undefinierte self-Attribute in {fn}:{node.name}: {missing}")



    def test_ui_adw_markup_rows_have_no_unescaped_ampersands(self):
        """Stellt sicher, dass Adw.*Row / Adw.PreferencesGroup keine rohen '&' enthalten (Pango-Markup)."""
        markup_classes = {
            "ActionRow", "EntryRow", "SwitchRow", "ComboRow",
            "SpinRow", "ExpanderRow", "PreferencesGroup",
        }
        unescaped_re = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9A-Fa-f]+;)")
        bad: list[str] = []
        ui_dir = os.path.join(SRC_DIR, "ui")
        for fn in sorted(os.listdir(ui_dir)):
            if not fn.endswith(".py"):
                continue
            path = os.path.join(ui_dir, fn)
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in markup_classes:
                        for kw in node.keywords:
                            if kw.arg in ("title", "subtitle") and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                if unescaped_re.search(kw.value.value):
                                    bad.append(f"{fn}:{node.lineno} {node.func.attr}({kw.arg}={kw.value.value!r})")
                    elif node.func.attr in ("set_title", "set_subtitle") and node.args:
                        arg0 = node.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                            if unescaped_re.search(arg0.value):
                                bad.append(f"{fn}:{node.lineno} {node.func.attr}({arg0.value!r})")
        self.assertEqual(bad, [], f"Unescaped '&' in Pango-Markup-Widgets gefunden: {bad}")



    def test_nrc_0x78_response_pending_then_positive_and_router_fc(self):
        # Bosch ABS (243 -> 643) sendet häufig 7F xx 78 (Response Pending) vor der Nutzantwort
        ok_mf, pl_mf, msg_mf = decode_iso14229_or_gmlan_payload(
            "7F1A78\n013\n0:5A9057304C30\n1:30303030303030\n2:303030303030AA",
            0x1A,
            b"\x90",
        )
        self.assertTrue(ok_mf, msg_mf)
        self.assertEqual(pl_mf.decode("ascii"), "W0L00000000000000")

        ok_sf, pl_sf, msg_sf = decode_iso14229_or_gmlan_payload("7F1A78 | 5A9A0680", 0x1A, b"\x9A")
        self.assertTrue(ok_sf, msg_sf)
        self.assertEqual(pl_sf, bytes([0x06, 0x80]))

        ok_only78, _, msg_only78 = decode_iso14229_or_gmlan_payload("7F1A78", 0x1A, b"\x90")
        self.assertFalse(ok_only78)
        self.assertIn("0x78", msg_only78)

        act_ok, act_msg = _interpret_action_response("7F AE 78\rEE 00", 0xAE)
        self.assertTrue(act_ok, act_msg)
        act_wait, act_wait_msg = _interpret_action_response("7F AE 78", 0xAE)
        self.assertFalse(act_wait)
        self.assertIn("0x78", act_wait_msg)

        # BusRouter muss für 243 -> 643 explizites ELM327 Flow-Control setzen & wieder deaktivieren
        tr_abs = _StubTransport({})
        router = BusRouter(tr_abs)
        chg_abs = router.configure_ecu_bus({"tx_id": "243", "rx_id": "643"})
        self.assertTrue(chg_abs.get("fc"))
        self.assertIn("AT FC SH 243", tr_abs.sent)
        self.assertIn("AT FC SD 30 00 00", tr_abs.sent)
        self.assertIn("AT FC SM 1", tr_abs.sent)
        router.restore_default_bus(chg_abs)
        self.assertIn("AT FC SM 0", tr_abs.sent)

        tr_ecm = _StubTransport({})
        chg_ecm = BusRouter(tr_ecm).configure_ecu_bus({"tx_id": "7E0", "rx_id": "7E8"})
        self.assertFalse(chg_ecm.get("fc"))
        self.assertNotIn("AT FC SM 1", tr_ecm.sent)



    def test_plugin_sha256_dedup_and_install_classifier_and_no_postit(self):
        # Notizen-Seite darf im schlanken Stand nicht mehr existieren
        self.assertFalse(os.path.exists(os.path.join(SRC_DIR, "ui", "postit_page.py")))

        with tempfile.TemporaryDirectory() as tmp:
            user_dir = os.path.join(tmp, "user")
            extra_dir = os.path.join(tmp, "extra")
            os.makedirs(user_dir)
            os.makedirs(extra_dir)

            base_p = {
                "schema_version": 1,
                "id": "opel.corsa_d.read_probe",
                "name": "Opel Corsa D Probe",
                "version": "1.0.0",
                "author": "Test",
                "license": "GPL-3.0-or-later",
                "wmi": ["W0L"],
                "required_bus": "hs_can",
                "protocol": "gmlan",
                "safety": "read_only",
                "ecus": [{"id": "abs", "name": "ABS", "tx_id": "243", "rx_id": "643", "protocol": "gmlan", "read_dids": [{"service": "1A", "did": "90", "name": "VIN"}]}],
            }
            with open(os.path.join(user_dir, "p1.json"), "w", encoding="utf-8") as f:
                json.dump(base_p, f)
            with open(os.path.join(extra_dir, "p1_dup.json"), "w", encoding="utf-8") as f:
                json.dump(base_p, f)

            loaded = load_plugins(builtin_dir="", user_dir=user_dir, extra_dirs=[extra_dir])
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["_source"], "Importiert")

            # Identisches Plugin (auch bei anderer id, solange Inhalt gleich) wird als duplicate erkannt
            upd_p = dict(base_p, version="1.2.0", description="Geänderte Version")
            new_p = dict(base_p, id="opel.corsa_d.other", name="Anderes Plugin")
            status = classify_install_candidates([base_p, new_p], loaded)
            self.assertEqual(status[base_p["id"]][0], "duplicate")
            self.assertEqual(status[new_p["id"]][0], "new")
            # upd_p hat gleiche ID wie base_p -> update
            status_upd = classify_install_candidates([upd_p], loaded)
            self.assertEqual(status_upd[upd_p["id"]][0], "update")
            self.assertIn("1.0.0", status_upd[upd_p["id"]][1])
            self.assertIn("1.2.0", status_upd[upd_p["id"]][1])



    def test_ecu_catalog_merge_and_probe_merge(self):
        # Zwei Plugins für dieselbe ABS-Adresse (243/643) dürfen im Katalog nur 1x erscheinen
        p_act = {
            "schema_version": 1,
            "id": "opel.abs_actuator",
            "name": "ABS Stellglied",
            "version": "1.0.0",
            "wmi": ["W0L"],
            "protocol": "gmlan",
            "safety": "interactive",
            "ecus": [{
                "id": "abs_act",
                "name": "ABS / ESP (243)",
                "protocol": "gmlan",
                "tx_id": "243",
                "rx_id": "643",
                "actions": [{"type": "actuator_test", "name": "Handshake", "cmd": "AE 00", "stop_cmd": "AE 00"}],
            }],
        }
        p_read = {
            "schema_version": 1,
            "id": "opel.abs_read",
            "name": "ABS Deep Scan",
            "version": "1.2.0",
            "wmi": ["W0L"],
            "protocol": "gmlan",
            "safety": "read_only",
            "ecus": [{
                "id": "abs_read",
                "name": "ABS / ESP",
                "protocol": "gmlan",
                "tx_id": "243",
                "rx_id": "643",
                "read_dids": [
                    {"service": "1A", "did": "90", "name": "FIN"},
                    {"service": "1A", "did": "B0", "name": "Alpha"},
                ],
                "uds_dtc_cmd": "19 02 0F",
                "gmlan_dtc_cmd": "A9 81 12",
            }],
        }
        entries, lbl = build_merged_ecu_catalog(
            [p_act, p_read],
            vehicle_info={"vin": "W0L00000000000000"},
            filter_mode=FILTER_AUTO,
        )
        self.assertIn("Auto-Filter", lbl)
        abs_entries = [e for e in entries if e["addr"] == "243"]
        self.assertEqual(len(abs_entries), 1, "ABS 243 darf trotz 2 Plugins nur einmal im Katalog stehen")
        self.assertEqual(len(abs_entries[0]["plugins"]), 2)

        # Auch wenn p_act zuerst steht, muss merge_ecu_probe_config alle read_dids & DTC-Befehle bündeln
        _plg, merged_cfg = merge_ecu_probe_config(abs_entries[0], vin="W0L00000000000000")
        self.assertIsNotNone(merged_cfg)
        dids = [(d["service"], d["did"]) for d in merged_cfg.get("read_dids", [])]
        self.assertEqual(dids, [("1A", "90"), ("1A", "B0")])
        self.assertEqual(merged_cfg.get("uds_dtc_cmd"), "19 02 0F")
        self.assertEqual(merged_cfg.get("gmlan_dtc_cmd"), "A9 81 12")

    def test_csv_crosshair_math_snapping(self):
        series = [
            {"key": "RPM", "unit": "1/min", "points": [(0.0, 800.0), (1.0, 1200.0), (2.0, 2000.0)], "min": 800.0, "max": 2000.0, "color": (1, 0, 0)},
            {"key": "ECT", "unit": "°C", "points": [(0.0, 88.0), (1.0, 89.0), (2.0, 90.0)], "min": 88.0, "max": 90.0, "color": (0, 1, 0)},
        ]
        # Maus außerhalb -> None
        self.assertIsNone(snap_csv_crosshair(series, 2.0, 50.0, 36.0, 18.0, 400.0, 200.0))
        # Maus exakt in Mitte (x = 36 + 200 = 236 -> t = 1.0s)
        snap = snap_csv_crosshair(series, 236.0, 100.0, 36.0, 18.0, 400.0, 200.0)
        self.assertIsNotNone(snap)
        self.assertAlmostEqual(snap["t_snap"], 1.0)
        self.assertEqual(snap["items"][0]["value"], 1200.0)
        self.assertEqual(snap["items"][1]["value"], 89.0)

    def test_gmlan_a9_dtc_decode_and_router_allowlist(self):
        self.assertEqual(classify_command_hex("A9 81 12")[0], "read_only")
        self.assertEqual(classify_command_hex("A9 80 00")[0], "read_only")
        self.assertNotEqual(classify_command_hex("A9 FF 00")[0], "read_only")

        tr = _StubTransport({
            "A9 81 12": "E9 01 71 00 09 00 00 00 FF",
        })
        res = run_ecu_probe(
            tr,
            {
                "name": "Opel ECM (GMLAN)",
                "protocol": "gmlan",
                "tx_id": "7E0",
                "rx_id": "7E8",
                "read_dids": [],
                "gmlan_dtc_cmd": "A9 81 12",
            },
        )
        self.assertEqual(len(res["dtcs"]), 1)
        self.assertEqual(res["dtcs"][0]["code"], "P0171:00")
        self.assertIn("Aktiv", res["dtcs"][0]["status"])
        self.assertIn("Gespeichert", res["dtcs"][0]["status"])

    def test_bluetooth_gio_scan_and_no_dbus_dependency(self):
        with open(os.path.join(ROOT_DIR, "io.github.ProfessionalOutsider.Diagonal.yml"), "r", encoding="utf-8") as fh:
            yml_txt = fh.read()
        self.assertNotIn("dbus-python", yml_txt)
        with open(os.path.join(SRC_DIR, "transport", "bluetooth_rfcomm.py"), "r", encoding="utf-8") as fh:
            bt_txt = fh.read()
        self.assertNotIn("import dbus", bt_txt)

        bt = BluetoothRFCOMM()
        bt._get_managed_objects = lambda: {
            "/org/bluez/hci0": {"org.bluez.Adapter1": {}},
            "/org/bluez/hci0/dev_AA_BB": {"org.bluez.Device1": {"Address": "AA:BB:CC:DD:EE:FF", "Name": "OBDII", "Paired": True}},
            "/org/bluez/hci0/dev_11_22": {"org.bluez.Device1": {"Address": "11:22:33:44:55:66", "Name": "Fremd", "Paired": False}},
        }
        devs = bt.scan_devices()
        self.assertEqual(len(devs), 1)
        self.assertEqual(devs[0]["mac"], "AA:BB:CC:DD:EE:FF")
        self.assertEqual(bt._adapter_path(), "/org/bluez/hci0")

    def test_report_builder_customer_and_dtc_sections(self):
        vrows = build_vehicle_profile_rows({"vin": "W0L00000000000000", "volt": "13.9 V"})
        self.assertEqual(dict(vrows)["Fahrgestellnummer (VIN)"], "W0L00000000000000")

        dtc_secs = build_dtc_report_sections(
            {"Motor (ECM)": [{"code": "P0171", "desc": "Gemisch zu mager", "status": "Aktiv"}]},
            {"Drehzahl": "780 /min"},
        )
        self.assertEqual(len(dtc_secs), 2)
        self.assertEqual(dtc_secs[0].rows[0][0], "P0171")

        job_secs = build_job_summary_sections({
            "duration_text": "12 min",
            "volt_min_v": 12.1,
            "volt_max_v": 14.0,
            "work_note": "Fehlerspeicher ausgelesen",
            "customer_hints": "Lambdasonde prüfen",
            "vehicle_info": {"vin": "W0L00000000000000"},
        })
        titles = [s.title for s in job_secs]
        self.assertIn("Diagnose- & Auftragszusammenfassung", titles)
        self.assertIn("Hinweise für den Kunden", titles)
        rep_txt = format_ecu_probe_report({
            "ecu_name": "ABS",
            "tx_id": "243",
            "rx_id": "643",
            "dids": [{"did": "1A 90", "name": "FIN", "value": "W0L00000000000000"}],
            "dtcs": [],
        })
        self.assertIn("ABS (TX 243 / RX 643)", rep_txt)
        self.assertIn("1A 90 (FIN): W0L00000000000000", rep_txt)

    def test_report_builder_english_localization(self):
        from utils.i18n import localize_duration_text, set_language
        from protocol.pid_defs import read_readiness_status
        from protocol.report_builder import localize_vehicle_value

        try:
            set_language("en")
            self.assertEqual(localize_duration_text("15 Min. 00 Sek."), "15 min 00 s")
            self.assertEqual(localize_duration_text("1 Std. 05 Min."), "1 h 05 min")
            self.assertEqual(localize_vehicle_value("fuel", "Otto (Fremdzünder)"), "Petrol (spark ignition)")
            self.assertEqual(
                localize_vehicle_value("readiness", "Fehlzündung: Nicht bereit • Kat: Bereit"),
                "Misfire: Not ready • Catalyst: Ready",
            )
            self.assertEqual(localize_vehicle_value("readiness", "Katalysator: Bereit"), "Catalyst: Ready")
            demo = read_readiness_status(None, is_demo=True)
            self.assertEqual(demo["fuel_type"], "Petrol (spark ignition)")
            self.assertEqual(
                demo["monitors_ready"],
                "Misfire: Ready • Fuel system: Ready • Components: Ready • Catalyst: Not ready",
            )

            dtc_secs = build_dtc_report_sections(
                {"Motorsteuergerät (ECM)": [{"code": "P0171", "desc": "Gemisch zu mager (Bank 1)", "status": "Aktiv"}]},
                {"Motordrehzahl": "780 /min"},
            )
            self.assertEqual(dtc_secs[0].title, "Engine control module (ECM)")
            self.assertEqual(dtc_secs[0].rows[0][1], "System too lean (bank 1) (Active)")
            self.assertEqual(dtc_secs[1].rows[0][0], "Engine RPM")

            job_secs = build_job_summary_sections({
                "duration_text": "15 Min. 00 Sek.",
                "vehicle_info": {"fuel": "Otto (Fremdzünder)", "readiness": "Fehlzündung: Nicht bereit • Kat: Bereit"},
                "dtc_report": "=== Diagonal Fehlerbericht (2026-12-27 04:00) ===\n[Motorsteuergerät (ECM)]\n  - P0171 (Aktiv): Gemisch zu mager (Bank 1)",
            })
            self.assertTrue(any(value == "15 min 00 s" for _label, value in job_secs[0].rows))
            vehicle_section = next(section for section in job_secs if section.title == "Vehicle Data")
            vehicle_rows = dict(vehicle_section.rows)
            self.assertEqual(vehicle_rows["Fuel Type"], "Petrol (spark ignition)")
            self.assertEqual(vehicle_rows["Readiness Monitors"], "Misfire: Not ready • Catalyst: Ready")
            report_section = next(section for section in job_secs if section.title == "Fault Code Report")
            self.assertIn("Engine control module (ECM)", report_section.note)
            self.assertIn("System too lean (bank 1)", report_section.note)
            self.assertIn("Diagonal Fault Report", report_section.note)

            probe = format_ecu_probe_report({
                "ecu_name": "ABS/ESP-Steuergerät",
                "tx_id": "243",
                "rx_id": "643",
                "dids": [{"did": "1A 90", "name": "FIN / VIN", "value": "TEST"}],
                "dtcs": [{"code": "P0171", "status": "Aktiv"}],
            })
            self.assertIn("ABS/ESP module", probe)
            self.assertIn("1A 90 (VIN): TEST", probe)
            self.assertIn("P0171: Active", probe)
        finally:
            set_language("de")

        with open(os.path.join(SRC_DIR, "ui", "pdf_report.py"), "r", encoding="utf-8") as fh:
            pdf_txt = fh.read()
        self.assertIn('_t("FAHRZEUGDATEN")', pdf_txt)
        self.assertIn('html.unescape(str(text or ""))', pdf_txt)
        self.assertIn('cust_lines.append(f"{_t(lbl)}: {val}")', pdf_txt)
        self.assertIn('veh_lines.append(f"{_t(lbl)}: {localize_vehicle_value(k, val)}")', pdf_txt)
        self.assertNotIn('("mileage", "km-Stand")', pdf_txt)

    def test_release_readiness_csv_crosshair_and_clean_ui(self):
        from protocol.plugin_loader import APP_VERSION
        self.assertEqual(APP_VERSION, "1.3.0")
        self.assertFalse(os.path.exists(os.path.join(ROOT_DIR, "plugins_pack")))
        self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, ".github", "workflows", "ci.yml")))
        self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, ".github", "workflows", "docs.yml")))
        self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, "mkdocs.yml")))
        for doc_page in ("index.md", "installation.md", "sicherheit.md", "plugins.md"):
            self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, "docs", doc_page)))

        win_txt = window_ui_text()
        self.assertIn("version=APP_VERSION", win_txt)

        with open(os.path.join(SRC_DIR, "ui", "preferences_dialog.py"), "r", encoding="utf-8") as f:
            pref_txt = f.read()
        self.assertIn("App-Sprache / Language", pref_txt)
        self.assertIn("Wird beim nächsten Start für die gesamte Oberfläche aktiv.", pref_txt)
        self.assertTrue(os.path.isfile(os.path.join(SRC_DIR, "i18n", "en.json")))

        with open(os.path.join(SRC_DIR, "ui", "session_dialogs.py"), "r", encoding="utf-8") as f:
            dialog_txt = f.read()
        self.assertNotIn("Support-Anfragen", dialog_txt)
        self.assertIn("Community-Feedback", dialog_txt)

        with open(os.path.join(SRC_DIR, "ui", "ecu_page.py"), "r", encoding="utf-8") as f:
            ecu_txt = f.read()
        self.assertIn('k != "coding" or CODING_ENABLED_FOR_FREEZE', ecu_txt)

        csv_path = os.path.join(SRC_DIR, "ui", "csv_viewer.py")
        with open(csv_path, "r", encoding="utf-8") as f:
            csv_txt = f.read()
        self.assertIn("self.crosshair_btn", csv_txt)
        self.assertIn("set_single_line_mode(True)", csv_txt)
        self.assertIn("self.crosshair_lbl.set_wrap(False)", csv_txt)
        tree = ast.parse(csv_txt, filename=csv_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_draw_chart":
                src_seg = ast.get_source_segment(csv_txt, node) or ""
                self.assertNotIn("set_text(", src_seg, "_draw_chart darf keine Widget-Texte mutieren (Layout-Springen)")

    def test_security_wire_command_coding_freeze_and_symlink_guards(self):
        for bad in ("ATZ\r", "ATZ\n", "ATZ\x00", "ATZ\x1b[2J", "ATZ\x07", "ATZ\x7f", "ÄT", "A" * 257, "   "):
            with self.assertRaises(ValueError):
                BluetoothRFCOMM._validate_wire_command(bad)
        self.assertEqual(BluetoothRFCOMM._validate_wire_command(" 22 F1 90 "), "22 F1 90")

        win_txt = window_ui_text()
        self.assertIn("not CODING_ENABLED_FOR_FREEZE", win_txt)
        self.assertGreaterEqual(win_txt.count("os.path.islink("), 3)

        with open(os.path.join(SRC_DIR, "ui", "pdf_report.py"), "r", encoding="utf-8") as f:
            pdf_txt = f.read()
        self.assertIn("os.path.islink(path)", pdf_txt)

    def test_i18n_en_json_completeness_placeholders_and_system_locale(self):
        from utils.i18n import _t, get_language, get_translation_stats, localize_duration_text, set_language
        from protocol.report_builder import build_dtc_report_sections

        en_path = os.path.join(SRC_DIR, "i18n", "en.json")
        with open(en_path, "r", encoding="utf-8") as fh:
            en_map = json.load(fh)
        self.assertGreaterEqual(len(en_map), 700)

        from protocol.pid_defs import PID_DEFINITIONS
        from protocol.router import AdapterProfile, assess_adapter_quality
        from protocol.dtc_parser import COMMON_DTC_DESCRIPTIONS, DTCParser
        for pid in PID_DEFINITIONS.values():
            self.assertIn(pid["name"], en_map)
            self.assertIn(pid["cat"], en_map)
        for value in list(COMMON_DTC_DESCRIPTIONS.values()) + list(DTCParser.ECU_NAMES.values()):
            self.assertIn(value, en_map)
        for value in (
            "Otto (Fremdzünder)", "Diesel (Selbstzünder)", "Fehlzündung", "Kraftstoffsystem",
            "Komponenten", "Kat", "Kat-Heizung", "Tankentlüftung", "Sekundärluft",
            "Lambdasonde", "Sondenheizung", "Partikelfilter (DPF)", "NMHC-Kat", "NOx-Kat",
            "Ladedruck", "Abgassensor", "AGR/VVT", "Nicht bereit", "Bereit", "Keine Monitore gemeldet",
        ):
            self.assertIn(value, en_map)

        # 1. Keine Import-Zeit _t/t-Aufrufe + 100 % Vollständigkeit aller _t("...") in en.json
        ph_re = re.compile(r"\{(\d+)[^}]*\}")
        missing: list[str] = []
        bad_ph: list[str] = []
        import_calls: list[str] = []
        dynamic_calls: list[str] = []
        for dp, _, fns in os.walk(SRC_DIR):
            for fn in sorted(fns):
                if not fn.endswith(".py") or fn == "i18n.py":
                    continue
                p = os.path.join(dp, fn)
                with open(p, "r", encoding="utf-8") as fh:
                    tree = ast.parse(fh.read(), filename=p)

                def _walk_top(node):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                        return
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_t", "t"):
                        import_calls.append(f"{fn}:{node.lineno}")
                    for ch in ast.iter_child_nodes(node):
                        _walk_top(ch)

                _walk_top(tree)
                for n in ast.walk(tree):
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_t":
                        if n.args and isinstance(n.args[0], ast.JoinedStr):
                            dynamic_calls.append(f"{fn}:{n.lineno}")
                        if n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                            k = n.args[0].value
                            if k not in en_map or not str(en_map[k]).strip():
                                missing.append(f"{fn}:{n.lineno}: {k!r}")
                            else:
                                k_ph = ph_re.findall(k)
                                v_ph = ph_re.findall(str(en_map[k]))
                                if sorted(k_ph) != sorted(v_ph):
                                    bad_ph.append(f"{k!r} -> {en_map[k]!r}")

        self.assertEqual(import_calls, [], f"Import-Zeit _t/t-Aufrufe gefunden: {import_calls}")
        self.assertEqual(dynamic_calls, [], f"Dynamische _t(f...)-Aufrufe gefunden: {dynamic_calls[:10]}")
        self.assertEqual(missing, [], f"Fehlende Schlüssel in src/i18n/en.json: {missing[:10]}")
        self.assertEqual(bad_ph, [], f"Abweichende Platzhalter in en.json: {bad_ph[:10]}")

        with open(os.path.join(SRC_DIR, "ui", "dashboard_tile.py"), "r", encoding="utf-8") as fh:
            dashboard_txt = fh.read()
        self.assertIn('label=_t(pid_def["name"])', dashboard_txt)
        with open(os.path.join(SRC_DIR, "ui", "win_vehicle.py"), "r", encoding="utf-8") as fh:
            vehicle_txt = fh.read()
        self.assertIn("self._voltage_alert_active", vehicle_txt)
        self.assertNotIn('elif "Batteriespannung" in', vehicle_txt)

        # 2. Pango-Markup-Check auch für alle englischen Übersetzungen, die & enthalten könnten
        unescaped_re = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9A-Fa-f]+;)")
        for k, v in en_map.items():
            if "&amp;" in k:
                self.assertFalse(unescaped_re.search(v), f"Unescaped '&' in en.json für Markup-Key {k!r}: {v!r}")

        # 3. Runtime-Umschaltung & Auto-System-Locale testen (immer zurücksetzen auf 'de')
        old_lc = os.environ.get("LC_ALL")
        try:
            set_language("en")
            self.assertEqual(get_language(), "en")
            self.assertEqual(_t("Verbindung"), "Connection")
            self.assertEqual(_t("Seite {0} / {1}", 2, 5), "Page 2 / 5")
            self.assertEqual(_t("Spannung: {0} V", "13.9"), "Voltage: 13.9 V")
            self.assertEqual(_t("Min {0}  •  Ø {1}  •  Max {2}", "13.7", "13.9", "14.0"), "Min 13.7  •  Avg 13.9  •  Max 14.0")
            self.assertEqual(_t(PID_DEFINITIONS["0C"]["name"]), "Engine RPM")
            self.assertEqual(_t("Metrisch"), "Metric")
            self.assertEqual(localize_duration_text("15 Min. 00 Sek."), "15 min 00 s")
            demo_quality = assess_adapter_quality(AdapterProfile(transport_kind="demo"))
            self.assertEqual(demo_quality["label"], "Demo simulation")
            self.assertEqual(demo_quality["hint"], "Virtual adapter active")
            secs = build_dtc_report_sections(None)
            self.assertEqual(secs[0].title, "Fault Memory")

            os.environ["LC_ALL"] = "de_DE.UTF-8"
            self.assertEqual(set_language("system"), "de")
            os.environ["LC_ALL"] = "en_US.UTF-8"
            self.assertEqual(set_language("system"), "en")

            stats = get_translation_stats()
            self.assertEqual(stats["translated_keys"], stats["total_keys"])
        finally:
            if old_lc is None:
                os.environ.pop("LC_ALL", None)
            else:
                os.environ["LC_ALL"] = old_lc
            set_language("de")

    def test_ui_class_bases_are_imported_or_defined(self):
        for dirpath, dirnames, filenames in os.walk(SRC_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                with open(p, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=p)
                defined = set()
                for node in tree.body:
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        for alias in node.names:
                            defined.add((alias.asname or alias.name).split(".")[0])
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        defined.add(node.name)
                    elif isinstance(node, ast.Assign):
                        for t_node in node.targets:
                            if isinstance(t_node, ast.Name):
                                defined.add(t_node.id)
                    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                        defined.add(node.target.id)
                for node in tree.body:
                    if not isinstance(node, ast.ClassDef):
                        continue
                    for base in node.bases:
                        if isinstance(base, ast.Name) and not hasattr(builtins, base.id):
                            self.assertIn(
                                base.id,
                                defined,
                                f"Basisklasse {base.id!r} in {p} ist weder importiert noch definiert",
                            )

    def test_module_global_references_resolve(self):
        builtin_names = set(dir(builtins))
        for dirpath, dirnames, filenames in os.walk(SRC_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                with open(p, "r", encoding="utf-8") as f:
                    table = symtable.symtable(f.read(), p, "exec")
                defined = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported()}

                def check(child):
                    for sym in child.get_symbols():
                        name = sym.get_name()
                        if (
                            sym.is_global()
                            and not (sym.is_assigned() or sym.is_imported())
                            and name not in defined
                            and name not in builtin_names
                        ):
                            self.fail(f"Globaler Name {name!r} wird in {p} ({child.get_name()}) verwendet, aber im Modul nicht definiert")
                    for grandchild in child.get_children():
                        check(grandchild)

                for child in table.get_children():
                    check(child)

    def test_instance_methods_have_self_parameter(self):
        for dirpath, dirnames, filenames in os.walk(SRC_DIR):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if not fn.endswith(".py"):
                    continue
                p = os.path.join(dirpath, fn)
                with open(p, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=p)
                for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
                    for sub in cls.body:
                        if not isinstance(sub, ast.FunctionDef):
                            continue
                        if any(isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod") for d in sub.decorator_list):
                            continue
                        first = sub.args.args[0].arg if sub.args.args else None
                        self.assertEqual(
                            first,
                            "self",
                            f"Methode {cls.name}.{sub.name} in {p} hat {first!r} statt 'self' als ersten Parameter",
                        )

    def test_flatpak_manifest_assets_and_build_script(self):
        yml_path = os.path.join(ROOT_DIR, "io.github.ProfessionalOutsider.Diagonal.yml")
        with open(yml_path, "r", encoding="utf-8") as fh:
            yml_txt = fh.read()
        for req_file in (
            "io.github.ProfessionalOutsider.Diagonal.desktop",
            "io.github.ProfessionalOutsider.Diagonal.metainfo.xml",
            os.path.join("icons", "io.github.ProfessionalOutsider.Diagonal.png"),
            "build.sh",
        ):
            abs_p = os.path.join(ROOT_DIR, req_file)
            self.assertTrue(os.path.isfile(abs_p), f"Flatpak-Asset fehlt: {req_file}")

        with open(os.path.join(ROOT_DIR, "icons", "io.github.ProfessionalOutsider.Diagonal.png"), "rb") as fh:
            png_hdr = fh.read(8)
        self.assertEqual(png_hdr, b"\x89PNG\r\n\x1a\n")
        self.assertIn("io.github.ProfessionalOutsider.Diagonal.desktop", yml_txt)

        with open(os.path.join(ROOT_DIR, "build.sh"), "r", encoding="utf-8") as fh:
            build_txt = fh.read()
        self.assertNotIn("--repo=build-dir/repo build-dir", build_txt)
        self.assertIn("SCRIPT_DIR=", build_txt)

        with open(os.path.join(ROOT_DIR, "README.md"), "r", encoding="utf-8") as fh:
            readme_txt = fh.read()
        self.assertIn("Still in Work", readme_txt)
        self.assertIn("AI", readme_txt)


class SafetyReviewRegressionTests(unittest.TestCase):
    def test_vehicle_match_is_enforced_in_catalog_probe_and_action(self):
        from protocol.ecu_catalog import FILTER_ALL, FILTER_AUTO, build_merged_ecu_catalog, merge_ecu_probe_config
        from protocol.plugin_loader import run_ecu_probe
        from protocol.actuator_engine import execute_actuator_action, prepare_action_execution

        passat_vin = "WVWZZZ3CZ8P654321"
        golf_vin = "WVWZZZ1KZ8W123456"
        plugin = {
            "schema_version": 1,
            "id": "vag.golf5.ecm",
            "name": "Golf 5 ECM",
            "wmi": ["WVW"],
            "vehicle_match": {"model_codes": ["1K"]},
            "ecus": [{
                "name": "Motor",
                "tx_id": "7E0",
                "rx_id": "7E8",
                "read_dids": [{"did": "F1 90"}],
                "actions": [{"type": "actuator_test", "cmd": "2F F0 20 03 01", "stop_cmd": "2F F0 20 00"}],
            }],
        }
        auto_entries, _ = build_merged_ecu_catalog([plugin], vehicle_info={"vin": passat_vin}, filter_mode=FILTER_AUTO)
        self.assertFalse(any(plugin["id"] in [p.get("id") for p in e["plugins"]] for e in auto_entries))
        all_entries, _ = build_merged_ecu_catalog([plugin], vehicle_info={"vin": passat_vin}, filter_mode=FILTER_ALL)
        self.assertTrue(any(plugin["id"] in [p.get("id") for p in e["plugins"]] for e in all_entries))

        ent = {"plugins": [plugin], "ecus": plugin["ecus"], "plugin": plugin}
        self.assertEqual(merge_ecu_probe_config(ent, vin=passat_vin), (None, None))
        tr = _StubTransport()
        with self.assertRaises(PermissionError):
            run_ecu_probe(tr, plugin["ecus"][0], plugin_cfg=plugin, vehicle_vin=passat_vin)
        self.assertEqual(tr.sent, [])

        action = plugin["ecus"][0]["actions"][0]
        mismatch = prepare_action_execution(
            None, plugin["ecus"][0], action,
            expected_vin=passat_vin, vin_verified=True, read_only_mode=False,
            plugin_cfg=plugin,
        )
        self.assertFalse(mismatch["ok"])
        match = prepare_action_execution(
            None, plugin["ecus"][0], action,
            is_demo=True, expected_vin=golf_vin, vin_verified=True, read_only_mode=False,
            plugin_cfg=plugin,
        )
        self.assertTrue(match["ok"], match)

        tr = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(golf_vin),
            "2F F0 20 03 01": "6F F0 20 03 01",
            "2F F0 20 00": "6F F0 20 00",
        })
        executed = execute_actuator_action(
            tr, plugin["ecus"][0], action,
            expected_vin=golf_vin, vin_verified=True, read_only_mode=False,
            plugin_cfg=plugin,
        )
        self.assertTrue(executed["ok"], executed)

    def test_strict_safety_response_parsing(self):
        from protocol.actuator_engine import _extract_speed_kmh, _extract_voltage_v

        for raw, expected in (("12.6V", 12.6), ("12.6 V", 12.6)):
            self.assertEqual(_extract_voltage_v(_StubTransport({"AT RV": raw})), expected)
        for raw in ("ERROR 12", "ELM327 v1.5", "327", "12.6V OK", "NO DATA"):
            self.assertIsNone(_extract_voltage_v(_StubTransport({"AT RV": raw})), raw)

        valid_speeds = (
            ("41 0D 00", 0),
            ("7E8 03 41 0D 1E", 30),
            ("7E803410D1E", 30),
            ("7E8 41 0D 00", 0),
            ("18DAF110 03 41 0D 00", 0),
            ("03410D1E", 30),
            ("0:41 0D 1E", 30),
        )
        for raw, expected in valid_speeds:
            self.assertEqual(_extract_speed_kmh(_StubTransport({"01 0D": raw})), expected, raw)
        for raw in ("ERROR 41 0D 00", "62 F1 90 41 0D 00", "41 0D 00 99", "NO DATA", "41 0D 00\n41 0D 1E", "41 0D 00\n62 F1 90 41 0D 00"):
            self.assertIsNone(_extract_speed_kmh(_StubTransport({"01 0D": raw})), raw)

    def test_missing_stop_is_blocked_unless_explicitly_allowed(self):
        from protocol.actuator_engine import execute_actuator_action, prepare_action_execution

        vin = "VSSZZZ3RZ9X000001"
        action = {"type": "actuator_test", "cmd": "2F F0 10 03 01", "duration_s": 0.3}
        tr = _StubTransport()
        result = execute_actuator_action(
            tr, {}, action,
            expected_vin=vin, vin_verified=True, read_only_mode=False,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(tr.sent, [])
        allowed = prepare_action_execution(
            None, {}, dict(action, allow_without_stop=True),
            is_demo=True, expected_vin=vin, vin_verified=True, read_only_mode=False,
        )
        self.assertTrue(allowed["ok"], allowed)

    def test_state_change_safety_guard(self):
        from protocol.actuator_engine import check_state_change_safety

        vin = "VSSZZZ3RZ9X000001"
        ecu = {"tx_id": "7E0", "rx_id": "7E8", "protocol": "uds"}
        ok, _info = check_state_change_safety(None, vin, True, True)
        self.assertFalse(ok)
        ok, _info = check_state_change_safety(None, vin, False, False)
        self.assertFalse(ok)
        tr = _StubTransport({
            "AT RV": "12.6V",
            "01 0D": "41 0D 00",
            "22 F1 90": _hex_ascii_vin_response(vin),
        })
        ok, info = check_state_change_safety(
            tr, vin, True, False, ecu_cfg=ecu,
        )
        self.assertTrue(ok, info)
        self.assertEqual(info["speed_kmh"], 0)
        self.assertEqual(info["volt_v"], 12.6)

    def test_privacy_redacts_vin_with_letter_serial(self):
        vin = "VSSZZZ3RZ9XABCDEF"
        hex_vin = " ".join(f"{ord(c):02X}" for c in vin)
        samples = (
            f"=== Diagonal Diagnose-Log ===\nNote: {vin}\n",
            f"=== Diagonal Diagnose-Log ===\n[RX  ] 62 F1 90 {hex_vin}\n",
        )
        for raw in samples:
            red, stats = anonymize_log_text(raw)
            self.assertNotIn(vin, red)
            self.assertNotIn(hex_vin, red)
            self.assertGreaterEqual(stats["vins"] + stats["hex_vins"], 1)
        with self.assertRaises(PrivacyLeakError):
            verify_no_vin_leak(samples[0])

    def test_transport_response_limits_and_deadline(self):
        from transport.bluetooth_rfcomm import MAX_RESPONSE_BYTES, BluetoothRFCOMM, TransportDisconnectedError
        from transport.transports import WifiTCPTransport

        class FakeSocket:
            def __init__(self, chunks=None, slow=False):
                self.chunks = list(chunks or [])
                self.slow = slow
                self.closed = False

            def settimeout(self, _timeout):
                pass

            def recv(self, _size):
                if self.slow:
                    time.sleep(0.002)
                    return b"x"
                return self.chunks.pop(0) if self.chunks else b""

            def shutdown(self, _how):
                pass

            def close(self):
                self.closed = True

        for transport, method in (
            (BluetoothRFCOMM(), "_read_response"),
            (WifiTCPTransport(), "_raw_read_until_prompt"),
        ):
            sock = FakeSocket([b"A" * (MAX_RESPONSE_BYTES + 1)])
            transport.sock = sock
            transport.is_connected = True
            with self.assertRaises(TransportDisconnectedError):
                getattr(transport, method)(timeout=0.1)
            self.assertTrue(sock.closed)

        bt = BluetoothRFCOMM()
        bt.sock = FakeSocket(slow=True)
        bt.is_connected = True
        self.assertEqual(bt._read_response(timeout=0.005), "")
        self.assertTrue(bt.last_timed_out)

    def test_prompt_buffer_and_transport_framing(self):
        from transport.prompt_buffer import PromptBuffer
        from transport.bluetooth_rfcomm import BluetoothRFCOMM, TransportDisconnectedError
        from transport.transports import WifiTCPTransport

        buffer = PromptBuffer(1024)
        buffer.append(b"41 0D ")
        buffer.append(b"00>\r\n")
        self.assertEqual(buffer.pop(), "41 0D 00")
        self.assertIsNone(buffer.pop())
        buffer.append(b"one>two>")
        with self.assertRaises(ValueError):
            buffer.pop()
        with self.assertRaises(OverflowError):
            PromptBuffer(4).append(b"12345")

        class FakeSocket:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            def settimeout(self, _timeout):
                pass

            def recv(self, _size):
                return self.chunks.pop(0) if self.chunks else b""

            def shutdown(self, _how):
                pass

            def close(self):
                pass

        import socket

        for transport, method in (
            (BluetoothRFCOMM(), "_read_response"),
            (WifiTCPTransport(), "_raw_read_until_prompt"),
        ):
            left, right = socket.socketpair()
            try:
                transport.sock = left
                transport.is_connected = True
                right.sendall(b"41 0D 00>\r\n")
                self.assertEqual(getattr(transport, method)(timeout=0.1), "41 0D 00")
            finally:
                left.close()
                right.close()

        bt = BluetoothRFCOMM()
        bt.sock = FakeSocket([b"41 0D 00>41 0D 1E>"])
        bt.is_connected = True
        with self.assertRaises(TransportDisconnectedError):
            bt._read_response(timeout=0.1)

        for transport, read_method in (
            (BluetoothRFCOMM(), "_read_response"),
            (WifiTCPTransport(), "_raw_read_until_prompt"),
        ):
            left, right = socket.socketpair()
            try:
                transport.sock = left
                transport.is_connected = True
                right.sendall(b"first>")
                self.assertEqual(getattr(transport, read_method)(timeout=0.1), "first")
                right.sendall(b"second>")
                with self.assertRaises(TransportDisconnectedError):
                    transport.send_uds("AT RV")
            finally:
                left.close()
                right.close()

            left, right = socket.socketpair()
            try:
                transport.sock = left
                transport.is_connected = True
                self.assertEqual(getattr(transport, read_method)(timeout=0.001), "")
                self.assertTrue(transport.last_timed_out)
                right.sendall(b">")
                with self.assertRaises(TransportDisconnectedError):
                    transport.send_uds("AT RV")
            finally:
                left.close()
                right.close()

    def test_logging_transport_connect_forwards_kwargs(self):
        class Inner:
            def connect(self, target, *args, **kwargs):
                self.call = (target, args, kwargs)
                return True

            def close(self):
                pass

        inner = Inner()
        logger = DiagnosticLogger()
        transport = LoggingTransport(inner, logger)
        self.assertTrue(transport.connect("/dev/ttyUSB0", baudrate=38400))
        self.assertEqual(inner.call, ("/dev/ttyUSB0", (), {"baudrate": 38400}))
        messages = [entry["msg"] for entry in logger.get_entries()]
        self.assertTrue(any("Verbinde Transport" in message for message in messages))
        self.assertTrue(any("Transport geöffnet" in message for message in messages))

    def test_wifi_endpoint_parsing(self):
        from transport.transports import WifiTCPTransport

        parse = WifiTCPTransport.parse_endpoint
        self.assertEqual(parse("192.168.0.10"), ("192.168.0.10", 35000))
        self.assertEqual(parse("adapter.local:1234"), ("adapter.local", 1234))
        self.assertEqual(parse("[::1]:35000"), ("::1", 35000))
        self.assertEqual(parse("::1"), ("::1", 35000))
        with self.assertRaises(ValueError):
            parse("adapter.local:invalid")

    def test_auto_address_keys_are_distinct(self):
        from protocol.ecu_catalog import FILTER_ALL, build_merged_ecu_catalog

        def plugin(plugin_id, rx):
            return {
                "schema_version": 1,
                "id": plugin_id,
                "name": plugin_id,
                "wmi": ["*"],
                "ecus": [{"name": "ABS", "tx_id": "", "rx_id": rx}],
            }

        entries, _ = build_merged_ecu_catalog(
            [plugin("ABS A", "643"), plugin("ABS B", "644")],
            filter_mode=FILTER_ALL,
        )
        auto_entries = [entry for entry in entries if entry["addr"] == "AUTO"]
        self.assertEqual(len(auto_entries), 2)
        self.assertEqual({entry["key"] for entry in auto_entries}, {"ecu_abs_643", "ecu_abs_644"})

    def test_trust_label_is_honest(self):
        from protocol.plugin_loader import TRUST_LABELS

        self.assertEqual(TRUST_LABELS["self_declared"][0], "Selbst deklariert")
        self.assertEqual(TRUST_LABELS["verified"][0], "Selbst deklariert")
        self.assertNotEqual(TRUST_LABELS["self_declared"][0], "Geprüft")

    def test_session_permissions_and_unique_folders(self):
        with tempfile.TemporaryDirectory() as cfg_dir, tempfile.TemporaryDirectory() as export_dir:
            os.chmod(export_dir, 0o700)
            store = SessionStore(cfg_dir)
            first = store.new_session()
            second = store.new_session()
            for session in (first, second):
                session["vin"] = "VSSZZZ3RZ9X000001"
                session["started_at"] = "2026-12-18T10:15:00"
            _ok, first_dir, _err = store.ensure_session_folders(first, export_dir)
            _ok, second_dir, _err = store.ensure_session_folders(second, export_dir)
            self.assertNotEqual(first_dir, second_dir)
            self.assertEqual(stat.S_IMODE(os.stat(export_dir).st_mode), 0o700)

    def test_atomic_output_path(self):
        from utils.atomic import atomic_output_path

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.txt")
            with atomic_output_path(path) as tmp_path:
                with open(tmp_path, "w", encoding="utf-8") as fh:
                    fh.write("content")
            with open(path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "content")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

            target = os.path.join(tmp, "target.txt")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("keep")
            link = os.path.join(tmp, "link.txt")
            os.symlink(target, link)
            with self.assertRaises(OSError):
                with atomic_output_path(link):
                    pass
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "keep")

            race_path = os.path.join(tmp, "race.txt")
            with self.assertRaises(OSError):
                with atomic_output_path(race_path) as secure_path:
                    tmp_name = next(
                        name for name in os.listdir(tmp)
                        if name.startswith("race.txt.tmp.")
                    )
                    tmp_path = os.path.join(tmp, tmp_name)
                    os.unlink(tmp_path)
                    os.symlink(target, tmp_path)
                    with open(secure_path, "w", encoding="utf-8") as fh:
                        fh.write("overwritten")
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "keep")
            self.assertFalse(os.path.lexists(race_path))

    def test_ui_safety_guards_are_wired(self):
        def read(rel):
            with open(os.path.join(SRC_DIR, rel), "r", encoding="utf-8") as fh:
                return fh.read()

        ecu_text = read("ui/win_ecu.py")
        self.assertIn("plugin_cfg=plugin", ecu_text)
        self.assertIn("self._stop_live_silently()", ecu_text)
        live_text = read("ui/win_live.py")
        self.assertIn("if self._plugin_running:", live_text)
        self.assertIn("not self._plugin_running", live_text)
        self.assertIn("prepare_action_execution(", read("ui/win_log.py"))
        self.assertIn("check_state_change_safety(", read("ui/win_faults.py"))
        self.assertIn("ohne Auto-Reset", read("ui/session_dialogs.py"))


if __name__ == "__main__":
    unittest.main()
