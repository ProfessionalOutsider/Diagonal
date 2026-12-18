import re
import time

from protocol.pid_defs import decode_vin


class OBD2:
    def __init__(self, transport):
        self.t = transport

    def read_dtcs(self):
        raw = self.t.send_uds("03")
        return self._parse_dtcs(raw)

    def _parse_dtcs(self, raw):
        codes = []
        # Alles in eine Zeile ohne Leerzeichen umwandeln (Kleinbuchstaben vermeiden)
        hexstr = raw.replace(" ", "").replace("\n", "").replace("\r", "").upper()

        # Suche nach "43" (Antwort auf Mode 03) irgendwo im String
        # (ELM327 hängt manchmal Header wie "7E8" davor)
        match = re.search(r"43", hexstr)
        if not match:
            return codes

        # Alles nach dem "43" nehmen
        data = hexstr[match.end():]

        for i in range(0, len(data), 4):
            chunk = data[i:i + 4]
            if len(chunk) < 4 or chunk == "0000":
                continue
            code = self._dtc_from_hex(chunk)
            if code:
                codes.append(code)
        return codes

    def _dtc_from_hex(self, chunk):
        try:
            first = int(chunk[0], 16)
            prefix = ["P", "C", "B", "U"][(first >> 6) & 0x3]
            digits = f"{(first >> 4) & 0x3}{first & 0xF}{chunk[2]}{chunk[3]}"
            return f"{prefix}{digits}"
        except ValueError:
            return None

    def clear_dtcs(self):
        return self.t.send_uds("04")

    def read_vin(self):
        raw = self.t.send_uds("09 02")
        vin = decode_vin(raw)
        if not vin and any(
            tok in (raw or "").upper()
            for tok in ("STOPPED", "SEARCHING", "BUS INIT")
        ):
            time.sleep(0.08)
            raw = self.t.send_uds("09 02")
            vin = decode_vin(raw)
        return vin or None
