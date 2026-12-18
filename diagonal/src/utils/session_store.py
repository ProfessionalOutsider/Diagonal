import datetime
import json
import os
import re
import shutil
import uuid

from utils.vin import is_valid_vin_format, normalize_vin, sanitize_vin_for_name

_RETENTION_DAYS = {
    "off": None,
    "1d": 1,
    "7d": 7,
    "30d": 30,
    "365d": 365,
}
_SAFE_FILE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_mkdir(path: str, mode: int = 0o700, chmod_existing: bool = True) -> tuple[bool, str]:
    try:
        existed = os.path.exists(path)
        os.makedirs(path, mode=mode, exist_ok=True)
        if not existed or chmod_existing:
            try:
                os.chmod(path, mode)
            except OSError:
                pass
        return True, "OK"
    except OSError as exc:
        return False, str(exc)


def _atomic_write_json_with_bak(path: str, data: object) -> tuple[bool, str]:
    parent = os.path.dirname(path)
    ok_dir, err_dir = _safe_mkdir(parent, 0o700)
    if not ok_dir:
        return False, err_dir

    tmp = f"{path}.tmp.{os.getpid()}"
    bak = f"{path}.bak"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())

        if os.path.isfile(path) and not os.path.islink(path):
            try:
                with open(path, "rb") as src_f:
                    old_bytes = src_f.read()
                bak_tmp = f"{bak}.tmp.{os.getpid()}"
                bfd = os.open(bak_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(bfd, "wb") as dst_f:
                    dst_f.write(old_bytes)
                    dst_f.flush()
                    os.fsync(dst_f.fileno())
                os.replace(bak_tmp, bak)
                try:
                    os.chmod(bak, 0o600)
                except OSError:
                    pass
            except Exception:
                pass

        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True, "OK"
    except OSError as exc:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        return False, str(exc)


def _load_json_with_bak(path: str):
    for cand in (path, f"{path}.bak"):
        if not os.path.isfile(cand) or os.path.islink(cand):
            continue
        try:
            with open(cand, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            continue
    return None


class SessionStore:
    """
    Zentrale, UI-unabhängige Verwaltung von Diagnose-Sitzungen:
    - Automatischer Start mit Verbindung, atomares .bak-Autosave (0o600)
    - Unterordner-Struktur <FIN_oder_Kennzeichen>_<Zeitstempel>_<Session-ID>/{csv,logs,ergebnisse}
    - Absturz-Wiederherstellung beim App-Start
    - Getrennte Führung von verifizierter FIN vs. manuell eingegebener FIN
    - Sichere Bereinigung abgeschlossener Sitzungen nach Aufbewahrungsfrist
    - Lokale Kundenhistorie (max. 10) für Schnellauswahl im Abschluss-Dialog
    """

    def __init__(self, config_dir: str):
        self.config_dir = config_dir
        self.active_path = os.path.join(config_dir, "active_session.json")
        self.active_bak_path = f"{self.active_path}.bak"
        self.sessions_dir = os.path.join(config_dir, "sessions")
        self.customers_path = os.path.join(config_dir, "customers.json")

    def _ensure_internal_dirs(self) -> tuple[bool, str]:
        ok1, err1 = _safe_mkdir(self.config_dir, 0o700)
        if not ok1:
            return False, err1
        return _safe_mkdir(self.sessions_dir, 0o700)

    @staticmethod
    def new_session(
        adapter_name: str = "",
        transport_kind: str = "",
        is_demo: bool = False,
    ) -> dict:
        now = datetime.datetime.now()
        now_iso = now.isoformat(timespec="seconds")
        return {
            "session_id": f"sess_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}",
            "status": "active",
            "started_at": now_iso,
            "ended_at": None,
            "updated_at": now_iso,
            "pinned": False,
            "adapter_name": str(adapter_name or ""),
            "transport_kind": str(transport_kind or ""),
            "is_demo": bool(is_demo),
            "vin": "",
            "vin_verified": False,
            "vehicle_info": {},
            "dtcs": {},
            "dtc_count": 0,
            "ecu_results": [],
            "volt_min_v": None,
            "volt_max_v": None,
            "customer": {},
            "work_note": "",
            "hints_note": "",
            "session_folder": "",
            "export_root": "",
            "exports": [],
            "_diagonal_managed": True,
        }

    @staticmethod
    def record_voltage(session: dict | None, volt: float | None):
        if not isinstance(session, dict) or volt is None:
            return
        v = round(float(volt), 2)
        vmin = session.get("volt_min_v")
        vmax = session.get("volt_max_v")
        session["volt_min_v"] = v if vmin is None else min(float(vmin), v)
        session["volt_max_v"] = v if vmax is None else max(float(vmax), v)

    @staticmethod
    def voltage_summary(session: dict | None) -> str:
        if not isinstance(session, dict):
            return "—"
        vmin = session.get("volt_min_v")
        vmax = session.get("volt_max_v")
        if not isinstance(vmin, (int, float)) or not isinstance(vmax, (int, float)):
            return "—"
        if abs(vmax - vmin) < 0.05:
            return f"{vmin:.1f} V"
        return f"{vmin:.1f}–{vmax:.1f} V"

    @staticmethod
    def compute_duration_text(session: dict | None, now: datetime.datetime | None = None) -> str:
        if not isinstance(session, dict) or not session.get("started_at"):
            return "—"
        try:
            start_dt = datetime.datetime.fromisoformat(str(session["started_at"]))
            end_raw = session.get("ended_at")
            end_dt = datetime.datetime.fromisoformat(str(end_raw)) if end_raw else (now or datetime.datetime.now())
            secs = max(0, int((end_dt - start_dt).total_seconds()))
        except Exception:
            return "—"
        mins, rem_s = divmod(secs, 60)
        hrs, rem_m = divmod(mins, 60)
        if hrs > 0:
            return f"{hrs} Std. {rem_m:02d} Min."
        if mins > 0:
            return f"{mins} Min. {rem_s:02d} Sek."
        return f"{rem_s} Sek."

    @staticmethod
    def set_vehicle_vin(session: dict | None, vin_raw: str | None, verified: bool = False):
        if not isinstance(session, dict):
            return
        cleaned = normalize_vin(vin_raw)
        if cleaned and is_valid_vin_format(cleaned):
            session["vin"] = cleaned
            session["vin_verified"] = bool(verified)
        else:
            session["vin"] = ""
            session["vin_verified"] = False

    @staticmethod
    def has_meaningful_data(session: dict | None) -> bool:
        if not isinstance(session, dict):
            return False
        if session.get("vin"):
            return True
        if session.get("dtcs") or session.get("dtc_count"):
            return True
        if session.get("ecu_results") or session.get("exports"):
            return True
        if str(session.get("work_note") or "").strip() or str(session.get("hints_note") or "").strip():
            return True
        cust = session.get("customer") or {}
        if any(str(v or "").strip() for v in cust.values()):
            return True
        return False

    def save_active_session(self, session: dict) -> tuple[bool, str]:
        ok_dirs, err = self._ensure_internal_dirs()
        if not ok_dirs:
            return False, err
        session["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        return _atomic_write_json_with_bak(self.active_path, session)

    def clear_active_session(self):
        for p in (self.active_path, self.active_bak_path):
            try:
                if os.path.exists(p) and not os.path.islink(p):
                    os.remove(p)
            except OSError:
                pass

    def find_recoverable_session(self) -> dict | None:
        raw = _load_json_with_bak(self.active_path)
        if not isinstance(raw, dict):
            return None
        if raw.get("status") not in ("active", "paused_disconnected"):
            return None
        if not self.has_meaningful_data(raw):
            return None
        return raw

    def ensure_session_folders(
        self,
        session: dict,
        export_root: str,
        vin_name_mode: str = "full",
    ) -> tuple[bool, str | None, str]:
        if not isinstance(session, dict):
            return False, None, "Ungültiges Sitzungsobjekt"

        existing = str(session.get("session_folder") or "").strip()
        if existing and os.path.isdir(existing) and not os.path.islink(existing):
            for sub in ("csv", "logs", "ergebnisse"):
                _safe_mkdir(os.path.join(existing, sub), 0o755)
            return True, existing, "OK"

        root_abs = os.path.abspath(os.path.expanduser(export_root or "~"))
        ok_root, err_root = _safe_mkdir(root_abs, 0o755, chmod_existing=False)
        if not ok_root:
            return False, None, f"Export-Ordner nicht beschreibbar: {err_root}"

        plate = str((session.get("customer") or {}).get("plate") or "")
        vin_tag = sanitize_vin_for_name(session.get("vin"), mode=vin_name_mode, plate=plate)
        try:
            dt = datetime.datetime.fromisoformat(str(session.get("started_at") or ""))
        except Exception:
            dt = datetime.datetime.now()
        ts_tag = dt.strftime("%Y-%m-%d_%H-%M-%S")
        session_tag = _SAFE_FILE_RE.sub("_", str(session.get("session_id") or "")).strip("._")
        folder_parts = [vin_tag, ts_tag]
        if session_tag:
            folder_parts.append(session_tag)
        folder_name = _SAFE_FILE_RE.sub("_", "_".join(folder_parts)).strip("._") or f"Sitzung_{ts_tag}"
        sess_dir = os.path.join(root_abs, folder_name)
        ok_dir, err_dir = _safe_mkdir(sess_dir, 0o755)
        if not ok_dir:
            return False, None, err_dir

        for sub in ("csv", "logs", "ergebnisse"):
            ok_sub, err_sub = _safe_mkdir(os.path.join(sess_dir, sub), 0o755)
            if not ok_sub:
                return False, None, err_sub

        # Markierer im Sitzungsordner, damit cleanup später nur echte Diagonal-Sitzungsordner erkennt
        marker = os.path.join(sess_dir, ".diagonal_session")
        try:
            if not os.path.exists(marker):
                with open(marker, "w", encoding="utf-8") as mf:
                    mf.write(str(session.get("session_id") or "") + "\n")
        except OSError:
            pass

        session["session_folder"] = sess_dir
        session["export_root"] = root_abs
        return True, sess_dir, "OK"

    def build_session_export_path(
        self,
        session: dict | None,
        category: str,
        kind_slug: str,
        ext: str,
        export_root: str,
        vin_name_mode: str = "full",
        anonymize: bool = False,
    ) -> tuple[bool, str, str]:
        cat = category if category in ("csv", "logs", "ergebnisse") else "ergebnisse"
        slug = _SAFE_FILE_RE.sub("_", str(kind_slug or "export")).strip("._") or "export"
        clean_ext = str(ext or "txt").lstrip(".").lower()
        ts_now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        if anonymize:
            root_abs = os.path.abspath(os.path.expanduser(export_root or "~"))
            target_dir = os.path.join(root_abs, cat)
            ok_dir, err = _safe_mkdir(target_dir, 0o755, chmod_existing=False)
            vin_raw = session.get("vin") if isinstance(session, dict) else ""
            vin_tag = sanitize_vin_for_name(vin_raw, mode="hash", plate="")
            fname = f"{slug}_{vin_tag}_{ts_now}.{clean_ext}"
            return ok_dir, os.path.join(target_dir, fname), err

        if isinstance(session, dict):
            ok_dir, sess_dir, err = self.ensure_session_folders(session, export_root, vin_name_mode=vin_name_mode)
            plate = str((session.get("customer") or {}).get("plate") or "")
            vin_tag = sanitize_vin_for_name(session.get("vin"), mode=vin_name_mode, plate=plate)
            fname = f"{slug}_{vin_tag}_{ts_now}.{clean_ext}"
            if ok_dir and sess_dir:
                return True, os.path.join(sess_dir, cat, fname), "OK"
            return False, os.path.join(os.path.expanduser(export_root or "~"), fname), err

        fname = f"{slug}_{ts_now}.{clean_ext}"
        return True, os.path.join(os.path.expanduser(export_root or "~"), fname), "OK"

    def _safe_completed_path(self, session_id: str) -> str | None:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", str(session_id or "")).strip("._")
        if not safe_id:
            return None
        real_base = os.path.realpath(self.sessions_dir)
        cand = os.path.realpath(os.path.join(real_base, f"{safe_id}.json"))
        try:
            if os.path.commonpath([real_base, cand]) != real_base:
                return None
        except ValueError:
            return None
        return cand

    def finalize_session(
        self,
        session: dict,
        save_customer: bool = True,
    ) -> tuple[bool, str]:
        if not isinstance(session, dict):
            return False, "Ungültige Sitzung"
        ok_dirs, err = self._ensure_internal_dirs()
        if not ok_dirs:
            return False, err

        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        session["status"] = "finished"
        if not session.get("ended_at"):
            session["ended_at"] = now_iso
        session["updated_at"] = now_iso
        session["duration_text"] = self.compute_duration_text(session)

        dest = self._safe_completed_path(session.get("session_id") or "")
        if not dest:
            return False, "Ungültige Sitzungs-ID"
        ok_w, err_w = _atomic_write_json_with_bak(dest, session)
        if not ok_w:
            return False, err_w

        if save_customer:
            self.record_recent_customer(session.get("customer") or {})

        self.clear_active_session()
        return True, dest

    def list_completed_sessions(self) -> list[dict]:
        if not os.path.isdir(self.sessions_dir):
            return []
        items: list[dict] = []
        for fname in os.listdir(self.sessions_dir):
            if not fname.endswith(".json") or fname.endswith(".bak"):
                continue
            fpath = os.path.join(self.sessions_dir, fname)
            if os.path.islink(fpath) or not os.path.isfile(fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("session_id"):
                    items.append(data)
            except Exception:
                continue
        items.sort(key=lambda s: s.get("ended_at") or s.get("updated_at") or s.get("started_at") or "", reverse=True)
        return items

    def _delete_managed_session_folder(self, sess: dict) -> bool:
        folder = str(sess.get("session_folder") or "").strip()
        exp_root = str(sess.get("export_root") or "").strip()
        if not folder or not exp_root or os.path.islink(folder) or not os.path.isdir(folder):
            return False
        marker = os.path.join(folder, ".diagonal_session")
        legacy_marker = os.path.join(folder, ".blueobd_session")
        if (not os.path.isfile(marker) or os.path.islink(marker)) and (not os.path.isfile(legacy_marker) or os.path.islink(legacy_marker)):
            return False
        try:
            real_root = os.path.realpath(exp_root)
            real_folder = os.path.realpath(folder)
            if os.path.commonpath([real_root, real_folder]) != real_root or real_folder == real_root:
                return False
            shutil.rmtree(real_folder)
            return True
        except Exception:
            return False

    def cleanup_completed_sessions(
        self,
        retention_code: str = "off",
        now: datetime.datetime | None = None,
    ) -> dict:
        days = _RETENTION_DAYS.get(retention_code)
        if days is None:
            return {"deleted_records": 0, "deleted_folders": 0}
        ref_now = now or datetime.datetime.now()
        cutoff = ref_now - datetime.timedelta(days=days)

        deleted_records = 0
        deleted_folders = 0
        for sess in self.list_completed_sessions():
            if sess.get("status") != "finished" or sess.get("pinned"):
                continue
            ts_raw = sess.get("ended_at") or sess.get("updated_at") or sess.get("started_at") or ""
            try:
                dt = datetime.datetime.fromisoformat(str(ts_raw))
            except Exception:
                continue
            if dt >= cutoff:
                continue
            fpath = self._safe_completed_path(sess["session_id"])
            if fpath and os.path.isfile(fpath) and not os.path.islink(fpath):
                try:
                    os.remove(fpath)
                    bak = f"{fpath}.bak"
                    if os.path.isfile(bak) and not os.path.islink(bak):
                        os.remove(bak)
                    deleted_records += 1
                except OSError:
                    continue
                if self._delete_managed_session_folder(sess):
                    deleted_folders += 1
        return {"deleted_records": deleted_records, "deleted_folders": deleted_folders}

    def delete_all_completed_sessions(self) -> dict:
        deleted_records = 0
        deleted_folders = 0
        for sess in self.list_completed_sessions():
            if sess.get("pinned"):
                continue
            fpath = self._safe_completed_path(sess["session_id"])
            if fpath and os.path.isfile(fpath) and not os.path.islink(fpath):
                try:
                    os.remove(fpath)
                    bak = f"{fpath}.bak"
                    if os.path.isfile(bak) and not os.path.islink(bak):
                        os.remove(bak)
                    deleted_records += 1
                except OSError:
                    continue
                if self._delete_managed_session_folder(sess):
                    deleted_folders += 1
        return {"deleted_records": deleted_records, "deleted_folders": deleted_folders}

    def get_recent_customers(self) -> list[dict]:
        raw = _load_json_with_bak(self.customers_path)
        if not isinstance(raw, list):
            return []
        return [dict(c) for c in raw if isinstance(c, dict)][:10]

    def record_recent_customer(self, customer: dict | None):
        if not isinstance(customer, dict):
            return
        clean = {
            k: str(customer.get(k) or "").strip()
            for k in ("name", "plate", "city", "phone", "vehicle", "mileage", "order_no", "note")
        }
        if not (clean["name"] or clean["plate"]):
            return
        existing = self.get_recent_customers()
        key = (clean["name"].lower(), clean["plate"].lower())
        filtered = [
            c for c in existing
            if (str(c.get("name", "")).strip().lower(), str(c.get("plate", "")).strip().lower()) != key
        ]
        filtered.insert(0, clean)
        self._ensure_internal_dirs()
        _atomic_write_json_with_bak(self.customers_path, filtered[:10])

    def clear_customer_history(self):
        for p in (self.customers_path, f"{self.customers_path}.bak"):
            try:
                if os.path.exists(p) and not os.path.islink(p):
                    os.remove(p)
            except OSError:
                pass
