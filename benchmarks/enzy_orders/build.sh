#!/usr/bin/env bash
set -euo pipefail

# Build the pure-Rul Enzy v0.1.0 orders benchmark binary.
# Environment overrides:
#   ENZY_ROOT   Path to the Enzy repository root (default: two levels up)
#   ENZY_BIN    Path to the `enzy` CLI binary (default: $ENZY_ROOT/build/enzy)
#   RUL_STDLIB  Path to Rul stdlib (default: $ENZY_ROOT/build/deps/rul/stdlib)
#   RUL         Path to the `rul` compiler binary (default: rul)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENZY_ROOT="${ENZY_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
ENZY_BIN="${ENZY_BIN:-$ENZY_ROOT/build/enzy}"
RUL_STDLIB="${RUL_STDLIB:-$ENZY_ROOT/build/deps/rul/stdlib}"
RUL="${RUL:-rul}"

LISTEN="127.0.0.1:18080"
OUT_DIR="$ENZY_ROOT/build/bench-orders"
BIN_OUT=""
OPT=1
TARGET_CPU="${RUL_TARGET_CPU:-}"

while (($#)); do
  case "$1" in
    --listen)
      LISTEN="$2"
      shift 2
      ;;
    --out)
      OUT_DIR="$2"
      shift 2
      ;;
    -o|--bin)
      BIN_OUT="$2"
      shift 2
      ;;
    --plain)
      OPT=0
      shift
      ;;
    --optimize)
      OPT=1
      shift
      ;;
    --target-cpu)
      if (($# < 2)) || [[ -z "$2" ]]; then
        echo "Usage: $0 [--listen IPV4:PORT] [--out DIR] [-o BIN] [--optimize|--plain] [--target-cpu PROFILE|--native]" >&2
        exit 2
      fi
      TARGET_CPU="$2"
      shift 2
      ;;
    --target-cpu=*)
      TARGET_CPU="${1#--target-cpu=}"
      if [[ -z "$TARGET_CPU" ]]; then
        echo "Usage: $0 [--listen IPV4:PORT] [--out DIR] [-o BIN] [--optimize|--plain] [--target-cpu PROFILE|--native]" >&2
        exit 2
      fi
      shift
      ;;
    --native)
      TARGET_CPU="native"
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--listen IPV4:PORT] [--out DIR] [-o BIN] [--optimize|--plain] [--target-cpu PROFILE|--native]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$OUT_DIR"
BIN_OUT="${BIN_OUT:-$OUT_DIR/enzy_orders}"

if [[ ! -x "$ENZY_BIN" ]]; then
  echo "FAIL: enzy CLI not found at $ENZY_BIN (run ./scripts/build.sh cli first)" >&2
  exit 1
fi
if [[ ! -f "$RUL_STDLIB/json_tape.rul" || ! -f "$RUL_STDLIB/sqlite_stmt.rul" ]]; then
  echo "FAIL: RUL_STDLIB ($RUL_STDLIB) missing json_tape.rul or sqlite_stmt.rul" >&2
  exit 1
fi

"$ENZY_BIN" sql \
  --engine sqlite \
  --schema "$SCRIPT_DIR/schema.sql" \
  --queries "$SCRIPT_DIR/queries.sql" \
  --out "$OUT_DIR/db_queries.gen.rul"

"$ENZY_BIN" gen \
  --listen "$LISTEN" \
  --out "$OUT_DIR" \
  --title "Enzy Orders Benchmark" \
  --version "0.1.0" \
  "$SCRIPT_DIR/app.rul"

LINK_FLAGS=()
BUILD_FLAGS=()
if ((OPT == 1)); then
  LINK_FLAGS=(--optimize)
  BUILD_FLAGS=(-O)
fi
if [[ -n "$TARGET_CPU" ]]; then
  BUILD_FLAGS+=(--target-cpu "$TARGET_CPU")
fi

"$RUL" link "${LINK_FLAGS[@]}" \
  "$ENZY_ROOT/src/wire/enzy_wire.rul" \
  "$ENZY_ROOT/src/auth/enzy_auth.rul" \
  "$ENZY_ROOT/src/reactor/enzy_reactor.rul" \
  "$RUL_STDLIB/json_tape.rul" \
  "$OUT_DIR/enzy_schema.gen.rul" \
  "$RUL_STDLIB/sqlite_stmt.rul" \
  "$ENZY_ROOT/src/sql/enzy_sql_rt_sqlite.rul" \
  "$OUT_DIR/db_queries.gen.rul" \
  "$SCRIPT_DIR/app.rul" \
  "$OUT_DIR/enzy_entry.gen.rul" \
  -o "$OUT_DIR/enzy_orders.rl" \
  --entry app::main

"$RUL" build "${BUILD_FLAGS[@]}" "$OUT_DIR/enzy_orders.rl" -o "$BIN_OUT"
echo "[enzy-bench] Built $BIN_OUT ($(wc -c < "$BIN_OUT") bytes, target-cpu=${TARGET_CPU:-baseline})"
