# Creating plugins

The base release intentionally ships **without preinstalled vehicle-specific plugins**. Vehicle-specific ECU definitions (advanced DIDs, custom DTC commands, approved actuator tests) are maintained separately as **JSON files** or **ZIP packages** and imported into the app.

## Minimal example (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "id": "beispiel.motor.basis",
  "name": "Example engine ECU (read-only)",
  "version": "1.0.0",
  "license": "GPL-3.0-or-later",
  "min_app_version": "1.0.0",
  "wmi": ["W0L"],
  "required_bus": "hs_can",
  "protocol": "uds",
  "safety": "read_only",
  "ecus": [
    {
      "id": "ecm",
      "name": "Engine control module (ECM)",
      "tx_id": "7E0",
      "rx_id": "7E8",
      "protocol": "uds",
      "read_dids": [
        { "service": "22", "did": "F1 90", "name": "VIN", "type": "ascii" },
        { "service": "22", "did": "F1 87", "name": "Part number", "type": "ascii" }
      ],
      "uds_dtc_cmd": "19 02 0C"
    }
  ],
  "fixtures": [
    {
      "name": "Basic read test",
      "ecu": "Engine control module (ECM)",
      "responses": {
        "22 F1 87": "7E80E62F18730334C3930363032324745",
        "19 02 0C": "7E8075902FF01710008"
      },
      "expect_dids": { "22 F1 87": "03L906022GE" },
      "expect_dtcs": ["P0171:00"]
    }
  ]
}
```

## Check before import (offline linter)

Every custom plugin can be checked offline without a vehicle using the built-in schema and replay linter:

```bash
python3 tools/diagonal_lint.py --replay mein_plugin.json
```

### Important rules

- **`safety`:** `read_only` (green) for read-only operations, `interactive` (yellow) for actuator tests. Unknown or write services are rejected by the safety classifier.
- **`fixtures`:** Realistic hex responses let you test DID and DTC parsing directly offline.
- **Do not publish real VINs:** When sharing plugins on GitHub, use only invented test VINs in `fixtures` (for example `W0L00000000000001`).
