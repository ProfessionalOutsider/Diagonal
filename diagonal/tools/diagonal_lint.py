#!/usr/bin/env python3
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from protocol.plugin_loader import compute_plugin_sha256, get_plugin_trust_level, lint_plugin, run_plugin_replay


def _expand_paths(paths: list[str]) -> list[str]:
    out: list[str] = []
    for raw in paths:
        if os.path.isdir(raw) and not os.path.islink(raw):
            for cur, dirnames, filenames in os.walk(raw, topdown=True, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not os.path.islink(os.path.join(cur, d)))
                for fn in sorted(filenames):
                    if not fn.startswith(".") and fn.lower().endswith(".json"):
                        fp = os.path.join(cur, fn)
                        if not os.path.islink(fp):
                            out.append(fp)
        else:
            out.append(raw)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Diagonal Community-Plugin Linter & Replay-Tester")
    parser.add_argument("paths", nargs="+", help="Pfad(e) zu Plugin-JSON-Dateien oder Ordnern")
    parser.add_argument("--replay", action="store_true", help="Führt zusätzlich eingebettete Replay-Fixtures aus")
    args = parser.parse_args(argv)

    targets = _expand_paths(args.paths)
    if not targets:
        print("Keine JSON-Plugin-Dateien gefunden.")
        return 1

    failed = 0
    for path in targets:
        print(f"==> Prüfe {path}")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            print(f"  [FAIL] JSON-Lesefehler: {exc}")
            failed += 1
            continue

        res = lint_plugin(data)
        analysis = res["analysis"]
        trust = get_plugin_trust_level(data)
        sha = compute_plugin_sha256(data)[:16]
        print(f"  Sicherheit: {analysis['effective_level']} ({analysis['color']}) | Vertrauen: {trust} | SHA256: {sha}…")
        for w in res["warnings"]:
            print(f"  [WARN] {w}")
        for e in res["errors"]:
            print(f"  [FAIL] {e}")
        if not res["ok"]:
            failed += 1
            continue
        if args.replay:
            rep = run_plugin_replay(data)
            for d in rep["details"]:
                print(f"  [REPLAY] {d}")
            if rep["failed"] > 0:
                failed += 1
                continue
        print("  [OK]")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
