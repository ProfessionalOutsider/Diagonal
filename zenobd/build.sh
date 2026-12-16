#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:-./dist}"
mkdir -p "$OUT_DIR"

rm -rf build-dir

flatpak-builder --user --install --force-clean --repo=build-dir/repo build-dir org.zenobd.ZenOBD.yml

flatpak build-bundle build-dir/repo "$OUT_DIR/zenobd.flatpak" org.zenobd.ZenOBD \
  --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo

echo "Fertig! Exportiert nach: $OUT_DIR/zenobd.flatpak"
