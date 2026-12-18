import contextlib
import re
import threading
import time

from protocol.router import BusRouter, classify_command_hex
from utils.i18n import _t
from utils.vin import is_valid_vin_format, normalize_vin


_SPEED_RESPONSE_RE = re.compile(
    r"^(?:(?:7E[8-F])|(?:18DA[0-9A-F]{4}))?(?:03)?410D([0-9A-F]{2})$"
)


def _extract_voltage_v(transport, volt_offset_v: float = 0.0) -> float | None:
    raw = str(transport.send_uds("AT RV") or "").strip()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*V?", raw, flags=re.IGNORECASE)
    if not m:
        return None
    voltage = float(m.group(1))
    if not 0 < voltage <= 100:
        return None
    voltage += float(volt_offset_v)
    if not 0 < voltage <= 100:
        return None
    return round(voltage, 2)


def _extract_speed_kmh(transport) -> int | None:
    raw = str(transport.send_uds("01 0D") or "").upper()
    if any(err in raw for err in ("NO DATA", "ERROR", "UNABLE", "STOPPED", "SEARCHING", "BUFFER", "?", "7F01", "7F 01", "BUS INIT", "INIT")):
        return None
    speeds = []
    for ln in re.split(r"[\r\n|]+", raw):
        ln = re.sub(r"^\s*(?:0|00)\s*:\s*", "", ln.strip())
        if not ln or ln.upper() == "OK":
            continue
        compact = re.sub(r"[^0-9A-F]", "", ln)
        m = _SPEED_RESPONSE_RE.fullmatch(compact)
        if not m:
            return None
        speeds.append(int(m.group(1), 16))
    return speeds[0] if len(speeds) == 1 else None


def _read_live_vin_fail_closed(transport, ecu_cfg: dict) -> str:
    """Liest die FIN direkt vom Fahrzeugbus (ECU 22 F1 90 / 1A 90 oder OBD 09 02) für Fail-Closed-Abgleich."""
    from protocol.plugin_loader import _send_verified_read_cmd, decode_iso14229_or_gmlan_payload

    ecu_proto = str((ecu_cfg or {}).get("protocol", "uds")).strip().lower()
    router = BusRouter(transport)
    changed = {"header": False, "filter": False, "proto": False}
    try:
        if ecu_cfg and (ecu_cfg.get("tx_id") or ecu_cfg.get("rx_id")):
            changed = router.configure_ecu_bus(ecu_cfg)
            svc = "1A" if ecu_proto == "gmlan" else "22"
            did_hex = "90" if ecu_proto == "gmlan" else "F1 90"
            raw_ecu = _send_verified_read_cmd(transport, f"{svc} {did_hex}")
            ok_ecu, payload_ecu, _ = decode_iso14229_or_gmlan_payload(
                raw_ecu, int(svc, 16), bytes.fromhex(did_hex.replace(" ", ""))
            )
            if ok_ecu and payload_ecu:
                cand = normalize_vin("".join(chr(b) if 0x20 <= b <= 0x7E else "" for b in payload_ecu))
                if is_valid_vin_format(cand):
                    return cand
    except Exception:
        pass
    finally:
        router.restore_default_bus(changed)

    try:
        raw_09 = _send_verified_read_cmd(transport, "09 02")
        ok_09, payload_09, _ = decode_iso14229_or_gmlan_payload(raw_09, 0x09, b"\x02")
        if ok_09 and payload_09:
            txt = "".join(chr(b) if 0x20 <= b <= 0x7E else "" for b in payload_09)
            cand = normalize_vin(txt)
            if is_valid_vin_format(cand):
                return cand
    except Exception:
        pass
    return ""


