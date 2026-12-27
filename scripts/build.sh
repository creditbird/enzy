#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p build

cmd="${1:-all}"

# Tests running at once. A test with a large region costs ~200 MB, so keep this low.
TEST_JOBS=4
# Maximum number of RegionNew allocations across the runtime modules.
REGION_BUDGET=5
BUDGET_DIRS=(src/wire src/auth src/reactor)
# Pinned sources that tests may link. `deps` fetches them; set the two variables
# to use copies you already have.
RUL_TAG=v1.3.3
RUL_EXT_REV=e999a8ff8d79a172797ff6da29a785231dba8538
export RUL_STDLIB="${RUL_STDLIB:-build/deps/rul/stdlib}"
export RUL_EXT="${RUL_EXT:-build/deps/rul-ext}"

# Shallow checkout of one revision: fetch_rev <url> <tag or commit> <directory>
fetch_rev() {
  rm -rf "$3"
  mkdir -p "$3"
  git -C "$3" init -q
  git -C "$3" fetch -q --depth 1 "$1" "$2"
  git -C "$3" checkout -q --detach FETCH_HEAD
}

run_deps() {
  echo "[enzy] Fetching rul ${RUL_TAG} and rul-ext ${RUL_EXT_REV:0:7} into build/deps..."
  fetch_rev https://github.com/rul-lang/rul "refs/tags/$RUL_TAG" build/deps/rul
  fetch_rev https://github.com/rul-lang/rul-ext "$RUL_EXT_REV" build/deps/rul-ext
}

run_check() {
  echo "[enzy] Checking pure-Rul modules..."
  while IFS= read -r -d '' f; do
    rul check --module "$f"
  done < <(find src tests examples -type f -name "*.rul" ! -name "*.gen.rul" -print0 | sort -z)
}

# The `enzy` program. Library modules come first, the entry module last.
run_cli() {
  echo "[enzy] Building build/enzy..."
  local openapi="${RUL_EXT}/openapi/openapi.rul"
  if [[ ! -f "$openapi" ]]; then
    echo "[enzy] FAIL: $openapi not found (run ./scripts/build.sh deps or set RUL_EXT)" >&2
    return 1
  fi
  rul link "$openapi" src/cli/enzy_gen.rul src/cli/enzy_build.rul src/cli/enzy_sql.rul src/cli/enzy_cli.rul -o build/enzy.rl --entry enzy_cli::main
  rul build build/enzy.rl -o build/enzy
}

# `enzy gen`, `enzy build`, and `enzy sql` end-to-end tests: errors, sockets, router, schema, OpenAPI, build.sh, SQL dispatch, and region sets.
run_gen_test() {
  run_cli || return 1
  local t
  for t in run router schema effects openapi_build cli_sql; do
    PYTHONDONTWRITEBYTECODE=1 python3 "tests/gen/$t.py" --enzy build/enzy || return 1
  done
}

