# Diagonal

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics app for Linux. It provides a GTK4/libadwaita interface for compatible ELM327, STN, vLinker, and OBDLink adapters. Features depend on your vehicle, adapter, and ECU.

<p align="center">
  <img src="icons/io.github.ProfessionalOutsider.Diagonal.png" alt="Diagonal logo" width="96">
</p>

![Diagonal window](docs/images/diagonal-window.png)

> **Status: Still in Work (Beta).** Development has used AI assistance. Always start in **Read-Only** mode and review the [safety documentation](docs/sicherheit.md) before connecting to a vehicle.

## A quick look

- View live data and trouble codes
- Save drives as CSV and review them offline
- Create PDF reports
- Import external community plugins as JSON or ZIP (not bundled)

## New here?

Start with the [getting started guide](docs/erste-schritte.md), then read the [safety notes](docs/sicherheit.md) before connecting a vehicle.

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally.

> **Disclaimer:** Diagonal is provided "as is," without warranty. Use it at your own risk; to the extent permitted by law, the authors are not liable for damage resulting from its use. Always back up your data and start in **Read-Only** mode.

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
