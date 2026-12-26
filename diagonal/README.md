# Diagonal

**Diagonal is an experimental vehicle-diagnostics application for Linux.**

Diagonal reads diagnostic data through compatible ELM327, STN, vLinker, and OBDLink adapters and displays it in a GTK4/libadwaita interface. It is under development; supported functions depend on the vehicle, adapter, and ECU.

![Diagonal window](docs/images/diagonal-window.png)

> **Status: Still in Work (Beta).** Development has used AI assistance. Always start in **Read-Only** mode and review the [safety documentation](docs/sicherheit.md) before connecting to a vehicle.

## What it can do

- View live data and diagnostic trouble codes
- Record drives to CSV and view them offline
- Create PDF reports
- Import external diagnostic plugins as JSON or ZIP

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally; there is no cloud service or telemetry.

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
