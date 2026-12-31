import select
import socket
import time

from transport.prompt_buffer import PromptBuffer, reject_pending_input


MAX_RESPONSE_BYTES = 64 * 1024


class TransportDisconnectedError(RuntimeError):
    """Wird ausgelöst, wenn die physische Verbindung zum Adapter abreißt."""


class BluetoothRFCOMM:
    BLUEZ = "org.bluez"
    ADAPTER_IFACE = "org.bluez.Adapter1"
    DEVICE_IFACE = "org.bluez.Device1"
    MAX_CONSECUTIVE_TIMEOUTS = 3

    def __init__(self):
        self.sock = None
        self.mac = None
        self.channel = 1
        self.is_connected = False
        self.last_timed_out = False
        self.consecutive_timeouts = 0
        self._bus = None
        self._prompt_buffer = PromptBuffer(MAX_RESPONSE_BYTES)

    def _get_managed_objects(self) -> dict:
        from gi.repository import Gio, GLib

        if self._bus is None:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        res = self._bus.call_sync(
            self.BLUEZ,
            "/",
            "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects",
            None,
            GLib.VariantType.new("(a{oa{sa{sv}}})"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        unpacked = res.unpack()
        return unpacked[0] if unpacked else {}

    def _adapter_path(self):
        for path, ifaces in self._get_managed_objects().items():
            if self.ADAPTER_IFACE in ifaces:
                return path
        return None

    def scan_devices(self):
        devices = []
        for path, ifaces in self._get_managed_objects().items():
            if self.DEVICE_IFACE in ifaces:
                props = ifaces[self.DEVICE_IFACE]
                mac = str(props.get("Address", ""))
                name = str(props.get("Name", props.get("Alias", mac)))
                paired = bool(props.get("Paired", False))
                if paired:
                    devices.append({"mac": mac, "name": name, "path": str(path)})
        return devices

    def find_spp_channel(self, mac, default=1):
        return default

    def connect(self, mac, channel=None):
        self.close()
        self.mac = mac
        self.channel = channel or self.find_spp_channel(mac)
        self.last_timed_out = False
        self.consecutive_timeouts = 0
        sock = socket.socket(
            socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM
        )
        sock.settimeout(5.0)
        try:
            sock.connect((mac, self.channel))
            self.sock = sock
            self.is_connected = True
            self._send_at("ATZ")
            time.sleep(1.0)
            self._send_at("ATE0")
            self._send_at("ATL0")
            self._send_at("ATS0")
            return True
        except Exception:
            self.close()
            raise

    @staticmethod
    def _validate_wire_command(cmd) -> str:
        if not isinstance(cmd, str):
            raise ValueError("Befehl muss ein String sein.")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cmd):
            raise ValueError("Steuerzeichen im Befehl verboten.")
        cleaned = cmd.strip()
        if not cleaned:
            raise ValueError("Leerer Befehl nicht erlaubt.")
        if len(cleaned) > 256:
            raise ValueError("Befehl überschreitet maximale Länge (256 Zeichen).")
        try:
            cleaned.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("Nur ASCII-Zeichen für ELM327-Befehle erlaubt.") from exc
        return cleaned

    def _reject_pending_input(self):
        reject_pending_input(
            lambda: bool(select.select([self.sock], [], [], 0)[0]),
            lambda: self.sock.recv(1024),
        )

    def _send_at(self, cmd):
        cleaned = self._validate_wire_command(cmd)
        if not self.sock or not self.is_connected:
            raise TransportDisconnectedError("Nicht mit Bluetooth-Adapter verbunden.")
        try:
            self._prompt_buffer.ensure_ready()
            self._reject_pending_input()
        except (OSError, ValueError) as exc:
            self.close()
            raise TransportDisconnectedError(str(exc)) from exc
        try:
            self.sock.sendall((cleaned + "\r").encode("ascii"))
        except OSError as exc:
            self.close()
            raise TransportDisconnectedError(f"Senden fehlgeschlagen ({exc}).") from exc
        return self._read_response()

    def _read_response(self, timeout=2.0):
        if not self.sock:
            raise TransportDisconnectedError("Bluetooth-Socket geschlossen.")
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
                        raise TransportDisconnectedError(
                            "Adapter antwortet nicht mehr (wiederholter Timeout)."
                        )
                    return ""
                self.sock.settimeout(remaining)
                chunk = self.sock.recv(1024)
                if not chunk:
                    self.close()
                    raise TransportDisconnectedError("Verbindung vom Dongle getrennt (RFCOMM EOF).")
                self._prompt_buffer.append(chunk)
        except socket.timeout:
            self._prompt_buffer.mark_timeout()
            self.last_timed_out = True
            self.consecutive_timeouts += 1
            if self.consecutive_timeouts >= self.MAX_CONSECUTIVE_TIMEOUTS:
                self.close()
                raise TransportDisconnectedError(
                    "Adapter antwortet nicht mehr (wiederholter Timeout)."
                )
            return ""
        except (OverflowError, ValueError) as exc:
            self.close()
            raise TransportDisconnectedError(str(exc)) from exc
        except TransportDisconnectedError:
            raise
        except OSError as exc:
            self.close()
            raise TransportDisconnectedError(f"Bluetooth-Verbindung verloren ({exc}).") from exc

    def send_uds(self, payload_hex):
        return self._send_at(payload_hex)

    
    def monitor_stream(self, stop_event, on_event, mask: str = "", can_filter: str = "") -> dict:
        from protocol.bus_monitor import run_elm_monitor_stream

        if not self.sock or not self.is_connected:
            raise TransportDisconnectedError("Nicht mit Bluetooth-Adapter verbunden.")

        def _raw_write(data: bytes):
            if not self.sock:
                raise TransportDisconnectedError("Bluetooth-Socket geschlossen.")
            self.sock.sendall(data)

        def _read_chunk(timeout: float = 0.15) -> bytes:
            if not self.sock:
                raise TransportDisconnectedError("Bluetooth-Socket geschlossen.")
            rlist, _, xlist = select.select([self.sock], [], [self.sock], timeout)
            if xlist:
                self.close()
                raise TransportDisconnectedError("Bluetooth-Verbindung verloren.")
            if not rlist:
                return b""
            chunk = self.sock.recv(1024)
            if not chunk:
                self.close()
                raise TransportDisconnectedError("Verbindung vom Dongle getrennt (RFCOMM EOF).")
            return chunk

        return run_elm_monitor_stream(
            send_at=self._send_at,
            raw_write=_raw_write,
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
            err = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if err != 0:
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
