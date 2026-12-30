import re

from utils.i18n import _t


COMMON_DTC_DESCRIPTIONS: dict[str, str] = {
    "P0010": "Nockenwellenverstellung Einlass Bank 1 – Fehlfunktion",
    "P0011": "Nockenwellenverstellung Einlass Bank 1 – zu früh",
    "P0014": "Nockenwellenverstellung Auslass Bank 1 – zu früh",
    "P0016": "Kurbelwelle zu Nockenwelle Bank 1 Sensor A – Korrelation",
    "P0087": "Kraftstoffrail-/Systemdruck zu niedrig",
    "P0088": "Kraftstoffrail-/Systemdruck zu hoch",
    "P0100": "Luftmassenmesser (MAF) – Fehlfunktion Stromkreis",
    "P0101": "Luftmassenmesser (MAF) – Bereichs-/Leistungsproblem",
    "P0105": "Saugrohrdrucksensor (MAP) – Fehlfunktion",
    "P0106": "Saugrohrdrucksensor (MAP) – unplausibles Signal",
    "P0110": "Ansaugluft-Temperatursensor – Fehlfunktion",
    "P0113": "Ansaugluft-Temperatursensor – Eingang zu hoch",
    "P0115": "Kühlmittel-Temperatursensor – Fehlfunktion",
    "P0118": "Kühlmittel-Temperatursensor – Signal zu hoch",
    "P0120": "Drosselklappensensor A – Fehlfunktion",
    "P0128": "Kühlmittelthermostat – Temperatur unter Sollbereich",
    "P0130": "Lambdasonde Bank 1 Sensor 1 – Fehlfunktion",
    "P0133": "Lambdasonde Bank 1 Sensor 1 – Reaktion zu langsam",
    "P0135": "Lambdasonden-Heizung Bank 1 Sensor 1 – Fehlfunktion",
    "P0141": "Lambdasonden-Heizung Bank 1 Sensor 2 – Fehlfunktion",
    "P0170": "Kraftstoffkorrektur Bank 1 – Fehlfunktion",
    "P0171": "Gemisch zu mager (Bank 1)",
    "P0172": "Gemisch zu fett (Bank 1)",
    "P0201": "Einspritzventil Zylinder 1 – Fehlfunktion",
    "P0202": "Einspritzventil Zylinder 2 – Fehlfunktion",
    "P0203": "Einspritzventil Zylinder 3 – Fehlfunktion",
    "P0204": "Einspritzventil Zylinder 4 – Fehlfunktion",
    "P0234": "Turbolader – Ladedruck überschritten",
    "P0299": "Turbolader – Ladedruck zu gering (Unterdruck/Leck)",
    "P0300": "Zufällige/mehrfache Fehlzündungen erkannt",
    "P0301": "Zylinder 1 – Fehlzündung erkannt",
    "P0302": "Zylinder 2 – Fehlzündung erkannt",
    "P0303": "Zylinder 3 – Fehlzündung erkannt",
    "P0304": "Zylinder 4 – Fehlzündung erkannt",
    "P0325": "Klopfsensor 1 – Fehlfunktion Stromkreis",
    "P0335": "Kurbelwellensensor A – Fehlfunktion",
    "P0340": "Nockenwellensensor A – Fehlfunktion",
    "P0380": "Glühkerzen-Stromkreis A – Fehlfunktion",
    "P0400": "Abgasrückführung (AGR) – Durchflussstörung",
    "P0401": "AGR-Durchfluss zu gering",
    "P0402": "AGR-Durchfluss zu hoch",
    "P0403": "AGR-Steuerventil – Fehlfunktion Stromkreis",
    "P0420": "Katalysator-Wirkungsgrad unter Schwellenwert (Bank 1)",
    "P0441": "Tankentlüftung (EVAP) – falscher Spüldurchsatz",
    "P0443": "Tankentlüftungsventil – Fehlfunktion Stromkreis",
    "P0500": "Fahrzeuggeschwindigkeitssensor – Fehlfunktion",
    "P0505": "Leerlaufsystem – Fehlfunktion",
    "P0560": "Systemspannung – Fehlfunktion",
    "P0562": "Systemspannung zu niedrig",
    "P0601": "Steuergerät interner Speicher Prüfsummenfehler",
    "P0685": "ECM/PCM Hauptrelais – Steuerkreis offen",
    "P0700": "Getriebesteuergerät (TCM) – Fehler angefordert",
    "P2002": "Dieselpartikelfilter (DPF) – Wirkungsgrad zu gering",
    "P2101": "Drosselklappen-Stellmotor – Bereichs-/Leistungsproblem",
    "P2135": "Drosselklappen-/Pedalsensor A/B – Spannungskorrelation",
    "P2279": "Falschluft im Ansaugsystem erkannt",
    "P2452": "DPF-Differenzdrucksensor – Fehlfunktion",
    "P2463": "Dieselpartikelfilter – Rußbeladung zu hoch",
    "C0035": "Raddrehzahlsensor vorne links – Fehlfunktion",
    "C0040": "Raddrehzahlsensor vorne rechts – Fehlfunktion",
    "C0045": "Raddrehzahlsensor hinten links – Fehlfunktion",
    "C0050": "Raddrehzahlsensor hinten rechts – Fehlfunktion",
    "B0001": "Fahrerairbag Stufe 1 – Auslösekreis",
    "U0001": "Hochgeschwindigkeits-CAN-Kommunikationsbus",
    "U0100": "Keine Kommunikation mit Motorsteuergerät (ECM)",
    "U0101": "Keine Kommunikation mit Getriebesteuergerät (TCM)",
    "U0121": "Keine Kommunikation mit ABS/ESP-Steuergerät",
    "U0140": "Keine Kommunikation mit Karosseriesteuergerät (BCM)",
    "U0155": "Keine Kommunikation mit Kombiinstrument (IPC)",
}

