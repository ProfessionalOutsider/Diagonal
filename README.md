<div align="center">
  <img src="blueobd/icons/io.github.ProfessionalOutsider.BlueOBD.png" alt="BlueOBD logo" width="128"/>
  <h1>BlueOBD – Offline Vehicle Diagnostics for Linux</h1>
</div>

> **Status: Beta**  
> This repository is being prepared for its first public beta release. GitHub Actions (automated CI tests) and the live GitHub Pages documentation will go active once the repository is switched to **Public**.

> **Transparency Note – Built with AI Assistance**  
> Large parts of BlueOBD's codebase, GTK4 UI implementation, test suite, and documentation were developed **with AI assistance**, guided by human vehicle diagnostics experience, architecture decisions, and manual hardware checks. Always start in the default **Read-Only** mode and review safety-relevant logic before connecting to a live vehicle.

**BlueOBD v1.0.0** is an open-source GTK4 / Libadwaita OBD-II, CAN, UDS, and KWP2000 diagnostic suite for Linux (`GPL-3.0-or-later`).
Works 100% offline with ELM327 / STN / vLinker / OBDLink adapters over Bluetooth RFCOMM, USB-Serial, and WiFi TCP.

- **Bilingual UI (German & English):** Automatic Linux locale detection (`LC_ALL` / `LANG`) plus in-app switcher (`src/i18n/en.json`), activated on next launch.
- **Documentation & Project Page:** <https://professionaloutsider.github.io/BlueOBD/> (MkDocs source in [`blueobd/docs/`](blueobd/docs/index.md)).

---

## Features (`v1.0.0`)

- **Universal OBD-II & DTCs:** Live PID dashboard, Readiness monitors, DTC reading & clearing, Freeze Frame data.
- **CSV Drive Recording & Offline Viewer:** Live PID recording, interactive non-jumping crosshair (`Fadenkreuz`) toggle, time-axis switch (`s` / `min`), and A4 PDF report export.
- **Plugin-Free Base Release:** BlueOBD `v1.0.0` intentionally ships **without proprietary or vehicle-specific plugins**. External JSON/ZIP ECU plugins can be validated offline with `tools/blueobd_lint.py` before import.
- **Fail-Closed Safety Architecture:** Starts in read-only mode; actuator actions verify live VIN, green battery voltage, and `0 km/h` speed with mandatory session reset in `finally`. Coding writes (`2E`/`3B`) are disabled in `v1.0.0`.
- **Privacy by Default:** Local session archive with configurable retention and optional plaintext/hex-VIN + MAC redaction for community log exports.

---

## Repository Structure

```text
blueobd/                  # Complete BlueOBD v1.0.0 application source, Flatpak manifest & tests
├── src/                 # GTK4 / Libadwaita UI, OBD-II/UDS/GMLAN protocol, transport & i18n
├── tests/               # 47 automated unit, security, privacy, Flatpak & i18n tests
├── tools/blueobd_lint.py # Offline plugin schema & replay-fixture verifier
├── docs/                # MkDocs documentation (German)
└── build.sh             # Builds, installs & exports ./dist/blueobd.flatpak
```

---

## Quick Start (Flatpak)

```bash
cd blueobd
./build.sh
flatpak run io.github.ProfessionalOutsider.BlueOBD
```

### Automated Flatpak Releases

Pushing a version tag (e.g. `git tag v1.0.0 && git push origin v1.0.0`) triggers [`.github/workflows/release.yml`](.github/workflows/release.yml): it builds the Flatpak on GitHub Actions and opens a **draft release** with the installable `blueobd-<version>.flatpak` bundle attached. The build can also be started manually via **Actions → Flatpak Release → Run workflow**.

### Run Tests & Plugin Linter

```bash
cd blueobd
python3 -m unittest discover -s tests -v
python3 tools/blueobd_lint.py --replay tests/fixtures
```

---

## Documentation Setup (GitHub Pages)

Once the repository is public, [`.github/workflows/docs.yml`](.github/workflows/docs.yml) builds [`blueobd/mkdocs.yml`](blueobd/mkdocs.yml) automatically on push to `main`:

1. Open **Settings → Pages** in your GitHub repository.
2. Set **Source** to **GitHub Actions**.
3. The documentation site will publish to `https://professionaloutsider.github.io/BlueOBD/`.
