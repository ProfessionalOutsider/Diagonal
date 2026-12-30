from __future__ import annotations
from utils.i18n import _t

from protocol.plugin_loader import match_plugin_to_vehicle, plugin_brand_label, plugin_matches_vin

FILTER_AUTO = "__AUTO__"
FILTER_ALL = "__ALL__"


def compute_entry_status_meta(
    ent: dict,
    scan_statuses_by_key: dict,
    probe_results_by_key: dict,
    connected: bool,
) -> tuple[str, str, int]:
    """Liefert (icon, text, sort_rank): Erreichbar/Fehler oben, Ungeprüft Mitte, Nicht erreicht unten."""
    key = ent["key"]
    dtcs = ent.get("dtcs") or []
    probe_res = probe_results_by_key.get(key) or {}
    if probe_res.get("dtcs"):
        n = len(dtcs) + len(probe_res["dtcs"])
        return "🔴", _t("{0} Fehler", n), 0
    if dtcs:
        return "🔴", _t("{0} Fehler", len(dtcs)), 0
    st = scan_statuses_by_key.get(key) or {}
    code = st.get("status")
    if code == "reachable":
        return "🟢", _t("Erreichbar"), 1
    if code == "bus_unsupported":
        return "⚠️", _t("Anderer Bus"), 3
    if code == "unreachable":
        return "⚪", _t("Keine Antwort"), 4
    if ent.get("is_builtin") and connected:
        return "🟢", _t("OBD-II Basis"), 1
    return "•", _t("Nicht geprüft"), 2