_ERR_TOKENS = ("NO DATA", "UNABLE", "ERROR", "SEARCHING", "STOPPED", "BUFFER FULL", "?")


def _is_error_line(line: str) -> bool:
    up = line.strip().upper()
    return not up or any(tok in up for tok in _ERR_TOKENS)


def _split_hex_bytes(hex_str: str) -> list[str]:
    even_len = len(hex_str) - (len(hex_str) % 2)
    return [hex_str[i : i + 2] for i in range(0, even_len, 2)]


def _extract_can_frame(raw_line: str) -> tuple[str, list[str]] | None:
    """Erkennt CAN-Frames mit AT S1 (mit Leerzeichen) und AT S0 (ohne Leerzeichen)."""
    parts = raw_line.strip().upper().split()
    if len(parts) >= 3 and len(parts[0]) in (3, 8) and re.fullmatch(r"[0-9A-F]+", parts[0]):
        if all(len(p) == 2 and re.fullmatch(r"[0-9A-F]{2}", p) for p in parts[1:]):
            return parts[0], parts[1:]

    compact = re.sub(r"[^0-9A-F]", "", raw_line.upper())
    if not compact:
        return None

    # 11-bit CAN ID (3 Hex-Zeichen) + N Datenbytes (2*N Hex-Zeichen) -> Gesamtlänge ungerade
    if len(compact) % 2 == 1 and 7 <= len(compact) <= 19:
        return compact[:3], _split_hex_bytes(compact[3:])

    # 29-bit CAN OBD-Antwort (z. B. 18DAF110 + Datenbytes <= 8)
    if len(compact) % 2 == 0 and 12 <= len(compact) <= 24 and compact.startswith("18DA"):
        return compact[:8], _split_hex_bytes(compact[8:])

    return None


