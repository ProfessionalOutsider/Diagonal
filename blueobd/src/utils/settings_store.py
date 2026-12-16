import datetime
import json
import os
import re
import uuid

DEFAULT_SETTINGS: dict = {
    "language": "system",
    "time_axis_unit": "s",
    "theme": "system",
    "unit_system": "metric",
    "volt_warn_v": 11.0,
    "volt_green_v": 12.0,
    "volt_offset_v": 0.0,
    "show_workshop_in_pdf": True,
    "auto_save_job_on_close": True,
    "auto_save_dtc_report": False,
    "auto_save_dtc_format": "pdf",
    "csv_print_mode": "both",
    "ask_log_anonymize": True,
    "redact_community_logs": True,
    "hide_polling_default": True,
    "session_retention": "off",
    "vin_in_names": "full",
    "dont_save_customers": False,
    "show_experimental_plugins": False,
    "developer_demo_mode": False,
    "export_dir": "",
    "extra_plugin_dirs": [],
    "custom_presets": {},
}

DEFAULT_WORKSHOP: dict = {
    "company": "",
    "owner": "",
    "street": "",
    "city": "",
    "contact": "",
    "tax_id": "",
}


def _clamp_float(val, low: float, high: float, default: float) -> float:
    try:
        num = float(val)
        return max(low, min(high, num))
    except (TypeError, ValueError):
        return default


def _sanitize_settings(raw: dict) -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return cfg
    cfg.update(raw)
    if cfg.get("language") not in ("system", "de", "en"):
        cfg["language"] = "system"
    if cfg.get("time_axis_unit") not in ("s", "min"):
        cfg["time_axis_unit"] = "s"
    if cfg.get("theme") not in ("system", "light", "dark"):
        cfg["theme"] = "system"
    if cfg.get("unit_system") not in ("metric", "imperial"):
        cfg["unit_system"] = "metric"
    if cfg.get("auto_save_dtc_format") not in ("pdf", "txt", "both"):
        cfg["auto_save_dtc_format"] = "pdf"
    if cfg.get("csv_print_mode") not in ("both", "chart", "table"):
        cfg["csv_print_mode"] = "both"
    if cfg.get("session_retention") not in ("off", "1d", "7d", "30d", "365d"):
        cfg["session_retention"] = "off"
    if cfg.get("vin_in_names") not in ("full", "tail", "hash"):
        cfg["vin_in_names"] = "full"

    cfg["volt_warn_v"] = round(_clamp_float(cfg.get("volt_warn_v"), 9.5, 13.0, 11.0), 1)
    cfg["volt_green_v"] = round(_clamp_float(cfg.get("volt_green_v"), 10.5, 14.0, 12.0), 1)
    cfg["volt_offset_v"] = round(_clamp_float(cfg.get("volt_offset_v"), -2.0, 2.0, 0.0), 2)

    for bkey in (
        "show_workshop_in_pdf",
        "auto_save_job_on_close",
        "auto_save_dtc_report",
        "ask_log_anonymize",
        "redact_community_logs",
        "hide_polling_default",
        "dont_save_customers",
        "show_experimental_plugins",
    ):
        cfg[bkey] = bool(cfg.get(bkey))

    raw_dirs = cfg.get("extra_plugin_dirs")
    if not isinstance(raw_dirs, list):
        cfg["extra_plugin_dirs"] = []
    else:
        clean_dirs = []
        for d in raw_dirs:
            ds = str(d or "").strip()
            if ds and ds not in clean_dirs:
                clean_dirs.append(ds)
        cfg["extra_plugin_dirs"] = clean_dirs[:20]

    presets = cfg.get("custom_presets")
    if not isinstance(presets, dict):
        cfg["custom_presets"] = {}
    else:
        clean_presets = {}
        for k, v in presets.items():
            if isinstance(k, str) and k.strip() and isinstance(v, list):
                codes = [str(c).strip().upper() for c in v if isinstance(c, str) and c.strip()]
                if codes:
                    clean_presets[k.strip()[:48]] = codes
        cfg["custom_presets"] = clean_presets

    return cfg