def build_merged_ecu_catalog(
    plugins: list[dict],
    vehicle_info: dict | None = None,
    dtc_grouped: dict | None = None,
    scan_statuses_by_key: dict | None = None,
    probe_results_by_key: dict | None = None,
    connected: bool = False,
    filter_mode: str = FILTER_AUTO,
    part_numbers: list[str] | None = None,
) -> tuple[list[dict], str]:
    """
    Erstellt die deduplizierte Steuergeräte-Liste ohne GTK-Abhängigkeit.
    Alle Plugins werden nach kanonischer CAN-Adresse (tx_id, rx_id) gemerged.
    Rückgabe: (entries, filter_status_text).
    """
    vinfo = dict(vehicle_info or {})
    dtcs_by_ecu = dict(dtc_grouped or {})
    scan_map = dict(scan_statuses_by_key or {})
    probe_map = dict(probe_results_by_key or {})

    vin = str(vinfo.get("vin") or "").strip()
    has_real_vin = bool(
        vin
        and "Unbekannt" not in vin
        and "Nicht verfügbar" not in vin
        and "(demo)" not in vin.lower()
    )

    def _match_status(plugin_data: dict) -> str | None:
        if not has_real_vin:
            return None
        status, _reason = match_plugin_to_vehicle(
            plugin_data, vin, part_numbers=part_numbers
        )
        return status

    if filter_mode == FILTER_AUTO:
        if has_real_vin:
            filter_label = _t("Auto-Filter: FIN {0}…", vin[:8])
        elif connected:
            filter_label = _t("Verbunden (ohne FIN — Basis + allgemeine UDS)")
        else:
            filter_label = _t("Offline-Basisansicht (Marke links wählbar)")
    elif filter_mode == FILTER_ALL:
        filter_label = _t("Alle Marken ({0} Plugins)", len(plugins))
    else:
        filter_label = _t("Markenfilter: {0}", filter_mode)

    ecm_dtcs = [
        item for k, v in dtcs_by_ecu.items()
        if ("ECM" in k or "Motor" in k or "7E8" in k)
        for item in v
    ]
    ecm_entry = {
        "key": "ecm_builtin",
        "name": _t("Motor (ECM)"),
        "addr": "7E0 / OBD-II",
        "plugins": [],
        "ecus": [],
        "dtcs": ecm_dtcs,
        "is_builtin": True,
        "brand": _t("OBD-II Basis"),
    }
    entries: list[dict] = [ecm_entry]

    for ecu_name, items in dtcs_by_ecu.items():
        if "ECM" in ecu_name or "Motor" in ecu_name or "7E8" in ecu_name:
            continue
        entries.append({
            "key": f"dtc_{ecu_name}",
            "name": _t(ecu_name),
            "addr": "CAN / KWP",
            "plugins": [],
            "ecus": [],
            "dtcs": list(items),
            "is_builtin": False,
            "brand": _t("Fahrzeug-Scan"),
        })

    def _plugin_sort_key(p: dict):
        if has_real_vin:
            rank = {"match": 0, "unclear": 1, "mismatch": 2}[_match_status(p)]
            return (rank, plugin_brand_label(p), str(p.get("name", "")))
        _matched, specific = plugin_matches_vin(p, "")
        return (1 if not specific else 2, plugin_brand_label(p), str(p.get("name", "")))

    by_addr: dict[str, dict] = {}
    for p in sorted(plugins, key=_plugin_sort_key):
        _matched, specific = plugin_matches_vin(p, vin if has_real_vin else "")
        brand_lbl = plugin_brand_label(p)

        if filter_mode == FILTER_ALL:
            include = True
        elif filter_mode == FILTER_AUTO:
            include = _match_status(p) == "match" if has_real_vin else (not specific)
        else:
            include = (brand_lbl == filter_mode) or (not specific)

        if not include:
            continue

        for ecu_cfg in p.get("ecus", []):
            ename = str(ecu_cfg.get("name", p.get("name", _t("Steuergerät")))).strip()
            tx = str(ecu_cfg.get("tx_id", "")).strip().upper() or "AUTO"
            rx = str(ecu_cfg.get("rx_id", "")).strip().upper()
            if "motor" in ename.lower() or "ecm" in ename.lower() or tx == "7E0":
                ecm_entry["plugins"].append(p)
                ecm_entry["ecus"].append(ecu_cfg)
                continue
            addr_key = f"{tx}_{rx}" if tx != "AUTO" else f"{ename.lower()}_{rx.lower()}"
            existing_ent = by_addr.get(addr_key)
            if existing_ent is not None:
                existing_ent["plugins"].append(p)
                existing_ent["ecus"].append(ecu_cfg)
                if existing_ent["brand"] == "Allgemein (OBD / UDS)" and brand_lbl != "Allgemein (OBD / UDS)":
                    existing_ent["brand"] = brand_lbl
            else:
                ent_new = {
                    "key": f"ecu_{addr_key}",
                    "name": ename,
                    "addr": tx,
                    "plugins": [p],
                    "ecus": [ecu_cfg],
                    "dtcs": [],
                    "is_builtin": False,
                    "brand": brand_lbl,
                }
                by_addr[addr_key] = ent_new
                entries.append(ent_new)

    if ecm_entry["plugins"]:
        def _pair_rank(pair):
            if has_real_vin:
                rank = {"match": 0, "unclear": 1, "mismatch": 2}[_match_status(pair[0] or {})]
                return (rank, str((pair[0] or {}).get("name", "")))
            _m, sp = plugin_matches_vin(pair[0], "")
            return (1 if not sp else 2, str(pair[0].get("name", "")))

        paired = sorted(zip(ecm_entry["plugins"], ecm_entry["ecus"]), key=_pair_rank)
        ecm_entry["plugins"] = [a for a, _b in paired]
        ecm_entry["ecus"] = [b for _a, b in paired]

    for ent in entries:
        icon, st_txt, rank = compute_entry_status_meta(ent, scan_map, probe_map, connected)
        ent["status_icon"] = icon
        ent["status_text"] = st_txt
        ent["_rank"] = 0 if ent["is_builtin"] else rank
        ent["plugin"] = ent["plugins"][0] if ent["plugins"] else None
        ent["ecu"] = ent["ecus"][0] if ent["ecus"] else None
        ent["dropdown_sub"] = f"{ent['addr']} • {st_txt} • {_t(str(ent['brand']))}"

    entries.sort(key=lambda e: (e["_rank"], e["brand"], e["name"]))
    return entries, filter_label


