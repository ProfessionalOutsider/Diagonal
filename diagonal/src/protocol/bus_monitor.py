import datetime
import re
import struct
import time
from dataclasses import dataclass
from typing import Callable

from utils.atomic import atomic_output_path

MAX_MONITOR_FRAMES = 50000

PCAP_MAGIC_LE = 0xA1B2C3D4
PCAP_VERSION_MAJOR = 2
PCAP_VERSION_MINOR = 4
PCAP_SNAPLEN = 65535
LINKTYPE_CAN_SOCKETCAN = 227
CAN_EFF_FLAG = 0x80000000

FILTER_PRESETS = [
    ("diag_7xx", "Diagnose 7xx (CM 700 / CF 700)", "700", "700"),
    ("custom", "Benutzerdefiniert (Maske / Filter)", "", ""),
    ("all", "Alle Frames (ungefiltert — BUFFER FULL Risiko)", "", ""),
]

_STATUS_TOKENS = (
    "BUFFER FULL",
    "UNABLE TO CONNECT",
    "BUS INIT",
    "BUS ERROR",
    "CAN ERROR",
    "DATA ERROR",
    "RX ERROR",
    "STOPPED",
    "NO DATA",
    "SEARCHING",
)

_IGNORE_EXACT = {"", ">", "ATMA", "OK", "?"}
_SPACED_FRAME_RE = re.compile(r"^([0-9A-F]{3}|[0-9A-F]{8})\s+(.*)$")
_COMPACT_FRAME_RE = re.compile(r"^([0-9A-F]{3}|[0-9A-F]{8})([0-9A-F]*)$")
_HEX_BYTE_RE = re.compile(r"^[0-9A-F]{2}$")
_HEX_FILTER_RE = re.compile(r"^(?:[0-9A-F]{3}|[0-9A-F]{8})$")


@dataclass
class CANFrame:
    timestamp: float
    can_id: int
    is_extended: bool
    data: bytes
    raw: str = ""


def validate_can_filter(mask_raw: str, filter_raw: str) -> tuple[bool, str, str, str]:
    """Validiert optionales ELM327-Hardwarefilterpaar (beide leer = ungefiltert, oder 3/8 Hex-Stellen gleicher Breite)."""
    mask = str(mask_raw or "").strip().upper()
    flt = str(filter_raw or "").strip().upper()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in (mask + flt)):
        return False, "", "", "Ungültige Steuerzeichen in Maske oder Filter."
    if not mask and not flt:
        return True, "", "", ""
    if not mask or not flt:
        return False, "", "", "Bitte sowohl Maske als auch Filter angeben (oder beide leer lassen)."
    if not _HEX_FILTER_RE.fullmatch(mask) or not _HEX_FILTER_RE.fullmatch(flt):
        return False, "", "", "Maske und Filter müssen exakt 3 (11-bit) oder 8 (29-bit) Hex-Zeichen haben."
    if len(mask) != len(flt):
        return False, "", "", "Maske und Filter müssen dieselbe ID-Breite haben (beide 3 oder beide 8 Stellen)."
    return True, mask, flt, ""


def frame_matches_filter(can_id: int, is_extended: bool, mask_hex: str, filter_hex: str) -> bool:
    """Software-Gegenprobe für Demo-Transport und konsistente Filterlogik."""
    if not mask_hex or not filter_hex:
        return True
    want_ext = len(mask_hex) == 8
    if is_extended != want_ext:
        return False
    mask_val = int(mask_hex, 16)
    filter_val = int(filter_hex, 16)
    return (can_id & mask_val) == (filter_val & mask_val)


