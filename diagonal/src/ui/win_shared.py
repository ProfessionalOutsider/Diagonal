import re

from gi.repository import GLib

MAX_RECORDED_SAMPLES = 50000
BAUD_OPTIONS = ["38400", "115200", "500000", "9600"]

APP_CSS = """
:root {
    --accent-bg-color: var(--accent-blue);
    --accent-fg-color: #ffffff;
}
.volt-badge {
    border-radius: 999px;
    padding: 4px 11px;
    font-weight: 700;
    font-size: smaller;
    border: 1px solid alpha(@window_fg_color, 0.20);
}
.volt-idle {
    background-color: alpha(@window_fg_color, 0.12);
    color: @window_fg_color;
}
.volt-ok {
    background-color: #1b6e45;
    color: #ffffff;
}
.volt-low {
    background-color: #b01824;
    color: #ffffff;
}
.conn-badge {
    border-radius: 999px;
    padding: 3px 9px;
    background-color: alpha(@window_fg_color, 0.07);
    border: 1px solid alpha(@window_fg_color, 0.14);
}
.conn-badge:hover {
    background-color: alpha(@window_fg_color, 0.12);
}
.sig-bars {
    margin-bottom: 1px;
}
.sig-bar {
    min-width: 3px;
    border-radius: 1.5px;
    background-color: alpha(@window_fg_color, 0.20);
}
.sig-bar-1 { min-height: 4px; }
.sig-bar-2 { min-height: 7px; }
.sig-bar-3 { min-height: 10px; }
.sig-bar-4 { min-height: 13px; }
.sig-good  { background-color: @success_color; }
.sig-warn  { background-color: @warning_color; }
.sig-bad   { background-color: @error_color; }
.status-strip {
    background-color: alpha(@window_fg_color, 0.035);
    border-bottom: 1px solid alpha(@window_fg_color, 0.10);
    padding: 5px 14px;
}
.ampel-dot {
    min-width: 9px;
    min-height: 9px;
    border-radius: 999px;
}
.ampel-idle  { background-color: alpha(@window_fg_color, 0.28); }
.ampel-green { background-color: @success_color; }
.ampel-amber { background-color: @warning_color; }
.ampel-red   { background-color: @error_color; }
.mode-pill {
    border-radius: 999px;
    padding: 2px 10px;
    font-size: smaller;
    font-weight: 700;
}
.mode-ro {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}
.mode-ext {
    background-color: alpha(@warning_color, 0.18);
    color: @warning_color;
}
.bus-monitor-button {
    border: 1px solid alpha(@warning_color, 0.35);
    background-color: alpha(@warning_color, 0.10);
    color: @warning_color;
}
.bus-monitor-button:hover {
    background-color: alpha(@warning_color, 0.18);
}
.bus-monitor-button.bus-monitor-active {
    background-color: alpha(@warning_color, 0.24);
}
.monitor-strip {
    background-color: alpha(@warning_color, 0.08);
    border: 1px solid alpha(@warning_color, 0.26);
    border-radius: 10px;
    padding: 5px 14px;
}
.ecu-sidebar {
    background-color: alpha(@window_fg_color, 0.03);
    border-right: 1px solid alpha(@window_fg_color, 0.10);
}
.ecu-dot {
    min-width: 9px;
    min-height: 9px;
    border-radius: 999px;
}
.ecu-dot-green { background-color: @success_color; }
.ecu-dot-amber { background-color: @warning_color; }
.ecu-dot-red   { background-color: @error_color; }
.ecu-chip {
    border-radius: 999px;
    padding: 2px 10px;
    font-size: smaller;
    font-weight: 600;
}
.ecu-chip-blue  { background-color: color-mix(in srgb, var(--accent-color) 16%, transparent); color: var(--accent-color); }
.ecu-chip-green { background-color: alpha(@success_color, 0.16); color: @success_color; }
.ecu-chip-amber { background-color: alpha(@warning_color, 0.18); color: @warning_color; }
.ecu-chip-red   { background-color: alpha(@error_color, 0.16); color: @error_color; }
"""


def _esc(text) -> str:
    return GLib.markup_escape_text(str(text) if text is not None else "")
