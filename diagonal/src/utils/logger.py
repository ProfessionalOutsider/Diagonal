import datetime
import platform
import re
import threading
import time
from collections import deque

from utils.i18n import _t
from utils.vin import is_valid_vin_format, normalize_vin
from protocol.router import is_read_only_transport_command


class PrivacyLeakError(RuntimeError):
    """Wird ausgelöst, wenn nach der Anonymisierung noch FIN-Spuren entdeckt werden."""


_MAC_RE = re.compile(r"\b([0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}:[0-9A-Fa-f]{2}):(?:[0-9A-Fa-f]{2}:){2}[0-9A-Fa-f]{2}\b")
_PLAIN_VIN_HDR_RE = re.compile(
    r"(?im)(^\s*(?:VIN|FIN)\s*[:=]\s*)([A-HJ-NPR-Z0-9]{17})(\b|$)"
)
_VIN_TOKEN_RE = re.compile(r"\b([A-HJ-NPR-Z0-9]{17})\b")
_GENERIC_ADAPTER_TOKENS = (
    "OBDII", "OBD2", "ELM327", "STN", "OBDLINK", "VLINKER", "VGATE",
    "DEMO", "SIMULIERTER", "USB", "TTY", "WIFI", "BLUETOOTH", "STANDARD",
)


def _mask_vin_str(vin_raw: str) -> str:
    nv = normalize_vin(vin_raw)
    if len(nv) != 17:
        return "*****************"
    # Positionen 1..10 (WMI + Modell + Baujahr) bleiben für Plugin-Analyse erhalten; Werk + Seriennummer (11..17) werden geschwärzt
    return f"{nv[:10]}*******"


def _looks_like_real_vin(cand: str, known_vins: set[str]) -> bool:
    up = str(cand or "").upper()
    if up in known_vins:
        return True
    return is_valid_vin_format(up)


def _is_generic_adapter_name(name: str) -> bool:
    up = str(name or "").strip().upper()
    if not up:
        return True
    if _MAC_RE.fullmatch(up):
        return False
    return any(tok in up for tok in _GENERIC_ADAPTER_TOKENS)


def _extract_hex_byte_stream(text: str, strip_isotp_pci: bool = True) -> list[tuple[int, int, int]]:
    """
    Extrahiert Hex-Bytes mit ihren exakten String-Offs (start, end) aus ELM327/UDS/GMLAN-Logzeilen,
    optional inkl. Überspringen von ISO-TP-PCI-Bytes (01..07, 10..1F len, 20..2F) und CAN-Headern.
    """
    out: list[tuple[int, int, int]] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        line_start = pos
        pos += len(line)

        # Log-Zeitstempel/Prefix [HH:MM:SS.mmm] [RX  ] überspringen, nur Nutzteil nach ] bzw. -> prüfen
        scan_offset = 0
        m_rx = re.search(r"\]\s*\[[A-Z ]+\]\s*", line)
        if m_rx:
            scan_offset = m_rx.end()
        if "->" in line[scan_offset:]:
            arrow_idx = line.find("->", scan_offset)
            scan_offset = arrow_idx + 2

        sub = line[scan_offset:]
        # Nur Hex-Tokens sammeln (keine Klammer-Kommentare wie '(42 ms)' oder '(Teilenummer ...)')
        paren_idx = sub.find("(")
        if paren_idx != -1:
            sub = sub[:paren_idx]

        # Multi-Frame-Antworten auf einer Zeile sind per '|' getrennt — jeden Frame einzeln entpacken
        chunk_rel = 0
        for chunk in sub.split("|"):
            chunk_abs_start = line_start + scan_offset + chunk_rel
            chunk_rel += len(chunk) + 1
            tokens = list(re.finditer(r"\b[0-9A-Fa-f]{2,}\b", chunk))
            cleaned_tokens: list[tuple[str, int, int]] = []
            for idx, tm in enumerate(tokens):
                t_str = tm.group(0).upper()
                t_abs = chunk_abs_start + tm.start()
                if idx == 0 and len(t_str) in (3, 8) and strip_isotp_pci:
                    # 3-Hex/8-Hex CAN-Header (z. B. 7E8) oder 3-stellige ISO-TP-Länge (014)
                    continue
                if len(t_str) == 3:
                    continue
                if len(t_str) % 2 == 0 and len(t_str) >= 2:
                    byte_pairs = [
                        (int(t_str[k : k + 2], 16), t_abs + k, t_abs + k + 2)
                        for k in range(0, len(t_str), 2)
                    ]
                    cleaned_tokens.extend((f"{b:02X}", s, e) for b, s, e in byte_pairs)

            if not cleaned_tokens:
                continue

            if strip_isotp_pci and len(cleaned_tokens) >= 2:
                b0 = cleaned_tokens[0][0]
                b1 = cleaned_tokens[1][0]
                if b0[0] == "1" and len(cleaned_tokens) >= 4:
                    cleaned_tokens = cleaned_tokens[2:]
                elif b0[0] == "2" and len(cleaned_tokens) >= 2 and b0 not in ("22", "2E", "2F"):
                    cleaned_tokens = cleaned_tokens[1:]
                elif b0 == "22" and len(cleaned_tokens) >= 2 and b1 not in ("F1",):
                    cleaned_tokens = cleaned_tokens[1:]
                elif b0 in ("01", "02", "03", "04", "05", "06", "07") and b1 in ("49", "62", "5A", "7F"):
                    cleaned_tokens = cleaned_tokens[1:]

            for hbyte, s_pos, e_pos in cleaned_tokens:
                out.append((int(hbyte, 16), s_pos, e_pos))
    return out