class DTCParser:
    ECU_NAMES = {
        "7E8": "Motorsteuergerät (ECM)",
        "7E9": "Getriebesteuergerät (TCM)",
        "7EA": "ABS/ESP-Steuergerät",
        "7EB": "Airbag-Steuergerät",
        "7EC": "Klimasteuergerät",
        "7ED": "Karosseriesteuergerät (BCM)",
        "7EE": "Kombiinstrument (IPC)",
        "7EF": "Zusatzsteuergerät",
    }

    @staticmethod
    def _reassemble_can_frames(lines: list[str]) -> dict[str, list[str]]:
        buffers: dict[str, list[str]] = {}
        expected_len: dict[str, int] = {}

        for raw_line in lines:
            if _is_error_line(raw_line):
                continue
            frame = _extract_can_frame(raw_line)
            if not frame:
                continue
            ecu_id, data_bytes = frame
            if len(data_bytes) < 2:
                continue

            pci = int(data_bytes[0], 16)
            ftype = (pci >> 4) & 0xF

            if ftype == 0:
                length = pci & 0xF
                if 1 <= length <= 7 and len(data_bytes) >= 1 + length:
                    buffers[ecu_id] = data_bytes[1 : 1 + length]
                    expected_len[ecu_id] = length
            elif ftype == 1 and len(data_bytes) >= 3:
                total = ((pci & 0xF) << 8) | int(data_bytes[1], 16)
                if total >= 2:
                    buffers[ecu_id] = data_bytes[2:]
                    expected_len[ecu_id] = total
            elif ftype == 2 and ecu_id in buffers:
                buffers[ecu_id].extend(data_bytes[1:])

        for ecu_id, total in expected_len.items():
            if ecu_id in buffers:
                buffers[ecu_id] = buffers[ecu_id][:total]
        return buffers

    @staticmethod
    def decode_dtc(hex_pair: str) -> str | None:
        if not hex_pair or len(hex_pair) != 4:
            return None
        try:
            b0 = int(hex_pair[0:2], 16)
            prefix = ("P", "C", "B", "U")[(b0 >> 6) & 0x3]
            d1 = (b0 >> 4) & 0x3
            d2 = b0 & 0xF
            return f"{prefix}{d1}{d2:X}{hex_pair[2:4].upper()}"
        except ValueError:
            return None

    @staticmethod
    def _decode_pairs(dtc_bytes: list[str], status_label: str) -> list[dict]:
        entries: list[dict] = []
        for i in range(0, len(dtc_bytes) - 1, 2):
            pair = dtc_bytes[i] + dtc_bytes[i + 1]
            if pair == "0000":
                continue
            code = DTCParser.decode_dtc(pair)
            if code:
                entries.append({
                    "code": code,
                    "desc": _t(COMMON_DTC_DESCRIPTIONS.get(code, "Hersteller-/Standard-Fehlercode")),
                    "status": status_label,
                })
        return entries

    @staticmethod
    def parse_mode_response(raw_response: str, expected_sid: str, status_label: str) -> dict[str, list[dict]]:
        results: dict[str, list[dict]] = {}
        if not raw_response:
            return results

        sid_up = expected_sid.strip().upper()
        req_sid_int = (int(sid_up, 16) - 0x40) & 0xFF
        nrc_prefix = f"7F{req_sid_int:02X}"

        valid_lines = [ln for ln in re.split(r"[\r\n]+", raw_response) if not _is_error_line(ln)]
        if not valid_lines:
            return results

        # 1) CAN-Pfad (ISO 15765-4 mit AT H1, AT S0 oder AT S1)
        can_buffers = DTCParser._reassemble_can_frames(valid_lines)
        if can_buffers:
            for ecu_id, payload in can_buffers.items():
                if not payload or payload[0] != sid_up:
                    continue
                entries = DTCParser._decode_pairs(payload[2:], status_label)
                if entries:
                    ecu_name = _t(DTCParser.ECU_NAMES[ecu_id]) if ecu_id in DTCParser.ECU_NAMES else _t("Steuergerät ({0})", ecu_id)
                    results.setdefault(ecu_name, []).extend(entries)
            return results

        # 2) KWP2000 / ISO 9141-2 / Fallback ohne Header (mit und ohne Leerzeichen)
        for raw_line in valid_lines:
            compact = re.sub(r"[^0-9A-F]", "", raw_line.upper())
            if not compact or nrc_prefix in compact or len(compact) % 2 != 0:
                continue
            byte_list = _split_hex_bytes(compact)
            if not byte_list:
                continue

            if len(byte_list) >= 4 and byte_list[3] == sid_up:
                ecu_name = _t("Steuergerät ({0})", f"0x{byte_list[2]}")
                dtc_bytes = byte_list[4:]
            elif byte_list[0] == sid_up:
                ecu_name = _t("Motorsteuergerät")
                dtc_bytes = byte_list[1:]
            else:
                continue

            entries = DTCParser._decode_pairs(dtc_bytes, status_label)
            if entries:
                results.setdefault(ecu_name, []).extend(entries)

        return results


def read_all_dtcs(transport, is_demo: bool = False) -> dict[str, list[dict]]:
    if is_demo:
        return {
            _t("Motorsteuergerät (ECM)"): [
                {"code": "P0301", "desc": _t(COMMON_DTC_DESCRIPTIONS["P0301"]), "status": _t("Aktiv (Mode 03)")},
                {"code": "P0171", "desc": _t(COMMON_DTC_DESCRIPTIONS["P0171"]), "status": _t("Sporadisch (Mode 07)")},
            ],
            _t("Getriebesteuergerät (TCM)"): [
                {"code": "P0700", "desc": _t(COMMON_DTC_DESCRIPTIONS["P0700"]), "status": _t("Aktiv (Mode 03)")},
            ],
            _t("ABS/ESP-Steuergerät"): [
                {"code": "C0035", "desc": _t(COMMON_DTC_DESCRIPTIONS["C0035"]), "status": _t("Aktiv (Mode 03)")},
            ],
        }

    merged: dict[str, list[dict]] = {}
    modes = [
        ("03", "43", _t("Aktiv (Mode 03)")),
        ("07", "47", _t("Sporadisch (Mode 07)")),
        ("0A", "4A", _t("Permanent (Mode 0A)")),
    ]

    with transport.lock:
        transport.send_uds("AT H1")
        try:
            for cmd, sid, label in modes:
                raw = transport.send_uds(cmd)
                parsed = DTCParser.parse_mode_response(raw, sid, label)
                for ecu, items in parsed.items():
                    target = merged.setdefault(ecu, [])
                    seen = {(x["code"], x["status"]) for x in target}
                    for item in items:
                        if (item["code"], item["status"]) not in seen:
                            target.append(item)
                            seen.add((item["code"], item["status"]))
        finally:
            transport.send_uds("AT H0")
    return merged


