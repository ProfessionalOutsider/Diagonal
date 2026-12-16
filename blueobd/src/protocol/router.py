from dataclasses import dataclass, field
import re

from utils.i18n import _t

BUS_LABELS = {
    "obd2": "OBD-II Standard",
    "hs_can": "HS-CAN (Pin 6/14, 500 kbps)",
    "ms_can": "MS-CAN (Pin 3/11, 125 kbps)",
    "sw_can": "Single-Wire CAN (Pin 1, 33.3 kbps)",
    "kline": "K-Line / ISO 9141 / KWP (Pin 7)",
}

ECU_FUNCTION_TABS = [
    ("info", "Info"),
    ("dtc", "Fehler"),
    ("live", "Messwerte"),
    ("actuator", "Stellglieder"),
    ("basic_setting", "Grundeinstellung"),
    ("coding", "Codierung"),
]

READ_ONLY_SIDS = {
    "01", "02", "03", "07", "09", "0A",
    "1A", "21", "22", "3E",
}

READ_ONLY_19_SUBS = {"01", "02", "03", "04", "06", "0A"}

READ_ONLY_A9_SUBS = {"80", "81", "82"}

INTERACTIVE_SIDS = {
    "2F": "InputOutputControl (Stellglieddiagnose)",
    "AE": "DeviceControl (Stellglieddiagnose)",
    "31": "RoutineControl (Grundeinstellung / Routine)",
}

WRITE_CONTROL_SIDS = {
    "2E": "WriteDataByIdentifier (Schreiben)",
    "3B": "WriteDataByIdentifier (Schreiben)",
    "2F": "InputOutputControl (Stellglieddiagnose)",
    "AE": "DeviceControl (Stellglieddiagnose)",
    "31": "RoutineControl (Grundeinstellung / Routine)",
    "11": "ECUReset (Steuergeräte-Reset)",
    "14": "ClearDiagnosticInformation (Fehler löschen)",
    "85": "ControlDTCSetting",
}

BLOCKED_SIDS = {
    "27": "SecurityAccess (Zugriffsberechtigung) ist sicherheitshalber dauerhaft gesperrt",
    "34": "RequestDownload (Flash-Vorgang) ist dauerhaft gesperrt",
    "35": "RequestUpload (Speicher-Dump) ist dauerhaft gesperrt",
    "36": "TransferData (Flash-Daten) ist dauerhaft gesperrt",
    "37": "RequestTransferExit (Flash-Abschluss) ist dauerhaft gesperrt",
    "38": "RequestFileTransfer ist dauerhaft gesperrt",
    "3D": "WriteMemoryByAddress (direktes Speicherschreiben) ist dauerhaft gesperrt",
}

BLOCKED_PREFIXES = ("AT", "ST")


@dataclass
class AdapterProfile:
    """Erkanntes Hardware-Profil des angeschlossenen Diagnose-Adapters."""

    name: str = "Unbekannt"
    ident: str = ""
    stn_ident: str = ""
    transport_kind: str = "bluetooth"
    voltage: float | None = None
    capabilities: dict[str, bool] = field(default_factory=lambda: {
        "obd2": True,
        "hs_can": True,
        "ms_can": False,
        "sw_can": False,
        "kline": True,
    })

    @property
    def voltage_v(self) -> float | None:
        return self.voltage

    @voltage_v.setter
    def voltage_v(self, value: float | None):
        self.voltage = value

    def summary_text(self) -> str:
        active = [k.upper() for k, v in self.capabilities.items() if v]
        chip = self.stn_ident or self.ident or self.name
        return f"{chip} • Busse: {', '.join(active)}"

    def summary(self) -> str:
        return self.summary_text()


