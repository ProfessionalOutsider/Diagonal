# Diagonal – Offline Vehicle Diagnostics for Linux

> **Status: Still in Work (Work in Progress / Early Preview)**  
> Actively prepared for public release. GitHub Actions CI & GitHub Pages documentation activate once the repository is switched to **Public**.

> **Built with AI Assistance:** Large parts of Diagonal's codebase, GTK4 UI, automated tests, and documentation were created **with AI assistance** under human direction and vehicle-testing oversight. Always test carefully in **Read-Only** mode first.

**Diagonal v1.1.0** is an open-source GTK4 / Libadwaita OBD-II, CAN, UDS, and KWP2000 diagnostic suite for Linux (`GPL-3.0-or-later`). Works 100% offline with ELM327 / STN / vLinker / OBDLink adapters over Bluetooth RFCOMM, USB-Serial, and WiFi TCP. Includes full **German & English** UI support (`src/i18n/en.json`) with automatic Linux locale detection and in-app language switching (applied on next launch).

**Documentation & Project Page:** <https://professionaloutsider.github.io/Diagonal/> (source in `docs/` + `mkdocs.yml`).

---

## Features

- **Universal OBD-II & DTCs:** Live PID dashboard, Readiness monitors, DTC reading & clearing, Freeze Frame data.
- **CSV Drive Recording & Offline Viewer:** Live PID recording, interactive non-jumping crosshair (`Fadenkreuz`) toggle, time-axis switch (`s` / `min`), A4 PDF report export.
- **Safety-First ECU Plugins:** Diagonal ships **without proprietary or vehicle-specific plugins** (`v1.1.0` is plugin-free). External JSON/ZIP diagnostic plugins can be imported and checked via `tools/diagonal_lint.py` before use.
- **Fail-Closed Architecture:** Read-only mode enabled by default; actuator tests verify live VIN, battery voltage, and 0 km/h speed with mandatory session reset in `finally`. Coding writes (`2E`/`3B`) are disabled in `v1.1.0`.
- **Privacy by Default:** Local session archive and optional VIN/MAC redaction for log exports.

## Build (Flatpak)

```bash
./build.sh
# Exports ./dist/diagonal.flatpak (or pass target dir: ./build.sh ~/Downloads/DIAGNOSE)
```

Run installed Flatpak:

```bash
flatpak run io.github.ProfessionalOutsider.Diagonal
```

## Run Tests & Plugin Linter

```bash
python3 -m unittest discover -s tests -v
python3 tools/diagonal_lint.py --replay tests/fixtures
```

## Flatpak Permissions

- `--share=network` & `--allow=bluetooth`: WiFi TCP adapters and Bluetooth RFCOMM (`AF_BLUETOOTH`).
- `--device=all`: USB-Serial adapters (`/dev/ttyUSB*`, `/dev/ttyACM*`).
- `--system-talk-name=org.bluez`: List paired Bluetooth adapters via BlueZ (`Gio` D-Bus).
- For USB-Serial outside Flatpak/host permissions, your Linux user may need membership in group `dialout` (`sudo usermod -aG dialout $USER`).
