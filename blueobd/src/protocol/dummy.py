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
