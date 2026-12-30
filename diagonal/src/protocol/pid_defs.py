import re

from utils.i18n import _t

PID_DEFINITIONS: dict[str, dict] = {
    "RV": {
        "name": "Batteriespannung (OBD-Pin 16)",
        "unit": "V",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 0,
        "fn": None,
    },
    "04": {
        "name": "Berechnete Motorlast",
        "unit": "%",
        "cat": "Motor",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "05": {
        "name": "Kühlmitteltemperatur",
        "unit": "°C",
        "cat": "Motor",
        "bytes": 1,
        "fn": lambda d: float(d[0] - 40),
    },
    "06": {
        "name": "Kurzzeit-Kraftstofftrimm B1",
        "unit": "%",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: (d[0] - 128.0) * 100.0 / 128.0,
    },
    "07": {
        "name": "Langzeit-Kraftstofftrimm B1",
        "unit": "%",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: (d[0] - 128.0) * 100.0 / 128.0,
    },
    "0A": {
        "name": "Kraftstoffdruck",
        "unit": "kPa",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: float(d[0] * 3),
    },
    "0B": {
        "name": "Saugrohrdruck (MAP)",
        "unit": "kPa",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: float(d[0]),
    },
    "0C": {
        "name": "Motordrehzahl",
        "unit": "RPM",
        "cat": "Motor",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 4.0,
    },
    "0D": {
        "name": "Fahrzeuggeschwindigkeit",
        "unit": "km/h",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 1,
        "fn": lambda d: float(d[0]),
    },
    "0E": {
        "name": "Zündwinkelvorverstellung",
        "unit": "°",
        "cat": "Motor",
        "bytes": 1,
        "fn": lambda d: d[0] / 2.0 - 64.0,
    },
    "0F": {
        "name": "Ansauglufttemperatur",
        "unit": "°C",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: float(d[0] - 40),
    },
    "10": {
        "name": "Luftmassenmesser (MAF)",
        "unit": "g/s",
        "cat": "Luft & Kraftstoff",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 100.0,
    },
    "11": {
        "name": "Drosselklappenstellung",
        "unit": "%",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "14": {
        "name": "Lambdasonde B1 S1 Spannung",
        "unit": "V",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: d[0] / 200.0,
    },
    "15": {
        "name": "Lambdasonde B1 S2 Spannung",
        "unit": "V",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: d[0] / 200.0,
    },
    "1F": {
        "name": "Laufzeit seit Motorstart",
        "unit": "s",
        "cat": "Motor",
        "bytes": 2,
        "fn": lambda d: float((d[0] * 256) + d[1]),
    },
    "21": {
        "name": "Strecke mit aktiver MIL",
        "unit": "km",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 2,
        "fn": lambda d: float((d[0] * 256) + d[1]),
    },
    "22": {
        "name": "Raildruck (relativ)",
        "unit": "kPa",
        "cat": "Luft & Kraftstoff",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) * 0.079,
    },
    "23": {
        "name": "Raildruck (absolut)",
        "unit": "kPa",
        "cat": "Luft & Kraftstoff",
        "bytes": 2,
        "fn": lambda d: float(((d[0] * 256) + d[1]) * 10),
    },
    "2C": {
        "name": "AGR-Ansteuerung",
        "unit": "%",
        "cat": "Abgas & Kat",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "2F": {
        "name": "Tankfüllstand",
        "unit": "%",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "31": {
        "name": "Strecke seit Fehler-Löschung",
        "unit": "km",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 2,
        "fn": lambda d: float((d[0] * 256) + d[1]),
    },
    "33": {
        "name": "Umgebungsdruck (Baro)",
        "unit": "kPa",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 1,
        "fn": lambda d: float(d[0]),
    },
    "3C": {
        "name": "Katalysatortemp. B1 S1",
        "unit": "°C",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 10.0 - 40.0,
    },
    "3D": {
        "name": "Katalysatortemp. B2 S1",
        "unit": "°C",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 10.0 - 40.0,
    },
    "3E": {
        "name": "Katalysatortemp. B1 S2",
        "unit": "°C",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 10.0 - 40.0,
    },
    "42": {
        "name": "Steuergerätespannung",
        "unit": "V",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 1000.0,
    },
    "43": {
        "name": "Absolute Motorlast",
        "unit": "%",
        "cat": "Motor",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) * 100.0 / 255.0,
    },
    "44": {
        "name": "Soll-Lambdawert (λ)",
        "unit": "λ",
        "cat": "Abgas & Kat",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) * 2.0 / 65536.0,
    },
    "45": {
        "name": "Rel. Drosselklappenstellung",
        "unit": "%",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "46": {
        "name": "Umgebungslufttemperatur",
        "unit": "°C",
        "cat": "Fahrzeug & Elektrik",
        "bytes": 1,
        "fn": lambda d: float(d[0] - 40),
    },
    "49": {
        "name": "Gaspedalstellung D",
        "unit": "%",
        "cat": "Luft & Kraftstoff",
        "bytes": 1,
        "fn": lambda d: d[0] * 100.0 / 255.0,
    },
    "5C": {
        "name": "Motoröltemperatur",
        "unit": "°C",
        "cat": "Motor",
        "bytes": 1,
        "fn": lambda d: float(d[0] - 40),
    },
    "5E": {
        "name": "Kraftstoffverbrauch",
        "unit": "l/h",
        "cat": "Luft & Kraftstoff",
        "bytes": 2,
        "fn": lambda d: ((d[0] * 256) + d[1]) / 20.0,
    },
}

OBD_STANDARDS: dict[int, str] = {
    0x01: "OBD-II (CARB)",
    0x02: "OBD (EPA)",
    0x03: "OBD & OBD-II",
    0x04: "OBD-I",
    0x05: "Kein OBD-Standard",
    0x06: "EOBD (Europa)",
    0x07: "EOBD & OBD-II",
    0x08: "EOBD & OBD",
    0x09: "EOBD, OBD & OBD-II",
    0x0A: "JOBD (Japan)",
    0x0B: "JOBD & OBD-II",
    0x0C: "JOBD & EOBD",
    0x0D: "JOBD, EOBD & OBD-II",
    0x11: "EMD",
    0x12: "EMD+",
    0x13: "HD OBD-C",
    0x14: "HD OBD",
    0x1C: "OBD-II / EOBD / HD OBD",
}


def decode_pid_response(pid_code: str, raw: str) -> float | None:
    """Dekodiert eine einzelne Mode-01-Antwort (oder 'AT RV') unabhängig von AT S0/S1."""
    if not raw:
        return None

    code_u = pid_code.upper().strip()
    if code_u == "RV":
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", raw)
        return float(m.group(1)) if m else None

    pdef = PID_DEFINITIONS.get(code_u)
    if not pdef or not pdef.get("fn"):
        return None

    up = raw.upper()
    if any(err in up for err in ("NO DATA", "ERROR", "UNABLE", "STOPPED", "?", "7F01", "7F 01")):
        return None

    need = pdef["bytes"]
    for ln in re.split(r"[\r\n|]+", up):
        compact = re.sub(r"[^0-9A-F]", "", ln)
        if not compact:
            continue
        m = re.search(rf"(?:^|7E[89A-F][0-9A-F]{{2}})41{code_u}([0-9A-F]{{{need * 2},}})", compact)
        payload_hex = None
        if m:
            payload_hex = m.group(1)[: need * 2]
        elif f"41{code_u}" in compact:
            rest = compact.split(f"41{code_u}", 1)[1]
            if len(rest) >= need * 2:
                payload_hex = rest[: need * 2]

        if payload_hex:
            data = [int(payload_hex[i : i + 2], 16) for i in range(0, need * 2, 2)]
            try:
                return float(pdef["fn"](data))
            except Exception:
                return None
    return None


def query_supported_pids(transport, is_demo: bool = False) -> set[str]:
    """Ermittelt unterstützte Mode-01-PIDs anhand der Bitmasken 00, 20, 40, 60."""
    if is_demo:
        return {
            "RV", "04", "05", "06", "07", "0B", "0C", "0D",
            "0F", "10", "11", "1F", "21", "42", "43", "46", "5C",
        }

    supported: set[str] = {"RV"}
    for base in (0x00, 0x20, 0x40, 0x60):
        raw = transport.send_uds(f"01 {base:02X}")
        if not raw:
            break
        up = raw.upper()
        if any(err in up for err in ("NO DATA", "ERROR", "7F01", "7F 01")):
            break

        mask = None
        prefix = f"41{base:02X}"
        for ln in re.split(r"[\r\n|]+", up):
            compact = re.sub(r"[^0-9A-F]", "", ln)
            m = re.search(rf"(?:^|7E[89A-F][0-9A-F]{{2}}){prefix}([0-9A-F]{{8}})", compact)
            if not m and prefix in compact:
                rest = compact.split(prefix, 1)[1]
                if len(rest) >= 8:
                    mask = int(rest[:8], 16)
                    break
            elif m:
                mask = int(m.group(1), 16)
                break

        if mask is None:
            break

        for bit in range(32):
            if mask & (1 << (31 - bit)):
                supported.add(f"{base + bit + 1:02X}")

        if not (mask & 1):
            break
    return supported


def read_readiness_status(transport, is_demo: bool = False) -> dict | None:
    """Liest Mode 01 PID 01 (MIL, Fehleranzahl, Antriebsart, Readiness-Monitore)."""
    if is_demo:
        return {
            "mil_on": True,
            "dtc_count": 2,
            "fuel_type": _t("Otto (Fremdzünder)"),
            "monitors_ready": _t("Fehlzündung: Bereit • Kraftstoffsystem: Bereit • Komponenten: Bereit • Kat: Nicht bereit"),
        }

    raw = transport.send_uds("01 01")
    if not raw:
        return None
    up = raw.upper()
    if any(err in up for err in ("NO DATA", "ERROR", "7F01", "7F 01")):
        return None

    hex_bytes = None
    for ln in re.split(r"[\r\n|]+", up):
        compact = re.sub(r"[^0-9A-F]", "", ln)
        m = re.search(r"(?:^|7E[89A-F][0-9A-F]{2})4101([0-9A-F]{8})", compact)
        if m:
            hex_bytes = m.group(1)
            break
        if "4101" in compact:
            rest = compact.split("4101", 1)[1]
            if len(rest) >= 8:
                hex_bytes = rest[:8]
                break

    if not hex_bytes:
        return None

    a, b, c, d = [int(hex_bytes[i : i + 2], 16) for i in range(0, 8, 2)]
    mil_on = bool(a & 0x80)
    dtc_count = a & 0x7F
    is_diesel = bool(b & 0x08)
    fuel_type = _t("Diesel (Selbstzünder)") if is_diesel else _t("Otto (Fremdzünder)")

    monitors: list[str] = []
    for avail_mask, inc_mask, label in (
        (0x01, 0x10, "Fehlzündung"),
        (0x02, 0x20, "Kraftstoffsystem"),
        (0x04, 0x40, "Komponenten"),
    ):
        if b & avail_mask:
            monitors.append(f"{_t(label)}: {_t('Nicht bereit') if (b & inc_mask) else _t('Bereit')}")

    non_cont = (
        (
            (0x01, "NMHC-Kat"),
            (0x02, "NOx-Kat"),
            (0x08, "Ladedruck"),
            (0x20, "Abgassensor"),
            (0x40, "Partikelfilter (DPF)"),
            (0x80, "AGR/VVT"),
        )
        if is_diesel
        else (
            (0x01, "Kat"),
            (0x02, "Kat-Heizung"),
            (0x04, "Tankentlüftung"),
            (0x08, "Sekundärluft"),
            (0x20, "Lambdasonde"),
            (0x40, "Sondenheizung"),
            (0x80, "AGR/VVT"),
        )
    )
    for bit_mask, label in non_cont:
        if c & bit_mask:
            monitors.append(f"{_t(label)}: {_t('Nicht bereit') if (d & bit_mask) else _t('Bereit')}")

    return {
        "mil_on": mil_on,
        "dtc_count": dtc_count,
        "fuel_type": fuel_type,
        "monitors_ready": " • ".join(monitors) if monitors else _t("Keine Monitore gemeldet"),
    }


def _extract_mode09_data(raw: str, pid_hex: str) -> tuple[int, bytes]:
    """
    Parst ELM327-Antworten auf Mode 09 (09 02, 09 04, 09 0A).
    Unterstützt CAN ISO-TP Multi-Frame (AT S0/S1 mit 014 / 0:..F:),
    Single-Frame sowie KWP2000/ISO-9141-Mehrzeiler.
    """
    if not raw:
        return 0, b""

    pid_upper = pid_hex.upper().zfill(2)
    target_prefix = f"49{pid_upper}"
    lines = [ln.strip() for ln in re.split(r"[\r\n|]+", raw) if ln.strip()]

    total_len: int | None = None
    frame_bytes: list[int] = []
    capturing = False

    for ln in lines:
        up = ln.upper().strip()
        if any(err in up for err in ("NO DATA", "ERROR", "SEARCHING", "STOPPED", "UNABLE", "?")):
            continue

        compact = re.sub(r"[^0-9A-F]", "", up)
        if compact.startswith("7F09") or (len(compact) >= 8 and compact[3:7] == "7F09"):
            continue

        # Optionale ISO-TP-Gesamtlänge (z. B. '014', '083', '017')
        if re.fullmatch(r"[0-9A-F]{3}", up):
            if capturing:
                break
            total_len = int(up, 16)
            continue

        # Multi-Frame-Zeile: '0:490201...' .. 'F:...' (inkl. Wrap-Around auf '0:...')
        m = re.match(r"^([0-9A-F]{1,2})\s*:\s*([0-9A-F\s]+)$", up)
        if m:
            idx_hex = m.group(1)
            payload_hex = re.sub(r"\s+", "", m.group(2))
            if not capturing:
                if idx_hex == "0" and target_prefix in payload_hex:
                    payload_hex = payload_hex[payload_hex.find(target_prefix):]
                    capturing = True
                else:
                    continue
            elif idx_hex == "0" and payload_hex.startswith(target_prefix):
                break

            even_len = len(payload_hex) - (len(payload_hex) % 2)
            for i in range(0, even_len, 2):
                frame_bytes.append(int(payload_hex[i : i + 2], 16))

    if frame_bytes:
        if total_len is not None and total_len > 0:
            frame_bytes = frame_bytes[:total_len]
        raw_b = bytes(frame_bytes)
        if len(raw_b) >= 3 and raw_b[0] == 0x49 and raw_b[1] == int(pid_hex, 16):
            return raw_b[2], raw_b[3:]
        return 0, b""

    # Fallback: Single-Frame CAN oder KWP2000 / ISO-9141
    kwp_records: list[bytes] = []
    for ln in lines:
        compact = re.sub(r"[^0-9A-F]", "", ln.upper())
        if not compact or compact.startswith("7F09"):
            continue
        pos = compact.find(target_prefix)
        if pos != -1:
            sub = compact[pos + 4:]
            even_len = len(sub) - (len(sub) % 2)
            rec = bytes(int(sub[i : i + 2], 16) for i in range(0, even_len, 2))
            if len(rec) >= 2:
                kwp_records.append(rec)

    if len(kwp_records) > 1:
        return 1, b"".join(rec[1:] for rec in kwp_records)
    if len(kwp_records) == 1:
        return kwp_records[0][0], kwp_records[0][1:]
    return 0, b""


def decode_vin(raw: str) -> str:
    """Extrahiert die 17-stellige FIN/VIN aus einer '09 02'-Antwort."""
    _count, data = _extract_mode09_data(raw, "02")
    if not data:
        return ""
    text = "".join(chr(b) for b in data if 0x20 <= b <= 0x7E)
    vin = re.sub(r"[^A-Z0-9]", "", text.upper())
    m = re.search(r"[A-Z0-9]{17}", vin)
    return m.group(0) if m else ""


def decode_calids(raw: str) -> list[str]:
    """Extrahiert eine oder mehrere 16-Byte-Kalibrierungs-IDs aus '09 04'."""
    _count, data = _extract_mode09_data(raw, "04")
    if not data:
        return []
    calids: list[str] = []
    step = 16 if len(data) >= 16 else len(data)
    for i in range(0, len(data), step):
        chunk = data[i : i + step]
        text = "".join(chr(b) for b in chunk if 0x20 <= b <= 0x7E).strip()
        if text:
            calids.append(text)
    return calids


def decode_ecu_name(raw: str) -> str:
    """Extrahiert den Steuergeräte-Namen aus '09 0A'."""
    _count, data = _extract_mode09_data(raw, "0A")
    if not data:
        return ""
    text = "".join(chr(b) if 0x20 <= b <= 0x7E else " " for b in data)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s*-\s*", " - ", text)


def decode_obd_standard(raw: str) -> str:
    """Dekodiert '01 1C' unabhängig von AT S0/AT S1."""
    if not raw or any(err in raw.upper() for err in ("NO DATA", "ERROR", "7F01", "7F 01")):
        return "Unbekannt"
    for ln in re.split(r"[\r\n|]+", raw):
        compact = re.sub(r"[^0-9A-F]", "", ln.upper())
        m = re.search(r"411C([0-9A-F]{2})", compact)
        if m:
            code = int(m.group(1), 16)
            return OBD_STANDARDS.get(code, f"Standard 0x{code:02X}")
    return "Unbekannt"
