from __future__ import annotations

import re

from utils.i18n import _t, get_language, localize_duration_text

class ReportSection:
    """Strukturierter Abschnitt (Tabelle, Hinweisbox oder kompaktes Diagramm) für Berichte."""

    def __init__(
        self,
        title: str,
        rows: list[tuple[str, str]] | None = None,
        note: str = "",
        is_hint: bool = False,
        chart_series: dict | None = None,
    ):
        self.title = title
        self.rows = rows or []
        self.note = note
        self.is_hint = bool(is_hint)
        self.chart_series = chart_series


_READINESS_REPLACEMENTS = (
    ("Nicht bereit", "Not ready"),
    ("Bereit", "Ready"),
    ("Keine Monitore gemeldet", "No monitors reported"),
    ("Otto (Fremdzünder)", "Petrol (spark ignition)"),
    ("Diesel (Selbstzünder)", "Diesel (compression ignition)"),
    ("Kraftstoffsystem", "Fuel system"),
    ("Partikelfilter (DPF)", "Diesel particulate filter (DPF)"),
    ("Tankentlüftung", "EVAP purge"),
    ("Sekundärluft", "Secondary air"),
    ("Sondenheizung", "O2 sensor heater"),
    ("Lambdasonde", "O2 sensor"),
    ("Fehlzündung", "Misfire"),
    ("Komponenten", "Components"),
    ("Katalysator", "Catalyst"),
    ("NMHC-Kat", "NMHC catalyst"),
    ("NOx-Kat", "NOx catalyst"),
    ("Ladedruck", "Boost pressure"),
    ("Abgassensor", "Exhaust gas sensor"),
    ("Kat-Heizung", "Catalyst heater"),
    ("AGR/VVT", "EGR/VVT"),
    ("Kat", "Catalyst"),
)


def _replace_term(text: str, german: str, english: str) -> str:
    return re.sub(rf"(?<!\w){re.escape(german)}(?!\w)", english, text)


def localize_vehicle_value(key: str, value: object) -> str:
    if value is None:
        return _t("Unbekannt")
    text = _t(str(value))
    if key in ("fuel", "readiness") and get_language() == "en":
        for german, english in _READINESS_REPLACEMENTS:
            text = _replace_term(text, german, english)
    return text


def localize_report_text(text: object) -> str:
    from protocol.dtc_parser import COMMON_DTC_DESCRIPTIONS, DTCParser

    result = str(text)
    replacements = list(COMMON_DTC_DESCRIPTIONS.values()) + list(DTCParser.ECU_NAMES.values()) + [
        "Aktiv (Mode 03)", "Sporadisch (Mode 07)", "Permanent (Mode 0A)",
        "Gespeichert", "Aktiv", "Sporadisch", "Permanent",
        "Diagonal Fehlerbericht", "Diagonal Werkstatt-Ticket", "Diagonal Gesamtbericht",
        "Diagonal Auftragszusammenfassung", "Diagonal Messfahrt-Auswertung",
        "Fehlerspeicher", "Keine Fehler", "Dauer", "Fahrzeugdaten",
    ]
    for german in sorted(set(replacements), key=len, reverse=True):
        result = _replace_term(result, german, _t(german))
    return result


def build_vehicle_profile_rows(vehicle_info: dict | None, include_missing: bool = True) -> list[tuple[str, str]]:
    vinfo = dict(vehicle_info or {})
    labels = [
        ("vin", _t("Fahrgestellnummer (VIN)")),
        ("calib", _t("Kalibrierungs-ID (CALID)")),
        ("ecu", _t("Steuergerät / Bus")),
        ("std", _t("OBD-Standard")),
        ("volt", _t("Bordnetzspannung")),
        ("mil", _t("Motorkontrollleuchte")),
        ("fuel", _t("Antriebsart")),
        ("readiness", _t("Abgas-Monitore")),
        ("pids", _t("Unterstützte PIDs")),
    ]
    rows = []
    for k, lbl in labels:
        if not include_missing and k not in vinfo:
            continue
        value = vinfo.get(k)
        rows.append((_t(lbl), _t("Unbekannt") if value in (None, "Unbekannt") else localize_vehicle_value(k, value)))
    return rows


