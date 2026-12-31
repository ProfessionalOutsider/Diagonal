import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from utils.session_store import SessionStore
from utils.vin import validate_vin_input
from utils.i18n import _t, localize_duration_text


WORK_NOTE_SNIPPETS = [
    "Fehlerspeicher ausgelesen",
    "Keine Fehler abgelegt",
    "Batterie nachladen empfohlen",
    "Sichtprüfung durchgeführt",
    "Probefahrt ohne Befund",
]


def _esc(text) -> str:
    return GLib.markup_escape_text(str(text) if text is not None else "")


def show_vin_prompt_dialog(parent, on_manual_vin, on_skip_with_plate):
    """
    Dialog wenn die FIN beim Verbinden nicht gelesen werden konnte:
    Live-Prüfung (17 Zeichen, keine I/O/Q), klarer Hinweis auf Fail-Closed-Schutz,
    und Option 'Ohne FIN fortfahren' (optional mit Kennzeichen für den Sitzungsordner).
    """
    dlg = Adw.Dialog(title=_t("FIN konnte nicht gelesen werden"), content_width=480)
    toolbar = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_show_end_title_buttons(True)
    toolbar.add_top_bar(hb)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    outer.set_margin_top(18)
    outer.set_margin_bottom(18)
    outer.set_margin_start(20)
    outer.set_margin_end(20)

    intro = Gtk.Label(
        label=(
            _t("FIN konnte nicht gelesen werden — tippen Sie die FIN händisch ein.\n"
            "Hinweis: Eine manuell eingegebene FIN gilt für Sitzungsordner und Berichte, "
            "schaltet aber aus Sicherheitsgründen keine Stellglied- oder Schreibfunktionen frei.")
        ),
        xalign=0,
        wrap=True,
        css_classes=["dim-label"],
    )
    outer.append(intro)

    grp = Adw.PreferencesGroup()
    vin_row = Adw.EntryRow(title=_t("Fahrgestellnummer (FIN, 17 Zeichen)"))
    plate_row = Adw.EntryRow(title=_t("Optional: Kennzeichen (falls ohne FIN)"))
    grp.add(vin_row)
    grp.add(plate_row)
    outer.append(grp)

    status_lbl = Gtk.Label(
        label=_t("Noch keine FIN eingegeben (0 / 17 Zeichen)."),
        xalign=0,
        wrap=True,
        css_classes=["caption", "dim-label"],
    )
    outer.append(status_lbl)

    btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
    skip_btn = Gtk.Button(label=_t("Ohne FIN fortfahren"), css_classes=["pill"])
    apply_btn = Gtk.Button(label=_t("FIN übernehmen"), css_classes=["pill", "suggested-action"])
    apply_btn.set_sensitive(False)
    btn_bar.append(skip_btn)
    btn_bar.append(apply_btn)
    outer.append(btn_bar)

    def _on_vin_changed(_row):
        raw = vin_row.get_text()
        ok, cleaned, msg = validate_vin_input(raw)
        if not cleaned:
            status_lbl.set_text(_t("Noch keine FIN eingegeben (0 / 17 Zeichen)."))
            status_lbl.remove_css_class("error")
            status_lbl.remove_css_class("success")
            apply_btn.set_sensitive(False)
        elif ok:
            status_lbl.set_text(f"✓ {msg}: {cleaned}")
            status_lbl.remove_css_class("error")
            status_lbl.add_css_class("success")
            apply_btn.set_sensitive(True)
        else:
            status_lbl.set_text(f"✗ {msg}")
            status_lbl.remove_css_class("success")
            status_lbl.add_css_class("error")
            apply_btn.set_sensitive(False)

    def _do_apply(_widget=None):
        ok, cleaned, _msg = validate_vin_input(vin_row.get_text())
        if not ok:
            return
        plate = plate_row.get_text().strip()
        dlg.close()
        if on_manual_vin:
            on_manual_vin(cleaned, plate)

    def _do_skip(_btn):
        plate = plate_row.get_text().strip()
        dlg.close()
        if on_skip_with_plate:
            on_skip_with_plate(plate)

    vin_row.connect("changed", _on_vin_changed)
    vin_row.connect("entry-activated", _do_apply)
    apply_btn.connect("clicked", _do_apply)
    skip_btn.connect("clicked", _do_skip)

    toolbar.set_content(outer)
    dlg.set_child(toolbar)
    dlg.present(parent)


