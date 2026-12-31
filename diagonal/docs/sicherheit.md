# Safety (Fail-Closed)

Writing diagnostics can, in the worst case, lock ECUs or disturb safety-relevant systems. Diagonal therefore uses a **fail-closed design**: when in doubt, it blocks rather than sending blindly.

## Safeguards at a glance

| Layer | Safeguard |
| :--- | :--- |
| **Default mode** | At startup, **Read-Only** is always active — active commands and actuator tests are blocked. |
| **Blocked services** | Security-critical UDS services (`27` SecurityAccess, `34`–`38` Upload/Download, `3D` WriteMemoryByAddress) and plugin `AT`/`ST` manipulations are blocked. |
| **Critical routines** | UDS routines matching `31 xx FF xx` are discarded. |
| **Coding** | Write commands (`2E`/`3B`) are disabled in this version in both the plugin runner and the raw-command terminal. |
| **Actuator approval** | Before every active action, Diagonal checks live from the vehicle: the verified VIN and plugin vehicle match must agree, battery voltage must be in the green range (no estimate), and speed must be exactly `0 km/h`. Interactive raw commands are blocked; DTC clearing goes through the same checks. |
| **Clean shutdown** | Actuator/routine actions require a `stop_cmd` unless `allow_without_stop` is explicitly set. A `finally` block sends the reset and restores the session (`TesterPresent`/standard session) afterward. |
| **Filesystem & exports** | Transport commands allow only ASCII without control characters (`< 0x20`/`0x7F`); exports (PDF, CSV, logs) and plugin deletions block symlinks and path escapes. |

## Passive Bus-Monitor (`ATMA`)

The Log tab includes an amber **Bus-Monitor** button that replaces the earlier read-only listen mode. It pauses live polling, watchdog checks, fault reads, and raw commands, checks whether the adapter confirms hardware silent mode (`AT CSM 1`), and captures raw CAN frames using ELM327 `ATMA` with selectable hardware filter presets (`700 / 700` diagnostic default, custom mask/filter, or unfiltered).

- **Honest silent-mode reporting:** Not all ELM327-compatible adapters support `AT CSM 1`; the status strip displays whether silent mode was confirmed or whether the adapter may still send CAN ACKs.
- **Privacy note:** Raw CAN captures (`.pcap` with `LINKTYPE_CAN_SOCKETCAN` / DLT 227 or `candump -L` `.log`) can contain VIN bytes and cannot be reliably anonymized automatically. Exports are always clearly marked `_UNANON` and saved without VINs in the filename. An active session is saved before monitoring starts.

## Flatpak sandbox & permissions

The Flatpak sandbox is kept as narrow as possible; two permissions are intentionally required:

| Permission | Reason |
| :--- | :--- |
| `--share=network` | WiFi/TCP adapters (ELM327 Wi-Fi, vLinker). Bluetooth itself uses `--allow=bluetooth` and `--system-talk-name=org.bluez` and does not need network access. |
| `--device=all` | USB serial adapters (`/dev/ttyUSB*`, `/dev/ttyACM*`). |

Diagonal itself has no telemetry. Flatpak updates use the repository configured by the user; the optional beta repository is signed. External plugins are responsible for their own behavior. Users of Bluetooth only can remove the two lines in `io.github.ProfessionalOutsider.Diagonal.yml` before building; Bluetooth and the demo modes then work without them.

## Privacy & anonymization

When exporting diagnostic logs, Diagonal optionally offers **community anonymization**:

- Plaintext VINs and hex-encoded multi-frame VINs (for example `49 02 01 ...` or `62 F1 90 ...`) are redacted.
- MAC addresses and custom adapter names are also masked.

> **Disclaimer:** Diagonal is provided "as is," without warranty. Use it at your own risk; the authors accept no liability for damage resulting from its use. Always back up your data and start in **Read-Only** mode.
