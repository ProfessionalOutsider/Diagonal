import hashlib
import json
import os
import re
import threading
import time
import zipfile

from protocol.dummy import DummyTransport
from protocol.router import BusRouter, analyze_plugin_safety, check_plugin_compatibility, classify_command_hex
from utils.i18n import _t
from utils.vin import extract_vin_model_code, extract_vin_year_code, is_valid_vin_format, normalize_vin

CODING_ENABLED_FOR_FREEZE = False

TRUST_LABELS = {
    "verified": ("Selbst deklariert", "Plugin-Angabe ohne unabhängige Verifizierung"),
    "self_declared": ("Selbst deklariert", "Plugin-Angabe ohne unabhängige Verifizierung"),
    "community": ("Community (Read-Only)", "Ungeprüft, nur lesend"),
    "experimental": ("Experimentell", "Unbestätigte aktive Funktion — standardmäßig ausgeblendet"),
}

_DEMO_VERIFIED_MARKERS = ("muster", "demo", "simulation", "beispiel", "example", "placeholder", "ungetestet")

APP_VERSION = "1.3.1"

MAX_PLUGIN_FILE_BYTES = 512 * 1024        # 512 KB pro JSON-Plugin
MAX_ZIP_TOTAL_BYTES = 2 * 1024 * 1024     # 2 MB entpackt gesamt
MAX_ZIP_ENTRIES = 32
MAX_PLUGIN_FOLDER_FILES = 400
MAX_PLUGIN_FOLDER_DEPTH = 6
MAX_PLUGIN_FOLDER_TOTAL_BYTES = 20 * 1024 * 1024

WMI_BRAND_MAP = {
    "W0L": "Opel / Vauxhall", "W0V": "Opel / Vauxhall",
    "VSS": "Seat / Cupra", "WVW": "Volkswagen", "WV1": "Volkswagen Nutzfahrzeuge",
    "WV2": "Volkswagen Nutzfahrzeuge", "WAU": "Audi", "WUA": "Audi Sport",
    "TMB": "Škoda", "WBA": "BMW", "WBS": "BMW M",
    "WDB": "Mercedes-Benz", "WDD": "Mercedes-Benz", "W1K": "Mercedes-Benz",
    "WF0": "Ford", "VF1": "Renault", "VF3": "Peugeot", "VR3": "Peugeot", "VF7": "Citroën",
}

SUPPORTED_CAPABILITIES = {
    "obd2",
    "isotp_multiframe",
    "uds_read",
    "gmlan_read",
    "kline",
    "xy_corridor",
}

KNOWN_TOP_LEVEL_FIELDS = {
    "schema_version",
    "id",
    "name",
    "brand",
    "wmi",
    "version",
    "author",
    "license",
    "description",
    "min_app_version",
    "requires",
    "required_bus",
    "protocol",
    "safety",
    "ecu_group",
    "function",
    "trust_level",
    "model_codes",
    "year_codes",
    "part_number_prefixes",
    "extends",
    "verified_on",
    "ecus",
    "charts",
    "actions",
    "fixtures",
    "graph",
}

KNOWN_ECU_FIELDS = {
    "id",
    "name",
    "role",
    "ecu_group",
    "function",
    "tx_id",
    "rx_id",
    "protocol",
    "at_sp",
    "optional",
    "model_codes",
    "part_number_prefixes",
    "read_dids",
    "uds_dtc_cmd",
    "gmlan_dtc_cmd",
    "extra_cmds",
    "write_cmds",
    "commands",
    "actions",
}

UDS_NRC_MAP: dict[int, str] = {
    0x10: "Allgemeine Ablehnung",
    0x11: "Dienst nicht unterstützt",
    0x12: "Unterfunktion nicht unterstützt",
    0x13: "Ungültige Nachrichtenlänge",
    0x22: "Vorbedingungen nicht erfüllt",
    0x31: "Nicht unterstützt / außerhalb Bereich",
    0x33: "Security Access erforderlich",
    0x35: "Ungültiger Schlüssel",
    0x78: "Antwort ausstehend",
}


def _parse_version_tuple(ver_str: str) -> tuple[int, ...] | None:
    s = str(ver_str or "").strip().lstrip("vV")
    if not s or not re.fullmatch(r"\d+(?:\.\d+){0,3}", s):
        return None
    return tuple(int(part) for part in s.split("."))


def _read_bounded(stream, max_bytes: int, origin: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"{origin}: Datei überschreitet Limit ({max_bytes // 1024} KB).")
        chunks.append(chunk)
    return b"".join(chunks)


def lint_plugin(data: object, app_version: str = APP_VERSION) -> dict:
    """
    Prüft Schema v1, Aufwärtskompatibilität (unbekannte Felder -> Warnung),
    min_app_version, Capabilities, veraltete Felder und Sicherheitseinstufung.
    """
    errors: list[str] = []
    warnings: list[str] = []
    unknown_fields: list[str] = []
    deprecated_fields: list[str] = []

    if not isinstance(data, dict):
        return {
            "ok": False,
            "errors": ["Ungültiges JSON-Format (Objekt erwartet)."],
            "warnings": [],
            "unknown_fields": [],
            "deprecated_fields": [],
            "analysis": analyze_plugin_safety({}),
        }

    schema_ver = data.get("schema_version")
    if schema_ver != 1:
        errors.append(f"Nicht unterstützte schema_version '{schema_ver}' (erwartet: 1).")

    for key in ("id", "name"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"Pflichtfeld '{key}' fehlt oder ist leer.")

    min_ver_raw = data.get("min_app_version")
    if min_ver_raw is not None:
        req_t = _parse_version_tuple(str(min_ver_raw))
        cur_t = _parse_version_tuple(app_version)
        if req_t is None:
            errors.append(f"Ungültiges Format für 'min_app_version': {min_ver_raw}")
        elif cur_t is not None and req_t > cur_t:
            errors.append(
                f"Plugin benötigt mindestens Diagonal v{min_ver_raw} (aktuell: v{app_version})."
            )

    requires_raw = data.get("requires")
    if requires_raw is not None:
        if not isinstance(requires_raw, list):
            errors.append("Feld 'requires' muss eine Liste sein.")
        else:
            missing_caps = [
                str(c) for c in requires_raw
                if str(c).strip() not in SUPPORTED_CAPABILITIES
            ]
            if missing_caps:
                errors.append(
                    f"Benötigte Funktion(en) nicht unterstützt: {', '.join(missing_caps)}."
                )

    ecus = data.get("ecus")
    if not isinstance(ecus, list) or not ecus:
        errors.append("Feld 'ecus' muss mindestens ein Steuergerät enthalten.")
    else:
        for idx, ecu in enumerate(ecus):
            if not isinstance(ecu, dict) or not str(ecu.get("name", "")).strip():
                errors.append(f"Ungültiger ECU-Eintrag in 'ecus[{idx}]'.")
                continue
            for k in ecu.keys():
                if not str(k).startswith("_") and k not in KNOWN_ECU_FIELDS:
                    unknown_fields.append(f"ecus[{idx}].{k}")
            if "commands" in ecu:
                deprecated_fields.append(f"ecus[{idx}].commands -> bitte 'read_dids' / 'actions' nutzen")

    if "graph" in data:
        deprecated_fields.append("graph -> bitte 'charts' (Liste) nutzen")

    for k in data.keys():
        if not str(k).startswith("_") and k not in KNOWN_TOP_LEVEL_FIELDS:
            unknown_fields.append(str(k))

    if unknown_fields:
        warnings.append(
            f"Unbekannte optionale Felder werden ignoriert: {', '.join(sorted(set(unknown_fields)))}"
        )
    if deprecated_fields:
        warnings.append(
            f"Veraltete Felder gefunden: {', '.join(deprecated_fields)}"
        )

    if not data.get("author"):
        warnings.append("Metadaten-Hinweis: 'author' ist nicht angegeben.")
    if not data.get("license"):
        warnings.append("Metadaten-Hinweis: 'license' ist nicht angegeben (z. B. GPL-3.0 / MIT).")
    if not data.get("verified_on"):
        warnings.append("Hinweis: Kein 'verified_on'-Fahrzeugbeleg hinterlegt.")

    analysis = analyze_plugin_safety(data)
    if analysis.get("mismatch"):
        warnings.append("Sicherheitsdeklaration 'read_only' weicht vom tatsächlichen Befehlsinhalt ab.")
    if analysis.get("effective_level") in ("interactive", "write"):
        if not has_real_verified_evidence(data.get("verified_on")):
            warnings.append("Vertrauensstufe 'experimentell': Für Schreib-/Stellgliedfunktionen fehlt ein deklarierter Fahrzeugbeleg.")
        else:
            warnings.append("Aktive Funktion ist nur selbst deklariert und wird standardmäßig ausgeblendet.")
    if analysis.get("blocked_cmds"):
        errors.append("Blockierte/ungültige Befehle gefunden: " + "; ".join(analysis["blocked_cmds"]))

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "unknown_fields": sorted(set(unknown_fields)),
        "deprecated_fields": deprecated_fields,
        "analysis": analysis,
    }