def show_session_recovery_dialog(parent, recovered_session: dict, on_restore, on_discard):
    """Bietet beim Start die Wiederherstellung einer unterbrochenen Sitzung an."""
    started = str(recovered_session.get("started_at") or "")
    try:
        started_fmt = datetime.datetime.fromisoformat(started).strftime("%d.%m.%Y %H:%M")
    except Exception:
        started_fmt = started or _t("Unbekannt")

    vin = str(recovered_session.get("vin") or "").strip() or _t("Ohne FIN")
    dtc_cnt = int(recovered_session.get("dtc_count") or 0)
    dur = localize_duration_text(SessionStore.compute_duration_text(recovered_session))
    volt = SessionStore.voltage_summary(recovered_session)
    cust_name = str((recovered_session.get("customer") or {}).get("name") or "").strip()

    lines = [
        _t('Gestartet: {0} (Dauer: {1})', started_fmt, dur),
        _t('Fahrzeug / FIN: {0}', vin),
        _t('Fehlercodes: {0} • Bordnetz: {1}', dtc_cnt, volt),
    ]
    if cust_name:
        lines.append(_t('Kunde: {0}', cust_name))
    lines.append(_t("\nMöchtest du diese unterbrochene Sitzung wiederherstellen oder verwerfen?"))

    dlg = Adw.AlertDialog(
        heading=_t("Unterbrochene Sitzung gefunden"),
        body="\n".join(lines),
    )
    dlg.add_response("discard", _t("Verwerfen"))
    dlg.add_response("restore", _t("Wiederherstellen"))
    dlg.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
    dlg.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("restore")
    dlg.set_close_response("restore")

    def _on_resp(_d, resp):
        if resp == "restore":
            if on_restore:
                on_restore(recovered_session)
        else:
            if on_discard:
                on_discard()

    dlg.connect("response", _on_resp)
    dlg.present(parent)


