# Diagonal

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics application for Linux. It provides a GTK4/libadwaita interface for reading diagnostic data through compatible ELM327, STN, vLinker, and OBDLink adapters.

<p align="center">
  <img src="icons/io.github.ProfessionalOutsider.Diagonal.png" alt="Diagonal logo" width="96">
</p>

![Diagonal window](docs/images/diagonal-window.png)

> **Status: Still in Work (Beta).** The project is being prepared for public release. Development has used AI assistance; always start in **Read-Only** mode and review the [safety documentation](docs/sicherheit.md) before connecting to a vehicle.

## What it can do

- Explore live data and diagnostic trouble codes
- Record drives to CSV and revisit them offline
- Create PDF reports
- Import external diagnostic plugins as JSON or ZIP

## New here?

Start with the [getting started guide](docs/erste-schritte.md), then read the [safety notes](docs/sicherheit.md) before connecting a vehicle.

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally; the application itself has no cloud service or telemetry.

**Documentation & Project Page:** <https://professionaloutsider.github.io/Diagonal/> (source in `docs/` + `mkdocs.yml`).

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