def validate_plugin(data: object) -> tuple[bool, str]:
    res = lint_plugin(data)
    if res["ok"]:
        return True, "OK"
    return False, res["errors"][0]


def normalize_plugin_defaults(data: dict) -> dict:
    """Ergänzt rückwärtskompatible Standardwerte (v1), ohne Originalfelder zu zerstören."""
    if isinstance(data.get("graph"), dict) and not data.get("charts"):
        data["charts"] = [data["graph"]]
    return data


def extract_vin_wmi(vin: str | None) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", str(vin or "").upper().replace("(DEMO)", ""))
    if len(cleaned) < 3 or cleaned.startswith(("UNBEKANNT", "NICHT", "ERROR", "NONE")):
        return ""
    return cleaned[:3]


def plugin_matches_vin(plugin_data: dict, vin: str | None) -> tuple[bool, bool]:
    wmi_list = [str(w).strip().upper() for w in (plugin_data.get("wmi") or []) if str(w).strip()]
    if not wmi_list or "*" in wmi_list:
        return True, False
    vin_wmi = extract_vin_wmi(vin)
    if not vin_wmi:
        return True, True
    return any(vin_wmi == w or (len(w) >= 2 and vin_wmi.startswith(w)) for w in wmi_list), True


def plugin_brand_label(plugin_data: dict) -> str:
    explicit = str(plugin_data.get("brand") or "").strip()
    if explicit:
        return explicit
    wmi_list = [str(w).strip().upper() for w in (plugin_data.get("wmi") or []) if str(w).strip()]
    if not wmi_list or "*" in wmi_list:
        return "Allgemein (OBD / UDS)"
    wset = set(wmi_list)
    if wset & {"VSS", "WVW", "WV1", "WV2", "WAU", "WUA", "TMB"}:
        return "VAG (VW / Seat / Audi / Škoda)"
    if wset & {"W0L", "W0V"}:
        return "Opel / GM"
    for w in wmi_list:
        if w in WMI_BRAND_MAP:
            return WMI_BRAND_MAP[w]
    return f"Marke ({', '.join(wmi_list[:3])})"


