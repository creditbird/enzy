#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p build

cmd="${1:-all}"

run_check() {
  echo "[enzy] Checking pure-Rul modules..."
  while IFS= read -r -d '' f; do
    rul check --module "$f"
  done < <(find src tests -type f -name "*.rul" -print0 | sort -z)
}

run_test_core() {
  echo "[enzy] Running Tier 0 == Native AOT differential tests..."
  rul link --optimize src/core/version.rul tests/version_test.rul -o build/version_test.rl
  rul run build/version_test.rl
}

case "$cmd" in
  check)
    run_check
    ;;
  test-core)
    run_test_core
    ;;
  all)
    run_check
    run_test_core
    ;;
  *)
    echo "Usage: $0 {check|test-core|all}" >&2
    exit 2
    ;;
esac
