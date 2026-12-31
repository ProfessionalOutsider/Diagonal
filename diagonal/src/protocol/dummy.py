import random
import math
import time

class DummyOBD2:
    """Simuliert einen OBD2-Adapter für die UI-Entwicklung."""
    def __init__(self):
        self.start_time = time.time()
        self.dtc_reads = 0

    def read_dtcs(self):
        self.dtc_reads += 1
        # Jedes zweite Mal geben wir simulierte Fehler zurück
        if self.dtc_reads % 2 == 0:
            return ["P0301 - Zylinder 1 Fehlzündung", "P0171 - Gemisch zu mager"]
        return []

    def send_uds(self, payload_hex):
        """Simuliert die Antwort auf '01 0C' (Drehzahl)."""
        if payload_hex == "01 0C":
            # Simuliert einen Motor, der im Standgas leicht schwankt
            # und beim "Gas geben" (jede 10. Sekunde) hochdreht.
            t = time.time() - self.start_time
            if int(t) % 10 == 0:
                # Gas geben! (ca. 3000 RPM)
                base_rpm = 3000 + (math.sin(t * 5) * 200)
            else:
                # Standgas (ca. 800 RPM)
                base_rpm = 800 + (math.sin(t * 2) * 50)
            
            rpm = int(abs(base_rpm + random.uniform(-20, 20)))
            
            # Umrechnung in Hex (A und B)
            a = (rpm * 4) // 256
            b = (rpm * 4) % 256
            
            return f"41 0C {a:02X} {b:02X}"
        
        # Standard-Antwort für andere PIDs (z.B. VIN)
        return "49 02 01 00 00 00 00 00 00"

class DummyTransport:
    def __init__(self):
        self.obd = DummyOBD2()
        self.sock = True # Damit die UI denkt, wir sind verbunden

    def close(self):
        self.sock = None

    def send_uds(self, payload):
        return self.obd.send_uds(payload)

    def monitor_stream(self, stop_event, on_event, mask: str = "", can_filter: str = "") -> dict:
        from protocol.bus_monitor import (
            CANFrame,
            frame_matches_filter,
            validate_can_filter,
        )

        ok, clean_mask, clean_filter, err = validate_can_filter(mask, can_filter)
        if not ok:
            raise ValueError(err)

        on_event(
            "meta",
            {
                "csm_confirmed": True,
                "mask": clean_mask,
                "filter": clean_filter,
                "demo": True,
            },
        )
        samples = [
            (0x7E0, False, bytes.fromhex("02 01 0C 00 00 00 00 00")),
            (0x7E8, False, bytes.fromhex("04 41 0C 0D 20 00 00 00")),
            (0x7E0, False, bytes.fromhex("03 22 F1 87 00 00 00 00")),
            (0x7E8, False, bytes.fromhex("07 62 F1 87 30 31 32 33")),
            (0x252, False, bytes.fromhex("06 AE 13 00 00 0E 02 00")),
            (0x652, False, bytes.fromhex("02 EE 13 42 00 00 00 20")),
            (0x552, False, bytes.fromhex("05 00 00 00 00 00 00 03")),
        ]
        stats = {"frames": 0, "buffer_full": 0, "errors": 0, "csm_confirmed": True}
        idx = 0
        while not stop_event.is_set():
            can_id, is_ext, payload = samples[idx % len(samples)]
            idx += 1
            if frame_matches_filter(can_id, is_ext, clean_mask, clean_filter):
                frame = CANFrame(
                    timestamp=time.time(),
                    can_id=can_id,
                    is_extended=is_ext,
                    data=payload,
                )
                stats["frames"] += 1
                on_event("frame", frame)
            if not clean_mask and idx % 18 == 0:
                stats["buffer_full"] += 1
                on_event("status", "BUFFER FULL")
            stop_event.wait(0.22)
        return stats