def compute_plugin_sha256(plugin_data: dict) -> str:
    """Deterministische SHA-256-Prüfsumme über den bereinigten Plugin-Inhalt."""
    clean = {k: v for k, v in (plugin_data or {}).items() if not str(k).startswith("_")}
    canonical = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def has_real_verified_evidence(verified_on: object) -> bool:
    """Prüft, ob verified_on plausible, nicht-demo Texte enthält; das ist keine unabhängige Verifizierung."""
    if not verified_on:
        return False
    if isinstance(verified_on, dict):
        vals = [str(v or "").strip() for v in verified_on.values() if str(v or "").strip()]
        joined = " ".join(vals).lower()
    elif isinstance(verified_on, list):
        parts: list[str] = []
        for item in verified_on:
            if isinstance(item, dict):
                parts.extend(str(v or "").strip() for v in item.values() if str(v or "").strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        joined = " ".join(parts).lower()
    else:
        joined = str(verified_on).strip().lower()

    if len(joined) < 4:
        return False
    if any(marker in joined for marker in _DEMO_VERIFIED_MARKERS):
        return False
    return True


def get_plugin_trust_level(plugin_data: dict) -> str:
    """
    Ermittelt 'self_declared', 'community' oder 'experimental'.
    Aktive Funktionen mit nur deklariertem Fahrzeugbeleg bleiben self_declared und werden
    standardmäßig nicht als unabhängig verifiziert freigegeben.
    """
    analysis = (plugin_data or {}).get("_analysis") or analyze_plugin_safety(plugin_data)
    eff = analysis.get("effective_level", "read_only")
    has_evidence = has_real_verified_evidence((plugin_data or {}).get("verified_on"))
    declared_trust = str((plugin_data or {}).get("trust_level", "")).strip().lower()

    if eff in ("interactive", "write"):
        if declared_trust == "experimental" or not has_evidence:
            return "experimental"
        return "self_declared"

    if declared_trust == "experimental":
        return "experimental"
    if has_evidence:
        return "self_declared"
    return "community"


def is_unconfirmed_trust(trust: str) -> bool:
    return trust in ("experimental", "self_declared", "verified")


def match_plugin_to_vehicle(
    plugin_data: dict,
    vin: str | None = None,
    part_numbers: list[str] | None = None,
) -> tuple[str, str]:
    """
    Feingranulare Zuordnung (z. B. Golf 5 vs. Passat B6 trotz gleicher VAG-WMI):
    Unterstützt Top-Level-Felder sowie verschachteltes `vehicle_match`.
    Eine tatsächlich ausgelesene passende Steuergeräte-Teilenummer bestätigt baugleiche
    Steuergeräte auch über Plattformgrenzen hinweg.
    Rückgabe: (status, reason) mit status in ('match', 'mismatch', 'unclear').
    """
    matched_wmi, specific_wmi = plugin_matches_vin(plugin_data, vin)
    if specific_wmi:
        vin_wmi = extract_vin_wmi(vin)
        if not vin_wmi:
            return "unclear", "FIN nicht gelesen — WMI unklar (nur lesend)"
        if not matched_wmi:
            return "mismatch", f"Hersteller-Kürzel ({vin_wmi}) passt nicht zum Plugin"

    vm = plugin_data.get("vehicle_match") if isinstance(plugin_data.get("vehicle_match"), dict) else {}

    def _collect(key: str) -> list[str]:
        vals = []
        for src in (plugin_data.get(key), vm.get(key)):
            if isinstance(src, list):
                for item in src:
                    s = str(item or "").strip().upper()
                    if s and s not in vals:
                        vals.append(s)
        return vals

    model_codes = _collect("model_codes")
    year_codes = _collect("year_codes")
    pn_prefixes = _collect("part_number_prefixes")
    clean_pns = [re.sub(r"[^A-Z0-9]", "", str(x).upper()) for x in (part_numbers or []) if str(x).strip()]

    # Direktbestätigung über echte Steuergeräte-Teilenummer (z. B. baugleiches ECM im Passat & Golf)
    if pn_prefixes and clean_pns:
        if any(pn.startswith(pref) for pn in clean_pns for pref in pn_prefixes):
            return "match", "Steuergeräte-Teilenummer bestätigt"

    if model_codes:
        m_code = extract_vin_model_code(vin)
        if not m_code:
            return "unclear", "Modellcode (FIN-Stelle 7–8) unbekannt — nur lesend"
        if m_code not in model_codes:
            return "mismatch", f"Modellcode '{m_code}' passt nicht zu {model_codes}"

    if year_codes:
        y_code = extract_vin_year_code(vin)
        if not y_code:
            return "unclear", "Baujahr-Code (FIN-Stelle 10) unbekannt — nur lesend"
        if y_code not in year_codes:
            return "mismatch", f"Baujahr-Code '{y_code}' passt nicht zu {year_codes}"

    if pn_prefixes:
        if not clean_pns:
            return "unclear", "Steuergeräte-Teilenummer noch nicht ausgelesen — nur lesend"
        if not any(pn.startswith(pref) for pn in clean_pns for pref in pn_prefixes):
            return "mismatch", f"Teilenummer passt nicht zu Präfix {pn_prefixes}"

    return "match", "Fahrzeug / Steuergerät bestätigt"


def _iter_json_files_recursive(root_dir: str) -> list[tuple[str, str]]:
    clean_root = (root_dir or "").rstrip(os.sep) or (root_dir or "")
    if not clean_root or os.path.islink(clean_root) or not os.path.isdir(clean_root):
        return []
    real_root = os.path.realpath(clean_root)
    found: list[tuple[str, str]] = []
    for cur_dir, dirnames, filenames in os.walk(real_root, topdown=True, followlinks=False):
        rel_dir = os.path.relpath(cur_dir, real_root)
        depth = 0 if rel_dir == "." else len(rel_dir.split(os.sep))
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not os.path.islink(os.path.join(cur_dir, d)))
        if depth >= MAX_PLUGIN_FOLDER_DEPTH:
            dirnames[:] = []
        for fname in sorted(filenames):
            if fname.startswith(".") or not fname.lower().endswith(".json"):
                continue
            fpath = os.path.join(cur_dir, fname)
            if os.path.islink(fpath):
                continue
            try:
                real_f = os.path.realpath(fpath)
                if os.path.commonpath([real_root, real_f]) != real_root:
                    continue
            except ValueError:
                continue
            found.append((real_f, fname if rel_dir == "." else os.path.join(rel_dir, fname)))
            if len(found) >= MAX_PLUGIN_FOLDER_FILES:
                return found
    return found


def load_plugins(builtin_dir: str | None = None, user_dir: str = "", extra_dirs: list[str] | None = None) -> list[dict]:
    """Lädt Plugins nach Priorität (Built-in < Ordner < Importiert) und verhindert Duplikate per ID & SHA-256."""
    by_id: dict[str, dict] = {}
    id_by_sha: dict[str, str] = {}
    sources: list[tuple[str, str]] = []
    if builtin_dir and os.path.isdir(builtin_dir):
        sources.append(("Built-in", builtin_dir))
    for ed in (extra_dirs or []):
        if ed and os.path.isdir(ed):
            sources.append(("Ordner", ed))
    if user_dir:
        sources.append(("Importiert", user_dir))
    for source_label, folder in sources:
        for fpath, rel_path in _iter_json_files_recursive(folder):
            try:
                if os.path.getsize(fpath) > MAX_PLUGIN_FILE_BYTES:
                    continue
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                lint_res = lint_plugin(data)
                if lint_res["ok"]:
                    normalize_plugin_defaults(data)
                    sha = compute_plugin_sha256(data)
                    data["_source"] = source_label
                    data["_path"] = fpath
                    data["_rel_path"] = rel_path
                    data["_analysis"] = lint_res["analysis"]
                    data["_lint"] = lint_res
                    data["_sha256"] = sha
                    data["_trust_level"] = get_plugin_trust_level(data)
                    prev_id = id_by_sha.get(sha)
                    if prev_id and prev_id != data["id"] and prev_id in by_id:
                        by_id.pop(prev_id, None)
                    id_by_sha[sha] = data["id"]
                    by_id[data["id"]] = data
            except Exception:
                continue
    return list(by_id.values())


def classify_install_candidates(candidates: list[dict], existing_plugins: list[dict] | None = None) -> dict[str, tuple[str, str]]:
    """Ordnet Import-Kandidaten gegen installierte Plugins als new, update oder duplicate ein."""
    existing = list(existing_plugins or [])
    by_sha = {(p.get("_sha256") or compute_plugin_sha256(p)): p for p in existing}
    by_id = {str(p.get("id", "")): p for p in existing if p.get("id")}
    res: dict[str, tuple[str, str]] = {}
    for idx, p in enumerate(candidates or []):
        pid = str(p.get("id") or f"idx_{idx}")
        sha = p.get("_sha256") or compute_plugin_sha256(p)
        if sha in by_sha:
            other = by_sha[sha]
            res[pid] = ("duplicate", f"Bereits identisch geladen ({other.get('name', pid)})")
        elif pid in by_id:
            old_v = str(by_id[pid].get("version", "1.0"))
            new_v = str(p.get("version", "1.0"))
            res[pid] = ("update", f"Aktualisiert v{old_v} → v{new_v}")
        else:
            res[pid] = ("new", "Neu")
    return res