def build_adapter_profile(
    transport,
    dev_name: str = "Adapter",
    is_demo: bool = False,
    logger=None,
) -> AdapterProfile:
    """Liest passiv Chipsatz-Kennung & Fähigkeiten für das strategische Bus-Routing."""
    if is_demo:
        return AdapterProfile(
            name="Simulierter All-Bus-Adapter",
            ident="ELM327 v2.3 (Demo)",
            stn_ident="STN2120 (Demo)",
            transport_kind="demo",
            voltage=13.9,
            capabilities={
                "obd2": True,
                "hs_can": True,
                "ms_can": True,
                "sw_can": True,
                "kline": True,
            },
        )

    ident = ""
    stn = ""
    volt = None
    with transport.lock:
        try:
            ident = (transport.send_uds("AT I") or "").strip()
        except Exception:
            pass
        try:
            raw_st = (transport.send_uds("ST I") or "").strip()
            if raw_st and "?" not in raw_st and any(
                t in raw_st.upper() for t in ("STN", "OBDLINK", "VLINKER", "VGATE")
            ):
                stn = raw_st
        except Exception:
            pass
        try:
            rv_raw = (transport.send_uds("AT RV") or "").strip()
            m = re.search(r"([0-9]+(?:\.[0-9]+)?)", rv_raw)
            if m:
                volt = float(m.group(1))
        except Exception:
            pass

    has_stn = bool(stn)
    prof = AdapterProfile(
        name=dev_name,
        ident=ident,
        stn_ident=stn,
        transport_kind="bluetooth",
        voltage=volt,
        capabilities={
            "obd2": True,
            "hs_can": True,
            "ms_can": has_stn,
            "sw_can": has_stn,
            "kline": True,
        },
    )
    if logger:
        logger.log("INFO", _t("Adapter-Profil: {0}", prof.summary_text()))
    return prof


def classify_command_hex(cmd_raw: object) -> tuple[str, str, str]:
    """
    Strikte Allowlist-Klassifizierung für Hex-Diagnosebefehle.
    Rückgabe: (level, sid, reason) mit level in ('read_only', 'interactive', 'write', 'blocked').
    """
    if not isinstance(cmd_raw, str):
        return "blocked", "", "Befehl muss ein Textstring sein"

    if any(ch in cmd_raw for ch in ("\r", "\n", "\0", "\t", ";")):
        return "blocked", "", "Steuer- oder Trennzeichen im Diagnosebefehl verboten"

    cmd_up = " ".join(cmd_raw.strip().upper().split())
    if not cmd_up:
        return "blocked", "", "Leerer Befehl"

    if not re.fullmatch(r"[0-9A-F ]+", cmd_up):
        first_tok = cmd_up.split()[0]
        if first_tok.startswith(BLOCKED_PREFIXES):
            return "blocked", first_tok[:2], "AT/ST-Adapterbefehle sind in Hex-Pfaden nicht erlaubt"
        return "blocked", "", "Nur Hex-Bytes mit Leerzeichen erlaubt (^[0-9A-F ]+$)"

    tokens = cmd_up.split(" ")
    if any(len(tok) != 2 for tok in tokens):
        return "blocked", tokens[0][:2], "Jedes Byte muss exakt zweistellig und durch Leerzeichen getrennt sein"

    sid = tokens[0]
    if sid == "19":
        if len(tokens) >= 2 and tokens[1] in READ_ONLY_19_SUBS:
            return "read_only", sid, "UDS ReadDTCInformation (lesend)"
        return "write", sid, "Unbekannte/nicht freigegebene UDS-19-Unterfunktion"

    if sid == "A9":
        if len(tokens) >= 2 and tokens[1] in READ_ONLY_A9_SUBS:
            return "read_only", sid, "GMLAN ReadDiagnosticInformation (lesend)"
        return "write", sid, "Unbekannte/nicht freigegebene GMLAN-A9-Unterfunktion"

    if sid in READ_ONLY_SIDS:
        return "read_only", sid, "Freigegebener Lese-Dienst"

    if sid == "31":
        if len(tokens) >= 3 and tokens[2] == "FF":
            return "blocked", sid, "Reservierter UDS-Routinebereich (31 xx FF xx) ist sicherheitshalber gesperrt"
        return "interactive", sid, INTERACTIVE_SIDS[sid]

    if sid in INTERACTIVE_SIDS:
        return "interactive", sid, INTERACTIVE_SIDS[sid]

    if sid in BLOCKED_SIDS:
        return "blocked", sid, BLOCKED_SIDS[sid]

    if sid in WRITE_CONTROL_SIDS:
        return "write", sid, WRITE_CONTROL_SIDS[sid]

    return "blocked", sid, f"Unbekannter oder nicht freigegebener Service 0x{sid}"