def _read_coding_backup_value(transport, ecu_cfg: dict, target_did: str) -> str | None:
    from protocol.plugin_loader import _send_verified_read_cmd, decode_iso14229_or_gmlan_payload

    did_clean = re.sub(r"[^0-9A-F]", "", target_did)
    if len(did_clean) < 2 or len(did_clean) % 2 != 0:
        return None
    read_svc = "1A" if str((ecu_cfg or {}).get("protocol", "uds")).lower() == "gmlan" else "22"
    spaced_did = " ".join(did_clean[i : i + 2] for i in range(0, len(did_clean), 2))
    router = BusRouter(transport)
    changed = router.configure_ecu_bus(ecu_cfg)
    try:
        raw_bkp = _send_verified_read_cmd(transport, f"{read_svc} {spaced_did}")
        ok_bkp, payload_bkp, _ = decode_iso14229_or_gmlan_payload(
            raw_bkp, int(read_svc, 16), bytes.fromhex(did_clean)
        )
        return payload_bkp.hex(" ").upper() if ok_bkp else raw_bkp
    finally:
        router.restore_default_bus(changed)


def _check_live_safety_preconditions(
    transport,
    ecu_cfg: dict,
    volt_min: float,
    volt_offset_v: float,
    exp_vin_clean: str,
) -> tuple[bool, dict]:
    if transport is None:
        return False, {"ok": False, "reason": _t("Kein aktiver Fahrzeug-Transport verbunden (Fail-Closed).")}

    with (getattr(transport, "lock", None) or contextlib.nullcontext()):
        volt_v = _extract_voltage_v(transport, volt_offset_v)
        if volt_v is None:
            return False, {
                "ok": False,
                "reason": _t("Batteriespannung nicht lesbar — Ausführung blockiert (Fail-Closed)."),
            }
        if volt_v < volt_min:
            return False, {
                "ok": False,
                "reason": _t("Batteriespannung zu niedrig ({0:.1f} V < {1:.1f} V).", volt_v, volt_min),
            }

        speed_kmh = _extract_speed_kmh(transport)
        if speed_kmh is None:
            return False, {
                "ok": False,
                "reason": _t("Geschwindigkeit (01 0D) nicht lesbar — Stillstand unbestätigt (Fail-Closed)."),
            }
        if speed_kmh > 0:
            return False, {
                "ok": False,
                "reason": _t("Fahrzeug bewegt sich ({0} km/h). Ausführung nur im Stand!", speed_kmh),
            }

        live_vin = _read_live_vin_fail_closed(transport, ecu_cfg)
        if not live_vin:
            return False, {
                "ok": False,
                "reason": _t("Fahrzeug-FIN konnte vor dem Eingriff nicht live bestätigt werden (Fail-Closed)."),
            }
        if live_vin != exp_vin_clean:
            return False, {
                "ok": False,
                "reason": _t(
                    "Fahrzeug-Abgleich fehlgeschlagen: Live-FIN ({0}…) stimmt nicht mit Sitzung ({1}…) überein!",
                    live_vin[:8],
                    exp_vin_clean[:8],
                ),
            }

    return True, {"volt_v": volt_v, "speed_kmh": speed_kmh, "live_vin": live_vin}


def check_state_change_safety(
    transport,
    expected_vin: str | None,
    vin_verified: bool,
    read_only_mode: bool,
    volt_min: float = 11.8,
    volt_offset_v: float = 0.0,
    is_demo: bool = False,
    ecu_cfg: dict | None = None,
) -> tuple[bool, dict]:
    if read_only_mode:
        return False, {
            "ok": False,
            "reason": _t("Sicherheitsmodus 'Nur lesend' ist aktiv — Schreib-/Stellgliedfunktionen sind blockiert."),
        }
    exp_vin_clean = normalize_vin(expected_vin)
    if not vin_verified or not is_valid_vin_format(exp_vin_clean):
        return False, {
            "ok": False,
            "reason": _t("Fahrzeug-FIN ist nicht verifiziert (Fail-Closed). Manuell eingegebene oder fehlende FIN schaltet keine Stellglieder/Schreibfunktionen frei."),
        }
    if is_demo:
        return True, {"ok": True, "volt_v": 13.9, "speed_kmh": 0, "live_vin": exp_vin_clean}
    return _check_live_safety_preconditions(
        transport, ecu_cfg or {}, volt_min, volt_offset_v, exp_vin_clean
    )


