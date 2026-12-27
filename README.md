<div align="center">
  <img src="diagonal/icons/io.github.ProfessionalOutsider.Diagonal.png" alt="Diagonal logo" width="128"/>
  <h1>Diagonal</h1>
</div>

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics app for Linux. It provides a GTK4/libadwaita interface for compatible ELM327, STN, vLinker, and OBDLink adapters. Features depend on your vehicle, adapter, and ECU.

![Diagonal window](diagonal/docs/images/diagonal-window.png)

> **Status: Beta / development.** Development has used AI assistance. Always start in **Read-Only** mode and review the [safety documentation](diagonal/docs/sicherheit.md) before connecting to a vehicle.

## A quick look

- View live data and trouble codes
- Save drives as CSV and review them offline
- Create PDF reports
- Import external community plugins as JSON or ZIP (not bundled)

## New here?

Start with the [getting started guide](diagonal/docs/erste-schritte.md), then read the [safety notes](diagonal/docs/sicherheit.md) before connecting a vehicle.

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally.

> **Disclaimer:** Diagonal is provided "as is," without warranty. Use it at your own risk; the authors accept no liability for damage resulting from its use. Always back up your data and start in **Read-Only** mode.

- [Documentation](https://professionaloutsider.github.io/Diagonal/)
- [Installation and adapters](diagonal/docs/installation.md)

---

## Repository Structure

```text
diagonal/                  # Application source, Flatpak manifest & tests
├── src/                 # GTK4 / Libadwaita UI, OBD-II/UDS/GMLAN protocol, transport & i18n
├── tests/               # Unit, security, privacy, Flatpak & i18n tests
├── tools/diagonal_lint.py # Offline plugin schema & replay-fixture verifier
├── docs/                # MkDocs documentation (English)
└── build.sh             # Builds, installs & exports ./dist/diagonal.flatpak
```

---

## Quick Start (Flatpak)

```bash
cd diagonal
./build.sh
flatpak run io.github.ProfessionalOutsider.Diagonal
```

### Beta Flatpak installation & updates

Add the beta repository once, then install Diagonal:

```bash
flatpak remote-add --user --if-not-exists diagonal-beta https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakrepo
flatpak install --user diagonal-beta io.github.ProfessionalOutsider.Diagonal
```

For updates, run `flatpak update`. Alternatively, the [`.flatpakref`](https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakref) sets up the repository and app together:

```bash
flatpak install --user https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakref
```

See [Beta updates](diagonal/docs/installation.md#beta-updates-flatpak-repository) for details.

### Automated Flatpak Releases

The [Flatpak Release workflow](.github/workflows/release.yml) builds bundles only for semantic version tags such as `v1.1.1`; merges to `main` do not create a release. It creates a **draft GitHub release**; publishing the draft remains a manual step. With the beta signing secrets configured, it also packages a signed multi-architecture OSTree repository for GitHub Pages under `/beta/`. See [Beta updates](diagonal/docs/installation.md#beta-updates-flatpak-repository).

### Run Tests & Plugin Linter

```bash
cd diagonal
python3 -m unittest discover -s tests -v
python3 tools/diagonal_lint.py --replay tests/fixtures
```

---

## Documentation

The MkDocs source is in [`diagonal/docs/`](diagonal/docs/index.md), with configuration in [`diagonal/mkdocs.yml`](diagonal/mkdocs.yml).
