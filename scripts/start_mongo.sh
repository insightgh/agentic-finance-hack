#!/usr/bin/env bash
# Starts a project-local single-node MongoDB replica set (rs0) for development.
# Transactions and change streams require a replica set; a standalone mongod does not support them.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MONGOD="${MONGOD_BIN:-$ROOT/.local/mongodb/bin/mongod}"
DATA="$ROOT/.local/mongo-data"
PORT="${MONGO_PORT:-27017}"
mkdir -p "$DATA"
if ! [ -x "$MONGOD" ]; then
  echo "mongod not found at $MONGOD. Download it with scripts/install_mongo.sh or set MONGOD_BIN." >&2
  exit 1
fi
exec "$MONGOD" --replSet rs0 --dbpath "$DATA" --port "$PORT" --bind_ip 127.0.0.1 --quiet --logpath "$ROOT/.local/mongod.log" --logappend
