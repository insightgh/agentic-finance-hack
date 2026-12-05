#!/usr/bin/env bash
# Downloads the official MongoDB Community server binary for macOS arm64 into .local/mongodb (gitignored)
# and verifies its SHA-256 checksum. For Linux, set MONGO_TGZ to the matching fastdl.mongodb.org tarball.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VER="${MONGO_VERSION:-8.0.20}"
TGZ="${MONGO_TGZ:-mongodb-macos-arm64-$VER.tgz}"
URL="https://fastdl.mongodb.org/osx/$TGZ"
[[ "$TGZ" == *linux* ]] && URL="https://fastdl.mongodb.org/linux/$TGZ"
TMP="$(mktemp -d)"
curl -sSfL -o "$TMP/m.tgz" "$URL"
EXPECTED="$(curl -sSfL "$URL.sha256" | awk '{print $1}')"
ACTUAL="$(shasum -a 256 "$TMP/m.tgz" | awk '{print $1}')"
[ "$EXPECTED" = "$ACTUAL" ] || { echo "checksum mismatch" >&2; exit 1; }
tar -xzf "$TMP/m.tgz" -C "$TMP"
rm -rf "$ROOT/.local/mongodb"; mkdir -p "$ROOT/.local"
mv "$TMP"/mongodb-*/ "$ROOT/.local/mongodb"
echo "Installed $("$ROOT/.local/mongodb/bin/mongod" --version | head -1)"