def _redact_hex_vins_in_text(text: str, known_vins: set[str]) -> tuple[str, int]:
    chars = list(text)
    hex_vin_hits = 0
    seen_spans: set[tuple[int, int]] = set()

    for strip_pci in (True, False):
        stream = _extract_hex_byte_stream(text, strip_isotp_pci=strip_pci)
        if len(stream) < 17:
            continue
        ascii_chars = [chr(b) if 32 <= b <= 126 else "." for b, _s, _e in stream]
        ascii_str = "".join(ascii_chars)
        for idx in range(0, len(ascii_str) - 16):
            cand = ascii_str[idx : idx + 17]
            if not _looks_like_real_vin(cand, known_vins):
                continue
            key_span = (stream[idx][1], stream[idx + 16][2])
            if key_span not in seen_spans:
                seen_spans.add(key_span)
                hex_vin_hits += 1
            for offset in (10, 11, 12, 13, 14, 15, 16):
                _, s_pos, e_pos = stream[idx + offset]
                chars[s_pos:e_pos] = list("2A")

    return "".join(chars), hex_vin_hits


def verify_no_vin_leak(text: str, known_vins: set[str] | list[str] | None = None):
    known = {normalize_vin(v) for v in (known_vins or set()) if normalize_vin(v)}
    for m in _VIN_TOKEN_RE.finditer(text.upper()):
        tok = m.group(1)
        if "*" not in tok and _looks_like_real_vin(tok, known):
            raise PrivacyLeakError("Gegenprobe fehlgeschlagen: Klartext-FIN im anonymisierten Export erkannt.")

    for kv in known:
        if len(kv) == 17:
            if kv in text.upper() or kv[10:] in text.upper():
                raise PrivacyLeakError("Gegenprobe fehlgeschlagen: Seriennummer einer bekannten FIN noch im Klartext.")

    for strip_pci in (True, False):
        stream = _extract_hex_byte_stream(text, strip_isotp_pci=strip_pci)
        ascii_str = "".join(chr(b) if 32 <= b <= 126 else "." for b, _s, _e in stream)
        for idx in range(0, max(0, len(ascii_str) - 16)):
            cand = ascii_str[idx : idx + 17]
            if _looks_like_real_vin(cand, known):
                raise PrivacyLeakError("Gegenprobe fehlgeschlagen: Hex-codierte FIN noch in Rohdaten vorhanden.")
        for kv in known:
            if len(kv) == 17 and kv[10:] in ascii_str:
                raise PrivacyLeakError("Gegenprobe fehlgeschlagen: Hex-Seriennummer einer bekannten FIN noch vorhanden.")


