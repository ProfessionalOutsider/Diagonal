import hashlib
import re

from utils.i18n import _t

_VIN_ALLOWED_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def normalize_vin(raw: str | None) -> str:
    txt = str(raw or "").upper().replace("(DEMO)", "").strip()
    return re.sub(r"[^A-Z0-9]", "", txt)


def is_valid_vin_format(vin_raw: str | None) -> bool:
    norm = normalize_vin(vin_raw)
    return bool(_VIN_ALLOWED_RE.fullmatch(norm))


def validate_vin_input(raw: str | None) -> tuple[bool, str, str]:
    norm = normalize_vin(raw)
    if not norm:
        return False, "", _t("Bitte eine 17-stellige FIN eingeben.")
    if len(norm) != 17:
        return False, norm, _t("FIN hat {0} Zeichen statt 17.", str(len(norm)))
    if any(ch in norm for ch in ("I", "O", "Q")):
        return False, norm, _t("FIN darf gemäß ISO 3779 kein I, O oder Q enthalten.")
    if not _VIN_ALLOWED_RE.fullmatch(norm):
        return False, norm, _t("FIN enthält ungültige Zeichen.")
    return True, norm, "OK"


def extract_vin_wmi(vin_raw: str | None) -> str:
    norm = normalize_vin(vin_raw)
    return norm[:3] if len(norm) >= 3 else ""


def extract_vin_model_code(vin_raw: str | None) -> str:
    norm = normalize_vin(vin_raw)
    return norm[6:8] if len(norm) >= 8 else ""


def extract_vin_year_code(vin_raw: str | None) -> str:
    norm = normalize_vin(vin_raw)
    return norm[9] if len(norm) >= 10 else ""


def sanitize_vin_for_name(vin_raw: str | None, mode: str = "full", plate: str | None = None) -> str:
    norm = normalize_vin(vin_raw)
    if is_valid_vin_format(norm):
        if mode == "hash":
            digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8].upper()
            return f"FIN_{digest}"
        if mode == "tail":
            return norm[-6:]
        return norm
    clean_plate = _SAFE_NAME_RE.sub("_", str(plate or "").upper()).strip("._")
    if clean_plate:
        return clean_plate[:20]
    return "Ohne_FIN"
