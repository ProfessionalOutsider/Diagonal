# Installation & Adapter

## Flatpak bauen & installieren

Im geklonten Repository reicht ein Aufruf:

```bash
./build.sh
```

Das Skript baut das Paket über `io.github.ProfessionalOutsider.BlueOBD.yml`, installiert es für den aktuellen Benutzer und exportiert zusätzlich ein Bundle nach `./dist/blueobd.flatpak` (optional `./build.sh /ziel/ordner`).

Starten:

```bash
flatpak run io.github.ProfessionalOutsider.BlueOBD
```

---

## Adapter einrichten

### 1. Bluetooth (RFCOMM)
1. OBD-Adapter einmalig regulär über die Linux-/GNOME-Einstellungen koppeln (**Pairing**).
2. In BlueOBD unter **Verbindung → Bluetooth** den Adapter auswählen.
3. BlueOBD fragt gekoppelte Geräte direkt über BlueZ (`Gio` D-Bus) ab.

### 2. USB-Seriell (`/dev/ttyUSB*`, `/dev/ttyACM*`)
Für den Zugriff auf serielle Adapter benötigt dein Benutzerkonto unter Linux in der Regel die Gruppe `dialout`:

```bash
sudo usermod -aG dialout "$USER"
```

Danach einmal ab- und wieder anmelden.

### 3. WiFi TCP
* Gerät mit dem WLAN des Adapters verbinden (häufig `192.168.0.10`, Port `35000`) und Host/Port direkt in BlueOBD unter **Verbindung → WiFi** eintragen.

---

## Unterstützte Adapter-Chipsätze
- Bewährte Chipsätze: **OBDLink / STN11xx / STN21xx**, **vLinker**, originale **ELM327** (`v1.4`+).
- Sehr günstige Klon-Adapter mit fehlerhafter `v2.1`-Firmware melden teils unvollständige Antworten — BlueOBD zeigt Verbindungsqualität und Timing direkt auf der Verbindungsseite an.
