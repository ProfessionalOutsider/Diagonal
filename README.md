<div align="center">
  <img src="diagonal/icons/io.github.ProfessionalOutsider.Diagonal.png" alt="Diagonal logo" width="128"/>
  <h1>Diagonal – Offline Vehicle Diagnostics for Linux</h1>
</div>

> **Status: Beta**  
> This repository is being prepared for its first public beta release. GitHub Actions (automated CI tests) and the live GitHub Pages documentation will go active once the repository is switched to **Public**.

> **Transparency Note – Built with AI Assistance**  
> Large parts of Diagonal's codebase, GTK4 UI implementation, test suite, and documentation were developed **with AI assistance**, guided by human vehicle diagnostics experience, architecture decisions, and manual hardware checks. Always start in the default **Read-Only** mode and review safety-relevant logic before connecting to a live vehicle.

**Diagonal v1.1.0** is an open-source GTK4 / Libadwaita OBD-II, CAN, UDS, and KWP2000 diagnostic suite for Linux (`GPL-3.0-or-later`).
Works 100% offline with ELM327 / STN / vLinker / OBDLink adapters over Bluetooth RFCOMM, USB-Serial, and WiFi TCP.

- **Bilingual UI (German & English):** Automatic Linux locale detection (`LC_ALL` / `LANG`) plus in-app switcher (`src/i18n/en.json`), activated on next launch.
- **Documentation & Project Page:** <https://professionaloutsider.github.io/Diagonal/> (MkDocs source in [`diagonal/docs/`](diagonal/docs/index.md)).

---

## Features (`v1.1.0`)

- **Universal OBD-II & DTCs:** Live PID dashboard, Readiness monitors, DTC reading & clearing, Freeze Frame data.
- **CSV Drive Recording & Offline Viewer:** Live PID recording, interactive non-jumping crosshair (`Fadenkreuz`) toggle, time-axis switch (`s` / `min`), and A4 PDF report export.
- **Plugin-Free Base Release:** Diagonal `v1.1.0` intentionally ships **without proprietary or vehicle-specific plugins**. External JSON/ZIP ECU plugins can be validated offline with `tools/diagonal_lint.py` before import.
- **Fail-Closed Safety Architecture:** Starts in read-only mode; actuator actions verify live VIN, green battery voltage, and `0 km/h` speed with mandatory session reset in `finally`. Coding writes (`2E`/`3B`) are disabled in `v1.1.0`.
- **Privacy by Default:** Local session archive with configurable retention and optional plaintext/hex-VIN + MAC redaction for community log exports.

---

## Repository Structure

```text
diagonal/                  # Complete Diagonal v1.1.0 application source, Flatpak manifest & tests
├── src/                 # GTK4 / Libadwaita UI, OBD-II/UDS/GMLAN protocol, transport & i18n
├── tests/               # 50 automated unit, security, privacy, Flatpak & i18n tests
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

Pushing a version tag (e.g. `git tag v1.1.0 && git push origin v1.1.0`) triggers [`.github/workflows/release.yml`](.github/workflows/release.yml): it builds the Flatpak on GitHub Actions and opens a **draft release** with the installable `diagonal-<version>.flatpak` bundle attached. The build can also be started manually via **Actions → Flatpak Release → Run workflow**.

### Run Tests & Plugin Linter

```bash
cd diagonal
python3 -m unittest discover -s tests -v
python3 tools/diagonal_lint.py --replay tests/fixtures
```

---

## Documentation Setup (GitHub Pages)

Once the repository is public, [`.github/workflows/docs.yml`](.github/workflows/docs.yml) builds [`diagonal/mkdocs.yml`](diagonal/mkdocs.yml) automatically on push to `main`:

1. Open **Settings → Pages** in your GitHub repository.
2. Set **Source** to **GitHub Actions**.
3. The documentation site will publish to `https://professionaloutsider.github.io/Diagonal/`.