def inspect_plugin_folder(folder_path: str) -> tuple[bool, list[dict], list[str], str]:
    clean_root = (folder_path or "").rstrip(os.sep) or (folder_path or "")
    if not clean_root or os.path.islink(clean_root) or not os.path.isdir(clean_root):
        return False, [], [], "Ausgewählter Ordner ist ungültig oder nicht lesbar."
    files = _iter_json_files_recursive(clean_root)
    if not files:
        return False, [], [], "Keine .json-Dateien in diesem Ordner (oder Unterordnern) gefunden."
    plugins_by_id: dict[str, dict] = {}
    skipped: list[str] = []
    total_bytes = 0
    for fpath, rel_path in files:
        try:
            fsize = os.path.getsize(fpath)
            if fsize > MAX_PLUGIN_FILE_BYTES:
                skipped.append(f"{rel_path}: zu groß (> {MAX_PLUGIN_FILE_BYTES // 1024} KB)")
                continue
            total_bytes += fsize
            if total_bytes > MAX_PLUGIN_FOLDER_TOTAL_BYTES:
                skipped.append(f"{rel_path}: Ordner-Gesamtlimit erreicht")
                break
            with open(fpath, "rb") as f:
                raw_bytes = _read_bounded(f, MAX_PLUGIN_FILE_BYTES, rel_path)
            data = json.loads(raw_bytes.decode("utf-8"))
            lint_res = lint_plugin(data)
            if not lint_res["ok"]:
                skipped.append(f"{rel_path}: {lint_res['errors'][0]}")
                continue
            normalize_plugin_defaults(data)
            data["_analysis"] = lint_res["analysis"]
            data["_lint"] = lint_res
            data["_rel_path"] = rel_path
            data["_sha256"] = compute_plugin_sha256(data)
            data["_trust_level"] = get_plugin_trust_level(data)
            plugins_by_id[data["id"]] = data
        except Exception as exc:
            skipped.append(f"{rel_path}: {exc}")
    plugins = list(plugins_by_id.values())
    if not plugins:
        detail = skipped[0] if skipped else "Keine gültigen Diagonal-Plugins gefunden."
        return False, [], skipped, f"Keine gültigen Diagonal-Plugins im Ordner gefunden ({detail})."
    msg = f"{len(plugins)} gültige(s) Plugin(s) gefunden" + (f" ({len(skipped)} übersprungen)" if skipped else "")
    return True, plugins, skipped, msg