def _inspect_hex_entry(cmd_hex: str, label: str, write_cmds: list[str], interactive_cmds: list[str], blocked_cmds: list[str]):
    level, sid, reason = classify_command_hex(cmd_hex)
    if level == "interactive":
        interactive_cmds.append(f"{label} ({sid}: {reason})")
    elif level == "write":
        write_cmds.append(f"{label} ({sid}: {reason})")
    elif level == "blocked":
        blocked_cmds.append(f"{label}: {reason}")


def analyze_plugin_safety(plugin_data: object) -> dict:
    """
    Prüft den echten JSON-Inhalt eines Plugins unabhängig vom Titel (defensiv gegen defekte Typen).
    """
    if not isinstance(plugin_data, dict):
        return {
            "effective_level": "write",
            "color": "red",
            "badge": "Ungültige Plugin-Struktur",
            "declared": "invalid",
            "mismatch": True,
            "read_count": 0,
            "chart_count": 0,
            "action_count": 0,
            "interactive_cmds": [],
            "write_cmds": [],
            "blocked_cmds": ["Plugin ist kein JSON-Objekt"],
        }

    read_count = 0
    write_cmds: list[str] = []
    interactive_cmds: list[str] = []
    blocked_cmds: list[str] = []

    ecus_raw = plugin_data.get("ecus")
    if ecus_raw is not None and not isinstance(ecus_raw, list):
        blocked_cmds.append("Feld 'ecus' ist keine Liste")
    ecus = ecus_raw if isinstance(ecus_raw, list) else []

    charts_raw = plugin_data.get("charts")
    if charts_raw is not None and not isinstance(charts_raw, list):
        blocked_cmds.append("Feld 'charts' ist keine Liste")
    charts = charts_raw if isinstance(charts_raw, list) else []

    actions_raw = plugin_data.get("actions")
    if actions_raw is not None and not isinstance(actions_raw, list):
        blocked_cmds.append("Feld 'actions' ist keine Liste")
    actions = list(actions_raw) if isinstance(actions_raw, list) else []

    for ecu in ecus:
        if not isinstance(ecu, dict):
            blocked_cmds.append("Ungültiger ECU-Eintrag (kein Objekt)")
            continue
        ecu_proto = str(ecu.get("protocol", "uds")).strip().lower()
        default_svc = "1A" if ecu_proto == "gmlan" else "22"

        read_dids = ecu.get("read_dids")
        if isinstance(read_dids, list):
            for did_item in read_dids:
                if not isinstance(did_item, dict):
                    blocked_cmds.append("Ungültiger read_dids-Eintrag")
                    continue
                svc = str(did_item.get("service", default_svc))
                did_hex = str(did_item.get("did", ""))
                if any(ch in svc or ch in did_hex for ch in ("\r", "\n", "\0", "\t", ";")):
                    blocked_cmds.append(f"{did_item.get('name', 'DID')}: Steuerzeichen verboten")
                    continue
                svc_clean = svc.strip().upper()
                did_clean = " ".join(did_hex.strip().upper().split())
                full_cmd = f"{svc_clean} {did_clean}".strip()
                lvl, sid, reason = classify_command_hex(full_cmd)
                if lvl == "read_only":
                    read_count += 1
                elif lvl == "interactive":
                    interactive_cmds.append(f"{did_item.get('name', 'DID')} ({sid}: {reason})")
                elif lvl == "write":
                    write_cmds.append(f"{did_item.get('name', 'DID')} ({sid}: {reason})")
                else:
                    blocked_cmds.append(f"{did_item.get('name', 'DID')}: {reason}")
        elif read_dids is not None:
            blocked_cmds.append("Feld 'read_dids' ist keine Liste")

        dtc_cmd = ecu.get("uds_dtc_cmd")
        if dtc_cmd is not None and str(dtc_cmd).strip():
            lvl, sid, reason = classify_command_hex(str(dtc_cmd))
            if lvl == "read_only":
                read_count += 1
            elif lvl == "interactive":
                interactive_cmds.append(f"DTC-Abfrage ({sid}: {reason})")
            elif lvl == "write":
                write_cmds.append(f"DTC-Abfrage ({sid}: {reason})")
            else:
                blocked_cmds.append(f"uds_dtc_cmd: {reason}")

        for raw_field in ("extra_cmds", "write_cmds", "commands"):
            cmds = ecu.get(raw_field)
            if cmds is None:
                continue
            if not isinstance(cmds, list):
                blocked_cmds.append(f"Feld '{raw_field}' ist keine Liste")
                continue
            for entry in cmds:
                cmd_val = entry.get("cmd", "") if isinstance(entry, dict) else entry
                lbl = entry.get("name", raw_field) if isinstance(entry, dict) else raw_field
                _inspect_hex_entry(str(cmd_val), str(lbl), write_cmds, interactive_cmds, blocked_cmds)

        ecu_acts = ecu.get("actions")
        if isinstance(ecu_acts, list):
            actions.extend(ecu_acts)
        elif ecu_acts is not None:
            blocked_cmds.append("Feld 'ecu.actions' ist keine Liste")

    for act in actions:
        if not isinstance(act, dict):
            blocked_cmds.append("Ungültiger actions-Eintrag")
            continue
        atype = str(act.get("type", "")).strip().lower()
        name = str(act.get("name", atype or "Aktion"))
        cmd_val = act.get("cmd")
        routine_id = str(act.get("routine_id", "")).strip().upper()
        did_target = str(act.get("did", "")).strip().upper()

        if isinstance(cmd_val, str) and cmd_val.strip():
            _inspect_hex_entry(cmd_val, name, write_cmds, interactive_cmds, blocked_cmds)
        elif atype == "coding" or did_target:
            write_cmds.append(f"{name} (Codierung {did_target or 'DID'})".strip())
        elif atype in ("actuator_test", "basic_setting") or routine_id:
            r_clean = re.sub(r"[^0-9A-F]", "", routine_id)
            if r_clean.startswith("FF"):
                blocked_cmds.append(f"{name}: Reservierte Routine-ID ({routine_id}) gesperrt")
            else:
                interactive_cmds.append(f"{name} ({atype or 'routine'} {routine_id})".strip())
        else:
            blocked_cmds.append(f"{name}: Unbekannter Aktionstyp ohne Befehl")

    if isinstance(plugin_data.get("graph"), dict) and not charts:
        chart_count = 1
    else:
        chart_count = len(charts)

    declared = str(plugin_data.get("safety", "read_only")).strip().lower()
    if blocked_cmds or write_cmds or declared in ("coding", "write"):
        effective = "write"
        color = "red"
        badge = "Schreib- / Codierzugriff" if not blocked_cmds else "Blockierte / Schreib-Befehle"
    elif interactive_cmds or declared in ("actuator_test", "basic_setting", "interactive"):
        effective = "interactive"
        color = "yellow"
        badge = "Stellglied / Grundeinstellung"
    else:
        effective = "read_only"
        color = "green"
        badge = "Nur lesend (risikolos)"

    mismatch = (declared == "read_only") and (effective != "read_only")
    return {
        "effective_level": effective,
        "color": color,
        "badge": badge,
        "declared": declared,
        "mismatch": mismatch,
        "read_count": read_count,
        "chart_count": chart_count,
        "action_count": len(actions),
        "interactive_cmds": interactive_cmds,
        "write_cmds": write_cmds,
        "blocked_cmds": blocked_cmds,
    }