def show_log_anonymize_dialog(parent, default_anonymize: bool, on_choice):
    """Community-Datenschutz-Dialog vor Log-Export oder Kopieren."""
    dlg = Adw.AlertDialog(
        heading=_t("Log anonymisieren?"),
        body=(
            _t("Wenn du einen Log für Community-Feedback teilst, werden Fahrgestellnummern "
            "(auch codiert im Rohdatenverlauf), MAC-Adressen und eigene Adapternamen entfernt. "
            "Der Hersteller deines Adapters kann weiterhin erkennbar sein.\n\n"
            "Teilenummern, Softwarestände und Antwortzeiten bleiben für die Fehlersuche erhalten.")
        ),
    )
    remember_chk = Gtk.CheckButton(label=_t("Auswahl merken (in Einstellungen jederzeit änderbar)"))
    dlg.set_extra_child(remember_chk)

    dlg.add_response("cancel", _t("Abbrechen"))
    dlg.add_response("original", "Original")
    dlg.add_response("anonymize", _t("Anonymisieren"))
    dlg.set_response_appearance("anonymize", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("anonymize" if default_anonymize else "original")
    dlg.set_close_response("cancel")

    def _on_resp(_d, resp):
        if resp in ("anonymize", "original"):
            if on_choice:
                on_choice(resp, remember_chk.get_active())

    dlg.connect("response", _on_resp)
    dlg.present(parent)


def show_bus_monitor_start_dialog(parent, on_start):
    """Start-Dialog für den passiven ATMA-Bus-Monitor mit Filterwahl und ehrlichem Datenschutz-Hinweis."""
    from protocol.bus_monitor import FILTER_PRESETS, validate_can_filter

    dlg = Adw.Dialog(title=_t("Bus-Monitor starten (passiv)"), content_width=520)
    toolbar = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_show_end_title_buttons(True)
    toolbar.add_top_bar(hb)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    outer.set_margin_top(16)
    outer.set_margin_bottom(18)
    outer.set_margin_start(20)
    outer.set_margin_end(20)

    warn = Gtk.Label(
        label=_t(
            "Datenschutz-Hinweis: Rohe CAN-Bus-Mitschnitte (.pcap / .log) können FIN-Bytes "
            "enthalten und lassen sich nicht zuverlässig automatisch anonymisieren. "
            "Bitte nur lokal speichern und nicht ungeprüft teilen.\n\n"
            "Während der Monitor läuft, werden Live-Polling, Watchdog, Fehler-Abfragen "
            "und Rohbefehle pausiert. Nicht alle ELM327-Adapter bestätigen einen echten "
            "Hardware-Silent-Mode (AT CSM 1) — der tatsächliche Status wird nach dem Start angezeigt."
        ),
        xalign=0,
        wrap=True,
        css_classes=["caption"],
    )
    warn_box = Gtk.Box(css_classes=["monitor-strip"])
    warn_box.append(warn)
    outer.append(warn_box)

    grp = Adw.PreferencesGroup(title=_t("Hardware-Filter"))
    preset_labels = Gtk.StringList.new([_t(lbl) for _key, lbl, _m, _f in FILTER_PRESETS])
    preset_row = Adw.ComboRow(title=_t("Filter-Profil"), model=preset_labels)
    preset_row.set_selected(0)
    grp.add(preset_row)

    mask_row = Adw.EntryRow(title=_t("Maske (3 oder 8 Hex-Zeichen, z. B. 700)"))
    filter_row = Adw.EntryRow(title=_t("Filter (3 oder 8 Hex-Zeichen, z. B. 700)"))
    mask_row.set_text("700")
    filter_row.set_text("700")
    mask_row.set_visible(False)
    filter_row.set_visible(False)
    grp.add(mask_row)
    grp.add(filter_row)
    outer.append(grp)

    status_lbl = Gtk.Label(
        label=_t("Standard: nur Diagnose-IDs 0x700–0x7FF (reduziert BUFFER FULL)."),
        xalign=0,
        wrap=True,
        css_classes=["caption", "dim-label"],
    )
    outer.append(status_lbl)

    btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
    cancel_btn = Gtk.Button(label=_t("Abbrechen"), css_classes=["pill"])
    start_btn = Gtk.Button(
        label=_t("Sitzung speichern & Monitor starten"),
        css_classes=["pill", "bus-monitor-button", "bus-monitor-active"],
    )
    btn_bar.append(cancel_btn)
    btn_bar.append(start_btn)
    outer.append(btn_bar)

    def _current_filter() -> tuple[bool, str, str, str, str]:
        idx = preset_row.get_selected()
        if idx < 0 or idx >= len(FILTER_PRESETS):
            idx = 0
        key, _lbl, p_mask, p_filter = FILTER_PRESETS[idx]
        if key == "custom":
            ok, cm, cf, err = validate_can_filter(mask_row.get_text(), filter_row.get_text())
            if ok and not cm and not cf:
                return False, "", "", key, _t("Bitte Maske und Filter für benutzerdefinierten Modus angeben.")
            return ok, cm, cf, key, _t(err) if err else ""
        return True, p_mask, p_filter, key, ""

    def _sync_filter_ui(*_args):
        ok, cm, cf, key, err = _current_filter()
        is_custom = key == "custom"
        mask_row.set_visible(is_custom)
        filter_row.set_visible(is_custom)
        status_lbl.remove_css_class("error")
        if not ok:
            status_lbl.set_text(err)
            status_lbl.add_css_class("error")
            start_btn.set_sensitive(False)
        elif key == "all":
            status_lbl.set_text(_t("Ungefiltert: Bei 500 kbit/s HS-CAN kann es mit ELM327 schnell zu BUFFER FULL kommen."))
            start_btn.set_sensitive(True)
        elif key == "diag_7xx":
            status_lbl.set_text(_t("Standard: nur Diagnose-IDs 0x700–0x7FF (reduziert BUFFER FULL)."))
            start_btn.set_sensitive(True)
        else:
            status_lbl.set_text(_t("Aktiver Hardware-Filter: Maske {0} / Filter {1}", cm, cf))
            start_btn.set_sensitive(True)

    def _do_start(_btn):
        ok, cm, cf, key, _err = _current_filter()
        if not ok:
            return
        dlg.close()
        if on_start:
            on_start(cm, cf, key)

    preset_row.connect("notify::selected", _sync_filter_ui)
    mask_row.connect("changed", _sync_filter_ui)
    filter_row.connect("changed", _sync_filter_ui)
    cancel_btn.connect("clicked", lambda _b: dlg.close())
    start_btn.connect("clicked", _do_start)

    _sync_filter_ui()
    toolbar.set_content(outer)
    dlg.set_child(toolbar)
    dlg.present(parent)


def show_bus_monitor_stop_dialog(parent, stats: dict, on_choice):
    """Stopp-Dialog für den Bus-Monitor: bewusst ohne falsche Anonymisierungs-Option."""
    frames = int(stats.get("frames") or 0)
    buf_full = int(stats.get("buffer_full") or 0)
    dur_s = max(0.0, float(stats.get("duration_s") or 0.0))
    csm = stats.get("csm_confirmed")
    csm_txt = (
        _t("AT CSM 1 bestätigt")
        if csm is True
        else (_t("AT CSM 1 nicht bestätigt (evtl. CAN-ACK)") if csm is False else _t("unbekannt"))
    )
    body = _t(
        "Frames: {0} • BUFFER FULL: {1} • Dauer: {2} s\nSilent-Mode: {3}\n\n"
        "Rohe CAN-Mitschnitte werden NICHT anonymisiert (nur lokal speichern, nicht ungeprüft teilen).",
        frames,
        buf_full,
        f"{dur_s:.1f}",
        csm_txt,
    )
    dlg = Adw.AlertDialog(
        heading=_t("Bus-Monitor beenden?"),
        body=body,
    )
    dlg.add_response("cancel", _t("Weiter aufzeichnen"))
    dlg.add_response("skip", _t("Ohne Export beenden"))
    dlg.add_response("candump", _t("Als .log (Original)"))
    dlg.add_response("pcap", _t("Als .pcap (Original)"))
    dlg.set_response_appearance("pcap", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("pcap")
    dlg.set_close_response("cancel")
    dlg.connect(
        "response",
        lambda _d, response: on_choice(response) if response in ("pcap", "candump", "skip") and on_choice else None,
    )
    dlg.present(parent)


def show_safety_unlock_dialog(parent, on_unlock):
    """Ausdrückliche Bestätigung zum Verlassen des Nur-Lesend-Modus."""
    dlg = Adw.AlertDialog(
        heading=_t("Erweiterte Funktionen freigeben?"),
        body=(
            _t("Standardmäßig arbeitet Diagonal im sicheren Modus 'Nur lesend'.\n\n"
            "Wenn du erweiterte Funktionen aktivierst, werden geprüfte Stellgliedtests "
            "nach zusätzlicher Vorprüfung (verifizierte FIN, Spannung ≥ 11,8 V, 0 km/h) "
            "freigeschaltet. Codierungen (2E/3B) bleiben in dieser Version gesperrt.\n\n"
            "Die Freigabe läuft bei jeder neuen Verbindung oder jedem Fahrzeugwechsel automatisch ab.")
        ),
    )
    dlg.add_response("cancel", _t("Im Nur-lesend-Modus bleiben"))
    dlg.add_response("unlock", _t("Erweiterte Funktionen aktivieren"))
    dlg.set_response_appearance("unlock", Adw.ResponseAppearance.DESTRUCTIVE)
    dlg.set_default_response("cancel")
    dlg.set_close_response("cancel")
    dlg.connect("response", lambda _d, r: on_unlock() if (r == "unlock" and on_unlock) else None)
    dlg.present(parent)


def show_action_prep_dialog(parent, ecu_cfg: dict, act: dict, prep: dict, on_run):
    """
    Geführte Vorprüfung in verständlicher Alltagssprache;
    technische Hex-Befehle sind sauber in einem aufklappbaren Details-Bereich versteckt.
    """
    ok = bool(prep.get("ok"))
    can_run = ok and prep.get("level") == "interactive"
    act_name = str(act.get("name") or _t("Stellgliedtest"))
    desc = _t(str(act.get("description") or "").strip())

    dlg = Adw.Dialog(title=_t('Vorprüfung: {0}', act_name), content_width=520)
    toolbar = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_show_end_title_buttons(True)
    toolbar.add_top_bar(hb)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    outer.set_margin_top(16)
    outer.set_margin_bottom(16)
    outer.set_margin_start(18)
    outer.set_margin_end(18)

    status_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, css_classes=["card"])
    sb_lbl = Gtk.Label(
        label=(
            _t("✅ Alle Sicherheitsprüfungen bestanden — bereit nach Bestätigung.")
            if can_run
            else _t('🔒 Blockiert: {0}', prep.get('reason', 'Sicherheitsbedingungen nicht erfüllt.'))
        ),
        xalign=0,
        wrap=True,
        css_classes=["heading"],
    )
    sb_lbl.set_margin_top(10)
    sb_lbl.set_margin_bottom(10)
    sb_lbl.set_margin_start(12)
    sb_lbl.set_margin_end(12)
    status_banner.append(sb_lbl)
    outer.append(status_banner)

    if desc:
        d_lbl = Gtk.Label(label=desc, xalign=0, wrap=True, css_classes=["dim-label"])
        outer.append(d_lbl)

    chk_grp = Adw.PreferencesGroup(title=_t("Geprüfte Vorbedingungen"))
    vin_val = prep.get("live_vin") or _t("Nicht bestätigt")
    volt_val = f"{prep['voltage_v']:.1f} V" if prep.get("voltage_v") is not None else _t("Nicht lesbar")
    spd_val = _t('{0} km/h', prep['speed_kmh']) if prep.get("speed_kmh") is not None else _t("Nicht lesbar")

    rows_data = [
        (_t("Steuergerät"), _t(str(ecu_cfg.get("name") or ecu_cfg.get("tx_id") or _t("Unbekannt")))),
        (_t("Fahrzeug-Abgleich (Live-FIN)"), str(vin_val)),
        (_t("Bordnetzspannung"), volt_val),
        (_t("Fahrzeug-Stillstand"), spd_val),
    ]
    if prep.get("backup_value"):
        rows_data.append((_t("Vorher-Sicherung (Backup)"), str(prep["backup_value"])))

    for k, v in rows_data:
        r = Adw.ActionRow(title=_esc(k))
        r.add_suffix(Gtk.Label(label=v, css_classes=["numeric"]))
        chk_grp.add(r)
    outer.append(chk_grp)

    # Technische Hex-Details einklappbar
    exp = Gtk.Expander(label=_t("Technische Details (Hex-Befehle)"))
    tech_lines = [
        _t('Befehl     : {0}', prep.get('cmd') or act.get('cmd') or '—'),
        _t('Auto-Reset : {0}', act.get('stop_cmd') or '—'),
        _t('Kategorie  : {0} (SID {1})', prep.get('level') or act.get('type') or '—', prep.get('sid') or '—'),
        _t('Begründung : {0}', prep.get('reason') or '—'),
    ]
    tech_lbl = Gtk.Label(
        label="\n".join(tech_lines),
        xalign=0,
        selectable=True,
        wrap=True,
        css_classes=["monospace", "caption", "dim-label"],
    )
    tech_lbl.set_margin_top(6)
    tech_lbl.set_margin_start(10)
    exp.set_child(tech_lbl)
    outer.append(exp)

    btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
    cancel_btn = Gtk.Button(label=_t("Abbrechen") if can_run else _t("Schließen"), css_classes=["pill"])
    cancel_btn.connect("clicked", lambda _b: dlg.close())
    btn_row.append(cancel_btn)

    if can_run:
        run_label = _t("Jetzt ausführen (mit Auto-Reset)") if act.get("stop_cmd") else _t("Jetzt ausführen (ohne Auto-Reset)")
        run_btn = Gtk.Button(label=run_label, css_classes=["pill", "suggested-action"])

        def _do_run(_b):
            dlg.close()
            if on_run:
                on_run(ecu_cfg, act)

        run_btn.connect("clicked", _do_run)
        btn_row.append(run_btn)
    outer.append(btn_row)

    toolbar.set_content(outer)
    dlg.set_child(toolbar)
    dlg.present(parent)


def show_session_finish_dialog(
    parent,
    session: dict,
    current_customer: dict,
    recent_customers: list[dict],
    work_note: str,
    hints_note: str,
    connected: bool,
    on_action,
):
    """
    Sitzungs-Abschluss-Dialog mit Kundendaten (inkl. Schnellauswahl der letzten 10 Kunden),
    Diagnose-Fazit mit Textbausteinen, Dauer/Spannungs-Übersicht und Druck-/Speicher-Aktionen.
    """
    dlg = Adw.Dialog(title=_t("Sitzung abschließen"), content_width=640, content_height=680)
    toolbar = Adw.ToolbarView()
    hb = Adw.HeaderBar()
    hb.set_show_end_title_buttons(True)
    toolbar.add_top_bar(hb)

    scroll = Gtk.ScrolledWindow(vexpand=True)
    scroll.set_overlay_scrolling(False)

    clamp = Adw.Clamp(maximum_size=620)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    content.set_margin_top(14)
    content.set_margin_bottom(14)
    content.set_margin_start(16)
    content.set_margin_end(16)

    dur = localize_duration_text(SessionStore.compute_duration_text(session))
    volt = SessionStore.voltage_summary(session)
    vin = str(session.get("vin") or "").strip() or _t("Ohne FIN")
    dtc_cnt = int(session.get("dtc_count") or 0)

    sum_grp = Adw.PreferencesGroup(title=_t("Sitzungsübersicht"))
    sum_grp.add(Adw.ActionRow(
        title=_esc(_t('FIN: {0}', vin)),
        subtitle=_esc(_t('Diagnosedauer: {0} • Bordnetz: {1} • Fehlercodes: {2}', dur, volt, dtc_cnt)),
    ))
    content.append(sum_grp)

    cust_grp = Adw.PreferencesGroup(
        title=_t("Kunde &amp; Fahrzeug (für Bericht / PDF)"),
        description=_t("Alle Angaben bleiben 100 % lokal (0600) und erscheinen nie in anonymisierten Logs."),
    )

    entries: dict[str, Adw.EntryRow] = {}
    fields = [
        ("name", _t("Kunde / Name")),
        ("plate", _t("Kennzeichen")),
        ("city", _t("Anschrift / PLZ")),
        ("phone", _t("Telefon")),
        ("vehicle", _t("Fahrzeug / Modell / Baujahr")),
        ("mileage", _t("Kilometerstand")),
        ("order_no", _t("Auftragsnummer")),
        ("note", _t("Kundenbeanstandung / Symptom")),
    ]

    if recent_customers:
        quick_labels = [_t("Letzten Kunden einfügen…")] + [
            f"{c.get('name') or _t('Ohne Name')}" + (f" ({c.get('plate')})" if c.get("plate") else "")
            for c in recent_customers
        ]
        quick_row = Adw.ComboRow(title=_t("Schnellauswahl (letzte Kunden)"))
        quick_row.set_model(Gtk.StringList.new(quick_labels))

        def _on_pick_recent(row, _pspec):
            idx = row.get_selected()
            if idx <= 0 or idx - 1 >= len(recent_customers):
                return
            picked = recent_customers[idx - 1]
            for k, entry in entries.items():
                val = str(picked.get(k) or "")
                if val:
                    entry.set_text(val)

        quick_row.connect("notify::selected", _on_pick_recent)
        cust_grp.add(quick_row)

    for key, label in fields:
        er = Adw.EntryRow(title=label)
        er.set_text(str((current_customer or {}).get(key) or ""))
        entries[key] = er
        cust_grp.add(er)
    content.append(cust_grp)

    note_grp = Adw.PreferencesGroup(title=_t("Diagnose-Fazit &amp; Kundenhinweise"))
    chips_flow = Gtk.FlowBox(
        selection_mode=Gtk.SelectionMode.NONE,
        row_spacing=6,
        column_spacing=6,
        max_children_per_line=3,
    )
    work_tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
    work_tv.get_buffer().set_text(work_note or "")
    work_tv.set_top_margin(8)
    work_tv.set_bottom_margin(8)
    work_tv.set_left_margin(10)
    work_tv.set_right_margin(10)

    for snippet in WORK_NOTE_SNIPPETS:
        cb = Gtk.Button(label=f"+ {_t(snippet)}", css_classes=["pill", "caption"])

        def _add_snip(_b, text=_t(snippet)):
            buf = work_tv.get_buffer()
            cur = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
            buf.set_text(f"{cur}\n{text}" if cur else text)

        cb.connect("clicked", _add_snip)
        chips_flow.append(cb)
    content.append(note_grp)
    content.append(chips_flow)

    work_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card"])
    w_lbl = Gtk.Label(label=_t("Durchgeführte Arbeiten / Fazit"), xalign=0, css_classes=["heading"])
    w_lbl.set_margin_top(8)
    w_lbl.set_margin_start(10)
    work_card.append(w_lbl)
    w_sc = Gtk.ScrolledWindow(min_content_height=72)
    w_sc.set_overlay_scrolling(False)
    w_sc.set_child(work_tv)
    work_card.append(w_sc)
    content.append(work_card)

    hints_tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
    hints_tv.get_buffer().set_text(hints_note or "")
    hints_tv.set_top_margin(8)
    hints_tv.set_bottom_margin(8)
    hints_tv.set_left_margin(10)
    hints_tv.set_right_margin(10)
    hints_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card"])
    h_lbl = Gtk.Label(label=_t("Hinweise für den Kunden (optional, im PDF hervorgehoben)"), xalign=0, css_classes=["heading"])
    h_lbl.set_margin_top(8)
    h_lbl.set_margin_start(10)
    hints_card.append(h_lbl)
    h_sc = Gtk.ScrolledWindow(min_content_height=58)
    h_sc.set_overlay_scrolling(False)
    h_sc.set_child(hints_tv)
    hints_card.append(h_sc)
    content.append(hints_card)

    disc_chk = Gtk.CheckButton(label=_t("Adapter-Verbindung nach Abschluss trennen"))
    disc_chk.set_active(False)
    disc_chk.set_visible(bool(connected))
    content.append(disc_chk)

    clamp.set_child(content)
    scroll.set_child(clamp)
    toolbar.set_content(scroll)

    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    footer.set_margin_top(10)
    footer.set_margin_bottom(10)
    footer.set_margin_start(14)
    footer.set_margin_end(14)

    def _collect_payload() -> dict:
        wbuf = work_tv.get_buffer()
        hbuf = hints_tv.get_buffer()
        return {
            "customer": {k: er.get_text().strip() for k, er in entries.items()},
            "work_note": wbuf.get_text(wbuf.get_start_iter(), wbuf.get_end_iter(), True).strip(),
            "hints_note": hbuf.get_text(hbuf.get_start_iter(), hbuf.get_end_iter(), True).strip(),
            "disconnect_after": bool(connected and disc_chk.get_active()),
        }

    def _finish(action_name: str):
        payload = _collect_payload()
        dlg.close()
        if on_action:
            on_action(action_name, payload)

    back_btn = Gtk.Button(label=_t("Zurück"), css_classes=["pill"])
    back_btn.connect("clicked", lambda _b: _finish("cancel"))
    end_btn = Gtk.Button(label=_t("Nur beenden"), css_classes=["pill"])
    end_btn.connect("clicked", lambda _b: _finish("end_only"))
    save_btn = Gtk.Button(label=_t("Speichern"), css_classes=["pill"])
    save_btn.connect("clicked", lambda _b: _finish("save"))
    print_btn = Gtk.Button(
        child=Adw.ButtonContent(icon_name="printer-symbolic", label=_t("Übersicht drucken (PDF)")),
        css_classes=["pill", "suggested-action"],
    )
    print_btn.connect("clicked", lambda _b: _finish("print"))

    footer.append(back_btn)
    footer.append(Gtk.Box(hexpand=True))
    footer.append(end_btn)
    footer.append(save_btn)
    footer.append(print_btn)
    toolbar.add_bottom_bar(footer)

    dlg.set_child(toolbar)
    dlg.present(parent)