def read_freeze_frame(transport, is_demo: bool = False) -> dict[str, str]:
    if is_demo:
        return {
            _t("Auslösender Fehlercode"): "P0301",
            _t("Motordrehzahl"): "2140 RPM",
            _t("Kühlmitteltemperatur"): "88 °C",
            _t("Fahrzeuggeschwindigkeit"): "64 km/h",
            _t("Berechnete Motorlast"): "48 %",
            _t("Saugrohrdruck (MAP)"): "72 kPa",
            _t("Kurzzeit-Gemisch B1"): "+4.7 %",
            _t("Langzeit-Gemisch B1"): "+11.2 %",
        }

    def _get_ff(pid_hex: str) -> str | None:
        raw = transport.send_uds(f"02 {pid_hex} 00")
        if not raw:
            return None
        marker = f"42{pid_hex.upper()}00"
        for ln in re.split(r"[\r\n]+", raw):
            if _is_error_line(ln):
                continue
            clean = re.sub(r"[^0-9A-F]", "", ln.upper())
            if "7F02" in clean:
                continue
            idx = clean.find(marker)
            if idx != -1:
                return clean[idx + len(marker) :]
        return None

    ff: dict[str, str] = {}
    dtc_hex = _get_ff("02")
    if dtc_hex and len(dtc_hex) >= 4 and dtc_hex[:4] != "0000":
        code = DTCParser.decode_dtc(dtc_hex[:4])
        if code:
            ff[_t("Auslösender Fehlercode")] = code

    if (h := _get_ff("0C")) and len(h) >= 4:
        ff[_t("Motordrehzahl")] = f"{int(((int(h[:2], 16) * 256) + int(h[2:4], 16)) / 4.0)} RPM"
    if (h := _get_ff("05")) and len(h) >= 2:
        ff[_t("Kühlmitteltemperatur")] = f"{int(h[:2], 16) - 40} °C"
    if (h := _get_ff("0D")) and len(h) >= 2:
        ff[_t("Fahrzeuggeschwindigkeit")] = f"{int(h[:2], 16)} km/h"
    if (h := _get_ff("04")) and len(h) >= 2:
        ff[_t("Berechnete Motorlast")] = f"{int(int(h[:2], 16) * 100.0 / 255.0)} %"
    if (h := _get_ff("0B")) and len(h) >= 2:
        ff[_t("Saugrohrdruck (MAP)")] = f"{int(h[:2], 16)} kPa"
    if (h := _get_ff("06")) and len(h) >= 2:
        ff[_t("Kurzzeit-Gemisch B1")] = f"{(int(h[:2], 16) - 128) * 100.0 / 128.0:+.1f} %"
    if (h := _get_ff("07")) and len(h) >= 2:
        ff[_t("Langzeit-Gemisch B1")] = f"{(int(h[:2], 16) - 128) * 100.0 / 128.0:+.1f} %"
    return ff


def clear_obd_dtcs(transport, is_demo: bool = False) -> bool:
    if is_demo:
        return True
    raw = transport.send_uds("04")
    if not raw:
        return False

    positive = False
    for ln in re.split(r"[\r\n]+", raw):
        if _is_error_line(ln):
            continue
        up = ln.strip().upper()
        if up == "OK":
            continue
        compact = re.sub(r"[^0-9A-F]", "", up)
        if not compact:
            continue
        if "7F04" in compact:
            return False

        frame = _extract_can_frame(ln)
        if frame:
            _ecu_id, data_bytes = frame
            if len(data_bytes) >= 2 and (data_bytes[0][0] == "0") and data_bytes[1] == "44":
                positive = True
            continue

        if compact == "44" or (len(compact) >= 8 and len(compact) % 2 == 0 and compact[6:8] == "44"):
            positive = True

    return positive
