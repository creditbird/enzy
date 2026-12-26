#!/usr/bin/env python3
"""Region sets read from text by `enzy gen` against the binaries (standard library only).

Usage: effects.py --enzy build/enzy

For every handler and hook of the sample application, the regions that the
generated program declares for it must be those that `rul inspect` reports for
the `.rl` that `rul optimize` makes of its module. Run from the repository root.
"""

import argparse
import pathlib
import re
import sys
import tempfile

from run import APP, ROOT, check, run


def regions(text):
    return {int(slot): name for name, slot in re.findall(r"^(?:ex|im)port region (\S+) (\d+)", text, re.M)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        run(str(pathlib.Path(args.enzy).resolve()), "gen", "--out", str(work), *APP)
        entry = (work / "enzy_entry.gen.rul").read_text()
        entry_regions = regions(entry)
        read = {}
        for name, number in re.findall(r"^import func (\S+) (\d+)", entry, re.M):
            if not name.startswith("enzy_"):
                slots = re.findall(rf"^func_region_effect func={number} slot=(\d+) ", entry, re.M)
                read[name] = {entry_regions[int(s)] for s in slots}
        seen = 0
        for path in APP:
            text = (ROOT / path).read_text()
            names = regions(text)
            run("rul", "optimize", path, "-o", str(work / "m.rl"))
            table = run("rul", "inspect", str(work / "m.rl")).stdout
            for name, number in re.findall(r"^export func (\S+) (\d+)", text, re.M):
                if name not in read:
                    continue
                slots = re.findall(rf"FuncRegionEffect \| Target=Arena\({number}\) \| Bounds=\[(\d+)\.\.", table)
                binary = {names[int(s)] for s in slots if int(s) != 65535}
                check(slots and binary == read[name], f"{name}: text {sorted(read[name])}, binary {sorted(binary)}")
                seen += 1
        check(seen == len(read), f"compared {seen} of {len(read)} functions")
    print(f"PASS {seen} handlers and hooks: same region sets, "
          f"{len({frozenset(v) for v in read.values()})} different sets")


if __name__ == "__main__":
    sys.exit(main())
