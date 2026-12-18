# Eigene Plugins erstellen

Diagonal `v1.0.3` enthält absichtlich **keine vorinstallierten Fahrzeug-Plugins**. Spezifische Steuergeräte-Definitionen (erweiterte DIDs, eigene DTC-Kommandos, freigegebene Stellgliedtests) werden als **JSON-Dateien** oder **ZIP-Pakete** separat gepflegt und in der App importiert.

---

## Minimales Beispiel (`schema_version: 1`)

```json
{
  "schema_version": 1,
  "id": "beispiel.motor.basis",
  "name": "Beispiel-Motorsteuergerät (Nur lesend)",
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
      "name": "Motorsteuergerät (ECM)",
      "tx_id": "7E0",
      "rx_id": "7E8",
      "protocol": "uds",
      "read_dids": [
        { "service": "22", "did": "F1 90", "name": "FIN", "type": "ascii" },
        { "service": "22", "did": "F1 87", "name": "Teilenummer", "type": "ascii" }
      ],
      "uds_dtc_cmd": "19 02 0C"
    }
  ],
  "fixtures": [
    {
      "name": "Basis-Lesetest",
      "ecu": "Motorsteuergerät (ECM)",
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

---

## Vor dem Import prüfen (Offline-Linter)

Jedes eigene Plugin lässt sich vorab ohne Fahrzeug gegen den eingebauten Schema- & Replay-Linter prüfen:

```bash
python3 tools/diagonal_lint.py --replay mein_plugin.json
```

### Wichtige Regeln
- **`safety`:** `read_only` (grün) für reines Auslesen, `interactive` (gelb) für Stellgliedtests. Unbekannte oder schreibende Dienste werden vom Sicherheitsklassifizierer abgewiesen.
- **`fixtures`:** Mit realistischen Hex-Antworten testest du DID- und DTC-Parsing direkt offline.
- **Keine echten FINs veröffentlichen:** Wenn du Plugins auf GitHub teilst, verwende in `fixtures` ausschließlich erfundene Test-FINs (z. B. `W0L00000000000001`).