def merge_ecu_probe_config(
    ent: dict,
    explicit_plugin: dict | None = None,
    explicit_ecu: dict | None = None,
    vin: str = "",
    part_numbers: list[str] | None = None,
) -> tuple[dict | None, dict | None]:
    """
    Führt alle read_dids sowie uds_dtc_cmd/gmlan_dtc_cmd über mehrere Plugins derselben ECU-Adresse zusammen.
    So gehen bei kombinierten Read-Only- und Stellglied-Plugins keine Abfragen verloren.
    """
    plugin = ent.get("plugin") or explicit_plugin
    ecus_list = list(ent.get("ecus") or [])
    plugins_list = list(ent.get("plugins") or [])
    if not ecus_list:
        return plugin, explicit_ecu

    pairs = [(plugins_list[i] if i < len(plugins_list) else plugin, ec) for i, ec in enumerate(ecus_list)]
    has_match_vin = bool(
        vin
        and "Unbekannt" not in vin
        and "Nicht verfügbar" not in vin
        and "(demo)" not in vin.lower()
    )
    if has_match_vin:
        matched_pairs = []
        for pair in pairs:
            status, _reason = match_plugin_to_vehicle(
                pair[0] or {}, vin, part_numbers=part_numbers
            )
            if status == "match":
                matched_pairs.append(pair)
        if not matched_pairs:
            return None, None
        pairs = matched_pairs

    best_plugin, best_ecu = pairs[0]
    if len(pairs) == 1:
        return best_plugin, (explicit_ecu or best_ecu)

    merged = dict(best_ecu)
    seen_dids: set[tuple[str, str]] = set()
    merged_dids: list[dict] = []
    uds_dtc = str(merged.get("uds_dtc_cmd", "")).strip()
    gmlan_dtc = str(merged.get("gmlan_dtc_cmd", "")).strip()

    for _p, ec in pairs:
        if not uds_dtc and str(ec.get("uds_dtc_cmd", "")).strip():
            uds_dtc = str(ec.get("uds_dtc_cmd", "")).strip()
        if not gmlan_dtc and str(ec.get("gmlan_dtc_cmd", "")).strip():
            gmlan_dtc = str(ec.get("gmlan_dtc_cmd", "")).strip()
        default_svc = "1A" if str(ec.get("protocol", "")).lower() == "gmlan" else "22"
        for item in (ec.get("read_dids") or []):
            if not isinstance(item, dict):
                continue
            svc = str(item.get("service", default_svc)).strip().upper()
            did = str(item.get("did", "")).strip().upper()
            if (svc, did) not in seen_dids:
                seen_dids.add((svc, did))
                merged_dids.append(item)

    if merged_dids:
        merged["read_dids"] = merged_dids
    if uds_dtc:
        merged["uds_dtc_cmd"] = uds_dtc
    if gmlan_dtc:
        merged["gmlan_dtc_cmd"] = gmlan_dtc
    return best_plugin, merged


def snap_csv_crosshair(
    active_series: list[dict],
    hx_raw: float,
    hy_raw: float,
    pad_l: float,
    pad_t: float,
    pw: float,
    ph: float,
) -> dict | None:
    """
    Berechnet Fadenkreuz-Koordinaten und eingerastete Kanalwerte (ohne GTK/Cairo-Abhängigkeit).
    Rückgabe None, wenn keine Daten vorliegen oder Maus außerhalb des Plotbereichs steht.
    """
    valid = [s for s in (active_series or []) if len(s.get("points") or []) >= 2]
    if not valid or pw <= 0 or ph <= 0:
        return None
    if not (pad_l - 8 <= hx_raw <= pad_l + pw + 8 and pad_t - 8 <= hy_raw <= pad_t + ph + 8):
        return None

    hx = min(max(float(hx_raw), pad_l), pad_l + pw)
    hy = min(max(float(hy_raw), pad_t), pad_t + ph)
    all_x = [p[0] for s in valid for p in s["points"]]
    x_min, x_max = min(all_x), max(all_x)
    x_span = max(x_max - x_min, 1e-6)

    t_cursor = x_min + ((hx - pad_l) / pw) * x_span
    ref_pts = valid[0]["points"]
    t_snap = min(ref_pts, key=lambda p: abs(p[0] - t_cursor))[0]
    gx_snap = pad_l + ((t_snap - x_min) / x_span) * pw

    items: list[dict] = []
    for s in valid:
        pts = s["points"]
        px_i, py_i = min(pts, key=lambda p: abs(p[0] - t_snap))
        y_min = float(s.get("min", min(p[1] for p in pts)))
        y_max = float(s.get("max", max(p[1] for p in pts)))
        y_span = max(y_max - y_min, 1e-6)
        gx_i = pad_l + ((px_i - x_min) / x_span) * pw
        gy_i = pad_t + ph - ((py_i - y_min) / y_span) * ph
        items.append({
            "key": s.get("key", ""),
            "unit": s.get("unit", ""),
            "color": s.get("color", (0.2, 0.6, 0.9)),
            "x": px_i,
            "value": py_i,
            "gx": gx_i,
            "gy": gy_i,
        })

    return {
        "t_snap": t_snap,
        "gx_snap": gx_snap,
        "hy": hy,
        "items": items,
    }
