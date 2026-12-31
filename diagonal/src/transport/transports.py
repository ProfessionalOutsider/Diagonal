import glob
import os
import select
import socket
import termios
import time

from transport.bluetooth_rfcomm import BluetoothRFCOMM, MAX_RESPONSE_BYTES, TransportDisconnectedError
from transport.prompt_buffer import PromptBuffer, reject_pending_input

PROTOCOL_OPTIONS = [
    ("Automatisch (AT SP 0)", "0"),
    ("ISO 15765-4 CAN 11-bit 500k (SP 6)", "6"),
    ("ISO 15765-4 CAN 29-bit 500k (SP 7)", "7"),
    ("ISO 15765-4 CAN 11-bit 250k (SP 8)", "8"),
    ("ISO 15765-4 CAN 29-bit 250k (SP 9)", "9"),
    ("KWP2000 Fast Init (SP 5)", "5"),
    ("KWP2000 5-Baud Init (SP 4)", "4"),
    ("ISO 9141-2 (SP 3)", "3"),
    ("SAE J1850 PWM (SP 1)", "1"),
    ("SAE J1850 VPW (SP 2)", "2"),
    ("SAE J1939 CAN 29-bit 250k (SP A)", "A"),
    ("CAN 125 kbps • User 1 (SP B)", "B"),
    ("Single-Wire CAN 33.3 kbps • User 2 (SP C)", "C"),
]

COMMON_BAUDRATES = [115200, 38400, 500000, 230400, 9600]


def validate_wire_command(cmd) -> str:
    """Identische Transport-Härtung für Bluetooth, USB-Seriell und WiFi."""
    return BluetoothRFCOMM._validate_wire_command(cmd)


def scan_serial_ports() -> list[dict]:
    """Findet angeschlossene USB-Diagnoseinterfaces (/dev/ttyUSB*, /dev/ttyACM*, by-id) inkl. Zugriffsstatus."""
    found: dict[str, dict] = {}

    def _add(real_path: str, name: str):
        if not real_path.startswith("/dev/") or not os.path.exists(real_path):
            return
        ok = os.access(real_path, os.R_OK | os.W_OK)
        lbl = f"{name} ({real_path})" if ok else f"{name} ({real_path}) — Keine Berechtigung"
        found[real_path] = {"port": real_path, "name": name, "permission_ok": ok, "label": lbl}

    by_id_dir = "/dev/serial/by-id"
    if os.path.isdir(by_id_dir):
        for entry in sorted(os.listdir(by_id_dir)):
            real = os.path.realpath(os.path.join(by_id_dir, entry))
            _add(real, entry)
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/rfcomm*"):
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real not in found:
                _add(real, os.path.basename(path))
    return list(found.values())


class _BaseELMStreamTransport:
    """Gemeinsame ELM327/STN-Initialisierung & Abbruch-Erkennung für USB & WiFi."""

    MAX_CONSECUTIVE_TIMEOUTS = 3

    def __init__(self):
        self.is_connected = False
        self.last_timed_out = False
        self.consecutive_timeouts = 0
        self.target = None

    def _raw_write(self, data: bytes):
        raise NotImplementedError

    def _raw_read_until_prompt(self, timeout: float) -> str:
        raise NotImplementedError

    def _reject_pending_input(self):
        raise NotImplementedError

    def _init_elm(self):
        self.last_timed_out = False
        self.consecutive_timeouts = 0
        self._send_at("ATZ")
        time.sleep(0.8)
        self._send_at("ATE0")
        self._send_at("ATL0")
        self._send_at("ATS0")

    def _send_at(self, cmd: str) -> str:
        cleaned = validate_wire_command(cmd)
        if not self.is_connected:
            raise TransportDisconnectedError("Nicht mit Adapter verbunden.")
        try:
            self._prompt_buffer.ensure_ready()
            self._reject_pending_input()
        except (OSError, ValueError) as exc:
            self.close()
            raise TransportDisconnectedError(str(exc)) from exc
        try:
            self._raw_write((cleaned + "\r").encode("ascii"))
        except OSError as exc:
            self.close()
            raise TransportDisconnectedError(f"Senden fehlgeschlagen ({exc}).") from exc
        return self._raw_read_until_prompt(timeout=2.0)

    def send_uds(self, payload_hex: str) -> str:
        return self._send_at(payload_hex)

    def check_socket_alive(self) -> bool:
        return self.is_connected

    def close(self):
        self.is_connected = False