def inspect_plugin_file(src_path: str) -> tuple[bool, list[dict], str]:
    """Liest und prüft eine .json- oder .zip-Datei speicherbegrenzt VOR der Installation."""
    plugins: list[dict] = []

    def _parse_bytes(raw_bytes: bytes, origin: str) -> tuple[bool, dict | None, str]:
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            return False, None, f"{origin}: Ungültiges JSON ({exc})"
        lint_res = lint_plugin(data)
        if not lint_res["ok"]:
            return False, None, f"{origin}: {lint_res['errors'][0]}"
        normalize_plugin_defaults(data)
        data["_analysis"] = lint_res["analysis"]
        data["_lint"] = lint_res
        data["_sha256"] = compute_plugin_sha256(data)
        data["_trust_level"] = get_plugin_trust_level(data)
        return True, data, "OK"

    if src_path.lower().endswith(".zip"):
        try:
            total_bytes = 0
            entry_count = 0
            with zipfile.ZipFile(src_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    entry_count += 1
                    if entry_count > MAX_ZIP_ENTRIES:
                        return False, [], f"ZIP enthält zu viele Einträge (max. {MAX_ZIP_ENTRIES})."
                    base = os.path.basename(info.filename)
                    if not base.lower().endswith(".json") or base.startswith("."):
                        continue
                    if info.file_size > MAX_PLUGIN_FILE_BYTES:
                        return False, [], f"{base}: Datei zu groß (max. {MAX_PLUGIN_FILE_BYTES // 1024} KB)."
                    with zf.open(info, "r") as member:
                        raw_bytes = _read_bounded(member, MAX_PLUGIN_FILE_BYTES, base)
                    total_bytes += len(raw_bytes)
                    if total_bytes > MAX_ZIP_TOTAL_BYTES:
                        return False, [], f"ZIP-Gesamtgröße überschreitet {MAX_ZIP_TOTAL_BYTES // (1024 * 1024)} MB."
                    ok, data, msg = _parse_bytes(raw_bytes, base)
                    if not ok:
                        return False, [], msg
                    plugins.append(data)
            if not plugins:
                return False, [], "Keine gültigen Diagonal-JSON-Plugins im ZIP-Archiv gefunden."
            return True, plugins, "OK"
        except Exception as exc:
            return False, [], f"ZIP konnte nicht gelesen werden: {exc}"

    try:
        if os.path.getsize(src_path) > MAX_PLUGIN_FILE_BYTES:
            return False, [], f"Plugin-Datei zu groß (max. {MAX_PLUGIN_FILE_BYTES // 1024} KB)."
        with open(src_path, "rb") as f:
            raw_bytes = _read_bounded(f, MAX_PLUGIN_FILE_BYTES, os.path.basename(src_path))
        ok, data, msg = _parse_bytes(raw_bytes, os.path.basename(src_path))
        if not ok or not data:
            return False, [], msg
        return True, [data], "OK"
    except Exception as exc:
        return False, [], f"Datei konnte nicht gelesen werden: {exc}"


def save_inspected_plugins(plugins: list[dict], user_dir: str) -> tuple[bool, str]:
    """Speichert geprüfte Plugins atomar mit kollisionssicherem Dateinamen & 0600-Rechten."""
    os.makedirs(user_dir, mode=0o700, exist_ok=True)
    try:
        os.chmod(user_dir, 0o700)
    except OSError:
        pass

    saved_names: list[str] = []
    for raw_data in plugins:
        clean_data = {k: v for k, v in raw_data.items() if not str(k).startswith("_")}
        ok, msg = validate_plugin(clean_data)
        if not ok:
            return False, msg

        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", clean_data["id"]).strip("._") or "plugin"
        id_hash = hashlib.sha256(clean_data["id"].encode("utf-8")).hexdigest()[:8]
        dest = os.path.join(user_dir, f"{safe_id}_{id_hash}.json")
        tmp = f"{dest}.tmp.{os.getpid()}"

        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(clean_data, out, indent=2, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, dest)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        saved_names.append(clean_data["name"])

    if len(saved_names) == 1:
        return True, f"Plugin '{saved_names[0]}' installiert."
    return True, f"{len(saved_names)} Plugins installiert."


def install_plugin_file(src_path: str, user_dir: str) -> tuple[bool, str]:
    ok, plugins, msg = inspect_plugin_file(src_path)
    if not ok:
        return False, msg
    return save_inspected_plugins(plugins, user_dir)


def delete_user_plugin(plugin_data: dict, user_dir: str) -> tuple[bool, str]:
    """Löscht ausschließlich reguläre Dateien innerhalb des echten Benutzer-Plugin-Ordners."""
    if plugin_data.get("_source") != "Importiert":
        return False, "Integrierte Standard-Plugins können nicht gelöscht werden."
    fpath = str(plugin_data.get("_path") or "")
    if not fpath or os.path.islink(fpath):
        return False, "Ungültiger Plugin-Pfad (Symlink verboten)."

    real_user = os.path.realpath(user_dir)
    real_target = os.path.realpath(fpath)
    try:
        inside = os.path.commonpath([real_user, real_target]) == real_user and real_target != real_user
    except ValueError:
        inside = False

    if not inside or not os.path.isfile(real_target):
        return False, "Ungültiger Plugin-Pfad."

    try:
        os.remove(real_target)
        return True, f"Plugin '{plugin_data.get('name', '')}' entfernt."
    except Exception as exc:
        return False, f"Löschen fehlgeschlagen: {exc}"


def _extract_anchored_nrc(ln_up: str, req_sid: int) -> int | None:
    """
    Erkennt 7F <req_sid> <nrc> nur verankert am Frame-/Nutzdatenanfang,
    damit Payload-Bytes wie '7F2211' in einer VIN/CALID keinen Fehlalarm auslösen.
    """
    sid_hex = f"{req_sid:02X}"
    compact = re.sub(r"[^0-9A-F]", "", ln_up)
    patterns = (
        rf"^(?:7E[8-F]|18DA[0-9A-F]{{4}})?037F{sid_hex}([0-9A-F]{{2}})",
        rf"^(?:7E[8-F]|18DA[0-9A-F]{{4}})?7F{sid_hex}([0-9A-F]{{2}})",
        rf"^[0-9A-F]{{2}}:037F{sid_hex}([0-9A-F]{{2}})",
        rf"^0:037F{sid_hex}([0-9A-F]{{2}})",
    )
    for pat in patterns:
        m = re.match(pat, compact)
        if m:
            return int(m.group(1), 16)
    return None


def decode_iso14229_or_gmlan_payload(raw: str, req_sid: int, sub_bytes: bytes = b"") -> tuple[bool, bytes, str]:
    """
    Dekodiert UDS- (0x22 -> 0x62 / 0x19 -> 0x59) oder GMLAN-Antworten (0x1A -> 0x5A)
    als Single-Frame und ISO-TP Multi-Frame inkl. verankerter NRC-Erkennung.
    """
    if not raw:
        return False, b"", _t("Keine Antwort")

    pos_sid = (req_sid + 0x40) & 0xFF
    prefix_hex = f"{pos_sid:02X}" + sub_bytes.hex().upper()

    lines = [ln.strip() for ln in re.split(r"[\r\n|]+", raw) if ln.strip()]
    total_len: int | None = None
    frame_bytes: list[int] = []
    capturing = False
    pending_nrc = False

    for ln in lines:
        up = ln.upper().strip()
        if any(err in up for err in ("NO DATA", "ERROR", "SEARCHING", "STOPPED", "UNABLE", "BUFFER FULL", "?")):
            continue

        nrc = _extract_anchored_nrc(up, req_sid)
        if nrc is not None:
            if nrc == 0x78:
                pending_nrc = True
                continue
            return False, b"", _t("{0} (NRC 0x{1:02X})", _t(UDS_NRC_MAP.get(nrc, "Abgelehnt")), nrc)

        if re.fullmatch(r"[0-9A-F]{3}", up):
            if capturing:
                break
            total_len = int(up, 16)
            continue

        m = re.match(r"^([0-9A-F]{1,2})\s*:\s*([0-9A-F\s]+)$", up)
        if m:
            idx_hex = m.group(1)
            payload_hex = re.sub(r"\s+", "", m.group(2))
            if not capturing:
                if idx_hex in ("0", "00") and prefix_hex in payload_hex:
                    payload_hex = payload_hex[payload_hex.find(prefix_hex):]
                    capturing = True
                else:
                    continue
            elif idx_hex in ("0", "00") and payload_hex.startswith(prefix_hex):
                break

            even_len = len(payload_hex) - (len(payload_hex) % 2)
            for i in range(0, even_len, 2):
                frame_bytes.append(int(payload_hex[i : i + 2], 16))

    if frame_bytes:
        if total_len is not None and total_len > 0:
            frame_bytes = frame_bytes[:total_len]
        raw_b = bytes(frame_bytes)
        expected = bytes([pos_sid]) + sub_bytes
        if raw_b.startswith(expected):
            return True, raw_b[len(expected):], "OK"
        return False, b"", _t("Unerwartetes Multi-Frame-Format")

    for ln in lines:
        compact = re.sub(r"[^0-9A-F]", "", ln.upper())
        pos = compact.find(prefix_hex)
        if pos != -1:
            rest = compact[pos + len(prefix_hex):]
            even_len = len(rest) - (len(rest) % 2)
            payload = bytes(int(rest[i : i + 2], 16) for i in range(0, even_len, 2))
            return True, payload, "OK"

    if pending_nrc:
        return False, b"", _t("{0} (NRC 0x78)", _t(UDS_NRC_MAP.get(0x78, "Antwort ausstehend")))
    return False, b"", _t("Keine gültigen Steuergeräte-Daten")


def _format_did_value(payload: bytes, val_type: str) -> str:
    if not payload:
        return _t("Leer")
    if val_type == "ascii":
        cleaned = "".join(chr(b) if 0x20 <= b <= 0x7E else " " for b in payload)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned or payload.hex(" ").upper()
    if val_type == "bcd_date":
        h = payload.hex()
        if len(h) == 8 and h.isdigit():
            return f"{h[0:4]}-{h[4:6]}-{h[6:8]}"
        if len(h) == 6 and h.isdigit():
            return f"20{h[0:2]}-{h[2:4]}-{h[4:6]}"
        return payload.hex(" ").upper()
    if val_type == "uint":
        return str(int.from_bytes(payload, "big"))
    return payload.hex(" ").upper()


def _decode_uds_dtcs(raw: str) -> tuple[bool, list[dict], str]:
    ok, payload, msg = decode_iso14229_or_gmlan_payload(raw, 0x19, bytes([0x02]))
    if not ok:
        return False, [], msg
    if len(payload) < 1:
        return True, [], _t("Keine DTCs")

    data = payload[1:]
    dtcs: list[dict] = []
    uncompleted_ignored = 0
    prefixes = ("P", "C", "B", "U")

    for i in range(0, len(data) - 3, 4):
        b1, b2, ftb, status = data[i], data[i + 1], data[i + 2], data[i + 3]
        if b1 == 0 and b2 == 0 and ftb == 0:
            continue

        real_fault_mask = 0x01 | 0x04 | 0x08 | 0x80
        if not (status & real_fault_mask):
            uncompleted_ignored += 1
            continue

        sys_ch = prefixes[(b1 >> 6) & 0x03]
        code = f"{sys_ch}{(b1 & 0x3F):02X}{b2:02X}:{ftb:02X}"
        flags = []
        if status & 0x01:
            flags.append(_t("Aktiv"))
        if status & 0x04:
            flags.append(_t("Pending"))
        if status & 0x08:
            flags.append(_t("Gespeichert"))
        if status & 0x80:
            flags.append(_t("MIL"))
        dtcs.append({
            "code": code,
            "status": ", ".join(flags) if flags else f"Status 0x{status:02X}",
        })

    if not dtcs and uncompleted_ignored > 0:
        return True, [], _t("Keine Fehlercodes ({0} ungetestete Monitore ausgeblendet)", uncompleted_ignored)
    return True, dtcs, "OK"


def _decode_gmlan_a9_dtcs(raw: str) -> tuple[bool, list[dict], str]:
    """Dekodiert GMLAN Service 0xA9 (Antwort 0xE9 oder Subfunktion 0x81) im Format B1 B2 FTB Status."""
    if not raw:
        return False, [], _t("Keine GMLAN-DTC-Antwort")
    txt_up = str(raw).upper()
    if any(err in txt_up for err in ("NO DATA", "UNABLE", "ERROR", "STOPPED")):
        return False, [], _t("Keine gültigen Steuergeräte-Daten")

    ok, payload, msg = decode_iso14229_or_gmlan_payload(raw, 0xA9, b"")
    chunks: list[bytes] = []
    if ok and payload:
        chunks.append(payload)
    else:
        for ln in re.split(r"[\r\n|]+", txt_up):
            compact = re.sub(r"[^0-9A-F]", "", ln)
            pos = compact.find("81")
            if pos != -1 and len(compact) - (pos + 2) >= 8:
                rest = compact[pos + 2:]
                even_len = len(rest) - (len(rest) % 2)
                chunks.append(bytes(int(rest[i : i + 2], 16) for i in range(0, even_len, 2)))

    if not chunks:
        return False, [], msg if msg else "Keine gültigen Steuergeräte-Daten"

    prefixes = ("P", "C", "B", "U")
    dtcs: list[dict] = []
    seen_codes: set[str] = set()
    for data in chunks:
        # GMLAN 0xA9 0x81 kann 4-Byte-Blöcke (B1, B2, FTB, Status) liefern; 00 00 00 xx ist Endmarker
        for i in range(0, len(data) - 3, 4):
            b1, b2, ftb, status = data[i], data[i + 1], data[i + 2], data[i + 3]
            if b1 == 0 and b2 == 0 and ftb == 0:
                continue
            sys_ch = prefixes[(b1 >> 6) & 0x03]
            code = f"{sys_ch}{(b1 & 0x3F):02X}{b2:02X}:{ftb:02X}"
            if code in seen_codes:
                continue
            seen_codes.add(code)
            flags = []
            if status & 0x01:
                flags.append(_t("Aktiv"))
            if status & 0x04:
                flags.append(_t("Pending"))
            if status & 0x08:
                flags.append(_t("Gespeichert"))
            if status & 0x80:
                flags.append(_t("MIL"))
            dtcs.append({
                "code": code,
                "status": ", ".join(flags) if flags else f"GMLAN Status 0x{status:02X}",
            })
    return True, dtcs, "OK"


def _send_verified_read_cmd(transport, cmd: str, logger=None) -> str:
    """Laufzeit-Schranke: Sendet nur Befehle, die als read_only klassifiziert sind."""
    level, _sid, reason = classify_command_hex(cmd)
    if level != "read_only":
        if logger:
            logger.log("WARN", _t("Unsicherer Plugin-Befehl blockiert ({0}): '{1}' — {2}", level, cmd, reason))
        raise PermissionError(f"Plugin-Befehl '{cmd}' blockiert ({level}: {reason}).")
    return transport.send_uds(cmd)


_DEMO_DID_VALUES = {
    "F1 90": "TEST0000000000001 (Demo)",
    "F1 87": "55577643",
    "F1 89": "55580510",
    "F1 91": "0261208940",
    "F1 94": "12637490",
    "F1 97": "ECU-DEMO-01",
    "F1 8C": "BOSCH-0049182",
    "90": "TEST0000000000001",
    "91": "55577643",
    "97": "ECU-DEMO-01",
    "99": "2011-04-12",
    "9A": "AA2F",
}


def _mark_aborted(result: dict) -> dict:
    result["aborted"] = True
    result["dtc_note"] = _t("Vom Nutzer gestoppt")
    return result


def _default_read_service(ecu_proto: str) -> str:
    return "1A" if ecu_proto == "gmlan" else "22"


def _run_ecu_probe_demo(ecu_cfg: dict, ecu_proto: str, result: dict, stop_event) -> dict:
    for item in ecu_cfg.get("read_dids", []):
        if stop_event and stop_event.is_set():
            return _mark_aborted(result)
        did_norm = str(item.get("did", "")).upper().strip()
        svc = str(item.get("service", _default_read_service(ecu_proto))).upper().strip()
        level, _sid, reason = classify_command_hex(f"{svc} {did_norm}")
        if level != "read_only":
            raise PermissionError(f"Plugin-Befehl '{svc} {did_norm}' blockiert ({level}: {reason}).")
        result["dids"].append({
            "did": f"{svc} {did_norm}",
            "name": item.get("name", did_norm),
            "value": _DEMO_DID_VALUES.get(did_norm, _t("Demo-Wert OK")),
            "ok": True,
        })
    dtc_cmd = str(ecu_cfg.get("uds_dtc_cmd", "")).strip()
    gmlan_dtc = str(ecu_cfg.get("gmlan_dtc_cmd", "")).strip()
    for check_cmd in (dtc_cmd, gmlan_dtc):
        if check_cmd:
            level, _sid, reason = classify_command_hex(check_cmd)
            if level != "read_only":
                raise PermissionError(f"Plugin-Befehl '{check_cmd}' blockiert ({level}: {reason}).")
    has_dtc_cfg = bool(dtc_cmd or gmlan_dtc)
    result["dtcs"] = [{"code": "P0171:00", "status": _t("Pending (Demo)")}] if has_dtc_cfg else []
    result["dtc_note"] = _t("1 Diagnose-Eintrag (Simulation)") if has_dtc_cfg else _t("Nur Identifikation")
    return result


def _probe_did(transport, item: dict, ecu_proto: str, logger) -> dict:
    svc_str = str(item.get("service", _default_read_service(ecu_proto))).strip().upper()
    did_str = str(item.get("did", "")).strip().upper()
    cmd_probe = f"{svc_str} {did_str}"
    if any(ch in cmd_probe for ch in ("\r", "\n", "\0", "\t", ";")):
        raise PermissionError(f"Plugin-Befehl '{cmd_probe}' blockiert (Steuerzeichen).")

    did_clean = re.sub(r"[^0-9A-F]", "", did_str)
    if not did_clean or len(did_clean) % 2 != 0:
        return {}

    did_bytes = bytes.fromhex(did_clean)
    spaced_did = " ".join(did_clean[i : i + 2] for i in range(0, len(did_clean), 2))
    raw = _send_verified_read_cmd(transport, f"{svc_str} {spaced_did}", logger=logger)
    req_sid = int(svc_str, 16)
    ok, payload, msg = decode_iso14229_or_gmlan_payload(raw, req_sid, did_bytes)
    return {
        "did": f"{svc_str} {spaced_did}",
        "name": item.get("name", did_str),
        "value": _format_did_value(payload, item.get("type", "ascii")) if ok else msg,
        "ok": ok,
    }


def _probe_read_dids(transport, ecu_cfg: dict, ecu_proto: str, result: dict, stop_event, logger) -> str:
    """Liest alle DID-Einträge; gibt 'aborted', 'unreachable' oder 'ok' zurück."""
    no_answer_streak = 0
    for item in ecu_cfg.get("read_dids", []):
        if stop_event and stop_event.is_set():
            return "aborted"

        entry = _probe_did(transport, item, ecu_proto, logger)
        if not entry:
            continue
        if not entry["ok"] and entry["value"] == _t("Keine gültigen Steuergeräte-Daten"):
            no_answer_streak += 1
        else:
            no_answer_streak = 0
        result["dids"].append(entry)

        if ecu_cfg.get("optional", False) and no_answer_streak >= 2 and not any(d["ok"] for d in result["dids"]):
            return "unreachable"
    return "ok"


def _dtc_decode_needs_fallback(raw: str, ok: bool, msg: str) -> bool:
    return "BUFFER FULL" in str(raw).upper() or (not ok and ("0x12" in msg or "0x31" in msg))


def _probe_uds_dtc(transport, dtc_cmd: str, result: dict, logger):
    raw_dtc = _send_verified_read_cmd(transport, dtc_cmd, logger=logger)
    ok, dtcs, msg = _decode_uds_dtcs(raw_dtc)
    for fallback_cmd in ("19 02 09", "19 02 08"):
        if not _dtc_decode_needs_fallback(raw_dtc, ok, msg):
            break
        raw_dtc = _send_verified_read_cmd(transport, fallback_cmd, logger=logger)
        ok, dtcs, msg = _decode_uds_dtcs(raw_dtc)
    result["dtcs"] = dtcs
    if ok:
        cnt = len(dtcs)
        if msg != "OK":
            result["dtc_note"] = msg
        elif cnt == 0:
            result["dtc_note"] = _t("Keine UDS-Fehlercodes")
        elif cnt == 1:
            result["dtc_note"] = _t("1 UDS-Eintrag")
        else:
            result["dtc_note"] = _t("{0} UDS-Einträge", cnt)
    else:
        result["dtc_note"] = msg


def _dtc_decode_needs_fallback(raw: str, ok: bool, msg: str) -> bool:
    return "BUFFER FULL" in str(raw).upper() or (not ok and ("0x12" in msg or "0x31" in msg))


def _probe_gmlan_dtc(transport, gmlan_dtc_cmd: str, result: dict, logger):
    raw_gm = _send_verified_read_cmd(transport, gmlan_dtc_cmd, logger=logger)
    g_ok, g_dtcs, g_msg = _decode_gmlan_a9_dtcs(raw_gm)
    if g_ok:
        existing_codes = {d["code"] for d in result["dtcs"]}
        for gd in g_dtcs:
            if gd["code"] not in existing_codes:
                result["dtcs"].append(gd)
                existing_codes.add(gd["code"])
        cnt = len(result["dtcs"])
        if cnt == 0 and not result["dtc_note"]:
            result["dtc_note"] = _t("Keine GMLAN-Fehlercodes")
        elif cnt > 0:
            result["dtc_note"] = _t("{0} Diagnose-Eintrag/Einträge", cnt)
    elif not result["dtc_note"]:
        result["dtc_note"] = g_msg


def run_ecu_probe(
    transport,
    ecu_cfg: dict,
    is_demo: bool = False,
    stop_event: threading.Event | None = None,
    router: BusRouter | None = None,
    default_proto: str = "0",
    logger=None,
    plugin_cfg: dict | None = None,
    vehicle_vin: str = "",
    part_numbers: list[str] | None = None,
) -> dict:
    """Führt lesende Standard-Abfragen (UDS 0x22 / GMLAN 0x1A) mit Laufzeit-Allowlist über den BusRouter aus."""
    ecu_proto = str(ecu_cfg.get("protocol", "uds")).strip().lower()
    result: dict = {
        "ecu_name": ecu_cfg.get("name", "Steuergerät"),
        "tx_id": ecu_cfg.get("tx_id", ""),
        "rx_id": ecu_cfg.get("rx_id", ""),
        "protocol": ecu_proto,
        "dids": [],
        "dtcs": [],
        "dtc_note": "",
        "aborted": False,
        "unreachable": False,
    }

    if plugin_cfg is not None and not is_demo:
        match_status, match_reason = match_plugin_to_vehicle(
            plugin_cfg, vehicle_vin, part_numbers=part_numbers
        )
        if match_status != "match":
            raise PermissionError(
                _t("Plugin-Fahrzeugabgleich nicht bestanden ({0}): {1}", match_status, match_reason)
            )

    if is_demo:
        return _run_ecu_probe_demo(ecu_cfg, ecu_proto, result, stop_event)

    active_router = router or BusRouter(transport)
    changed = {"header": False, "filter": False, "proto": False}

    try:
        changed = active_router.configure_ecu_bus(ecu_cfg)

        did_status = _probe_read_dids(transport, ecu_cfg, ecu_proto, result, stop_event, logger)
        if did_status == "aborted":
            return _mark_aborted(result)
        if did_status == "unreachable":
            result["unreachable"] = True
            result["dtc_note"] = _t("Steuergerät nicht verbaut oder über diesen Bus nicht erreichbar")
            return result

        if stop_event and stop_event.is_set():
            return _mark_aborted(result)

        dtc_cmd = str(ecu_cfg.get("uds_dtc_cmd", "")).strip()
        gmlan_dtc_cmd = str(ecu_cfg.get("gmlan_dtc_cmd", "")).strip()
        if dtc_cmd:
            _probe_uds_dtc(transport, dtc_cmd, result, logger)
        if gmlan_dtc_cmd and (not dtc_cmd or not result.get("dtcs")):
            _probe_gmlan_dtc(transport, gmlan_dtc_cmd, result, logger)
    finally:
        active_router.restore_default_bus(changed, default_sp=default_proto)

    return result


def _is_alive_bus_response(raw: str) -> bool:
    """Prüft, ob ein Steuergerät geantwortet hat (positive Antwort oder verankerter UDS/KWP-NRC)."""
    if not raw:
        return False
    for ln in re.split(r"[\r\n|]+", str(raw)):
        up = ln.strip().upper()
        if not up:
            continue
        if any(err in up for err in ("NO DATA", "ERROR", "SEARCHING", "STOPPED", "UNABLE", "BUFFER", "?", "INIT")):
            continue
        if re.fullmatch(r"[0-9A-F\s:]+", up):
            compact = re.sub(r"[^0-9A-F]", "", up)
            if len(compact) >= 4:
                return True
    return False


def scan_ecu_presence(
    transport,
    entries: list[dict],
    is_demo: bool = False,
    stop_event: threading.Event | None = None,
    router: BusRouter | None = None,
    default_proto: str = "0",
    adapter_profile=None,
    logger=None,
) -> dict:
    """
    Prüft 100 % lesend, welche Steuergeräte im Fahrzeug antworten:
    1) Optionaler kurzer Gateway-Check (710 / 77A), falls vorhanden.
    2) Sicherer Read-Only Ping (01 00 / 3E 00 / erste Lese-DID) auf jeder ECU-Adresse.
    """
    statuses: dict[str, dict] = {}
    reachable_count = 0
    gateway_detected = False
    aborted = False

    if is_demo:
        for ent in entries:
            if stop_event and stop_event.is_set():
                aborted = True
                break
            key = str(ent.get("key", ""))
            addr = str(ent.get("addr", "")).upper()
            if addr.startswith("714"):
                statuses[key] = {"status": "unreachable", "detail": _t("Keine Antwort (Simulation)")}
            else:
                statuses[key] = {"status": "reachable", "detail": _t("Erreichbar (Demo)")}
                reachable_count += 1
        return {
            "gateway_detected": False,
            "statuses": statuses,
            "reachable_count": reachable_count,
            "aborted": aborted,
        }

    active_router = router or BusRouter(transport)
    try:
        try:
            transport.send_uds("AT ST 19")  # Kurzes Timeout (~100 ms) für schnellen Bus-Scan
        except Exception:
            pass

        # Optionaler Gateway-Check (VAG/UDS 710 -> 77A), ohne Zwang für ältere Fahrzeuge (z. B. Seat Exeo)
        if not adapter_profile or adapter_profile.capabilities.get("hs_can", True):
            gw_changed = {"header": False, "filter": False, "proto": False}
            try:
                gw_changed = active_router.configure_ecu_bus({"tx_id": "710", "rx_id": "77A"})
                gw_raw = _send_verified_read_cmd(transport, "3E 00", logger=logger)
                gateway_detected = _is_alive_bus_response(gw_raw)
            except Exception:
                gateway_detected = False
            finally:
                active_router.restore_default_bus(gw_changed, default_sp=default_proto)

        for ent in entries:
            if stop_event and stop_event.is_set():
                aborted = True
                break
            key = str(ent.get("key", ""))
            plugins = list(ent.get("plugins") or [])
            ecus = list(ent.get("ecus") or [])

            if adapter_profile and plugins:
                compat_ok = any(check_plugin_compatibility(adapter_profile, p)[0] for p in plugins)
                if not compat_ok:
                    _, note = check_plugin_compatibility(adapter_profile, plugins[0])
                    statuses[key] = {"status": "bus_unsupported", "detail": note}
                    continue

            if ent.get("is_builtin"):
                try:
                    raw = _send_verified_read_cmd(transport, "01 00", logger=logger)
                    if _is_alive_bus_response(raw):
                        statuses[key] = {"status": "reachable", "detail": _t("Erreichbar (OBD-II / 7E0)")}
                        reachable_count += 1
                    else:
                        statuses[key] = {"status": "unreachable", "detail": _t("Keine Antwort auf 01 00")}
                except Exception as exc:
                    statuses[key] = {"status": "unreachable", "detail": str(exc)}
                continue

            if not ecus:
                statuses[key] = {"status": "reachable" if ent.get("dtcs") else "unreachable", "detail": _t("Scan-Eintrag")}
                if ent.get("dtcs"):
                    reachable_count += 1
                continue

            ecu_cfg = ecus[0]
            changed = {"header": False, "filter": False, "proto": False}
            alive = False
            try:
                changed = active_router.configure_ecu_bus(ecu_cfg)
                raw = _send_verified_read_cmd(transport, "3E 00", logger=logger)
                alive = _is_alive_bus_response(raw)
                if not alive and ecu_cfg.get("read_dids"):
                    first_did = ecu_cfg["read_dids"][0]
                    ecu_proto = str(ecu_cfg.get("protocol", "uds")).strip().lower()
                    svc = str(first_did.get("service", "1A" if ecu_proto == "gmlan" else "22")).strip().upper()
                    did_clean = re.sub(r"[^0-9A-F]", "", str(first_did.get("did", "")).upper())
                    if did_clean and len(did_clean) % 2 == 0:
                        spaced = " ".join(did_clean[i : i + 2] for i in range(0, len(did_clean), 2))
                        raw2 = _send_verified_read_cmd(transport, f"{svc} {spaced}", logger=logger)
                        alive = _is_alive_bus_response(raw2)
            except Exception:
                alive = False
            finally:
                active_router.restore_default_bus(changed, default_sp=default_proto)

            if alive:
                statuses[key] = {"status": "reachable", "detail": _t("Erreichbar ({0})", ecu_cfg.get("tx_id", "CAN"))}
                reachable_count += 1
            else:
                statuses[key] = {"status": "unreachable", "detail": _t("Keine Antwort (nicht verbaut / anderer Bus)")}
    finally:
        try:
            transport.send_uds("AT ST 32")  # Standard-Timeout (~200 ms) wiederherstellen
        except Exception:
            pass

    return {
        "gateway_detected": gateway_detected,
        "statuses": statuses,
        "reachable_count": reachable_count,
        "aborted": aborted,
    }


class ReplayTransport(DummyTransport):
    """Deterministischer Offline-Transport für Plugin-Fixtures und Regressionstests."""

    def __init__(self, responses: dict[str, str]):
        super().__init__()
        self.responses = {str(k).strip().upper(): str(v) for k, v in (responses or {}).items()}
        self.sent: list[str] = []

    def send_uds(self, payload_hex: str) -> str:
        key = str(payload_hex).strip().upper()
        self.sent.append(key)
        if key.startswith("AT "):
            return "OK"
        return self.responses.get(key, "NO DATA")


def run_plugin_replay(plugin_data: dict) -> dict:
    """
    Führt eingebettete Plugin-Fixtures offline gegen den ReplayTransport aus.
    Rückgabe: {'total': int, 'passed': int, 'failed': int, 'details': list[str]}
    """
    lint_res = lint_plugin(plugin_data)
    if not lint_res["ok"]:
        return {
            "total": 0,
            "passed": 0,
            "failed": 1,
            "details": [f"Lint-Fehler: {'; '.join(lint_res['errors'])}"],
        }

    fixtures = plugin_data.get("fixtures") or []
    if not isinstance(fixtures, list) or not fixtures:
        return {"total": 0, "passed": 0, "failed": 0, "details": ["Keine Replay-Fixtures hinterlegt."]}

    passed = 0
    failed = 0
    details: list[str] = []

    for idx, fx in enumerate(fixtures):
        if not isinstance(fx, dict):
            failed += 1
            details.append(f"Fixture #{idx + 1}: kein Objekt")
            continue
        fx_name = str(fx.get("name", f"Fixture #{idx + 1}"))
        tr = ReplayTransport(fx.get("responses") or {})
        ecu_name_filter = str(fx.get("ecu", "")).strip()
        target_ecus = [
            e for e in plugin_data.get("ecus", [])
            if not ecu_name_filter or e.get("name") == ecu_name_filter
        ]
        if not target_ecus:
            failed += 1
            details.append(f"{fx_name}: ECU '{ecu_name_filter}' nicht im Plugin")
            continue

        all_dids: dict[str, str] = {}
        all_dtcs: list[str] = []
        try:
            for ecu_cfg in target_ecus:
                res = run_ecu_probe(tr, ecu_cfg, is_demo=False)
                for d in res.get("dids", []):
                    all_dids[d["did"]] = d["value"]
                for dtc in res.get("dtcs", []):
                    all_dtcs.append(dtc["code"])
        except Exception as exc:
            failed += 1
            details.append(f"{fx_name}: Laufzeitfehler ({exc})")
            continue

        fx_ok = True
        for did_key, exp_val in (fx.get("expect_dids") or {}).items():
            got = all_dids.get(str(did_key).upper())
            if got != exp_val:
                fx_ok = False
                details.append(f"{fx_name}: DID {did_key} erwartet '{exp_val}', erhalten '{got}'")
        if "expect_dtcs" in fx:
            exp_dtcs = list(fx.get("expect_dtcs") or [])
            if sorted(all_dtcs) != sorted(exp_dtcs):
                fx_ok = False
                details.append(f"{fx_name}: DTCs erwartet {exp_dtcs}, erhalten {all_dtcs}")

        if fx_ok:
            passed += 1
            details.append(f"{fx_name}: OK")
        else:
            failed += 1

    return {"total": passed + failed, "passed": passed, "failed": failed, "details": details}


from protocol.actuator_engine import (  # noqa: E402, F401
    _interpret_action_response,
    _read_live_vin_fail_closed,
    check_state_change_safety,
    execute_actuator_action,
    prepare_action_execution,
)
