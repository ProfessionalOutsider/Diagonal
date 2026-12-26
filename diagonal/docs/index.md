# Diagonal

**Welcome to Diagonal!**

Diagonal is an experimental vehicle-diagnostics application for Linux. It reads OBD-II/UDS data through compatible ELM327, STN, vLinker, and OBDLink adapters and displays it in a GTK4/libadwaita interface.

<p align="center">
  <img src="images/diagonal-logo.png" alt="Diagonal logo" width="96">
</p>

![Diagonal window](images/diagonal-window.png)

## Tabs at a glance

| Tab | What it does |
| :--- | :--- |
| **Connection** | Select an adapter and protocol, test the connection, or start demo mode. |
| **Vehicle** | Enter or verify vehicle/VIN details and manage the diagnostic session. |
| **ECUs** | Read ECU identification and diagnostic data, if supported. |
| **Faults** | Read trouble codes; clearing them requires the applicable safety checks. |
| **Dashboard** | View live values and drive recordings. |
| **Log** | View diagnostic messages and save or export logs. |

## New here?

Start with [Getting started](erste-schritte.md). Before connecting to a vehicle, please read the [safety notes](sicherheit.md).

## Safety and privacy

Diagonal starts in **Read-Only** mode. Active functions require explicit approval; coding writes (`2E`/`3B`) are disabled in this version. Data is stored locally; the application itself has no cloud service or telemetry.

> **Beta / development:** Diagonal is being prepared for public release. Supported functions depend on the vehicle, adapter, and ECU. Please start in **Read-Only** mode.

## More documentation

- [Installation and adapters](installation.md)
- [Safety (fail-closed)](sicherheit.md)
- [Creating plugins](plugins.md)
