#!/usr/bin/env bash
# Install podup to $PREFIX/bin (default /usr/local/bin).
set -euo pipefail

PREFIX="${PREFIX:-/usr/local}"
missing=0

need() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "missing dependency: $1  ($2)" >&2
    missing=1
  fi
}

need python3 "install python3"
need podman  "install podman"
need skopeo  "dnf install skopeo  |  apt install skopeo"

if [ "$missing" -ne 0 ]; then
  exit 1
fi

src="$(cd "$(dirname "$0")" && pwd)/podup.py"
install -Dm 755 "$src" "$PREFIX/bin/podup"
echo "Installed podup -> $PREFIX/bin/podup"
echo "Try: podup check"