def check_plugin_compatibility(arg1, arg2) -> tuple[bool, str]:
    """
    Fail-Fast-Prüfung, bevor ein Modul auf den Fahrzeugbus geschickt wird.
    Akzeptiert (profile, plugin_data) sowie aus Abwärtsgründen auch (plugin_data, profile).
    """
    if isinstance(arg1, dict) and not isinstance(arg2, dict):
        plugin_data, profile = arg1, arg2
    else:
        profile, plugin_data = arg1, arg2

    if not profile:
        return False, "Kein Diagnose-Adapter verbunden."
    if not isinstance(plugin_data, dict):
        return False, "Ungültiges Plugin-Objekt."

    req_bus = str(plugin_data.get("required_bus", "hs_can")).strip().lower()
    if not profile.capabilities.get(req_bus, False):
        bus_txt = BUS_LABELS.get(req_bus, req_bus)
        return (
            False,
            f"Dieses Modul benötigt '{bus_txt}'. "
            f"Dein aktueller Adapter ({profile.ident or profile.name}) unterstützt diesen Bus nicht "
            f"(hierfür ist z. B. ein vLinker MC+ oder OBDLink MX+ nötig).",
        )
    return True, "OK"


class BusRouter:
    """Zentrales Routing für Header, Empfangsfilter, Protokollwahl und sauberes Zurücksetzen."""

    def __init__(self, transport, profile: AdapterProfile | None = None, logger=None):
        self.transport = transport
        self.profile = profile
        self.logger = logger

    def configure_ecu_bus(self, ecu_cfg: dict, plugin_cfg: dict | None = None) -> dict:
        tx_id = str(ecu_cfg.get("tx_id", "")).strip().upper()
        rx_id = str(ecu_cfg.get("rx_id", "")).strip().upper()
        proto_sp = str(ecu_cfg.get("at_sp", "")).strip().upper()

        changed = {"header": False, "filter": False, "proto": False, "fc": False}
        if proto_sp and re.fullmatch(r"[0-9A-C]", proto_sp):
            self.transport.send_uds(f"AT SP {proto_sp}")
            changed["proto"] = True

        if re.fullmatch(r"[0-9A-F]{3}|[0-9A-F]{8}", tx_id):
            self.transport.send_uds(f"AT SH {tx_id}")
            changed["header"] = True

        if re.fullmatch(r"[0-9A-F]{3}|[0-9A-F]{8}", rx_id):
            self.transport.send_uds(f"AT CRA {rx_id}")
            changed["filter"] = True

        if re.fullmatch(r"[0-9A-F]{3}", tx_id) and tx_id not in ("7DF", "7E0"):
            self.transport.send_uds(f"AT FC SH {tx_id}")
            self.transport.send_uds("AT FC SD 30 00 00")
            self.transport.send_uds("AT FC SM 1")
            changed["fc"] = True

        return changed

    def restore_default_bus(self, changed: dict, default_sp: str = "0"):
        sp_clean = str(default_sp or "0").strip().upper()
        if not re.fullmatch(r"[0-9A-C]", sp_clean):
            sp_clean = "0"
        try:
            if changed.get("fc"):
                self.transport.send_uds("AT FC SM 0")
            if changed.get("filter"):
                self.transport.send_uds("AT AR")
            if changed.get("header"):
                self.transport.send_uds("AT SH 7DF")
            if changed.get("proto"):
                self.transport.send_uds(f"AT SP {sp_clean}")
            self.transport.send_uds("AT H0")
        except Exception:
            pass