# Runs one test in both modes (plain link, then `--optimize`).
# Writes build/test-core/<id>.log and prints one PASS/FAIL line.
# Exit code: 0 pass, 1 fail.
run_one_test() {
  local id="$1"
  local test_file="$2"
  local log fail="" first
  log="build/test-core/$id.log"
  : >"$log"

  local start=$SECONDS
  if [[ ! "$test_file" =~ ^[A-Za-z0-9_./-]+$ ]]; then
    fail="invalid test file name (allowed: [A-Za-z0-9_./-])"
  fi

  local -a listed=() link_files=()
  if [[ -z "$fail" ]]; then
    first="$(head -n 1 "$test_file" || true)"
    first="${first%$'\r'}"
    if [[ "$first" =~ ^#[[:space:]]*link:[[:space:]]*(.*)$ ]]; then
      read -r -a listed <<<"${BASH_REMATCH[1]}"
    fi

    if [[ ! "$first" =~ ^#[[:space:]]*link: ]]; then
      fail="missing '# link:' header on the first line"
    elif ((${#listed[@]} == 0)); then
      fail="'# link:' header lists no files"
    else
      local f path
      for f in "${listed[@]}"; do
        # The test itself is always linked last, so listing it is optional.
        [[ "$f" == "$test_file" ]] && continue
        case "$f" in
          '${RUL_STDLIB}/'*) path="$RUL_STDLIB/${f#*/}" ;;
          '${RUL_EXT}/'*) path="$RUL_EXT/${f#*/}" ;;
          *) path="$f" ;;
        esac
        if [[ "$f" == /* || "$f" == *..* ]]; then
          fail="linked file must be relative to the repo root: $f"
          break
        elif [[ ! -f "$path" ]]; then
          fail="linked file not found: $f"
          [[ "$path" == "$f" ]] || fail+=" (run ./scripts/build.sh deps)"
          break
        fi
        link_files+=("$path")
      done
    fi
  fi

  local mode out rc
  local -a flag
  if [[ -z "$fail" ]]; then
    for mode in plain optimize; do
      flag=()
      [[ "$mode" == optimize ]] && flag=(--optimize)
      out="build/test-core/$id.$mode"
      {
        echo "--- [$mode] rul link ${flag[*]:-} ${link_files[*]} $test_file"
      } >>"$log"
      if ! rul link "${flag[@]}" "${link_files[@]}" "$test_file" -o "$out.rl" >>"$log" 2>&1; then
        fail="link failed ($mode)"
        break
      fi
      echo "--- [$mode] rul run $out.rl" >>"$log"
      rc=0
      rul run "$out.rl" >>"$log" 2>&1 || rc=$?
      if ((rc != 0)); then
        fail="run exited with code $rc ($mode)"
        break
      fi
      # Take only this mode's output for the result check.
      if ! sed -n "/^--- \[$mode\] rul run/,\$p" "$log" | grep -q 'Output_i64=0 '; then
        fail="result is not 'Output_i64=0 ' ($mode)"
        break
      fi
    done
  fi

  local took=$((SECONDS - start))
  if [[ -n "$fail" ]]; then
    echo "FAILED: $fail" >>"$log"
    echo "FAIL ${test_file} (${took}s): ${fail}"
    return 1
  fi
  echo "PASS ${test_file} (${took}s)"
}

# Test files written by a generate.py must match what it writes now.
run_generated_check() {
  local g
  while IFS= read -r -d '' g; do
    echo "[enzy] $g --check"
    python3 "$g" --check || return 1
  done < <(find tests -type f -name 'generate.py' -print0 | sort -z)
}

run_test_core() {
  run_generated_check || return 1
  echo "[enzy] Running Tier 0 == Native AOT differential tests (plain + --optimize)..."
  rm -rf build/test-core
  mkdir -p build/test-core

  local -a tests=()
  while IFS= read -r -d '' f; do
    tests+=("$f")
  done < <(find tests -type f -name '*_test.rul' -print0 | sort -z)

  if ((${#tests[@]} == 0)); then
    echo "[enzy] FAIL: no tests/**/*_test.rul found" >&2
    return 1
  fi

  local t bad_name=0
  for t in "${tests[@]}"; do
    if [[ ! "$t" =~ ^[A-Za-z0-9_./-]+$ ]]; then
      echo "[enzy] FAIL: invalid test file name (allowed: [A-Za-z0-9_./-]): $(printf '%q' "$t")" >&2
      bad_name=1
    fi
  done
  ((bad_name == 0)) || return 1

  local -a job_args=()
  local i id
  for ((i = 0; i < ${#tests[@]}; i++)); do
    printf -v id '%04d' "$((i + 1))"
    job_args+=("$id" "${tests[$i]}")
  done

  local start=$SECONDS
  local results="build/test-core/results.txt"
  : >"$results"
  # Each worker prints one line; keep it short so lines never interleave.
  printf '%s\0' "${job_args[@]}" |
    xargs -0 -n 2 -P "$TEST_JOBS" bash "$ROOT/scripts/build.sh" _run-one |
    tee "$results" || true

  local failed=0 total=${#tests[@]}
  failed="$(grep -c '^FAIL ' "$results" || true)"
  local passed
  passed="$(grep -c '^PASS ' "$results" || true)"
  # A test whose worker died without printing a result also counts as failed.
  if ((passed + failed != total)); then
    failed=$((total - passed))
  fi

  if ((failed > 0)); then
    for ((i = 0; i < ${#tests[@]}; i++)); do
      t="${tests[$i]}"
      printf -v id '%04d' "$((i + 1))"
      if ! awk -v p="PASS ${t} (" 'index($0, p) == 1 { found = 1; exit } END { exit !found }' "$results"; then
        echo
        echo "===== FAILED: $t ====="
        cat "build/test-core/${id}.log" 2>/dev/null || echo "(no log)"
      fi
    done
    echo
    echo "[enzy] test-core: ${failed} of ${total} test(s) FAILED ($((SECONDS - start))s)" >&2
    return 1
  fi
  echo "[enzy] test-core: ${total} test(s) passed in both modes ($((SECONDS - start))s)"
  run_sql_offline
}

run_sql_offline() {
  echo "[enzy] Running enzy sql offline analyzer tests (plain + --optimize)..."
  rm -rf build/test-sql
  mkdir -p build/test-sql
  local mode out
  local -a flag
  for mode in plain optimize; do
    flag=()
    [[ "$mode" == optimize ]] && flag=(--optimize)
    out="build/test-sql/cli.$mode"
    rul link "${flag[@]}" src/cli/enzy_sql.rul tests/sql/enzy_sql_main.rul -o "$out.rl" >/dev/null
    rul build "${flag[@]}" -o "$out" "$out.rl" >/dev/null
    python3 -B tests/sql/check_cli.py "$out" --fuzz 300 --seed 1
  done
}

run_budget() {
  echo "[enzy] Checking runtime region budget (<= ${REGION_BUDGET}) and pure-Rul layout..."
  local total=0 d n f c rc
  for d in "${BUDGET_DIRS[@]}"; do
    [[ -d "$d" ]] || continue
    n=0
    while IFS= read -r -d '' f; do
      rc=0
      c="$(grep -c -E '^[[:space:]]*((node[[:space:]]+)?[A-Za-z0-9_$.%]+[[:space:]]*=[[:space:]]*)?RegionNew([[:space:]]|$)' "$f")" || rc=$?
      if ((rc > 1)); then
        return "$rc"
      fi
      n=$((n + c))
    done < <(find "$d" -type f -name '*.rul' -print0)
    echo "  $d: $n"
    total=$((total + n))
  done
  echo "  total: $total / $REGION_BUDGET"

  local bad=0
  if ((total > REGION_BUDGET)); then
    echo "[enzy] FAIL: $total RegionNew allocations exceed the budget of $REGION_BUDGET" >&2
    bad=1
  fi

  local foreign
  foreign="$(find . \( -path ./.git -o -path ./build \) -prune -o -type f \
    \( -name '*.rs' -o -name 'Cargo.toml' \) -print)"
  if [[ -n "$foreign" ]]; then
    echo "[enzy] FAIL: Rust files are not allowed:" >&2
    echo "$foreign" >&2
    bad=1
  fi
  ((bad == 0)) || return 1
  echo "[enzy] budget OK"
}

# ---- socket tests -------------------------------------------------------
GATE_APP=tests/support/gate_app.rul
REACTOR_RUN=tests/reactor/run.py
GATES_RUN=tests/gates/run.py
GATE_BUILD=build/gates

# Prints the files to link for a source file, one per line, the file last.
# The `# link:` header on its first line wins; without one, the three runtime
# modules (sorted) come first.
link_list() {
  local file="$1" first f path
  local -a listed=()
  first="$(head -n 1 "$file" || true)"
  first="${first%$'\r'}"
  if [[ "$first" =~ ^#[[:space:]]*link:[[:space:]]*(.*)$ ]]; then
    read -r -a listed <<<"${BASH_REMATCH[1]}"
    for f in "${listed[@]}"; do
      [[ "$f" == "$file" ]] && continue
      case "$f" in
        '${RUL_STDLIB}/'*) path="$RUL_STDLIB/${f#*/}" ;;
        '${RUL_EXT}/'*) path="$RUL_EXT/${f#*/}" ;;
        *) path="$f" ;;
      esac
      if [[ ! -f "$path" ]]; then
        echo "[enzy] FAIL: linked file not found: $f" >&2
        return 1
      fi
      printf '%s\n' "$path"
    done
  else
    local d
    for d in "${BUDGET_DIRS[@]}"; do
      [[ -d "$d" ]] || continue
      find "$d" -type f -name '*.rul' | sort
    done
  fi
  printf '%s\n' "$file"
}

# build_gate_app <plain|optimize> -> build/gates/gate_app.<mode>
build_gate_app() {
  local mode="$1" out
  out="$GATE_BUILD/gate_app.$mode"
  local -a files=() flag=() bflag=()
  if [[ ! -f "$GATE_APP" ]]; then
    echo "[enzy] FAIL: $GATE_APP not found. The socket tests need the test application; it is not part of this checkout." >&2
    return 1
  fi
  mkdir -p "$GATE_BUILD"
  if [[ "$mode" == optimize ]]; then
    flag=(--optimize)
    bflag=(-O)
  fi
  local list
  list="$(link_list "$GATE_APP")" || return 1
  while IFS= read -r f; do files+=("$f"); done <<<"$list"
  echo "[enzy] Building the test app ($mode, ${#files[@]} files)..." >&2
  rul link "${flag[@]}" "${files[@]}" -o "$out.rl" >"$out.log" 2>&1 || {
    cat "$out.log" >&2
    echo "[enzy] FAIL: link failed ($mode)" >&2
    return 1
  }
  rul build "${bflag[@]}" "$out.rl" -o "$out" >>"$out.log" 2>&1 || {
    cat "$out.log" >&2
    echo "[enzy] FAIL: build failed ($mode)" >&2
    return 1
  }
  printf '%s\n' "$out"
}

_socket_child_pid=""
_stop_socket_child() {
  local sig="$1"
  if [[ -n "${_socket_child_pid:-}" ]]; then
    kill -TERM -- "-$_socket_child_pid" 2>/dev/null || kill -TERM "$_socket_child_pid" 2>/dev/null || true
    local i
    for i in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 -- "-$_socket_child_pid" 2>/dev/null || break
      sleep 0.1
    done
    kill -KILL -- "-$_socket_child_pid" 2>/dev/null || kill -KILL "$_socket_child_pid" 2>/dev/null || true
    wait "$_socket_child_pid" 2>/dev/null || true
    _socket_child_pid=""
  fi
  exit $((128 + sig))
}

run_test_sockets() {
  local f mode bin rc=0 step_rc=0
  for f in "$REACTOR_RUN" "$GATE_APP"; do
    if [[ ! -f "$f" ]]; then
      echo "[enzy] FAIL: $f not found. test-sockets needs the reactor tests and the test application." >&2
      return 1
    fi
  done
  trap '_stop_socket_child 2' INT
  trap '_stop_socket_child 15' TERM
  trap '_stop_socket_child 1' HUP
  for mode in plain optimize; do
    bin="$(build_gate_app "$mode")" || { trap - INT TERM HUP; return 1; }
    echo "[enzy] Reactor socket tests on the $mode build..."
    setsid python3 "$REACTOR_RUN" --binary "$bin" &
    _socket_child_pid=$!
    step_rc=0
    wait "$_socket_child_pid" || step_rc=$?
    _socket_child_pid=""
    if ((step_rc != 0)); then
      echo "[enzy] FAIL: reactor socket tests failed ($mode build)" >&2
      rc=1
    fi
  done
  trap - INT TERM HUP
  ((rc == 0)) || return 1
  echo "[enzy] test-sockets: passed on the plain and the --optimize build"
}

# gates [--only N[,N]] [--binary <path>]
run_gates() {
  local binary="" only=""
  while (($#)); do
    case "$1" in
      --only)
        if (($# < 2)) || [[ -z "$2" ]]; then
          echo "build.sh: --only needs gate numbers, like 2 or 1,3" >&2
          return 2
        fi
        only="$2"
        shift 2
        ;;
      --binary)
        if (($# < 2)) || [[ -z "$2" ]]; then
          echo "build.sh: --binary needs a path" >&2
          return 2
        fi
        binary="$2"
        shift 2
        ;;
      *) echo "Usage: $0 gates [--only N[,N]] [--binary <path>]" >&2; return 2 ;;
    esac
  done
  if [[ ! -f "$GATES_RUN" ]]; then
    echo "[enzy] FAIL: $GATES_RUN not found" >&2
    return 1
  fi
  if [[ -z "$binary" ]]; then
    binary="$(build_gate_app optimize)" || return 1
  fi
  local -a args=(--binary "$binary")
  [[ -z "$only" ]] || args+=(--only "$only")
  exec python3 "$GATES_RUN" "${args[@]}"
}

case "$cmd" in
  check)
    run_check
    ;;
  test-core)
    run_test_core
    ;;
  budget)
    run_budget
    ;;
  cli)
    run_cli
    ;;
  gen)
    run_gen_test
    ;;
  deps)
    run_deps
    ;;
  test-sockets)
    run_test_sockets
    ;;
  gates)
    shift
    run_gates "$@"
    ;;
  _run-one)
    # Internal: worker used by test-core.
    run_one_test "${2:?test id required}" "${3:?test file required}"
    ;;
  all)
    run_check
    run_budget
    run_test_core
    run_gen_test
    ;;
  *)
    echo "Usage: $0 {check|budget|deps|test-core|cli|gen|test-sockets|gates [--only N] [--binary <path>]|all}" >&2
    exit 2
    ;;
esac