class USBSerialTransport(_BaseELMStreamTransport):
    """Reiner Linux-termios USB-Seriell-Transport (FTDI, CH340, CP210x, OBDLink EX/SX, KKL)."""

    def __init__(self, baudrate: int = 115200):
        super().__init__()
        self.fd: int | None = None
        self.baudrate = int(baudrate)
        self._prompt_buffer = PromptBuffer(MAX_RESPONSE_BYTES)

    @staticmethod
    def _baud_const(baud: int):
        return getattr(termios, f"B{int(baud)}", termios.B115200)

    def connect(self, port_spec: str, baudrate: int | None = None):
        self.close()
        port = str(port_spec).strip()
        if "@" in port and baudrate is None:
            port, b_str = port.rsplit("@", 1)
            if b_str.isdigit():
                baudrate = int(b_str)
        if not port or "\0" in port or ".." in port.split("/"):
            raise ValueError("Ungültiger serieller Gerätepfad.")
        real_port = os.path.realpath(port)
        if not real_port.startswith("/dev/"):
            raise ValueError("Nur Geräte unter /dev/ sind für USB-Seriell zulässig.")
        baud = int(baudrate or self.baudrate)
        self.baudrate = baud
        self.target = real_port
        try:
            fd = os.open(real_port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError as exc:
            raise PermissionError(
                f"Keine USB-Berechtigung für {real_port}. Nutze im Verbindungs-Tab '1-Klick freischalten'."
            ) from exc
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = self._baud_const(baud)
            attrs[5] = self._baud_const(baud)
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
            self.fd = fd
            self.is_connected = True
            self._init_elm()
            return True
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            self.fd = None
            self.is_connected = False
            raise

    def _raw_write(self, data: bytes):
        if self.fd is None:
            raise TransportDisconnectedError("USB-Port geschlossen.")
        os.write(self.fd, data)

    def _reject_pending_input(self):
        reject_pending_input(
            lambda: bool(select.select([self.fd], [], [], 0)[0]),
            lambda: os.read(self.fd, 1024),
        )

    def _raw_read_until_prompt(self, timeout: float = 2.0) -> str:
        if self.fd is None:
            raise TransportDisconnectedError("USB-Port geschlossen.")
        self.last_timed_out = False
        deadline = time.monotonic() + timeout
        try:
            self._prompt_buffer.ensure_ready()
            while True:
                response = self._prompt_buffer.pop()
                if response is not None:
                    self._reject_pending_input()
                    self._prompt_buffer.reset()
                    self.consecutive_timeouts = 0
                    return response
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self._prompt_buffer.mark_timeout()
                    self.last_timed_out = True
                    self.consecutive_timeouts += 1
                    if self.consecutive_timeouts >= self.MAX_CONSECUTIVE_TIMEOUTS:
                        self.close()
                        raise TransportDisconnectedError("USB-Adapter antwortet nicht mehr (Timeout).")
                    return ""

                rlist, _, xlist = select.select([self.fd], [], [self.fd], rem)
                if xlist:
                    self.close()
                    raise TransportDisconnectedError("USB-Verbindung getrennt.")
                if not rlist:
                    continue
                chunk = os.read(self.fd, 1024)
                if not chunk:
                    self.close()
                    raise TransportDisconnectedError("USB-Adapter entfernt (EOF).")
                self._prompt_buffer.append(chunk)
        except (OverflowError, ValueError) as exc:
            self.close()
            raise TransportDisconnectedError(str(exc)) from exc
        except OSError as exc:
            self.close()
            raise TransportDisconnectedError(f"USB-Verbindung verloren ({exc}).") from exc

    def monitor_stream(self, stop_event, on_event, mask: str = "", can_filter: str = "") -> dict:
        from protocol.bus_monitor import run_elm_monitor_stream

        if self.fd is None or not self.is_connected:
            raise TransportDisconnectedError("USB-Port geschlossen.")

        def _read_chunk(timeout: float = 0.15) -> bytes:
            if self.fd is None:
                raise TransportDisconnectedError("USB-Port geschlossen.")
            rlist, _, xlist = select.select([self.fd], [], [self.fd], timeout)
            if xlist:
                self.close()
                raise TransportDisconnectedError("USB-Verbindung getrennt.")
            if not rlist:
                return b""
            chunk = os.read(self.fd, 1024)
            if not chunk:
                self.close()
                raise TransportDisconnectedError("USB-Adapter entfernt (EOF).")
            return chunk

        return run_elm_monitor_stream(
            send_at=self._send_at,
            raw_write=self._raw_write,
            read_chunk=_read_chunk,
            reset_prompt_buffer=self._prompt_buffer.reset,
            stop_event=stop_event,
            on_event=on_event,
            mask=mask,
            can_filter=can_filter,
        )

    def check_socket_alive(self) -> bool:
        if self.fd is None or not self.is_connected or self._prompt_buffer.resync_required:
            return False
        if self.target and not os.path.exists(self.target):
            return False
        try:
            _, _, xlist = select.select([], [], [self.fd], 0.0)
            return not bool(xlist)
        except OSError:
            return False

    def close(self):
        self.is_connected = False
        self._prompt_buffer.reset()
        fd = self.fd
        self.fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class WifiTCPTransport(_BaseELMStreamTransport):
    """WLAN-ELM327 / STN TCP-Socket-Transport (Standard z. B. 192.168.0.10:35000)."""

    def __init__(self):
        super().__init__()
        self.sock: socket.socket | None = None
        self._prompt_buffer = PromptBuffer(MAX_RESPONSE_BYTES)

    @staticmethod
    def parse_endpoint(endpoint: str) -> tuple[str, int]:
        raw = str(endpoint or "").strip() or "192.168.0.10:35000"
        if raw.startswith("["):
            closing = raw.find("]")
            if closing < 0:
                raise ValueError("Ungültiger IPv6-Endpunkt.")
            host = raw[1:closing]
            remainder = raw[closing + 1 :]
            if remainder and not remainder.startswith(":"):
                raise ValueError("Ungültiger IPv6-Endpunkt.")
            port_s = remainder[1:] if remainder else "35000"
        elif raw.count(":") == 1:
            host, port_s = raw.rsplit(":", 1)
        else:
            host, port_s = raw, "35000"
        try:
            port = int(port_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("Ungültiger TCP-Port.") from exc
        return host.strip(), port

    def connect(self, endpoint: str = "192.168.0.10:35000"):
        self.close()
        host, port = self.parse_endpoint(endpoint)
        if not host or len(host) > 253 or any(ch.isspace() or ord(ch) < 32 for ch in host):
            raise ValueError("Ungültiger WiFi-Hostname oder IP-Adresse.")
        if not (1 <= port <= 65535):
            raise ValueError(f"Ungültiger TCP-Port: {port}")
        self.target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        try:
            self.sock = socket.create_connection((host, port), timeout=4.0)
            self.is_connected = True
            self._init_elm()
            return True
        except Exception:
            self.close()
            raise

    def _raw_write(self, data: bytes):
        if not self.sock:
            raise TransportDisconnectedError("WiFi-Socket geschlossen.")
        self.sock.sendall(data)

    def _reject_pending_input(self):
        reject_pending_input(
            lambda: bool(select.select([self.sock], [], [], 0)[0]),
            lambda: self.sock.recv(1024),
        )

    def _raw_read_until_prompt(self, timeout: float = 2.0) -> str:
        if not self.sock:
            raise TransportDisconnectedError("WiFi-Socket geschlossen.")
        self.last_timed_out = False
        deadline = time.monotonic() + timeout
        try:
            self._prompt_buffer.ensure_ready()
            while True:
                response = self._prompt_buffer.pop()
                if response is not None:
                    self._reject_pending_input()
                    self._prompt_buffer.reset()
                    self.consecutive_timeouts = 0
                    return response
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._prompt_buffer.mark_timeout()
                    self.last_timed_out = True
                    self.consecutive_timeouts += 1
                    if self.consecutive_timeouts >= self.MAX_CONSECUTIVE_TIMEOUTS:
                        self.close()
                        raise TransportDisconnectedError("WLAN-Adapter antwortet nicht mehr (Timeout).")
                    return ""
                self.sock.settimeout(remaining)
                chunk = self.sock.recv(1024)
                if not chunk:
                    self.close()
                    raise TransportDisconnectedError("WLAN-Dongle hat Verbindung getrennt (EOF).")
                self._prompt_buffer.append(chunk)
        except socket.timeout:
            self._prompt_buffer.mark_timeout()
            self.last_timed_out = True
            self.consecutive_timeouts += 1
            if self.consecutive_timeouts >= self.MAX_CONSECUTIVE_TIMEOUTS:
                self.close()
                raise TransportDisconnectedError("WLAN-Adapter antwortet nicht mehr (Timeout).")
            return ""
        except (OverflowError, ValueError) as exc:
            self.close()
            raise TransportDisconnectedError(str(exc)) from exc
        except TransportDisconnectedError:
            raise
        except OSError as exc:
            self.close()
            raise TransportDisconnectedError(f"WLAN-Verbindung verloren ({exc}).") from exc

    def monitor_stream(self, stop_event, on_event, mask: str = "", can_filter: str = "") -> dict:
        from protocol.bus_monitor import run_elm_monitor_stream

        if not self.sock or not self.is_connected:
            raise TransportDisconnectedError("WiFi-Socket geschlossen.")

        def _read_chunk(timeout: float = 0.15) -> bytes:
            if not self.sock:
                raise TransportDisconnectedError("WiFi-Socket geschlossen.")
            rlist, _, xlist = select.select([self.sock], [], [self.sock], timeout)
            if xlist:
                self.close()
                raise TransportDisconnectedError("WLAN-Verbindung verloren.")
            if not rlist:
                return b""
            chunk = self.sock.recv(1024)
            if not chunk:
                self.close()
                raise TransportDisconnectedError("WLAN-Dongle hat Verbindung getrennt (EOF).")
            return chunk

        return run_elm_monitor_stream(
            send_at=self._send_at,
            raw_write=self._raw_write,
            read_chunk=_read_chunk,
            reset_prompt_buffer=self._prompt_buffer.reset,
            stop_event=stop_event,
            on_event=on_event,
            mask=mask,
            can_filter=can_filter,
        )

    def check_socket_alive(self) -> bool:
        if not self.sock or not self.is_connected or self._prompt_buffer.resync_required:
            return False
        try:
            if self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) != 0:
                return False
            rlist, _, xlist = select.select([self.sock], [], [self.sock], 0.0)
            if xlist:
                return False
            if rlist:
                peek = self.sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
                if peek == b"":
                    return False
            return True
        except BlockingIOError:
            return True
        except OSError:
            return False

    def close(self):
        self.is_connected = False
        self._prompt_buffer.reset()
        sock = self.sock
        self.sock = None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


def create_transport(kind: str, **kwargs):
    k = str(kind or "bluetooth").strip().lower()
    if k == "usb":
        return USBSerialTransport(baudrate=int(kwargs.get("baudrate", 115200)))
    if k == "wifi":
        return WifiTCPTransport()
    return BluetoothRFCOMM()