# Diagonal

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics app for Linux. It displays diagnostic data from compatible adapters in a GTK4/libadwaita interface. Features depend on your vehicle, adapter, and ECU.

<p align="center">
  <img src="images/diagonal-logo.png" alt="Diagonal logo" width="96">
</p>

![Diagonal window](images/diagonal-window.png)

## Tabs at a glance

| Tab | What it does |
| :--- | :--- |
| **Connection** | Choose an adapter and protocol, or try demo mode. |
| **Vehicle** | Enter vehicle details and manage the session. |
| **ECUs** | View ECU information and diagnostic data. |
| **Faults** | View trouble codes. Clearing requires safety checks. |
| **Dashboard** | View live values and recordings. |
| **Log** | View and export diagnostic logs. |

## New here?

Start with [Getting started](erste-schritte.md). Read the [safety notes](sicherheit.md) before connecting a vehicle.

## Installation & updates

For the beta Flatpak repository, add the source once and install Diagonal:

```bash
flatpak remote-add --user --if-not-exists diagonal-beta https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakrepo
flatpak install --user diagonal-beta io.github.ProfessionalOutsider.Diagonal
```

The [`.flatpakref`](https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakref) sets up the source and app together:

```bash
flatpak install --user https://professionaloutsider.github.io/Diagonal/beta/diagonal-beta.flatpakref
```

Check for updates with `flatpak update` or GNOME Software. See [Beta updates](installation.md#beta-updates-flatpak-repository) for details.

## Safety and privacy

Diagonal starts in **Read-Only** mode. Coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally.

Community plugins are external add-ons and are not included in this repository.

> **Beta / development:** Features and vehicle support vary. Please test carefully in **Read-Only** mode.

> **Disclaimer:** Diagonal is provided "as is," without warranty. Use it at your own risk; the authors accept no liability for damage resulting from its use. Always back up your data and start in **Read-Only** mode.

## More documentation

- [Installation and adapters](installation.md)
- [Safety (fail-closed)](sicherheit.md)
- [Community plugins](plugins.md) — external add-ons, not bundled