def prepare_action_execution(
    transport,
    ecu_cfg: dict,
    action_cfg: dict,
    is_demo: bool = False,
    volt_min: float = 11.8,
    volt_offset_v: float = 0.0,
    expected_vin: str | None = None,
    vin_verified: bool = False,
    read_only_mode: bool = True,
    plugin_cfg: dict | None = None,
    part_numbers: list[str] | None = None,
) -> dict:
    """
    Fail-Closed-Vorprüfung für Stellgliedtests, Grundeinstellungen & Codierungen:
    - Modus 'Nur lesend' blockiert immer
    - Codierung (2E/3B) im Feature-Freeze deaktiviert
    - Live-Spannung >= Schwellwert, Live-Geschwindigkeit == 0 km/h (unlesbar = blockiert)
    - Live gelesene FIN muss mit verifizierter Sitzungs-FIN übereinstimmen
    """
    from protocol.plugin_loader import CODING_ENABLED_FOR_FREEZE

    if read_only_mode:
        return {
            "ok": False,
            "reason": _t("Sicherheitsmodus 'Nur lesend' ist aktiv — Schreib-/Stellgliedfunktionen sind blockiert."),
        }

    atype = str((action_cfg or {}).get("type", "actuator_test")).strip().lower()
    cmd = str((action_cfg or {}).get("cmd", "")).strip().upper()
    routine_id = str((action_cfg or {}).get("routine_id", "")).strip().upper()
    target_did = str((action_cfg or {}).get("did", "")).strip().upper()

    if not cmd and routine_id and re.fullmatch(r"[0-9A-F]{2}\s+[0-9A-F]{2}", routine_id):
        cmd = f"31 01 {routine_id}"

    if not cmd:
        return {"ok": False, "reason": _t("Kein gültiger Aktionsbefehl oder Routine-ID definiert.")}

    level, sid, reason = classify_command_hex(cmd)
    if level == "blocked":
        return {"ok": False, "reason": _t("Befehl blockiert: {0}", reason)}

    if (atype == "coding" or sid in ("2E", "3B")) and not CODING_ENABLED_FOR_FREEZE:
        return {
            "ok": False,
            "reason": _t("Codierung (2E/3B) ist in diesem Feature-Freeze deaktiviert, bis Backup, Rücklesen und 1-Klick-Wiederherstellung am Fahrzeug verifiziert sind."),
        }

    stop_cmd = str((action_cfg or {}).get("stop_cmd", "")).strip().upper()
    if stop_cmd:
        s_lvl, _s_sid, s_reason = classify_command_hex(stop_cmd)
        if s_lvl != "interactive":
            return {"ok": False, "reason": _t("Rücksetzbefehl nicht freigegeben: {0}", s_reason)}
    elif level == "interactive" and (action_cfg or {}).get("allow_without_stop") is not True:
        return {
            "ok": False,
            "reason": _t("Für Stellglied-/Routinenaktionen ist ein Rücksetzbefehl erforderlich. Nur bei ausdrücklich geprüften Ausnahmen kann 'allow_without_stop' gesetzt werden."),
        }

    if plugin_cfg is not None and not is_demo:
        from protocol.plugin_loader import match_plugin_to_vehicle

        match_status, match_reason = match_plugin_to_vehicle(
            plugin_cfg, normalize_vin(expected_vin), part_numbers=part_numbers
        )
        if match_status != "match":
            return {
                "ok": False,
                "reason": _t("Plugin-Fahrzeugabgleich nicht bestanden ({0}): {1}", match_status, match_reason),
            }

    safety_ok, live_info = check_state_change_safety(
        transport,
        expected_vin,
        vin_verified,
        read_only_mode,
        volt_min=volt_min,
        volt_offset_v=volt_offset_v,
        is_demo=is_demo,
        ecu_cfg=ecu_cfg,
    )
    if not safety_ok:
        return live_info

    exp_vin_clean = normalize_vin(expected_vin)
    if is_demo:
        return {
            "ok": True,
            "type": atype,
            "cmd": cmd,
            "level": level,
            "sid": sid,
            "voltage_v": live_info["volt_v"],
            "speed_kmh": live_info["speed_kmh"],
            "live_vin": live_info["live_vin"],
            "backup_value": _t("00 00 (Demo-Backup)") if (atype == "coding" and target_did) else None,
            "requires_confirmation": True,
            "reason": _t("Alle Fail-Closed-Vorbedingungen erfüllt — bereit nach ausdrücklicher Bestätigung."),
        }

    backup_value = None
    if (atype == "coding" or sid in ("2E", "3B")) and target_did:
        with (getattr(transport, "lock", None) or contextlib.nullcontext()):
            backup_value = _read_coding_backup_value(transport, ecu_cfg, target_did)

    return {
        "ok": True,
        "type": atype,
        "cmd": cmd,
        "level": level,
        "sid": sid,
        "voltage_v": live_info["volt_v"],
        "speed_kmh": live_info["speed_kmh"],
        "live_vin": live_info["live_vin"],
        "backup_value": backup_value,
        "requires_confirmation": True,
        "reason": _t("Alle Fail-Closed-Vorbedingungen erfüllt — bereit nach ausdrücklicher Bestätigung."),
    }


