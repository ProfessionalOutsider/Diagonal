# Diagonal

**Freie, 100 % offline nutzbare Fahrzeugdiagnose für Linux** (`GPL-3.0-or-later`) auf Basis von **GTK4 / Libadwaita**.

Diagonal spricht klassische **ELM327 / STN / vLinker / OBDLink**-Adapter über **Bluetooth (RFCOMM)**, **USB-Seriell** und **WiFi TCP** an — ohne Cloud, ohne Telemetrie und im sicheren Standardmodus **„Nur lesend“**.

---

## Überblick (v1.0.3)

- **Zweisprachig (Deutsch & Englisch):** Automatische Spracherkennung über die Linux-Systemsprache (`LC_ALL`/`LANG`), umschaltbar in den Einstellungen (*wird beim nächsten Start aktiv*).
- **Universelles OBD-II-Dashboard:** Live-PIDs, Bereitschaftstests (Readiness), Fehlerspeicher lesen/löschen und Freeze-Frame-Daten.
- **CSV-Messfahrten & PDF-Berichte:** Live-Aufzeichnung, ruhiges Fadenkreuz-Overlay mit Daueranzeige und Ein/Aus-Schalter, Zeitachsen-Umschalter (`s` / `min`) und A4-PDF-Export.
- **Erweiterbar durch externe Plugins:** Diagonal `v1.0.3` wird bewusst **ohne eigene Fahrzeug-Plugins** ausgeliefert. Fahrzeugspezifische Steuergeräte-Definitionen lassen sich separat als JSON oder ZIP importieren und mit `tools/diagonal_lint.py` vorab prüfen.
- **Datenschutz eingebaut:** Lokales Sitzungsarchiv mit wählbarer Aufbewahrung und automatische FIN-/MAC-Schwärzung beim Log-Export.

!!! warning "Hinweis zur Nutzung (Still in Work & KI-gestützte Entwicklung)"
    Diagonal befindet sich aktuell noch aktiv im Aufbau (**Still in Work**). Große Teile des Codes, der GTK4-Oberfläche, der Testsuite und dieser Dokumentation wurden **mit KI-Unterstützung** unter menschlicher Anleitung erstellt. Der Standardmodus ist **Nur lesend** — jegliche Anwendung am Fahrzeug erfolgt auf eigene Verantwortung.

## Weiterführende Seiten

- [Installation & Adapter-Einrichtung](installation.md)
- [Sicherheitskonzept (Fail-Closed)](sicherheit.md)
- [Eigene Diagnose-Plugins erstellen](plugins.md)
