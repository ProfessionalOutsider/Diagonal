# Sicherheit (Fail-Closed)

Schreibende Diagnosen können im ungünstigsten Fall Steuergeräte sperren oder sicherheitsrelevante Systeme stören. Diagonal verfolgt daher konsequent ein **Fail-Closed-Design**: Im Zweifel wird lieber blockiert als blind gesendet.

---

## Schutzmechanismen im Überblick

| Ebene | Schutzmaßnahme |
| :--- | :--- |
| **Standardmodus** | Beim Start ist immer **Nur lesend** aktiv — alle aktiven Befehle und Stellgliedtests sind gesperrt. |
| **Gesperrte Dienste** | Sicherheitskritische UDS-Dienste (`27` SecurityAccess, `34`–`38` Upload/Download, `3D` WriteMemoryByAddress) und `AT`/`ST`-Manipulationen aus Plugins werden hart blockiert. |
| **Kritische Routinen** | UDS-Routinen nach dem Muster `31 xx FF xx` werden pauschal verworfen. |
| **Codierung (`v1.0.3`)** | Schreibbefehle (`2E` / `3B`) sind im Release `1.0.3` sowohl im Plugin-Runner als auch im Rohbefehl-Terminal deaktiviert. |
| **Stellglied-Freigabe** | Vor jeder aktiven Aktion prüft Diagonal **live** vom Fahrzeug: verifizierte FIN und Plugin-Fahrzeugabgleich stimmen überein, Bordnetzspannung liegt im grünen Bereich (keine Schätzung) und Geschwindigkeit ist exakt `0 km/h`. Interaktive Rohbefehle sind gesperrt; DTC-Löschen durchläuft dieselbe Prüfung. |
| **Sauberer Abbruch** | Für Stellglied-/Routinenaktionen ist ein `stop_cmd` erforderlich, sofern nicht ausdrücklich `allow_without_stop` gesetzt ist. Ein `finally`-Block sendet den Reset und setzt die Sitzung (`TesterPresent` / Standard-Session) danach zurück. |
| **Dateisystem & Export** | Transport-Befehle erlauben nur ASCII ohne Steuerzeichen (`< 0x20` / `0x7F`); Exporte (PDF, CSV, Logs) und Plugin-Löschungen blockieren Symlinks und Pfadausbrüche. |

## Flatpak-Sandbox & Berechtigungen

Die Flatpak-Sandbox ist so knapp wie möglich gehalten; zwei Berechtigungen sind bewusst erforderlich:

| Berechtigung | Grund |
| :--- | :--- |
| `--share=network` | WiFi/TCP-Adapter (ELM327-WLAN, vLinker). Bluetooth selbst nutzt `--allow=bluetooth` + `--system-talk-name=org.bluez` und braucht kein Netzwerk. |
| `--device=all` | Serielle USB-Adapter (`/dev/ttyUSB*`, `/dev/ttyACM*`). |

Weder die App noch ein Plugin kann damit auf Fahrzeugdaten im Internet zugreifen: Diagonal arbeitet ausschließlich lokal, es gibt keine Telemetrie und keine Update-Server. Wer nur Bluetooth nutzt, kann die beiden Zeilen in `io.github.ProfessionalOutsider.Diagonal.yml` vor dem Bauen entfernen — Bluetooth und die Demo-Modi funktionieren dann vollständig.

## Datenschutz & Anonymisierung

Beim Export von Diagnose-Logs bietet Diagonal optional die **Community-Anonymisierung**:
- Klartext-FINs und auch **hex-codierte Multi-Frame-FINs** (z. B. `49 02 01 ...` oder `62 F1 90 ...`) werden zuverlässig geschwärzt.
- MAC-Adressen und benutzerdefinierte Adapter-Namen werden ebenfalls maskiert.