def _line_starts_with_positive_sid(ln_up: str, pos_sid: str) -> bool:
    """Prüft verankert am Frame-/Nutzdatenanfang, ob pos_sid die Antwort-SID ist."""
    m_iso = re.match(r"^(?:0|00)\s*:\s*([0-9A-F\s]+)$", ln_up)
    if m_iso:
        compact_iso = re.sub(r"\s+", "", m_iso.group(1))
        if compact_iso.startswith(pos_sid):
            return True
        if len(compact_iso) >= 4 and compact_iso[0] == "0" and compact_iso[1] in "1234567" and compact_iso[2:4] == pos_sid:
            return True
        return False

    tokens = [t for t in ln_up.split() if re.fullmatch(r"[0-9A-F]+", t)]
    if not tokens:
        return False

    if len(tokens) == 1:
        tok = tokens[0]
        if len(tok) >= 5 and len(tok) % 2 == 1:
            tok = tok[3:]  # 3-Hex CAN-Header vor kompakten Bytes (AT S0)
        elif len(tok) > 8 and len(tok) % 2 == 0 and tok.startswith(("18DA", "18DB")):
            tok = tok[8:]  # 8-Hex Extended CAN-Header
        if len(tok) % 2 != 0:
            return False
        byte_list = [tok[i : i + 2] for i in range(0, len(tok), 2)]
    else:
        if len(tokens[0]) in (3, 8) and not (len(tokens[0]) == 2):
            tokens = tokens[1:]
        byte_list = []
        for t in tokens:
            if len(t) % 2 == 0:
                byte_list.extend(t[i : i + 2] for i in range(0, len(t), 2))
            else:
                return False

    if not byte_list:
        return False
    if byte_list[0] == pos_sid:
        return True
    if len(byte_list) >= 2 and re.fullmatch(r"0[1-7]", byte_list[0]) and byte_list[1] == pos_sid:
        return True
    if len(byte_list) >= 3 and byte_list[0].startswith("1") and byte_list[2] == pos_sid:
        return True
    return False


