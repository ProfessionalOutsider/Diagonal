import threading


class BaseProtocol:
    def __init__(self, transport):
        self.t = transport

    def _send(self, cmd):
        return self.t.send_uds(cmd)


class UDS(BaseProtocol):
    """ISO 14229 (UDS) Basis für Diagnose, Aktuatortests & JSON-Module."""

    def __init__(self, transport):
        super().__init__(transport)
        self._tp_stop = threading.Event()
        self._tp_thread = None

    def set_target(self, tx_id="7E0", rx_id="7E8"):
        with self.t.lock:
            self.t.send_uds(f"AT SH {tx_id}")
            self.t.send_uds(f"AT CRA {rx_id}" if rx_id else "AT AR")

    def reset_target(self):
        with self.t.lock:
            self.t.send_uds("AT AR")
            self.t.send_uds("AT SH 7DF")
            self.t.send_uds("AT H0")

    def diagnostic_session(self, session_hex="03"):
        return self._send(f"10 {session_hex}")

    def tester_present(self, suppress_response=True):
        return self._send("3E 80" if suppress_response else "3E 00")

    def start_tester_present(self, interval_s=2.0):
        self.stop_tester_present()
        self._tp_stop.clear()

        def _loop():
            while not self._tp_stop.wait(interval_s):
                try:
                    self.tester_present(True)
                except Exception:
                    break

        self._tp_thread = threading.Thread(target=_loop, daemon=True)
        self._tp_thread.start()

    def stop_tester_present(self):
        self._tp_stop.set()
        self._tp_thread = None

    def read_did(self, did_hex):
        return self._send(f"22 {did_hex}")

    def write_did(self, did_hex, data_hex):
        return self._send(f"2E {did_hex} {data_hex}")

    def read_dtcs(self, status_mask="FF"):
        raw = self._send(f"19 02 {status_mask}")
        clean = "".join(c for c in raw.upper() if c in "0123456789ABCDEF")
        if "5902" not in clean:
            return []
        data = clean.split("5902", 1)[1][2:]
        dtcs = []
        for i in range(0, len(data) - 7, 8):
            chunk = data[i:i + 8]
            status = int(chunk[6:8], 16)
            dtcs.append({
                "raw_hex": chunk[:6],
                "status_byte": status,
                "active": bool(status & 0x01),
                "pending": bool(status & 0x04),
                "confirmed": bool(status & 0x08),
                "mil": bool(status & 0x80),
            })
        return dtcs

    def read_dtc_extended_data(self, dtc_3bytes_hex, record="FF"):
        return self._send(f"19 06 {dtc_3bytes_hex} {record}")

    def read_dtc_snapshot(self, dtc_3bytes_hex, record="FF"):
        return self._send(f"19 04 {dtc_3bytes_hex} {record}")

    def routine_control(self, subfunction, routine_id_hex, option_hex=""):
        cmd = f"31 {subfunction} {routine_id_hex}"
        return self._send(f"{cmd} {option_hex}".strip())

    def clear_dtcs(self):
        return self._send("14 FF FF FF")


class KWP2000(BaseProtocol):
    """ISO 14230 (KWP2000) Basisdienste."""

    def start_session(self, mode="81"):
        return self._send(f"10 {mode}")

    def tester_present(self):
        return self._send("3E")

    def read_local_id(self, lid_hex):
        return self._send(f"21 {lid_hex}")

    def read_dtcs(self):
        return self._send("18 00 FF 00")

    def clear_dtcs(self):
        return self._send("14 FF 00")


class CANMonitor(BaseProtocol):
    """ISO 11898 Hilfsfunktionen für Roh-CAN-Frames."""

    def set_headers(self, enabled=True):
        return self._send("AT H1" if enabled else "AT H0")

    def set_filter(self, can_id_hex=None):
        return self._send(f"AT CRA {can_id_hex}" if can_id_hex else "AT AR")