def parse_elm_can_line(line: str, ts: float | None = None) -> tuple[str, CANFrame | str | None]:
    """Parst eine einzelne ELM327-Zeile im Format AT H1 / AT S1 / AT CAF0."""
    raw = str(line or "").replace("\r", "").replace("\n", "").replace(">", "").strip()
    if not raw:
        return "ignore", None
    up = raw.upper()
    if up in _IGNORE_EXACT:
        return "ignore", None

    # ELM327 hängt teils '<DATA ERROR' oder '<RX ERROR' direkt hinter beschädigte Frames
    if "<" in up:
        for tok in ("DATA ERROR", "RX ERROR"):
            if tok in up:
                return "status", tok
        return "status", "FRAME ERROR"

    for tok in _STATUS_TOKENS:
        if tok in up:
            return "status", tok

    # Bevorzugt Format mit Leerzeichen (AT H1 + AT S1)
    m = _SPACED_FRAME_RE.match(up)
    if m:
        id_hex, rest = m.group(1), m.group(2).strip()
        tokens = rest.split() if rest else []
        if tokens and all(_HEX_BYTE_RE.fullmatch(t) for t in tokens) and len(tokens) <= 8:
            data = bytes(int(t, 16) for t in tokens)
            return "frame", CANFrame(
                timestamp=time.time() if ts is None else float(ts),
                can_id=int(id_hex, 16),
                is_extended=len(id_hex) == 8,
                data=data,
                raw=raw,
            )

    # Fallback für kompakte Ausgabe ohne Leerzeichen (AT S0)
    compact = re.sub(r"\s+", "", up)
    mc = _COMPACT_FRAME_RE.fullmatch(compact)
    if mc:
        id_hex, data_hex = mc.group(1), mc.group(2)
        if len(data_hex) % 2 == 0 and len(data_hex) <= 16:
            data = bytes.fromhex(data_hex) if data_hex else b""
            return "frame", CANFrame(
                timestamp=time.time() if ts is None else float(ts),
                can_id=int(id_hex, 16),
                is_extended=len(id_hex) == 8,
                data=data,
                raw=raw,
            )

    return "ignore", None


def format_can_frame_line(frame: CANFrame) -> str:
    dt = datetime.datetime.fromtimestamp(frame.timestamp)
    ts_str = dt.strftime("%H:%M:%S.%f")[:-3]
    id_str = f"{frame.can_id:08X}" if frame.is_extended else f"{frame.can_id:03X}"
    data_str = " ".join(f"{b:02X}" for b in frame.data)
    return f"[{ts_str}] {id_str} [{len(frame.data)}] {data_str}".rstrip()


def format_candump_log(frames: list[CANFrame], iface: str = "can0") -> str:
    lines: list[str] = []
    for frame in frames:
        id_str = f"{frame.can_id:08X}" if frame.is_extended else f"{frame.can_id:03X}"
        data_hex = frame.data.hex().upper()
        lines.append(f"({frame.timestamp:.6f}) {iface} {id_str}#{data_hex}")
    return ("\n".join(lines) + "\n") if lines else ""


def encode_pcap_socketcan(frames: list[CANFrame]) -> bytes:
    """Erzeugt eine standardkonforme libpcap-Datei mit LINKTYPE_CAN_SOCKETCAN (DLT 227)."""
    chunks = [
        struct.pack(
            "<IHHiIII",
            PCAP_MAGIC_LE,
            PCAP_VERSION_MAJOR,
            PCAP_VERSION_MINOR,
            0,
            0,
            PCAP_SNAPLEN,
            LINKTYPE_CAN_SOCKETCAN,
        )
    ]
    for frame in frames:
        ts_sec = int(frame.timestamp)
        ts_usec = int(round((frame.timestamp - ts_sec) * 1_000_000))
        if ts_usec >= 1_000_000:
            ts_sec += 1
            ts_usec -= 1_000_000
        elif ts_usec < 0:
            ts_usec = 0
        payload = bytes(frame.data[:8])
        can_id_field = (frame.can_id & 0x1FFFFFFF) | CAN_EFF_FLAG if frame.is_extended else (frame.can_id & 0x7FF)
        # Wireshark DLT 227 erwartet can_id in Network Byte Order (Big-Endian) + dlc + 3 Pad-Bytes + 8 Datenbytes
        can_pkt = struct.pack(">IB3x8s", can_id_field, len(payload), payload.ljust(8, b"\x00"))
        chunks.append(struct.pack("<IIII", ts_sec, ts_usec, len(can_pkt), len(can_pkt)))
        chunks.append(can_pkt)
    return b"".join(chunks)


def write_pcap_socketcan(out_path: str, frames: list[CANFrame]) -> None:
    data = encode_pcap_socketcan(frames)
    with atomic_output_path(out_path) as tmp_path:
        with open(tmp_path, "wb") as fh:
            fh.write(data)


def write_candump_log(out_path: str, frames: list[CANFrame], iface: str = "can0") -> None:
    text = format_candump_log(frames, iface=iface)
    with atomic_output_path(out_path) as tmp_path:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(text)


