import grp
import os
import pwd
import re
import shlex

from utils.i18n import _t

UDEV_RULES_PATH = "/etc/udev/rules.d/99-diagonal-usb.rules"


def _safe_username(username: str | None = None) -> str:
    cand = username or os.environ.get("USER") or ""
    if not cand:
        try:
            cand = pwd.getpwuid(os.getuid()).pw_name
        except Exception:
            cand = ""
    cand = cand.strip()
    return cand if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", cand) else ""


def _user_in_dialout() -> bool:
    try:
        user_gids = set(os.getgroups())
        user_gids.add(os.getgid())
        for gname in ("dialout", "uucp"):
            try:
                if grp.getgrnam(gname).gr_gid in user_gids:
                    return True
            except KeyError:
                continue
    except Exception:
        pass
    return False


def inspect_usb_serial_status(ports: list[dict] | None = None) -> dict:
    """Prüft erkannte USB-Ports, Lese-/Schreibrechte und Gruppenmitgliedschaft (rein lesend)."""
    if ports is None:
        from transport.transports import scan_serial_ports
        ports = scan_serial_ports()
    enriched: list[dict] = []
    denied_ports: list[dict] = []
    for p in ports:
        entry = dict(p) if isinstance(p, dict) else {"port": str(p), "name": str(p)}
        dev = str(entry.get("port") or entry.get("device") or "")
        ok = bool(dev and os.path.exists(dev) and os.access(dev, os.R_OK | os.W_OK))
        entry["permission_ok"] = ok
        name = entry.get("name") or os.path.basename(dev)
        entry["label"] = f"{name} ({dev})" if ok else _t("{0} ({1}) — Keine Berechtigung", name, dev)
        enriched.append(entry)
        if not ok:
            denied_ports.append(entry)

    has_rule = os.path.isfile(UDEV_RULES_PATH)
    in_dialout = _user_in_dialout()
    needs_setup = bool(denied_ports) or (not has_rule and not in_dialout)
    return {
        "ports": enriched,
        "denied_ports": denied_ports,
        "has_udev_rule": has_rule,
        "in_dialout": in_dialout,
        "needs_setup": needs_setup,
        "inside_flatpak": os.path.exists("/.flatpak-info"),
    }


def build_usb_fix_command(username: str | None = None) -> str:
    """Erzeugt einen sicheren Terminal-Einzeiler für die serielle USB-Gruppe."""
    user = _safe_username(username)
    target = shlex.quote(user) if user else "$USER"
    return f"sudo usermod -aG dialout {target}"
