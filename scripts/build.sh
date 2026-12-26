#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p build

cmd="${1:-all}"

# Tests running at once. A test with a large region costs ~200 MB, so keep this low.
TEST_JOBS=4
# Maximum number of `export region` declarations across the runtime modules.
REGION_BUDGET=5
BUDGET_DIRS=(src/wire src/auth src/reactor)
# Pinned sources that tests may link. `deps` fetches them; set the two variables
# to use copies you already have.
RUL_TAG=v1.3.3
RUL_EXT_REV=8400d3495f437986318c085ae933b7012c12ba7c
RUL_STDLIB="${RUL_STDLIB:-build/deps/rul/stdlib}"
RUL_EXT="${RUL_EXT:-build/deps/rul-ext}"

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
  done < <(find src tests -type f -name "*.rul" -print0 | sort -z)
}

# Prints the id used for build artifacts: tests/a/b_test.rul -> tests__a__b_test
test_id() {
  local id="${1%.rul}"
  printf '%s' "${id//\//__}"
}

# Runs one test in both modes (plain link, then `--optimize`).
# Writes build/test-core/<id>.log and prints one PASS/FAIL line.
# Exit code: 0 pass, 1 fail.
run_one_test() {
  local test_file="$1"
  local id log fail="" line first
  id="$(test_id "$test_file")"
  log="build/test-core/$id.log"
  : >"$log"

  local start=$SECONDS
  first="$(head -n 1 "$test_file" || true)"
  first="${first%$'\r'}"
  local -a listed=() link_files=()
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

  local start=$SECONDS
  local results="build/test-core/results.txt"
  : >"$results"
  # Each worker prints one line; keep it short so lines never interleave.
  printf '%s\0' "${tests[@]}" |
    xargs -0 -n 1 -P "$TEST_JOBS" bash "${BASH_SOURCE[0]}" _run-one |
    tee "$results" || true

  local failed=0 total=${#tests[@]} t
  failed="$(grep -c '^FAIL ' "$results" || true)"
  local passed
  passed="$(grep -c '^PASS ' "$results" || true)"
  # A test whose worker died without printing a result also counts as failed.
  if ((passed + failed != total)); then
    failed=$((total - passed))
  fi

  if ((failed > 0)); then
    for t in "${tests[@]}"; do
      if ! grep -q "^PASS $t " "$results"; then
        echo
        echo "===== FAILED: $t ====="
        cat "build/test-core/$(test_id "$t").log" 2>/dev/null || echo "(no log)"
      fi
    done
    echo
    echo "[enzy] test-core: ${failed} of ${total} test(s) FAILED ($((SECONDS - start))s)" >&2
    return 1
  fi
  echo "[enzy] test-core: ${total} test(s) passed in both modes ($((SECONDS - start))s)"
}

run_budget() {
  echo "[enzy] Checking runtime region budget (<= ${REGION_BUDGET}) and pure-Rul layout..."
  local total=0 d n
  for d in "${BUDGET_DIRS[@]}"; do
    [[ -d "$d" ]] || continue
    n="$(find "$d" -type f -name '*.rul' -print0 |
      xargs -0 -r grep -h -E '^[[:space:]]*export[[:space:]]+region([[:space:]]|$)' | wc -l)"
    echo "  $d: $n"
    total=$((total + n))
  done
  echo "  total: $total / $REGION_BUDGET"

  local bad=0
  if ((total > REGION_BUDGET)); then
    echo "[enzy] FAIL: $total export regions exceed the budget of $REGION_BUDGET" >&2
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
  deps)
    run_deps
    ;;
  _run-one)
    # Internal: worker used by test-core.
    run_one_test "${2:?test file required}"
    ;;
  all)
    run_check
    run_budget
    run_test_core
    ;;
  *)
    echo "Usage: $0 {check|budget|deps|test-core|all}" >&2
    exit 2
    ;;
esac