def build_dtc_report_sections(grouped: dict | None, freeze_frame: dict | None = None) -> list[ReportSection]:
    if not grouped:
        return [ReportSection(_t("Fehlerspeicher"), note=_t("Keine gespeicherten Fehlercodes (Mode 03 / 07 / 0A) gefunden."))]
    sections: list[ReportSection] = []
    for ecu_name, items in grouped.items():
        rows = [(item["code"], f"{_t(str(item['desc']))} ({_t(str(item['status']))})") for item in items]
        sections.append(ReportSection(_t(ecu_name), rows=rows or [(_t("Status"), _t("Keine Fehler"))]))
    if freeze_frame:
        sections.append(ReportSection(
            _t("Umgebungsbedingungen (Freeze Frame Mode 02)"),
            rows=[(_t(str(k)), str(v)) for k, v in freeze_frame.items()],
        ))
    return sections


def build_job_summary_sections(
    job: dict,
    live_dtc_grouped: dict | None = None,
    include_live_dtcs: bool = False,
) -> list[ReportSection]:
    summary_rows: list[tuple[str, str]] = []
    if job.get("duration_text") and job["duration_text"] != "—":
        summary_rows.append((_t("Diagnosedauer"), localize_duration_text(str(job["duration_text"]))))
    vmin, vmax = job.get("volt_min_v"), job.get("volt_max_v")
    if isinstance(vmin, (int, float)) and isinstance(vmax, (int, float)):
        summary_rows.append((_t("Bordnetz (Min/Max)"), f"{vmin:.1f}–{vmax:.1f} V"))
    if job.get("work_note"):
        summary_rows.append((_t("Durchgeführte Arbeiten"), str(job["work_note"])))

    sections = [ReportSection(_t("Diagnose- & Auftragszusammenfassung"), rows=summary_rows or [(_t("Status"), _t("Dokumentiert"))])]
    hints = job.get("customer_hints") or job.get("hints_note")
    if hints:
        sections.append(ReportSection(_t("Hinweise für den Kunden"), note=str(hints), is_hint=True))
    veh = job.get("vehicle_info") or {}
    if veh:
        sections.append(ReportSection(
            _t("Fahrzeugdaten"),
            rows=build_vehicle_profile_rows(veh, include_missing=False),
        ))
    if include_live_dtcs and live_dtc_grouped:
        for ecu_name, items in live_dtc_grouped.items():
            sections.append(ReportSection(
                _t("Fehlerspeicher: {0}", _t(ecu_name)),
                rows=[(it["code"], f"{_t(str(it['desc']))} ({_t(str(it['status']))})") for it in items],
            ))
    elif job.get("dtc_report"):
        sections.append(ReportSection(_t("Fehlercode-Protokoll"), note=localize_report_text(job["dtc_report"])))
    if job.get("plugin_report"):
        sections.append(ReportSection(_t("Erweiterte Modul-Diagnose"), note=localize_report_text(job["plugin_report"])))
    return sections


def format_ecu_probe_report(res: dict, fallback_key: str = "ecu") -> str:
    ecu_name = _t(str(res.get("ecu_name", fallback_key)))
    lines = [f"=== {ecu_name} (TX {res.get('tx_id')} / RX {res.get('rx_id')}) ==="]
    for d in res.get("dids", []):
        lines.append(f"  {d['did']} ({_t(str(d['name']))}): {_t(str(d['value']))}")
    for dtc in res.get("dtcs", []):
        lines.append(f"  DTC {dtc['code']}: {_t(str(dtc['status']))}")
    return localize_report_text("\n".join(lines))
