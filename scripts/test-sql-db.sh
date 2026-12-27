#!/usr/bin/env bash
# Runs the generated query modules against real databases, plain and --optimize.
#
# Needs: rul, python3 (standard library only) and a disposable PostgreSQL 18
# container started from the official image with POSTGRES_PASSWORD=pgpass and
# POSTGRES_DB=pgtest, published on 127.0.0.1:16461. The schema `public` of
# that database is dropped and created again on every run.
#
# Usage: ENZY_PG_CONTAINER=<name> RUL_STDLIB=<dir> RUL_EXT=<dir> \
#          ./scripts/test-sql-db.sh [sqlite] [postgres]
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
RUL_STDLIB="${RUL_STDLIB:-build/deps/rul/stdlib}"
RUL_EXT="${RUL_EXT:-build/deps/rul-ext}"
engines=("$@")
((${#engines[@]})) || engines=(sqlite postgres)
out=build/sql
mkdir -p "$out"

openapi="$RUL_EXT/openapi/openapi.rul"
if [[ -f "$openapi" ]]; then
  rul link "$openapi" src/cli/enzy_gen.rul src/cli/enzy_build.rul src/cli/enzy_sql.rul src/cli/enzy_cli.rul \
    -o "$out/enzy.rl" --entry enzy_cli::main >"$out/build.log"
  rul build -o "$out/enzy" "$out/enzy.rl" >>"$out/build.log"
  sql_cmd=("$out/enzy" sql)
else
  rul link src/cli/enzy_sql.rul tests/sql/enzy_sql_main.rul -o "$out/cli.rl" >"$out/build.log"
  rul build -o "$out/enzy-sql" "$out/cli.rl" >>"$out/build.log"
  sql_cmd=("$out/enzy-sql")
fi

reset_db() {
  if [[ "$1" == sqlite ]]; then
    rm -f "$out/roundtrip.db"
    python3 -I -c '
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.executescript(open("examples/sql/schema.sql", encoding="utf-8").read())
db.close()' "$out/roundtrip.db"
  else
    : "${ENZY_PG_CONTAINER:?set ENZY_PG_CONTAINER to the test container}"
    { echo 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'; cat examples/sql/schema.sql; } |
      docker exec -i "$ENZY_PG_CONTAINER" psql -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres -d pgtest \
        >>"$out/build.log" 2>&1
  fi
}

failed=0
for engine in "${engines[@]}"; do
  "${sql_cmd[@]}" --engine "$engine" --schema examples/sql/schema.sql \
    --queries examples/sql/queries.sql --out "$out/q_$engine.rul"
  rul check --module "$out/q_$engine.rul" >>"$out/build.log"
  if [[ "$engine" == sqlite ]]; then
    libs=(tests/support/buf_stub.rul "$RUL_STDLIB/sqlite_stmt.rul" src/sql/enzy_sql_rt_sqlite.rul)
  else
    libs=(tests/support/buf_stub.rul "$RUL_EXT/pg/pg.rul" "$RUL_EXT/pg/pg_net.rul" src/sql/enzy_sql_rt_pg.rul)
  fi
  libs+=("$out/q_$engine.rul")
  python3 -B tests/sql/make_roundtrip.py "$engine" "$out/roundtrip_$engine.rul" "${libs[@]}"
  for mode in plain optimize; do
    flag=()
    [[ "$mode" == optimize ]] && flag=(--optimize)
    rul link "${flag[@]}" "${libs[@]}" "$out/roundtrip_$engine.rul" -o "$out/rt.rl" >>"$out/build.log"
    rul build "${flag[@]}" -o "$out/rt" "$out/rt.rl" >>"$out/build.log"
    reset_db "$engine"
    rc=0
    result="$(timeout 120 "$out/rt" | od -An -td8 | tr -d ' \n')" || rc=$?
    if [[ "$rc" == 0 && "$result" == 0 ]]; then
      echo "ok   $engine $mode"
    else
      echo "FAIL $engine $mode (exit=$rc first failed check=${result:-none})"
      failed=1
    fi
  done
  if [[ "$engine" == sqlite ]]; then
    reset_db "$engine"
    python3 -B tests/sql/extra_db.py lock "$engine" "$out" "${libs[@]}" || failed=1
  fi
  reset_db "$engine"
  python3 -B tests/sql/extra_db.py bench "$engine" "$out" "${libs[@]}" || failed=1
done
exit "$failed"
