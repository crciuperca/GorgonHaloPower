#!/usr/bin/env bash
# Build and install FlyGoat/RyzenAdj from source.
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "run as root: sudo $0" >&2
    exit 1
fi

if command -v ryzenadj >/dev/null 2>&1; then
    echo "RyzenAdj is already installed: $(command -v ryzenadj)"
    exit 0
fi

echo "Installing build dependencies (git, cmake, gcc, libpci)..."
if ! apt-get install -y --no-install-recommends git cmake build-essential pkg-config libpci-dev; then
    echo "Refreshing the package list and retrying..."
    apt-get update
    apt-get install -y --no-install-recommends git cmake build-essential pkg-config libpci-dev
fi

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

echo "Descarc RyzenAdj..."
git clone --depth 1 https://github.com/FlyGoat/RyzenAdj.git "$tmpdir/RyzenAdj"

echo "Compilez RyzenAdj..."
cmake -S "$tmpdir/RyzenAdj" -B "$tmpdir/RyzenAdj/build" -DCMAKE_BUILD_TYPE=Release
cmake --build "$tmpdir/RyzenAdj/build" --parallel "$(nproc)"

install -m 0755 "$tmpdir/RyzenAdj/build/ryzenadj" /usr/local/bin/ryzenadj
echo "RyzenAdj installed to /usr/local/bin/ryzenadj"
