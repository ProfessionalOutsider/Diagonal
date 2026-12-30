import datetime
import html
import os
from gi.repository import Adw, Gio, GLib, Gtk

from utils.i18n import SUPPORTED_LANGUAGES, _t, get_translation_stats, localize_duration_text
from utils.units import UNIT_SYSTEMS


def _esc(val) -> str:
    return html.escape(str(val or ""), quote=False)


class SettingsDialog(Adw.PreferencesDialog):
    """Zentrale App-Einstellungen für Werkstatt, Sitzungen, Datenschutz, Spannung & Design."""

    DTC_FMT_LABELS = ["PDF-Bericht (.pdf)", "Textbericht (.txt)", "PDF + Textbericht"]
    DTC_FMT_CODES = ["pdf", "txt", "both"]

    CSV_MODE_LABELS = ["Diagramm + Messwert-Tabelle", "Nur Diagramm", "Nur Messwert-Tabelle"]
    CSV_MODE_CODES = ["both", "chart", "table"]

    TIME_UNIT_LABELS = ["Sekunden (s)", "Minuten (min)"]
    TIME_UNIT_CODES = ["s", "min"]

    RETENTION_LABELS = [
        "Aus (nichts automatisch löschen)",
        "Nach 1 Tag",
        "Nach 1 Woche",
        "Nach 1 Monat",
        "Nach 1 Jahr",
    ]
    RETENTION_CODES = ["off", "1d", "7d", "30d", "365d"]

    VIN_NAME_LABELS = [
        "Vollständige FIN im Ordner-/Dateinamen",
        "Nur letzte 6 Stellen (FIN_XXXXXX)",
        "Anonymisierter Hash (FIN_HASH)",
    ]
    VIN_NAME_CODES = ["full", "tail", "hash"]

    def __init__(
        self,
        parent_win,
        store,
        settings: dict,
        workshop: dict,
        on_settings_changed,
        on_workshop_changed,
        on_open_archive=None,
        session_store=None,
        on_cleanup_sessions=None,
    ):
        super().__init__()
        self.parent_win = parent_win
        self.store = store
        self.settings = dict(settings)
        self.workshop = dict(workshop)
        self.on_settings_changed = on_settings_changed
        self.on_workshop_changed = on_workshop_changed
        self.on_open_archive = on_open_archive
        self.session_store = session_store
        self.on_cleanup_sessions = on_cleanup_sessions
        self._loading = True

        self.set_title(_t("Einstellungen"))
        self.set_content_width(660)
        self.set_content_height(610)
        self.set_search_enabled(True)

        self._build_workshop_page()
        self._build_workflow_page()
        self._build_language_theme_page()

        self._loading = False

    def _build_workshop_page(self):
        page = Adw.PreferencesPage(
            title=_t("Werkstatt"),
            icon_name="user-home-symbolic",
        )

        ws_group = Adw.PreferencesGroup(
            title=_t("Werkstattdaten (Briefkopf für Berichte)"),
            description=_t("Optional — wird lokal in workshop.json (0600) gespeichert und oben rechts auf A4-Berichten gedruckt."),
        )

        self.ws_entries = {}
        fields = [
            ("company", _t("Firma / Werkstattname")),
            ("owner", _t("Inhaber / Mechaniker")),
            ("street", _t("Straße &amp; Hausnummer")),
            ("city", _t("PLZ &amp; Ort")),
            ("contact", _t("Telefon / E-Mail")),
            ("tax_id", _t("Steuernummer / USt-IdNr. (optional)")),
        ]
        for key, title in fields:
            row = Adw.EntryRow(title=title)
            row.set_text(self.workshop.get(key, ""))
            row.connect("changed", self._on_ws_field_changed)
            ws_group.add(row)
            self.ws_entries[key] = row
        page.add(ws_group)

        rep_group = Adw.PreferencesGroup(
            title=_t("Berichte &amp; Auftrags-Druck"),
            description=_t("Optionen für A4-Berichte und gespeicherte Aufträge."),
        )
        self.show_ws_pdf_row = Adw.SwitchRow(
            title=_t("Werkstatt-Briefkopf auf PDFs drucken"),
            subtitle=_t("Blendet deine Adressdaten oben rechts auf A4-Ausdrucken ein."),
        )
        self.show_ws_pdf_row.set_active(bool(self.settings.get("show_workshop_in_pdf", True)))
        self.show_ws_pdf_row.connect("notify::active", self._on_setting_changed)
        rep_group.add(self.show_ws_pdf_row)

        self.auto_save_row = Adw.SwitchRow(
            title=_t("Aktiven Auftrag beim Beenden lokal sichern"),
            subtitle=_t("Speichert ausgefüllte Aufträge automatisch ins Archiv."),
        )
        self.auto_save_row.set_active(bool(self.settings.get("auto_save_job_on_close", True)))
        self.auto_save_row.connect("notify::active", self._on_setting_changed)
        rep_group.add(self.auto_save_row)

        if self.on_open_archive:
            archive_row = Adw.ActionRow(
                title=_t("Gespeicherte Aufträge verwalten"),
                subtitle=_t('{0} Auftrag/Aufträge lokal im Archiv gespeichert', len(self.store.list_jobs())),
            )
            open_arch_btn = Gtk.Button(label=_t("Archiv öffnen…"))
            open_arch_btn.set_valign(Gtk.Align.CENTER)
            open_arch_btn.add_css_class("pill")
            open_arch_btn.connect("clicked", self._on_open_archive_clicked)
            archive_row.add_suffix(open_arch_btn)
            archive_row.set_activatable_widget(open_arch_btn)
            rep_group.add(archive_row)
        page.add(rep_group)
        self.add(page)

    def _build_workflow_page(self):
        page = Adw.PreferencesPage(
            title=_t("Diagnose, Sitzungen & Datenschutz"),
            icon_name="document-properties-symbolic",
        )

        export_group = Adw.PreferencesGroup(
            title=_t("Sitzungsordner &amp; Exporte"),
            description=_t("Zielordner für Sitzungen (&lt;FIN&gt;_&lt;Zeitstempel&gt;/{csv,logs,ergebnisse}) und Berichte."),
        )

        cur_dir = self.store.get_default_export_dir(self.settings)
        self.export_dir_row = Adw.ActionRow(
            title=_t("Basis-Exportordner"),
            subtitle=_esc(cur_dir),
        )
        pick_btn = Gtk.Button(label=_t("Wählen…"))
        pick_btn.set_valign(Gtk.Align.CENTER)
        pick_btn.add_css_class("pill")
        pick_btn.connect("clicked", self._on_pick_export_dir)
        self.export_dir_row.add_suffix(pick_btn)

        reset_dir_btn = Gtk.Button(icon_name="edit-clear-symbolic")
        reset_dir_btn.set_valign(Gtk.Align.CENTER)
        reset_dir_btn.add_css_class("flat")
        reset_dir_btn.set_tooltip_text(_t("Auf Standardordner zurücksetzen"))
        reset_dir_btn.connect("clicked", self._on_reset_export_dir)
        self.export_dir_row.add_suffix(reset_dir_btn)
        export_group.add(self.export_dir_row)

        self.vin_name_row = Adw.ComboRow(
            title=_t("FIN in Ordner- und Dateinamen"),
            subtitle=_t("Steuert, ob die vollständige FIN oder eine gekürzte Form verwendet wird."),
        )
        self.vin_name_row.set_model(Gtk.StringList.new([_t(s) for s in self.VIN_NAME_LABELS]))
        cur_vn = self.settings.get("vin_in_names", "full")
        self.vin_name_row.set_selected(self.VIN_NAME_CODES.index(cur_vn) if cur_vn in self.VIN_NAME_CODES else 0)
        self.vin_name_row.connect("notify::selected", self._on_setting_changed)
        export_group.add(self.vin_name_row)

        self.auto_save_dtc_row = Adw.SwitchRow(
            title=_t("Fehlerberichte nach dem Auslesen automatisch speichern"),
            subtitle=_t("Legt jeden Fehler-Scan direkt ohne Rückfrage im Sitzungsordner ab."),
        )
        self.auto_save_dtc_row.set_active(bool(self.settings.get("auto_save_dtc_report", False)))
        self.auto_save_dtc_row.connect("notify::active", self._on_setting_changed)
        export_group.add(self.auto_save_dtc_row)

        self.auto_save_dtc_fmt_row = Adw.ComboRow(
            title=_t("Dateiformat für automatische Fehlerberichte"),
            subtitle=_t("Gilt beim automatischen Speichern nach dem Fehler-Scan."),
        )
        self.auto_save_dtc_fmt_row.set_model(Gtk.StringList.new([_t(s) for s in self.DTC_FMT_LABELS]))
        cur_fmt = self.settings.get("auto_save_dtc_format", "pdf")
        self.auto_save_dtc_fmt_row.set_selected(self.DTC_FMT_CODES.index(cur_fmt) if cur_fmt in self.DTC_FMT_CODES else 0)
        self.auto_save_dtc_fmt_row.connect("notify::selected", self._on_setting_changed)
        export_group.add(self.auto_save_dtc_fmt_row)

        self.csv_print_mode_row = Adw.ComboRow(
            title=_t("CSV-Messfahrt im PDF-Ausdruck"),
            subtitle=_t("Standardvorgabe im CSV-Auswerter."),
        )
        self.csv_print_mode_row.set_model(Gtk.StringList.new([_t(s) for s in self.CSV_MODE_LABELS]))
        cur_cmode = self.settings.get("csv_print_mode", "both")
        self.csv_print_mode_row.set_selected(self.CSV_MODE_CODES.index(cur_cmode) if cur_cmode in self.CSV_MODE_CODES else 0)
        self.csv_print_mode_row.connect("notify::selected", self._on_setting_changed)
        export_group.add(self.csv_print_mode_row)

        self.time_unit_row = Adw.ComboRow(
            title=_t("Zeitachse in CSV-Diagrammen"),
            subtitle=_t("Standardeinheit für die X-Achse."),
        )
        self.time_unit_row.set_model(Gtk.StringList.new([_t(s) for s in self.TIME_UNIT_LABELS]))
        cur_tu = self.settings.get("time_axis_unit", "s")
        self.time_unit_row.set_selected(self.TIME_UNIT_CODES.index(cur_tu) if cur_tu in self.TIME_UNIT_CODES else 0)
        self.time_unit_row.connect("notify::selected", self._on_setting_changed)
        export_group.add(self.time_unit_row)
        page.add(export_group)

        sess_group = Adw.PreferencesGroup(
            title=_t("Sitzungs-Bereinigung &amp; Kundendaten"),
            description=_t("Betrifft nur abgeschlossene, nicht angeheftete Sitzungsdaten."),
        )
        self.retention_row = Adw.ComboRow(
            title=_t("Abgeschlossene Sitzungen automatisch bereinigen"),
            subtitle=_t("Wird beim App-Start geprüft (Standard: Aus)."),
        )
        self.retention_row.set_model(Gtk.StringList.new([_t(s) for s in self.RETENTION_LABELS]))
        cur_ret = self.settings.get("session_retention", "off")
        self.retention_row.set_selected(self.RETENTION_CODES.index(cur_ret) if cur_ret in self.RETENTION_CODES else 0)
        self.retention_row.connect("notify::selected", self._on_setting_changed)
        sess_group.add(self.retention_row)

        if self.on_cleanup_sessions:
            clean_row = Adw.ActionRow(
                title=_t("Sitzungsdaten jetzt bereinigen"),
                subtitle=_t("Entfernt abgelaufene oder alle abgeschlossenen Sitzungen."),
            )
            btn_now = Gtk.Button(label=_t("Frist anwenden"), valign=Gtk.Align.CENTER, css_classes=["pill"])
            btn_now.connect("clicked", lambda _b: self.on_cleanup_sessions("retention", self))
            btn_all = Gtk.Button(label=_t("Alle löschen"), valign=Gtk.Align.CENTER, css_classes=["pill", "destructive-action"])
            btn_all.connect("clicked", lambda _b: self.on_cleanup_sessions("all", self))
            clean_row.add_suffix(btn_now)
            clean_row.add_suffix(btn_all)
            sess_group.add(clean_row)

        self.dont_save_cust_row = Adw.SwitchRow(
            title=_t("Keine Kundendaten-Historie speichern"),
            subtitle=_t("Verhindert die lokale Schnellauswahl-Liste vergangener Kunden."),
        )
        self.dont_save_cust_row.set_active(bool(self.settings.get("dont_save_customers", False)))
        self.dont_save_cust_row.connect("notify::active", self._on_setting_changed)
        sess_group.add(self.dont_save_cust_row)
        page.add(sess_group)

        volt_group = Adw.PreferencesGroup(
            title=_t("Bordnetzspannung &amp; Kalibrierung"),
            description=_t("Schützt Steuergeräte bei schwacher Batterie und gleicht ungenaue Adapter-Messwerte aus."),
        )
        self.volt_green_row = Adw.SpinRow.new_with_range(11.4, 13.2, 0.1)
        self.volt_green_row.set_title(_t("Header-Voltmeter Grün ab (Volt)"))
        self.volt_green_row.set_subtitle(_t("Darunter wird die Spannungsanzeige oben links gelb/rot markiert."))
        self.volt_green_row.set_digits(1)
        self.volt_green_row.set_value(float(self.settings.get("volt_green_v", 12.0)))
        self.volt_green_row.connect("notify::value", self._on_setting_changed)
        volt_group.add(self.volt_green_row)

        self.volt_warn_row = Adw.SpinRow.new_with_range(10.0, 12.2, 0.1)
        self.volt_warn_row.set_title(_t("Kritische Watchdog-Warnung unter (Volt)"))
        self.volt_warn_row.set_subtitle(_t("Blendet automatisch eine Sicherheitswarnung bei Unterspannung ein."))
        self.volt_warn_row.set_digits(1)
        self.volt_warn_row.set_value(float(self.settings.get("volt_warn_v", 11.0)))
        self.volt_warn_row.connect("notify::value", self._on_setting_changed)
        volt_group.add(self.volt_warn_row)

        self.volt_offset_row = Adw.SpinRow.new_with_range(-2.0, 2.0, 0.05)
        self.volt_offset_row.set_title(_t("Adapter-Spannungskorrektur / Offset (V)"))
        self.volt_offset_row.set_subtitle(_t("Gleicht ungenaue Clone-Voltmeter aus (z. B. +0,50 V)."))
        self.volt_offset_row.set_digits(2)
        self.volt_offset_row.set_value(float(self.settings.get("volt_offset_v", 0.0)))
        self.volt_offset_row.connect("notify::value", self._on_setting_changed)
        volt_group.add(self.volt_offset_row)

        page.add(volt_group)

        log_group = Adw.PreferencesGroup(title=_t("Diagnose-Log &amp; Community-Anonymisierung"))
        self.hide_poll_row = Adw.SwitchRow(
            title=_t("Live-Polling im Diagnose-Log ausblenden"),
            subtitle=_t("Hält das Log übersichtlich, indem periodische Live-Anfragen gefiltert werden."),
        )
        self.hide_poll_row.set_active(bool(self.settings.get("hide_polling_default", True)))
        self.hide_poll_row.connect("notify::active", self._on_setting_changed)
        log_group.add(self.hide_poll_row)

        self.ask_anon_row = Adw.SwitchRow(
            title=_t("Beim Exportieren oder Kopieren eines Logs nachfragen"),
            subtitle=_t("Zeigt den Dialog 'Log anonymisieren?' mit Auswahl &amp; Prüfung auf Hex-FINs."),
        )
        self.ask_anon_row.set_active(bool(self.settings.get("ask_log_anonymize", True)))
        self.ask_anon_row.connect("notify::active", self._on_setting_changed)
        log_group.add(self.ask_anon_row)

        self.redact_logs_row = Adw.SwitchRow(
            title=_t("Logs standardmäßig anonymisieren (FIN/Hex-FIN, MAC, Adapter)"),
            subtitle=_t("Lässt Teilenummern, Softwarestände und Antwortzeiten für Plugins erhalten."),
        )
        self.redact_logs_row.set_active(bool(self.settings.get("redact_community_logs", True)))
        self.redact_logs_row.connect("notify::active", self._on_setting_changed)
        log_group.add(self.redact_logs_row)
        page.add(log_group)

        self.add(page)

    def _build_language_theme_page(self):
        page = Adw.PreferencesPage(
            title=_t("Design, Einheiten & Entwickler"),
            icon_name="preferences-desktop-locale-symbolic",
        )

        theme_group = Adw.PreferencesGroup(title=_t("Erscheinungsbild &amp; Einheiten"))
        self.theme_row = Adw.ComboRow(
            title=_t("Erscheinungsbild"),
            subtitle=_t("Wechselt sofort zwischen Systemvorgabe, hellem und dunklem Design."),
        )
        self.theme_codes = ["system", "light", "dark"]
        self.theme_row.set_model(Gtk.StringList.new([_t("Systemstandard"), _t("Hell"), _t("Dunkel")]))
        cur_theme = self.settings.get("theme", "system")
        self.theme_row.set_selected(self.theme_codes.index(cur_theme) if cur_theme in self.theme_codes else 0)
        self.theme_row.connect("notify::selected", self._on_setting_changed)
        theme_group.add(self.theme_row)

        self.unit_row = Adw.ComboRow(
            title=_t("Einheitensystem (Dashboard, CSV &amp; Berichte)"),
            subtitle=_t("Rechnet Werte automatisch zwischen Metrisch und Imperial um."),
        )
        self.unit_codes = [c for c, _lbl in UNIT_SYSTEMS]
        self.unit_row.set_model(Gtk.StringList.new([_t(lbl) for _c, lbl in UNIT_SYSTEMS]))
        cur_u = self.settings.get("unit_system", "metric")
        self.unit_row.set_selected(self.unit_codes.index(cur_u) if cur_u in self.unit_codes else 0)
        self.unit_row.connect("notify::selected", self._on_setting_changed)
        theme_group.add(self.unit_row)

        self.lang_row = Adw.ComboRow(
            title=_t("App-Sprache / Language"),
            subtitle=_t("Wird beim nächsten Start für die gesamte Oberfläche aktiv."),
        )
        self.lang_codes = [c for c, _lbl in SUPPORTED_LANGUAGES]
        self.lang_row.set_model(Gtk.StringList.new([lbl for _c, lbl in SUPPORTED_LANGUAGES]))
        cur_lang = self.settings.get("language", "system")
        self.lang_row.set_selected(self.lang_codes.index(cur_lang) if cur_lang in self.lang_codes else 0)
        self.lang_row.connect("notify::selected", self._on_setting_changed)
        theme_group.add(self.lang_row)

        stats = get_translation_stats()
        self.lang_status_row = Adw.ActionRow(
            title=_t("Englische Übersetzung (en.json)"),
            subtitle=_t('{0} von {1} Texten übersetzt', stats['translated_keys'], stats['total_keys']),
        )
        self.lang_status_row.add_prefix(Gtk.Image.new_from_icon_name("preferences-desktop-locale-symbolic"))
        theme_group.add(self.lang_status_row)
        page.add(theme_group)


        dev_group = Adw.PreferencesGroup(
            title=_t("Entwickleroptionen"),
            description=_t("Optionale Test- und Entwicklerfunktionen — im normalen Werkstattbetrieb ausgeblendet."),
        )
        self.dev_demo_row = Adw.SwitchRow(
            title=_t("Demo-Modus anzeigen"),
            subtitle=_t("Blendet den virtuellen Fahrzeug-Simulator (Demo-Adapter) auf der Verbindungsseite ein."),
        )
        self.dev_demo_row.set_active(bool(self.settings.get("developer_demo_mode", False)))
        self.dev_demo_row.connect("notify::active", self._on_setting_changed)
        dev_group.add(self.dev_demo_row)

        self.show_exp_plugins_row = Adw.SwitchRow(
            title=_t("Experimentelle Stellglied-Plugins anzeigen"),
            subtitle=_t("Zeigt unbestätigte Stellgliedtests ohne Fahrzeugbeleg (weiterhin mit Schutzprüfung)."),
        )
        self.show_exp_plugins_row.set_active(bool(self.settings.get("show_experimental_plugins", False)))
        self.show_exp_plugins_row.connect("notify::active", self._on_setting_changed)
        dev_group.add(self.show_exp_plugins_row)
        page.add(dev_group)

        self.add(page)

    def _on_ws_field_changed(self, _widget):
        if self._loading:
            return
        for key, entry in self.ws_entries.items():
            self.workshop[key] = entry.get_text().strip()
        self.store.save_workshop(self.workshop)
        if self.on_workshop_changed:
            self.on_workshop_changed(dict(self.workshop))

    def _on_setting_changed(self, _widget, _pspec=None):
        if self._loading:
            return
        self.settings["show_workshop_in_pdf"] = self.show_ws_pdf_row.get_active()
        self.settings["auto_save_job_on_close"] = self.auto_save_row.get_active()
        self.settings["vin_in_names"] = self.VIN_NAME_CODES[self.vin_name_row.get_selected()]
        self.settings["auto_save_dtc_report"] = self.auto_save_dtc_row.get_active()
        self.settings["auto_save_dtc_format"] = self.DTC_FMT_CODES[self.auto_save_dtc_fmt_row.get_selected()]
        self.settings["csv_print_mode"] = self.CSV_MODE_CODES[self.csv_print_mode_row.get_selected()]
        self.settings["time_axis_unit"] = self.TIME_UNIT_CODES[self.time_unit_row.get_selected()]
        self.settings["session_retention"] = self.RETENTION_CODES[self.retention_row.get_selected()]
        self.settings["dont_save_customers"] = self.dont_save_cust_row.get_active()
        self.settings["volt_green_v"] = round(float(self.volt_green_row.get_value()), 1)
        self.settings["volt_warn_v"] = round(float(self.volt_warn_row.get_value()), 1)
        self.settings["volt_offset_v"] = round(float(self.volt_offset_row.get_value()), 2)
        self.settings["developer_demo_mode"] = self.dev_demo_row.get_active()
        self.settings["show_experimental_plugins"] = self.show_exp_plugins_row.get_active()
        self.settings["hide_polling_default"] = self.hide_poll_row.get_active()
        self.settings["ask_log_anonymize"] = self.ask_anon_row.get_active()
        self.settings["redact_community_logs"] = self.redact_logs_row.get_active()
        self.settings["theme"] = self.theme_codes[self.theme_row.get_selected()]
        self.settings["unit_system"] = self.unit_codes[self.unit_row.get_selected()]
        self.settings["language"] = self.lang_codes[self.lang_row.get_selected()]

        self.store.save_settings(self.settings)
        if self.on_settings_changed:
            self.on_settings_changed(dict(self.settings))

    def _on_pick_export_dir(self, _btn):
        dialog = Gtk.FileDialog(title=_t("Ergebnis- & Exportordner wählen"))
        cur = self.store.get_default_export_dir(self.settings)
        if os.path.isdir(cur):
            dialog.set_initial_folder(Gio.File.new_for_path(cur))
        dialog.select_folder(self.parent_win, None, self._on_pick_export_dir_finish)

    def _on_pick_export_dir_finish(self, dialog, result):
        try:
            gfile = dialog.select_folder_finish(result)
            if not gfile:
                return
            path = gfile.get_path()
            if path:
                self.settings["export_dir"] = path
                self.export_dir_row.set_subtitle(_esc(path))
                self.store.save_settings(self.settings)
                if self.on_settings_changed:
                    self.on_settings_changed(dict(self.settings))
        except GLib.Error:
            pass

    def _on_reset_export_dir(self, _btn):
        self.settings["export_dir"] = ""
        self.export_dir_row.set_subtitle(_esc(self.store.get_default_export_dir(self.settings)))
        self.store.save_settings(self.settings)
        if self.on_settings_changed:
            self.on_settings_changed(dict(self.settings))

    def _on_open_archive_clicked(self, _btn):
        self.close()
        if self.on_open_archive:
            GLib.idle_add(self.on_open_archive)


