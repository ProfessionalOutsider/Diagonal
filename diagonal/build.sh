#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RAW_OUT="${1:-$SCRIPT_DIR/dist}"
mkdir -p "$RAW_OUT"
OUT_DIR="$(cd "$RAW_OUT" && pwd)"

cd "$SCRIPT_DIR"

if ! command -v flatpak-builder >/dev/null 2>&1; then
  echo "Fehler: 'flatpak-builder' ist nicht installiert (z. B. sudo apt install flatpak-builder)." >&2
  exit 1
fi

BUILD_DIR=".flatpak-build-dir"
REPO_DIR=".flatpak-repo"

rm -rf "$BUILD_DIR" "$REPO_DIR" build-dir

flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo >/dev/null 2>&1 || true

flatpak-builder --user --install --force-clean \
  --install-deps-from=flathub \
  --repo="$REPO_DIR" "$BUILD_DIR" io.github.ProfessionalOutsider.Diagonal.yml

flatpak build-bundle "$REPO_DIR" "$OUT_DIR/diagonal.flatpak" io.github.ProfessionalOutsider.Diagonal \
  --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo

echo "Fertig! Exportiert nach: $OUT_DIR/diagonal.flatpak"
