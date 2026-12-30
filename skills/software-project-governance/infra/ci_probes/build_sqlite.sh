#!/usr/bin/env bash
# Build two pinned SQLite shared libraries for the D12 Ubuntu self-built probe job.
#
# Both libraries come from the same pinned amalgamation (3.51.3):
#   nofts5/libsqlite3.so  -- compiled without SQLITE_ENABLE_FTS5 (FTS5 disabled)
#   fts5/libsqlite3.so    -- compiled with -DSQLITE_ENABLE_FTS5 (FTS5 enabled)
# The source archive is pinned by URL/version and verified by SHA-256 before
# extraction and compilation. t1_probe.py asserts sqlite_version and
# ENABLE_FTS5 so a silently ignored LD_PRELOAD (falling back to the system
# SQLite, e.g. 3.45.1 on ubuntu-24.04) fails instead of passing.
set -euo pipefail

SQLITE_VERSION="3.51.3"
SQLITE_AMALGAMATION_ID="3510300"
SQLITE_AMALGAMATION_URL="https://www.sqlite.org/2026/sqlite-amalgamation-3510300.zip"
SQLITE_AMALGAMATION_SHA256="acb1e6f5d832484bf6d32b681e858c38add8b2acdfd42ac5df24b8afb46552b4"
SQLITE_AMALGAMATION_DIR="sqlite-amalgamation-${SQLITE_AMALGAMATION_ID}"

OUT_DIR="${1:-}"
if [ -z "$OUT_DIR" ]; then
  echo "usage: build_sqlite.sh OUT_DIR" >&2
  exit 2
fi

rm -rf "$OUT_DIR/nofts5" "$OUT_DIR/fts5" "$OUT_DIR/src"
mkdir -p "$OUT_DIR/nofts5" "$OUT_DIR/fts5"
WORK_DIR="$OUT_DIR/src"
mkdir -p "$WORK_DIR"
ZIP_PATH="$WORK_DIR/sqlite-amalgamation-${SQLITE_AMALGAMATION_ID}.zip"

download() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 -o "$ZIP_PATH" "$SQLITE_AMALGAMATION_URL"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$ZIP_PATH" "$SQLITE_AMALGAMATION_URL"
  else
    echo "build_sqlite.sh: neither curl nor wget is available" >&2
    exit 1
  fi
}

download

echo "${SQLITE_AMALGAMATION_SHA256}  ${ZIP_PATH}" | sha256sum -c -
# If the SHA-256 check fails, set -e stops here before extraction/compilation.

if command -v unzip >/dev/null 2>&1; then
  unzip -q "$ZIP_PATH" -d "$WORK_DIR"
else
  python3 -m zipfile -e "$ZIP_PATH" "$WORK_DIR"
fi

SRC_DIR="$WORK_DIR/$SQLITE_AMALGAMATION_DIR"
if [ ! -f "$SRC_DIR/sqlite3.c" ]; then
  echo "build_sqlite.sh: missing $SRC_DIR/sqlite3.c after extraction" >&2
  exit 1
fi

CC="${CC:-gcc}"
COMMON_FLAGS=(-O2 -fPIC -shared -DSQLITE_THREADSAFE=1)
LINK_FLAGS=(-lpthread -ldl -lm)

echo "Compiling SQLite ${SQLITE_VERSION} without FTS5"
"$CC" "${COMMON_FLAGS[@]}" "$SRC_DIR/sqlite3.c" -o "$OUT_DIR/nofts5/libsqlite3.so" "${LINK_FLAGS[@]}"
echo "Compiling SQLite ${SQLITE_VERSION} with FTS5"
"$CC" "${COMMON_FLAGS[@]}" -DSQLITE_ENABLE_FTS5 "$SRC_DIR/sqlite3.c" -o "$OUT_DIR/fts5/libsqlite3.so" "${LINK_FLAGS[@]}"

test -f "$OUT_DIR/nofts5/libsqlite3.so"
test -f "$OUT_DIR/fts5/libsqlite3.so"
echo "Built SQLite ${SQLITE_VERSION} shared libraries under $OUT_DIR"