class JobArchiveDialog(Adw.Dialog):
    """Übersicht aller lokal gespeicherten Werkstatt-Aufträge mit Suche, Laden & PDF-Nachdruck."""

    def __init__(
        self,
        parent_win,
        store,
        on_load_job,
        on_print_job,
        on_save_current,
        on_new_job,
    ):
        super().__init__(title=_t("Gespeicherte Aufträge"), content_width=720, content_height=620)
        self.parent_win = parent_win
        self.store = store
        self.on_load_job = on_load_job
        self.on_print_job = on_print_job
        self.on_save_current = on_save_current
        self.on_new_job = on_new_job
        self.jobs = []

        toolbar = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        hb.set_show_end_title_buttons(True)

        new_btn = Gtk.Button(label=_t("Neuer Auftrag"))
        new_btn.add_css_class("pill")
        new_btn.connect("clicked", self._handle_new_job)
        hb.pack_start(new_btn)

        save_btn = Gtk.Button(label=_t("Aktuellen speichern"))
        save_btn.add_css_class("pill")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._handle_save_current)
        hb.pack_end(save_btn)
        toolbar.add_top_bar(hb)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(16); outer.set_margin_bottom(16)
        outer.set_margin_start(16); outer.set_margin_end(16)

        self.search_entry = Gtk.SearchEntry(placeholder_text=_t("Suchen nach Kunde, Kennzeichen, VIN oder Notiz…"))
        self.search_entry.connect("search-changed", lambda _e: self._render_list())
        outer.append(self.search_entry)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_overlay_scrolling(False)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.list_box.set_margin_end(8)
        scroll.set_child(self.list_box)
        outer.append(scroll)

        toolbar.set_content(outer)
        self.set_child(toolbar)
        self._reload_jobs()

    def _reload_jobs(self):
        self.jobs = self.store.list_jobs()
        self._render_list()

    def _render_list(self):
        for child in list(self.list_box):
            self.list_box.remove(child)

        query = self.search_entry.get_text().strip().lower()
        filtered = []
        for job in self.jobs:
            cust = job.get("customer") or {}
            veh = job.get("vehicle_info") or {}
            haystack = " ".join([
                cust.get("name", ""),
                cust.get("plate", ""),
                cust.get("city", ""),
                cust.get("vehicle", ""),
                veh.get("vin", ""),
                job.get("work_note", ""),
            ]).lower()
            if not query or query in haystack:
                filtered.append(job)

        if not filtered:
            self.list_box.append(Adw.StatusPage(
                icon_name="document-open-recent-symbolic",
                title=_t("Keine Aufträge gefunden"),
                description=_t("Speichere einen Auftrag über 'Aktuellen speichern'."),
            ))
            return

        group = Adw.PreferencesGroup(title=_t('{0} gespeicherte(r) Auftrag/Aufträge', len(filtered)))
        for job in filtered:
            cust = job.get("customer") or {}
            veh = job.get("vehicle_info") or {}
            plate = cust.get("plate", "").strip()
            name = cust.get("name", "").strip()
            vmodel = cust.get("vehicle", "").strip()
            vin = veh.get("vin", "").strip()

            title_parts = [p for p in (plate, name, vmodel) if p]
            title_txt = " — ".join(title_parts) if title_parts else _t('Auftrag {0}', job['id'])

            ts_raw = job.get("updated_at") or job.get("created_at") or ""
            try:
                ts_fmt = datetime.datetime.fromisoformat(ts_raw).strftime("%d.%m.%Y %H:%M")
            except Exception:
                ts_fmt = ts_raw
            sub_parts = [ts_fmt]
            if vin and _t("Nicht verfügbar") not in vin:
                sub_parts.append(_t('FIN: {0}', vin))
            if job.get("duration_text"):
                sub_parts.append(_t('Dauer: {0}', localize_duration_text(str(job['duration_text']))))
            vmin, vmax = job.get("volt_min_v"), job.get("volt_max_v")
            if isinstance(vmin, (int, float)) and isinstance(vmax, (int, float)):
                sub_parts.append(f"{vmin:.1f}–{vmax:.1f} V")
            if job.get("status"):
                status = str(job["status"])
                localized_status = _t(status)
                sub_parts.append(localized_status if localized_status != status else status.capitalize())
            if job.get("work_note"):
                sub_parts.append(job["work_note"].replace("\n", " ")[:48])

            row = Adw.ActionRow(title=_esc(title_txt), subtitle=_esc(" • ".join(sub_parts)))
            load_btn = Gtk.Button(label=_t("Laden"))
            load_btn.set_valign(Gtk.Align.CENTER)
            load_btn.add_css_class("pill")
            load_btn.add_css_class("suggested-action")
            load_btn.connect("clicked", lambda _b, j=job: self._handle_load(j))
            row.add_suffix(load_btn)

            pdf_btn = Gtk.Button(icon_name="printer-symbolic")
            pdf_btn.set_valign(Gtk.Align.CENTER)
            pdf_btn.add_css_class("flat")
            pdf_btn.set_tooltip_text(_t("Auftragszusammenfassung als PDF"))
            pdf_btn.connect("clicked", lambda _b, j=job: self.on_print_job(j))
            row.add_suffix(pdf_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.add_css_class("flat")
            del_btn.set_tooltip_text(_t("Auftrag löschen"))
            del_btn.connect("clicked", lambda _b, j=job: self._confirm_delete(j))
            row.add_suffix(del_btn)
            group.add(row)
        self.list_box.append(group)

    def _handle_load(self, job: dict):
        self.close()
        if self.on_load_job:
            self.on_load_job(job)

    def _handle_save_current(self, _btn):
        if self.on_save_current:
            self.on_save_current()
        self._reload_jobs()

    def _handle_new_job(self, _btn):
        self.close()
        if self.on_new_job:
            self.on_new_job()

    def _confirm_delete(self, job: dict):
        dlg = Adw.AlertDialog(
            heading=_t("Gespeicherten Auftrag löschen?"),
            body=_t("Der Auftrag wird unwiderruflich aus dem lokalen Archiv entfernt."),
        )
        dlg.add_response("cancel", _t("Abbrechen"))
        dlg.add_response("delete", _t("Löschen"))
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: (self.store.delete_job(job["id"]), self._reload_jobs()) if r == "delete" else None)
        dlg.present(self.parent_win)