def assess_adapter_quality(profile: AdapterProfile | None) -> dict:
    """Bewertet Adapter-Chipsatz & Zuverlässigkeit für Hinweise im UI (Clone vs. STN/vLinker/OBDLink)."""
    if not profile:
        return {"tier": "none", "label": "Kein Adapter", "hint": "Bitte zuerst Adapter verbinden."}
    joined = " ".join([profile.name or "", profile.ident or "", profile.stn_ident or ""]).upper()
    if getattr(profile, "transport_kind", "") == "demo":
        return {"tier": "demo", "label": "Demo-Simulation", "hint": "Virtueller Adapter aktiv."}
    if any(k in joined for k in ("STN", "OBDLINK", "VLINKER")):
        return {
            "tier": "high",
            "label": "Hochwertiger Chipsatz (STN / vLinker / OBDLink)",
            "hint": "Unterstützt große Puffer und stabile Timings.",
        }
    if "V2.1" in joined or "V2.2" in joined:
        return {
            "tier": "clone",
            "label": "Einfacher ELM327-Klon erkannt",
            "hint": "Für lesende Diagnose geeignet. Schreibfunktionen/Stellglieder mit Vorsicht nutzen; bei Spannungsabweichung Offset in Einstellungen kalibrieren.",
        }
    return {
        "tier": "standard",
        "label": "Standard ELM327",
        "hint": "Für lesende Diagnose bereit. Spannungswert ggf. in Einstellungen kalibrieren.",
    }


