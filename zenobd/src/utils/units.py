UNIT_SYSTEMS = [
    ("metric", "Metrisch (km/h, °C, kPa)"),
    ("imperial", "Imperial (mph, °F, psi)"),
]

_IMPERIAL_MAP: dict[str, tuple[str, callable]] = {
    "°C": ("°F", lambda v: v * 9.0 / 5.0 + 32.0),
    "km/h": ("mph", lambda v: v * 0.621371),
    "km": ("mi", lambda v: v * 0.621371),
    "kPa": ("psi", lambda v: v * 0.145038),
    "bar": ("psi", lambda v: v * 14.5038),
    "g/s": ("lb/min", lambda v: v * 0.132277),
    "L/h": ("gal/h", lambda v: v * 0.264172),
}


def convert_value_and_unit(val: float | None, metric_unit: str, unit_system: str = "metric") -> tuple[float | None, str]:
    unit = str(metric_unit or "").strip()
    if unit_system != "imperial" or val is None or unit not in _IMPERIAL_MAP:
        return val, unit
    target_unit, conv = _IMPERIAL_MAP[unit]
    return conv(float(val)), target_unit


def format_pid_value(val: float | None, metric_unit: str, unit_system: str = "metric") -> str:
    conv_val, unit = convert_value_and_unit(val, metric_unit, unit_system=unit_system)
    if conv_val is None:
        return "N/A"
    if unit in ("RPM", "°C", "°F", "km/h", "mph", "s", "min", "km", "mi", "kPa", "Nm", ""):
        return f"{int(round(conv_val))} {unit}".strip()
    return f"{conv_val:.1f} {unit}".strip()