def _interpret_action_response(raw: str, req_sid: int) -> tuple[bool, str]:
    from protocol.plugin_loader import UDS_NRC_MAP, _extract_anchored_nrc

    txt = str(raw or "").strip()
    if not txt:
        return False, _t("Keine Antwort vom Steuergerät")
    up = txt.upper()
    if any(err in up for err in ("NO DATA", "UNABLE", "ERROR", "STOPPED", "?")):
        return False, txt

    pos_sid = f"{(req_sid + 0x40) & 0xFF:02X}"
    lines = [ln.strip() for ln in re.split(r"[\r\n|]+", up) if ln.strip()]
    pending_nrc = False
    valid_lines: list[str] = []

    for ln in lines:
        if "SEARCHING" in ln:
            continue
        nrc = _extract_anchored_nrc(ln, req_sid)
        if nrc is not None:
            if nrc == 0x78:
                pending_nrc = True
                continue
            return False, _t("{0} (NRC 0x{1:02X})", _t(UDS_NRC_MAP.get(nrc, "Abgelehnt")), nrc)
        valid_lines.append(ln)

    if any(_line_starts_with_positive_sid(ln, pos_sid) for ln in valid_lines):
        return True, _t("Positiv quittiert ({0})", " | ".join(valid_lines) or txt)
    if pending_nrc:
        return False, _t("{0} (NRC 0x78)", _t(UDS_NRC_MAP.get(0x78, "Antwort ausstehend")))
    return False, _t("Unerwartete Antwort: {0}", txt)


