## Summary

<!-- Briefly describe what this PR changes and why. -->

Closes #

## Changes

- 

## Verification Checklist

- [ ] `./scripts/build.sh check` passes (`O(N)` static verification across all `.rul` modules)
- [ ] `./scripts/build.sh test-core` passes (`Tier 0 == Native AOT` bit-exact parity)
- [ ] `./scripts/build.sh budget` passes (runtime modules stay within the static framework budget, `<= 5` regions)
- [ ] 100% pure Rul in `src/` (no Rust/Cargo files) and no hardcoded local paths
