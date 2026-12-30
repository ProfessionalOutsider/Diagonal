import json
import locale
import os
import re

SUPPORTED_LANGUAGES: list[tuple[str, str]] = [
    ("system", "Systemsprache (Auto) / System Default"),
    ("de", "Deutsch"),
    ("en", "English"),
]

_BUILTIN_TRANSLATIONS: dict[str, dict[str, str]] = {
    "de": {
        "app.name": "Diagonal",
        "voltage.idle": "-- V",
        "tab.connection": "Verbindung",
        "tab.vehicle": "Fahrzeug",
        "tab.diagnostics": "Fehler",
        "tab.livedata": "Dashboard",
        "tab.log": "Log",
        "menu.jobs": "Aufträge & Archiv…",
        "menu.save_job": "Aktuellen Auftrag speichern",
        "menu.new_job": "Neuer Auftrag (Felder leeren)",
        "menu.open_csv": "CSV-Messfahrt öffnen…",
        "menu.plugin_manager": "Plugin-Manager…",
        "menu.settings": "Einstellungen…",
        "menu.about": "Über Diagonal",
        "settings.title": "Einstellungen",
        "settings.page.workshop": "Werkstatt",
        "jobs.title": "Gespeicherte Aufträge",
        "jobs.saved_toast": "Auftrag gespeichert",
        "jobs.loaded_toast": "Auftrag geladen",
    },
    "en": {
        "app.name": "Diagonal",
        "voltage.idle": "-- V",
        "tab.connection": "Connection",
        "tab.vehicle": "Vehicle",
        "tab.diagnostics": "Faults",
        "tab.livedata": "Dashboard",
        "tab.log": "Log",
        "menu.jobs": "Jobs & Archive…",
        "menu.save_job": "Save current job",
        "menu.new_job": "New job (clear fields)",
        "menu.open_csv": "Open CSV drive log…",
        "menu.plugin_manager": "Plugin Manager…",
        "menu.settings": "Preferences…",
        "menu.about": "About Diagonal",
        "settings.title": "Preferences",
        "settings.page.workshop": "Workshop",
        "jobs.title": "Saved Jobs",
        "jobs.saved_toast": "Job saved",
        "jobs.loaded_toast": "Job loaded",
    },
}

_ACTIVE_LANG = "de"
_CONFIGURED_LANG = "de"
_EXTERNAL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "i18n")
_EXT_CACHE: dict[str, dict[str, str]] = {}


def resolve_system_language() -> str:
    """Ermittelt anhand der Linux-Locale automatisch 'de' oder 'en'."""
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        raw = str(os.environ.get(env_key, "") or "").strip()
        if raw:
            low = raw.split(":", 1)[0].split(".", 1)[0].strip().lower()
            if low.startswith("de"):
                return "de"
            if low:
                return "en"
    try:
        loc = locale.getlocale()[0] or ""
        if str(loc).lower().startswith("de"):
            return "de"
    except Exception:
        pass
    return "en"


def _load_external_lang(code: str) -> dict[str, str]:
    if code in _EXT_CACHE:
        return _EXT_CACHE[code]
    path = os.path.join(_EXTERNAL_DIR, f"{code}.json")
    loaded: dict[str, str] = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                loaded = {str(k): str(v) for k, v in data.items()}
        except Exception:
            loaded = {}
    _EXT_CACHE[code] = loaded
    return loaded


def set_language(lang_code: str) -> str:
    global _ACTIVE_LANG, _CONFIGURED_LANG
    code = str(lang_code or "system").strip().lower()
    if code not in ("system", "de", "en"):
        code = "de"
    _CONFIGURED_LANG = code
    _ACTIVE_LANG = resolve_system_language() if code == "system" else code
    return _ACTIVE_LANG


def get_language() -> str:
    return _ACTIVE_LANG


def get_configured_language() -> str:
    return _CONFIGURED_LANG


def _t(text: str, *args, **kwargs) -> str:
    """Übersetzt deutsche Quelltexte anhand von src/i18n/en.json (Standard-Fallback: Deutsch)."""
    if _ACTIVE_LANG == "en":
        ext_map = _load_external_lang("en")
        out = ext_map.get(text) or text
    else:
        out = text
    if args or kwargs:
        try:
            return out.format(*args, **kwargs)
        except Exception:
            return out
    return out


_DURATION_PATTERNS = (
    (re.compile(r"^(\d+) Std\. (\d{2}) Min\.$"), "{0} Std. {1} Min."),
    (re.compile(r"^(\d+) Min\. (\d{2}) Sek\.$"), "{0} Min. {1} Sek."),
    (re.compile(r"^(\d+) Sek\.$"), "{0} Sek."),
)


def localize_duration_text(text: str) -> str:
    if not isinstance(text, str):
        return str(text)
    stripped = text.strip()
    for pattern, template in _DURATION_PATTERNS:
        match = pattern.fullmatch(stripped)
        if match:
            return _t(template, *match.groups())
    return text


def t(key: str, default: str | None = None, **kwargs) -> str:
    lang_map = _BUILTIN_TRANSLATIONS.get(_ACTIVE_LANG, {})
    ext_map = _load_external_lang(_ACTIVE_LANG) if _ACTIVE_LANG != "de" else {}
    de_map = _BUILTIN_TRANSLATIONS["de"]
    text = ext_map.get(key) or lang_map.get(key) or de_map.get(key) or default or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def get_translation_stats() -> dict[str, int]:
    en_map = _load_external_lang("en")
    total = len(en_map)
    translated = sum(1 for v in en_map.values() if isinstance(v, str) and v.strip())
    return {
        "total_keys": total,
        "translated_keys": translated,
    }