def build_monitor_export_filename(ext: str) -> str:
    """Erzeugt einen eindeutigen Dateinamen ohne FIN, klar markiert als nicht anonymisiert."""
    clean_ext = str(ext or "pcap").lstrip(".").lower()
    if clean_ext not in ("pcap", "log"):
        clean_ext = "pcap"
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"bus_monitor_{stamp}_UNANON.{clean_ext}"


def run_elm_monitor_stream(
    send_at: Callable[[str], str],
    raw_write: Callable[[bytes], None],
    read_chunk: Callable[[float], bytes],
    reset_prompt_buffer: Callable[[], None],
    stop_event,
    on_event: Callable[[str, object], None],
    mask: str = "",
    can_filter: str = "",
    max_restarts: int = 200,
) -> dict:
    """
    Führt einen passiven ELM327-ATMA-Stream mit hart kodierter Setup-Sequenz aus
    und stellt Header/Filter/Auto-Receive im finally-Block zuverlässig wieder her.
    """
    ok, clean_mask, clean_filter, err = validate_can_filter(mask, can_filter)
    if not ok:
        raise ValueError(err)

    csm_resp = ""
    try:
        csm_resp = str(send_at("AT CSM 1") or "").upper()
    except Exception:
        csm_resp = ""
    csm_confirmed = ("OK" in csm_resp) and ("?" not in csm_resp)

    for cmd in ("AT H1", "AT S1", "AT AL", "AT CAF0"):
        send_at(cmd)

    if clean_mask and clean_filter:
        send_at(f"AT CM {clean_mask}")
        send_at(f"AT CF {clean_filter}")
    else:
        send_at("AT AR")

    on_event(
        "meta",
        {
            "csm_confirmed": csm_confirmed,
            "mask": clean_mask,
            "filter": clean_filter,
        },
    )

    stats = {"frames": 0, "buffer_full": 0, "errors": 0, "csm_confirmed": csm_confirmed}
    buf = ""
    restarts = 0
    needs_restart = False

    atma_sent = False
    try:
        raw_write(b"ATMA\r")
        atma_sent = True
        while not stop_event.is_set():
            chunk = read_chunk(0.15)
            if not chunk:
                continue
            text = chunk.decode("ascii", errors="ignore")
            buf += text
            if ">" in buf:
                parts = buf.split(">")
                completed_text = "\n".join(parts[:-1])
                buf = parts[-1]
                for ln in re.split(r"[\r\n]+", completed_text):
                    kind, payload = parse_elm_can_line(ln)
                    if kind == "frame" and isinstance(payload, CANFrame):
                        stats["frames"] += 1
                        on_event("frame", payload)
                    elif kind == "status" and isinstance(payload, str):
                        if payload == "BUFFER FULL":
                            stats["buffer_full"] += 1
                            needs_restart = True
                        elif payload in ("CAN ERROR", "BUS ERROR", "DATA ERROR", "RX ERROR", "FRAME ERROR"):
                            stats["errors"] += 1
                        on_event("status", payload)
                if needs_restart and not stop_event.is_set() and restarts < max_restarts:
                    needs_restart = False
                    restarts += 1
                    raw_write(b"ATMA\r")
                continue

            if "\r" in buf or "\n" in buf:
                pieces = re.split(r"[\r\n]+", buf)
                buf = pieces[-1]
                for ln in pieces[:-1]:
                    kind, payload = parse_elm_can_line(ln)
                    if kind == "frame" and isinstance(payload, CANFrame):
                        stats["frames"] += 1
                        on_event("frame", payload)
                    elif kind == "status" and isinstance(payload, str):
                        if payload == "BUFFER FULL":
                            stats["buffer_full"] += 1
                            needs_restart = True
                        elif payload in ("CAN ERROR", "BUS ERROR", "DATA ERROR", "RX ERROR", "FRAME ERROR"):
                            stats["errors"] += 1
                        on_event("status", payload)
    finally:
        if atma_sent:
            try:
                raw_write(b"\r")
            except Exception:
                pass
            deadline = time.monotonic() + 1.5
            drain = ""
            while time.monotonic() < deadline:
                try:
                    chunk = read_chunk(0.15)
                except Exception:
                    break
                if not chunk:
                    continue
                drain += chunk.decode("ascii", errors="ignore")
                if ">" in drain:
                    break
        try:
            reset_prompt_buffer()
        except Exception:
            pass
        for restore_cmd in ("AT AR", "AT H0", "AT S0", "AT CAF1"):
            try:
                send_at(restore_cmd)
            except Exception:
                pass
    return stats