def anonymize_log_text(
    text: str,
    extra_vins: list[str] | None = None,
    custom_adapter_names: list[str] | None = None,
    verify: bool = True,
) -> tuple[str, dict]:
    out = str(text or "")
    stats = {"vins": 0, "hex_vins": 0, "macs": 0, "adapters": 0}

    known_vins: set[str] = set()
    for ev in (extra_vins or []):
        nv = normalize_vin(ev)
        if len(nv) == 17 and is_valid_vin_format(nv):
            known_vins.add(nv)
    for m in _VIN_TOKEN_RE.finditer(out.upper()):
        if _looks_like_real_vin(m.group(1), known_vins):
            known_vins.add(m.group(1))
    for hm in _PLAIN_VIN_HDR_RE.finditer(out):
        nv = normalize_vin(hm.group(2))
        if len(nv) == 17:
            known_vins.add(nv)

    out, hex_hits = _redact_hex_vins_in_text(out, known_vins)
    stats["hex_vins"] = hex_hits

    def _repl_hdr(m):
        stats["vins"] += 1
        return f"{m.group(1)}{_mask_vin_str(m.group(2))}{m.group(3)}"

    out = _PLAIN_VIN_HDR_RE.sub(_repl_hdr, out)

    def _repl_vin_tok(m):
        tok = m.group(1)
        if _looks_like_real_vin(tok, known_vins):
            stats["vins"] += 1
            return _mask_vin_str(tok)
        return tok

    out = _VIN_TOKEN_RE.sub(_repl_vin_tok, out)

    for kv in list(known_vins):
        if len(kv) == 17 and kv in out.upper():
            out = re.sub(re.escape(kv), _mask_vin_str(kv), out, flags=re.IGNORECASE)
            stats["vins"] += 1

    def _repl_mac(m):
        stats["macs"] += 1
        return f"{m.group(1).upper()}:**:**:**"

    out = _MAC_RE.sub(_repl_mac, out)

    def _repl_adapter_hdr(m):
        val = m.group(2).strip()
        if not _is_generic_adapter_name(val):
            stats["adapters"] += 1
            return f"{m.group(1)}[Adapter entfernt]"
        return m.group(0)

    out = re.sub(r"(?im)^(Adapter\s*:\s*)(.+)$", _repl_adapter_hdr, out)

    for cname in (custom_adapter_names or []):
        cn = str(cname or "").strip()
        if cn and not _is_generic_adapter_name(cn) and cn in out:
            out = out.replace(cn, "[Adapter entfernt]")
            stats["adapters"] += 1

    header = _t("=== Diagonal Diagnose-Log ===")
    if out.startswith(header):
        note = _t("Anonymisiert: Ja (FIN/Hex-FIN, MAC, Adaptername geprüft)")
        if note not in out:
            out = out.replace(
                header + "\n",
                header + "\n" + note + "\n",
                1,
            )

    if verify:
        verify_no_vin_leak(out, known_vins)

    return out, stats


def redact_sensitive_text(text: str, extra_vins: list[str] | None = None) -> str:
    redacted, _stats = anonymize_log_text(text, extra_vins=extra_vins, verify=True)
    return redacted


class DiagnosticLogger:
    """Thread-sicherer Diagnose-Logger mit Ringpuffer, Live-Listener und gehärteter Anonymisierung."""

    def __init__(self, max_entries=2500):
        self._lock = threading.Lock()
        self._entries = deque(maxlen=max_entries)
        self._listeners = []
        self.adapter_info = {}

    def add_listener(self, callback):
        with self._lock:
            self._listeners.append(callback)

    def set_adapter_info(self, **kwargs):
        with self._lock:
            self.adapter_info.update({k: v for k, v in kwargs.items() if v is not None})

    def clear_vehicle_info(self):
        with self._lock:
            for k in ("VIN", "Bus"):
                self.adapter_info.pop(k, None)

    def log(self, level, message, is_polling=False):
        ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
        entry = {
            "ts": ts,
            "level": level.upper(),
            "msg": str(message).strip(),
            "polling": is_polling,
        }
        with self._lock:
            self._entries.append(entry)
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(entry)
            except Exception:
                pass

    def clear(self):
        with self._lock:
            self._entries.clear()

    def get_entries(self, include_polling=True):
        with self._lock:
            if include_polling:
                return list(self._entries)
            return [e for e in self._entries if not e["polling"]]

    @staticmethod
    def format_entry(entry):
        return f"[{entry['ts']}] [{entry['level']:<4}] {entry['msg']}"

    def build_export_text(
        self,
        include_polling=True,
        redact_sensitive: bool = False,
        extra_vins: list[str] | None = None,
        custom_adapter_names: list[str] | None = None,
        return_stats: bool = False,
    ):
        lines = [
            _t("=== Diagonal Diagnose-Log ==="),
            f"Zeitpunkt : {datetime.datetime.now().isoformat(timespec='seconds')}",
            f"System    : {platform.system()} {platform.release()} ({platform.machine()})",
            f"Python    : {platform.python_version()}",
        ]
        adapter_names: list[str] = [
            str(n).strip() for n in (custom_adapter_names or []) if str(n or "").strip()
        ]
        with self._lock:
            for k, v in self.adapter_info.items():
                lines.append(f"{k:<10}: {v}")
                if k == "Adapter" and v:
                    val = str(v).strip()
                    if val and val not in adapter_names:
                        adapter_names.append(val)
            entries = list(self._entries)

        lines.append("=" * 40)
        for e in entries:
            if not include_polling and e["polling"]:
                continue
            lines.append(self.format_entry(e))
        text = "\n".join(lines) + "\n"
        if redact_sensitive:
            red, stats = anonymize_log_text(
                text,
                extra_vins=extra_vins,
                custom_adapter_names=adapter_names,
                verify=True,
            )
            return (red, stats) if return_stats else red
        empty_stats = {"vins": 0, "hex_vins": 0, "macs": 0, "adapters": 0}
        return (text, empty_stats) if return_stats else text


