import re
from utils.i18n import _t


def check_adapter(bt, default_proto: str = "0"):
    """Prüft ELM327-Basisfähigkeiten und setzt Header/Protokoll im finally-Block sauber zurück."""
    ident = (bt.send_uds("ATI") or "").upper()
    if "ELM" not in ident:
        return (
            "fail",
            _t("Kein echtes ELM327"),
            _t("Der Adapter antwortet nicht mit einer ELM327-Kennung."),
        )

    if "OK" not in (bt.send_uds("AT AL") or "").upper():
        return (
            "fail",
            _t("Kein echtes ELM327"),
            _t("AT AL (Long Messages) wird nicht unterstützt."),
        )
    if "OK" not in (bt.send_uds("AT SH 7E0") or "").upper():
        return (
            "fail",
            _t("Kein echtes ELM327"),
            _t("AT SH (Set Header) wird nicht unterstützt."),
        )

    try:
        bt.send_uds("AT SP 6")
        vin_resp = (bt.send_uds("09 02") or "").upper()
        if "BUFFER FULL" in vin_resp:
            return (
                "limited",
                _t("Eingeschränkt nutzbar"),
                _t("Adapterpuffer zu klein für tiefgehende Diagnose."),
            )
        if "NO DATA" in vin_resp or not vin_resp:
            return (
                "limited",
                _t("Eingeschränkt nutzbar"),
                _t("Keine CAN-Mode-09-Antwort erhalten. Bei K-Line-Fahrzeugen ggf. Protokoll manuell wählen."),
            )
        return (
            "ok",
            _t("Adapter in Ordnung"),
            _t("Adapter bereit. OBD-II- und erweiterte Lese-Diagnose verfügbar."),
        )
    finally:
        sp_clean = str(default_proto or "0").strip().upper()
        if not re.fullmatch(r"[0-9A-C]", sp_clean):
            sp_clean = "0"
        try:
            bt.send_uds("AT SH 7DF")
            bt.send_uds(f"AT SP {sp_clean}")
        except Exception:
            pass