def execute_actuator_action(
    transport,
    ecu_cfg: dict,
    action_cfg: dict,
    is_demo: bool = False,
    router: BusRouter | None = None,
    default_proto: str = "0",
    volt_min: float = 11.8,
    volt_offset_v: float = 0.0,
    expected_vin: str | None = None,
    vin_verified: bool = False,
    read_only_mode: bool = True,
    logger=None,
    cancel_event: threading.Event | None = None,
    plugin_cfg: dict | None = None,
    part_numbers: list[str] | None = None,
) -> dict:
    """
    Führt ausschließlich interaktive Stellgliedtests (0x2F / 0xAE / 0x31) mit
    direkter Vorab-Prüfung (Fail-Closed), 10 03-Quittungszwang, BusRouter-Isolation,
    abbrechbarer Haltezeit (ohne Lock-Blockade) und Pflicht-Rücksetzbefehl im finally-Block aus.
    """
    prep = prepare_action_execution(
        transport,
        ecu_cfg,
        action_cfg,
        is_demo=is_demo,
        volt_min=volt_min,
        volt_offset_v=volt_offset_v,
        expected_vin=expected_vin,
        vin_verified=vin_verified,
        read_only_mode=read_only_mode,
        plugin_cfg=plugin_cfg,
        part_numbers=part_numbers,
    )
    if not prep.get("ok"):
        return {
            "ok": False,
            "positive": False,
            "stop_ok": False,
            "cancelled": False,
            "raw": "",
            "stop_raw": "",
            "message": prep.get("reason", _t("Vorbedingungen nicht erfüllt.")),
        }

    if prep.get("level") != "interactive":
        return {
            "ok": False,
            "positive": False,
            "stop_ok": False,
            "cancelled": False,
            "raw": "",
            "stop_raw": "",
            "message": _t("Direktausführung ist nur für Stellglieder/Routinen (2F/AE/31) freigeschaltet."),
        }

    cmd = prep["cmd"]
    req_sid = int(prep["sid"], 16)
    stop_cmd = str((action_cfg or {}).get("stop_cmd", "")).strip().upper()
    if stop_cmd:
        s_lvl, _s_sid, s_reason = classify_command_hex(stop_cmd)
        if s_lvl != "interactive":
            return {
                "ok": False,
                "positive": False,
                "stop_ok": False,
                "cancelled": False,
                "raw": "",
                "stop_raw": "",
                "message": _t("Rücksetzbefehl nicht freigegeben: {0}", s_reason),
            }

    try:
        hold_s = float((action_cfg or {}).get("duration_s", 2.0))
    except (TypeError, ValueError):
        hold_s = 2.0
    hold_s = max(0.3, min(hold_s, 4.0))

    if is_demo:
        pos_hex = f"{(req_sid + 0x40) & 0xFF:02X}"
        sim_raw = f"{pos_hex} {cmd[3:]}".strip()
        sim_stop = f"{pos_hex} {stop_cmd[3:]}".strip() if stop_cmd else ""
        if logger:
            logger.log("INFO", _t("Demo-Stellgliedtest: {0} ({1} -> {2})", action_cfg.get("name", cmd), cmd, sim_raw))
        if stop_cmd:
            demo_message = _t(
                "Demo-Simulation erfolgreich ({0}) — nach {1:.1f} s sauber zurückgesetzt.",
                sim_raw,
                hold_s,
            )
        else:
            demo_message = _t("Demo-Simulation erfolgreich ({0}) — ohne Rücksetzbefehl (explizite Ausnahme).", sim_raw)
        return {
            "ok": True,
            "positive": True,
            "demo": True,
            "stop_ok": True,
            "cancelled": False,
            "raw": sim_raw,
            "stop_raw": sim_stop,
            "message": demo_message,
        }

    active_router = router or BusRouter(transport)
    changed = {"header": False, "filter": False, "proto": False}
    raw_resp = ""
    stop_resp = ""
    pos_ok = False
    stop_ok = not bool(stop_cmd)
    cancelled = False
    ext_session = bool((action_cfg or {}).get("extended_session", False))
    interp_msg = _t("Nicht ausgeführt")

    try:
        with (getattr(transport, "lock", None) or contextlib.nullcontext()):
            changed = active_router.configure_ecu_bus(ecu_cfg)
            if ext_session:
                sess_raw = str(transport.send_uds("10 03") or "")
                sess_ok, sess_msg = _interpret_action_response(sess_raw, 0x10)
                if not sess_ok:
                    interp_msg = _t("Erweiterte Diagnose-Sitzung (10 03) fehlgeschlagen: {0} — Abbruch (Fail-Closed).", sess_msg)
                    if logger:
                        logger.log("WARN", interp_msg)
                    return {
                        "ok": False,
                        "positive": False,
                        "stop_ok": False,
                        "cancelled": False,
                        "raw": sess_raw,
                        "stop_raw": "",
                        "message": interp_msg,
                    }
            raw_resp = str(transport.send_uds(cmd) or "")
            pos_ok, interp_msg = _interpret_action_response(raw_resp, req_sid)

        if pos_ok and stop_cmd:
            if cancel_event is not None:
                cancelled = bool(cancel_event.wait(hold_s))
            else:
                time.sleep(hold_s)
    finally:
        if stop_cmd:
            try:
                with (getattr(transport, "lock", None) or contextlib.nullcontext()):
                    stop_resp = str(transport.send_uds(stop_cmd) or "")
                    stop_ok, _ = _interpret_action_response(stop_resp, req_sid)
            except Exception as exc:
                stop_resp = str(exc)
                stop_ok = False
        if ext_session:
            try:
                with (getattr(transport, "lock", None) or contextlib.nullcontext()):
                    transport.send_uds("10 01")
            except Exception:
                pass
        with (getattr(transport, "lock", None) or contextlib.nullcontext()):
            active_router.restore_default_bus(changed, default_sp=default_proto)

    overall_ok = bool(pos_ok and stop_ok)
    if logger:
        logger.log(
            "INFO" if overall_ok else "WARN",
            _t("Stellgliedtest '{0}' ({1}): {2}", action_cfg.get("name", cmd), cmd, interp_msg)
            + (_t(" | Reset ({0}): {1}", stop_cmd, "OK" if stop_ok else stop_resp) if stop_cmd else ""),
        )

    suffix = ""
    if pos_ok and stop_cmd and stop_ok:
        suffix = _t(" — Vorzeitig abgebrochen und sicher zurückgesetzt.") if cancelled else _t(" — Stellglied wieder an ECU zurückgegeben.")
    elif pos_ok and stop_cmd and not stop_ok:
        suffix = _t(" — WARNUNG: Rücksetzbefehl nicht bestätigt!")

    return {
        "ok": overall_ok,
        "positive": pos_ok,
        "demo": False,
        "stop_ok": stop_ok,
        "cancelled": cancelled,
        "raw": raw_resp,
        "stop_raw": stop_resp,
        "message": interp_msg + suffix,
    }
