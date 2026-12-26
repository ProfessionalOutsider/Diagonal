<div align="center">
  <img src="diagonal/icons/io.github.ProfessionalOutsider.Diagonal.png" alt="Diagonal logo" width="128"/>
  <h1>Diagonal</h1>
</div>

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics application for Linux. It provides a GTK4/libadwaita interface for reading diagnostic data through compatible ELM327, STN, vLinker, and OBDLink adapters.

![Diagonal window](diagonal/docs/images/diagonal-window.png)

> **Status: Beta / development.** The project is being prepared for public release. Supported functions depend on the vehicle, adapter, and ECU. Development has used AI assistance; always start in **Read-Only** mode and review the [safety documentation](diagonal/docs/sicherheit.md) before connecting to a vehicle.

## What it can do

- Explore live data and diagnostic trouble codes
- Record drives to CSV and revisit them offline
- Create PDF reports
- Import external diagnostic plugins as JSON or ZIP

## New here?

Start with the [getting started guide](diagonal/docs/erste-schritte.md), then read the [safety notes](diagonal/docs/sicherheit.md) before connecting a vehicle.

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally; the application itself has no cloud service or telemetry.

- [Documentation](https://professionaloutsider.github.io/Diagonal/)
- [Installation and adapters](diagonal/docs/installation.md)

---

## Repository Structure

```text
diagonal/                  # Application source, Flatpak manifest & tests
├── src/                 # GTK4 / Libadwaita UI, OBD-II/UDS/GMLAN protocol, transport & i18n
├── tests/               # Unit, security, privacy, Flatpak & i18n tests
├── tools/diagonal_lint.py # Offline plugin schema & replay-fixture verifier
├── docs/                # MkDocs documentation (German)
└── build.sh             # Builds, installs & exports ./dist/diagonal.flatpak
```

---

## Quick Start (Flatpak)

```bash
cd diagonal
./build.sh
flatpak run io.github.ProfessionalOutsider.Diagonal
```

### Automated Flatpak Releases

The [Flatpak Release workflow](.github/workflows/release.yml) builds the bundle on `main` pushes, `v*` tags, and manual runs. It creates a **draft GitHub release**; publishing the draft remains a manual step.

### Run Tests & Plugin Linter

```bash
cd diagonal
python3 -m unittest discover -s tests -v
python3 tools/diagonal_lint.py --replay tests/fixtures
```

---

## Documentation

The MkDocs source is in [`diagonal/docs/`](diagonal/docs/index.md), with configuration in [`diagonal/mkdocs.yml`](diagonal/mkdocs.yml).