class SettingsStore:
    """Persistente Offline-Verwaltung für Einstellungen, Werkstattdaten, Presets und Aufträge."""

    def __init__(self, config_dir: str):
        self.config_dir = config_dir
        self.settings_path = os.path.join(config_dir, "settings.json")
        self.workshop_path = os.path.join(config_dir, "workshop.json")
        self.jobs_dir = os.path.join(config_dir, "jobs")

    def _ensure_dirs(self):
        os.makedirs(self.config_dir, mode=0o700, exist_ok=True)
        os.makedirs(self.jobs_dir, mode=0o700, exist_ok=True)
        for d in (self.config_dir, self.jobs_dir):
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass

    @staticmethod
    def _atomic_write_json(path: str, data):
        parent = os.path.dirname(path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}"
        bak = f"{path}.bak"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            if os.path.isfile(path) and not os.path.islink(path):
                try:
                    with open(path, "rb") as sf:
                        old_bytes = sf.read()
                    bf_tmp = f"{bak}.tmp.{os.getpid()}"
                    bfd = os.open(bf_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(bfd, "wb") as bf:
                        bf.write(old_bytes)
                        bf.flush()
                        os.fsync(bf.fileno())
                    os.replace(bf_tmp, bak)
                except OSError:
                    pass
            os.replace(tmp, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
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

    def load_settings(self) -> dict:
        raw = self._load_json_with_bak(self.settings_path)
        if isinstance(raw, dict):
            return _sanitize_settings(raw)
        return dict(DEFAULT_SETTINGS)

    def save_settings(self, data: dict):
        clean = _sanitize_settings(data)
        self._atomic_write_json(self.settings_path, clean)

    def get_default_export_dir(self, settings: dict | None = None) -> str:
        cfg = settings if settings is not None else self.load_settings()
        custom = str(cfg.get("export_dir", "")).strip()
        if custom and os.path.isdir(custom):
            return custom
        for candidate in (
            os.path.expanduser("~/Downloads"),
            os.path.expanduser("~/Dokumente"),
            os.path.expanduser("~/Documents"),
            os.path.expanduser("~"),
        ):
            if os.path.isdir(candidate):
                return candidate
        return os.path.expanduser("~")

    def load_workshop(self) -> dict:
        data = dict(DEFAULT_WORKSHOP)
        raw = self._load_json_with_bak(self.workshop_path)
        if isinstance(raw, dict):
            for k in DEFAULT_WORKSHOP:
                data[k] = str(raw.get(k, "")).strip()
        return data

    def save_workshop(self, data: dict):
        clean = {k: str((data or {}).get(k, "")).strip() for k in DEFAULT_WORKSHOP}
        self._atomic_write_json(self.workshop_path, clean)

    @staticmethod
    def new_job_id() -> str:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"job_{ts}_{uuid.uuid4().hex[:6]}"

    def _safe_job_path(self, job_id: str) -> str | None:
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(job_id)).strip("._")
        if not safe_id:
            return None
        real_jobs = os.path.realpath(self.jobs_dir)
        cand = os.path.realpath(os.path.join(real_jobs, f"{safe_id}.json"))
        try:
            if os.path.commonpath([real_jobs, cand]) != real_jobs:
                return None
        except ValueError:
            return None
        return cand

    def save_job(self, job: dict) -> dict:
        self._ensure_dirs()
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        job_id = str(job.get("id") or "").strip() or self.new_job_id()
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", job_id).strip("._") or self.new_job_id()
        hints_txt = str(job.get("hints_note") or job.get("customer_hints") or "").strip()
        raw_sessions = job.get("sessions")
        sessions = [dict(s) for s in raw_sessions if isinstance(s, dict)][:50] if isinstance(raw_sessions, list) else []
        vmin = job.get("volt_min_v")
        vmax = job.get("volt_max_v")
        payload = {
            "id": safe_id,
            "created_at": job.get("created_at") or now_iso,
            "updated_at": now_iso,
            "status": job.get("status") or "offen",
            "customer": dict(job.get("customer") or {}),
            "work_done": str(job.get("work_done") or job.get("work_note") or "").strip(),
            "work_note": str(job.get("work_note") or job.get("work_done") or "").strip(),
            "hints_note": hints_txt,
            "customer_hints": hints_txt,
            "duration_text": str(job.get("duration_text") or "").strip(),
            "volt_min_v": round(float(vmin), 2) if isinstance(vmin, (int, float)) else None,
            "volt_max_v": round(float(vmax), 2) if isinstance(vmax, (int, float)) else None,
            "sessions": sessions,
            "vehicle_info": dict(job.get("vehicle_info") or {}),
            "dtc_report": str(job.get("dtc_report") or ""),
            "plugin_report": str(job.get("plugin_report") or ""),
        }
        dest = os.path.join(self.jobs_dir, f"{safe_id}.json")
        self._atomic_write_json(dest, payload)
        return payload

    def list_jobs(self) -> list[dict]:
        if not os.path.isdir(self.jobs_dir):
            return []
        jobs = []
        for fname in os.listdir(self.jobs_dir):
            if not fname.endswith(".json"):
                continue
            fpath = os.path.join(self.jobs_dir, fname)
            if os.path.islink(fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("id"):
                    jobs.append(data)
            except Exception:
                continue
        jobs.sort(key=lambda j: j.get("updated_at") or j.get("created_at") or "", reverse=True)
        return jobs

    def load_job(self, job_id: str) -> dict | None:
        self._ensure_dirs()
        path = self._safe_job_path(job_id)
        if not path or not os.path.isfile(path) or os.path.islink(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def delete_job(self, job_id: str) -> bool:
        self._ensure_dirs()
        path = self._safe_job_path(job_id)
        if path and os.path.isfile(path) and not os.path.islink(path):
            os.remove(path)
            return True
        return False