def compute_link_quality(
    connected: bool,
    transport_kind: str = "bluetooth",
    rtt_ms: float | int | None = None,
    fail_streak: int = 0,
    is_demo: bool = False,
) -> dict:
    """
    Berechnet reale Verbindungsart und Signalqualitäts-Stufe (0..4 Balken)
    aus Transporttyp, gemessener Roundtrip-Antwortzeit (ms) und Timeout-Streak.
    """
    kind = "demo" if is_demo else str(transport_kind or "bluetooth").strip().lower()
    kind_meta = {
        "bluetooth": ("Bluetooth", "bluetooth-active-symbolic"),
        "usb": ("USB", "network-wired-symbolic"),
        "wifi": ("WLAN", "network-wireless-symbolic"),
        "demo": ("Demo", "applications-engineering-symbolic"),
    }
    label, icon = kind_meta.get(kind, ("Adapter", "network-wired-symbolic"))

    if not connected:
        return {
            "kind": kind,
            "label": label,
            "icon": "bluetooth-disabled-symbolic" if kind == "bluetooth" else "network-offline-symbolic",
            "bars": 0,
            "level": "idle",
            "quality_text": "Getrennt",
            "tooltip": f"{label}: Nicht verbunden (Klicken für Verbindungseinstellungen)",
        }

    streak = max(0, int(fail_streak or 0))
    rtt = None if rtt_ms is None else max(0, int(round(float(rtt_ms))))

    if streak >= 2:
        bars, level, q_txt = 1, "bad", "Instabil (Aussetzer)"
    elif streak == 1:
        bars, level, q_txt = 2, "warn", "Verzögert"
    elif kind in ("usb", "demo"):
        if rtt is not None and rtt > 500:
            bars, level, q_txt = 3, "good", "Kabel (langsam)"
        else:
            bars, level, q_txt = 4, "good", "Kabel stabil" if kind == "usb" else "Simulation aktiv"
    else:
        if rtt is None:
            bars, level, q_txt = 3, "good", "Verbunden"
        elif rtt <= 90:
            bars, level, q_txt = 4, "good", "Sehr gut"
        elif rtt <= 220:
            bars, level, q_txt = 3, "good", "Gut"
        elif rtt <= 450:
            bars, level, q_txt = 2, "warn", "Mittel"
        else:
            bars, level, q_txt = 1, "bad", "Schwach"

    rtt_part = f" • {rtt} ms" if rtt is not None else ""
    return {
        "kind": kind,
        "label": label,
        "icon": icon,
        "bars": bars,
        "level": level,
        "quality_text": q_txt,
        "tooltip": f"{label} • Signal: {q_txt}{rtt_part}",
    }
