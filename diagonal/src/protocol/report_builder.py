from __future__ import annotations

from utils.i18n import _t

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


def build_vehicle_profile_rows(vehicle_info: dict | None) -> list[tuple[str, str]]:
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
    return [(_t(lbl), _t("Unbekannt") if vinfo.get(k) in (None, "Unbekannt") else str(vinfo.get(k))) for k, lbl in labels]


def build_dtc_report_sections(grouped: dict | None, freeze_frame: dict | None = None) -> list[ReportSection]:
    if not grouped:
        return [ReportSection(_t("Fehlerspeicher"), note=_t("Keine gespeicherten Fehlercodes (Mode 03 / 07 / 0A) gefunden."))]
    sections: list[ReportSection] = []
    for ecu_name, items in grouped.items():
        rows = [(item["code"], f"{item['desc']} ({item['status']})") for item in items]
        sections.append(ReportSection(ecu_name, rows=rows or [(_t("Status"), _t("Keine Fehler"))]))
    if freeze_frame:
        sections.append(ReportSection(
            _t("Umgebungsbedingungen (Freeze Frame Mode 02)"),
            rows=[(k, str(v)) for k, v in freeze_frame.items()],
        ))
    return sections


def build_job_summary_sections(
    job: dict,
    live_dtc_grouped: dict | None = None,
    include_live_dtcs: bool = False,
) -> list[ReportSection]:
    summary_rows: list[tuple[str, str]] = []
    if job.get("duration_text") and job["duration_text"] != "—":
        summary_rows.append((_t("Diagnosedauer"), str(job["duration_text"])))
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
            rows=[(k.upper(), str(v)) for k, v in veh.items() if v and str(v) != "Unbekannt"],
        ))
    if include_live_dtcs and live_dtc_grouped:
        for ecu_name, items in live_dtc_grouped.items():
            sections.append(ReportSection(
                _t("Fehlerspeicher: {0}", ecu_name),
                rows=[(it["code"], f"{it['desc']} ({it['status']})") for it in items],
            ))
    elif job.get("dtc_report"):
        sections.append(ReportSection(_t("Fehlercode-Protokoll"), note=str(job["dtc_report"])))
    if job.get("plugin_report"):
        sections.append(ReportSection(_t("Erweiterte Modul-Diagnose"), note=str(job["plugin_report"])))
    return sections


def format_ecu_probe_report(res: dict, fallback_key: str = "ecu") -> str:
    lines = [f"=== {res.get('ecu_name', fallback_key)} (TX {res.get('tx_id')} / RX {res.get('rx_id')}) ==="]
    for d in res.get("dids", []):
        lines.append(f"  {d['did']} ({d['name']}): {d['value']}")
    for dtc in res.get("dtcs", []):
        lines.append(f"  DTC {dtc['code']}: {dtc['status']}")
    return "\n".join(lines)