class LoggingTransport:
    """Thread-sicherer Proxy um BluetoothRFCOMM / USB / WiFi / DummyTransport mit TX/RX-Logging."""

    def __init__(self, inner, logger, lock=None):
        self._inner = inner
        self._logger = logger
        self.lock = lock or threading.RLock()
        self.polling_context = False
        self.listen_mode = False
        self.last_io_ts = time.monotonic()
        self.last_rtt_ms: int | None = None
        self._rtt_samples: deque[int] = deque(maxlen=5)

    @property
    def avg_rtt_ms(self) -> int | None:
        if not self._rtt_samples:
            return self.last_rtt_ms
        return int(round(sum(self._rtt_samples) / len(self._rtt_samples)))

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def connect(self, target, *args, **kwargs):
        self._logger.log("INFO", _t("Verbinde Transport mit {0}...", target))
        t0 = time.monotonic()
        with self.lock:
            self._rtt_samples.clear()
            self.last_rtt_ms = None
            res = self._inner.connect(target, *args, **kwargs)
            self.last_io_ts = time.monotonic()
        dt = max(0, int((time.monotonic() - t0) * 1000))
        self._logger.log("INFO", _t("Transport geöffnet ({0} ms)", dt))
        return res

    def close(self):
        self._logger.log("INFO", _t("Schließe Transport-Verbindung."))
        self._rtt_samples.clear()
        self.last_rtt_ms = None
        if hasattr(self._inner, "close"):
            return self._inner.close()

    def set_listen_mode(self, enabled: bool):
        self.listen_mode = bool(enabled)

    def send_uds(self, cmd):
        cmd_clean = str(cmd).strip()
        is_poll = self.polling_context
        if self.listen_mode and not is_read_only_transport_command(cmd_clean):
            self._logger.log("WARN", _t("Bus-Monitor aktiv: Nicht lesender Befehl blockiert."), is_polling=is_poll)
            raise PermissionError(_t("Bus-Monitor aktiv: Nur lesende Diagnosebefehle sind erlaubt."))
        self._logger.log("TX", cmd_clean, is_polling=is_poll)
        t0 = time.monotonic()
        try:
            with self.lock:
                resp = self._inner.send_uds(cmd_clean)
                now_mono = time.monotonic()
                self.last_io_ts = now_mono
                dt = max(0, int((now_mono - t0) * 1000))
                self.last_rtt_ms = dt
                self._rtt_samples.append(dt)
            resp_fmt = " | ".join(line.strip() for line in str(resp).splitlines() if line.strip()) or _t("<leer>")
            self._logger.log("RX", f"{resp_fmt} ({dt} ms)", is_polling=is_poll)
            return resp
        except Exception as e:
            self._logger.log("ERR", _t("Fehler bei '{0}': {1}", cmd_clean, e), is_polling=is_poll)
            raise

    def monitor_stream(self, stop_event, on_event, mask: str = "", can_filter: str = "") -> dict:
        if not hasattr(self._inner, "monitor_stream"):
            raise RuntimeError(_t("Dieser Transport unterstützt keinen passiven Bus-Monitor."))
        with self.lock:
            stats = self._inner.monitor_stream(stop_event, on_event, mask=mask, can_filter=can_filter)
            self.last_io_ts = time.monotonic()
            return stats
