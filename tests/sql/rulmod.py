"""Writes a Compact Rul test program that drives the modules it is linked with.

The program imports exactly the functions it calls; signatures, region effects
and region declarations are read from the modules that export them.
"""
import re
import struct


class Lib:
    def __init__(self, paths):
        self.funcs = {}    # name -> (param types, result type, region names)
        self.regions = {}  # name -> (hi, witness)
        for path in paths:
            self._load(path)

    def _load(self, path):
        slots, ids, sigs, effects, decls = {}, {}, {}, {}, {}
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if m := re.match(r"(export |import )?region (\S+) (\d+)", line):
                    slots[int(m[3])] = (m[2], m[1] == "export ")
                elif m := re.match(r"export func (\S+) (\d+)", line):
                    ids[int(m[2])] = m[1]
                elif m := re.match(r"proof \S+ rule=func_sig target=(\d+) lo=\d+ hi=(\S+) witness=(\S+)", line):
                    sigs[int(m[1])] = ([] if m[2] == "0" else m[2].split(","), m[3])
                elif m := re.match(r"func_region_effect func=(\d+) slots=(\S+)", line):
                    effects[int(m[1])] = _slots(m[2])
                elif m := re.match(r"proof \S+ rule=func_region_effect func=(\d+) slot=(\d+)", line):
                    effects.setdefault(int(m[1]), []).append(int(m[2]))
                elif m := re.match(r"proof \S+ rule=region_decl target=(\d+) lo=(\d+) hi=(\d+) witness=(\S+)", line):
                    decls[int(m[1])] = (int(m[2]), int(m[3]), m[4])
        for slot, (name, owned) in slots.items():
            if owned and slot in decls:
                self.regions[name] = decls[slot]
        for fid, name in ids.items():
            params, result = sigs[fid]
            self.funcs[name] = (params, result, [slots[s][0] for s in effects.get(fid, [])])


def _slots(text):
    out = []
    for part in text.split(","):
        if "..=" in part:
            a, b = part.split("..=")
            out.extend(range(int(a), int(b) + 1))
        elif part and part != "none":
            out.append(int(part))
    return out


class Program:
    """Steps are grouped in functions; main returns 0 or the first failing step."""

    def __init__(self, lib):
        self.lib = lib
        self.used = []       # imported function names, in id order
        self.data = bytearray()
        self.strings = {}
        self.groups = []
        self.lines = []
        self.n = 0
        self.step = 0

    # -- values ---------------------------------------------------------
    def new(self):
        self.n += 1
        return "$v%d" % self.n

    def emit(self, line):
        self.lines.append(line)

    def i64(self, value):
        v = self.new()
        self.emit("%s = ConstI64 i64x1 const_i64=%d" % (v, value))
        return v

    def f64(self, value):
        v = self.new()
        self.emit("%s = ConstF64 f64x1 const=%r" % (v, value))
        return v

    def put(self, text):
        """Offset and length of `text` in the constant bytes."""
        raw = text.encode() if isinstance(text, str) else bytes(text)
        if raw not in self.strings:
            self.strings[raw] = len(self.data)
            self.data += raw
        return self.strings[raw], len(raw)

    def span(self, text):
        off, n = self.put(text)
        return self.i64((off << 32) | n)

    # -- calls and checks ----------------------------------------------
    def call(self, name, *args):
        """Calls an imported function; str arguments become text spans."""
        params, result, _ = self.lib.funcs[name]
        if len(params) != len(args):
            raise SystemExit("%s takes %d argument(s), test passes %d" % (name, len(params), len(args)))
        vals = []
        for kind, a in zip(params, args):
            if isinstance(a, str) and a.startswith("$"):
                vals.append(a)
            elif kind == "f64":
                vals.append(self.f64(float(a)))
            elif isinstance(a, str):
                vals.append(self.span(a))
            else:
                vals.append(self.i64(int(a)))
        if name not in self.used:
            self.used.append(name)
        v = self.new()
        lane = "f64x1 " if result == "f64" else ""
        self.emit("%s = Call %s%s(%s)" % (v, lane, name, ", ".join(vals)))
        return v

    def check(self, value, want, lane=""):
        self.step += 1
        m, bad = self.new(), self.new()
        self.emit("# step %d" % self.step)
        self.emit("%s = CmpEq %s%s %s" % (m, lane, value, want))
        self.emit("%s = MaskNot %s" % (bad, m))
        self.emit("If %s\n  Return %d\nEnd" % (bad, self.step))

    def eq(self, name, want, *args):
        v = self.call(name, *args)
        if isinstance(want, float):
            self.check(v, self.f64(want), "f64x1 ")
        else:
            self.check(v, self.i64(want))

    def text(self, getter, want):
        """`getter` is the prefix of a generated `_len` / `_copy` pair."""
        off, n = self.put(want)
        self.eq(getter + "_len", n)
        self.eq(getter + "_copy", n, COPY_AT)
        self.check(self.local("test::same", [self.i64(COPY_AT), self.i64(off), self.i64(n)]), self.i64(1))

    def local(self, name, vals):
        v = self.new()
        self.emit("%s = Call %s(%s)" % (v, name, ", ".join(vals)))
        return v

    def group(self, label):
        if self.lines:
            self.groups.append(self.lines)
        self.lines = ["# " + label]

    # -- output ----------------------------------------------------------
    def module(self, link, cap, extra_regions=(), exit_status=False):
        if self.lines:
            self.groups.append(self.lines)
            self.lines = []
        if "enzy_wire::init" not in self.used:
            self.used.append("enzy_wire::init")
        regions = []
        for name in self.used:
            for r in self.lib.funcs[name][2]:
                if r not in regions:
                    regions.append(r)
        for r in ("enzy.buf", *extra_regions):
            if r not in regions:
                regions.append(r)
        slot = {r: i for i, r in enumerate(regions)}
        everything = sorted(slot.values())

        def effect(names):
            return ",".join(str(x) for x in sorted(slot[r] for r in names))

        out = ["# link: %s" % link, "# Generated by the enzy sql tests. Do not edit.", "",
               "cap " + cap, "default fg=1 pol=simd", ""]
        out += ["import region %s %d" % (r, i) for i, r in enumerate(regions)]
        out.append("")
        out += ["import func %s %d" % (n, i) for i, n in enumerate(self.used)]
        k = len(self.used)
        # test::same, one function per group, then main.
        same, move, first = k, k + 1, k + 2
        main = first + len(self.groups)
        out.append("export func test::main %d" % main)
        out.append("")
        out.append("proof 1 rule=loop_bound target=0 lo=0 hi=1000000 witness=0")
        for r, i in slot.items():
            lo, hi, witness = self.lib.regions[r]
            out.append("proof auto rule=region_decl target=%d lo=%d hi=%d witness=%s" % (i, lo, hi, witness))

        def sig(fid, params, result):
            out.append("proof auto rule=func_sig target=%d lo=%d hi=%s witness=%s"
                       % (fid, len(params), ",".join(params) or "0", result))

        for i, n in enumerate(self.used):
            sig(i, *self.lib.funcs[n][:2])
        sig(same, ["i64"] * 3, "i64")
        sig(move, ["i64"] * 3, "i64")
        for i in range(len(self.groups)):
            sig(first + i, [], "i64")
        sig(main, [], "i64")
        for i, n in enumerate(self.used):
            names = self.lib.funcs[n][2]
            if names:
                out.append("func_region_effect func=%d slots=%s pre=owned post=owned" % (i, effect(names)))
        for fid in range(same, main + 1):
            out.append("func_region_effect func=%d slots=%s pre=owned post=owned"
                       % (fid, ",".join(map(str, everything))))
        out.append("")
        data = bytes(self.data) or b"\0"
        out.append("data seg 0 {\n  K = hex \"%s\"\n}" % data.hex())
        out.append("")
        ids = {"test::same": str(same), "test::to_sql": str(move), "test::to_tx": str(move)}
        for body in self.groups:
            for j, line in enumerate(body):
                body[j] = re.sub(r"Call (test::(?:same|to_sql|to_tx))\(", lambda m: "Call %s(" % ids[m[1]], line)
        buf = slot["enzy.buf"]
        for body in self.groups:
            body[:] = [line.replace("{buf}", str(buf)) for line in body]
        out.append(SAME.format(name=same, buf=buf))
        dst = "sqlitx.sql" if "sqlitx.sql" in slot else "pg.tx"
        out.append(MOVE.format(name=move, buf=buf, dst=slot[dst]))
        for i, body in enumerate(self.groups):
            out.append("Func %d\n" % (first + i))
            out += body
            out.append("Return 0\nEnd 0\n")
        out.append("Func test::main\nlocal %k = 0\n")
        out.append("$w = Call enzy_wire::init()")
        out.append(COPY.format(n=len(data), buf=buf))
        for i in range(len(self.groups)):
            out.append("$r%d = Call %d()\n$m%d = CmpEq $r%d 0\n$b%d = MaskNot $m%d\nIf $b%d\n  Return $r%d\nEnd"
                       % (i, first + i, i, i, i, i, i, i))
        out.append("Return 0\nEnd 0")
        if exit_status:
            # With cap STDIO the result is not printed, so it becomes the exit status.
            out[-len(self.groups) - 1:] = [re.sub(r"Return (\$r\d+|0)(?=\nEnd)", r"_ = SysExit \1\n  Return 0", x)
                                           if not x.startswith("Return 0") else "_ = SysExit 0\nReturn 0\nEnd 0"
                                           for x in out[-len(self.groups) - 1:]]
        return "\n".join(out) + "\n"


COPY_AT = 1 << 20

SAME = """# 1 when enzy.buf holds the same n bytes at a and b.
Func {name}
local %a = 0
local %b = 1
local %n = 2
local %i = 3

%i = 0
Block
  Loop proof=1
    $c = CmpLt %i %n
    $e = MaskNot $c
    BrIf $e 1
    $p = Add %a %i
    $q = Add %b %i
    $x = RegionLoad u8x1 {buf} $p
    $y = RegionLoad u8x1 {buf} $q
    $xx = Cast i64x1 $x
    $yy = Cast i64x1 $y
    $s = CmpEq $xx $yy
    $d = MaskNot $s
    If $d
      Return 0
    End
    %i = Add %i 1
    Br 0
  End
End
Return 1
End 0
"""

COPY = """%k = 0
Block
  Loop proof=1
    $c = CmpLt %k {n}
    $e = MaskNot $c
    BrIf $e 1
    $u = ConstDataLoad u8x1 0 %k
    RegionStore u8x1 {buf} %k $u
    %k = Add %k 1
    Br 0
  End
End"""

MOVE = """# Copies n bytes of enzy.buf at a to offset at of the driver region.
Func {name}
local %a = 0
local %n = 1
local %at = 2
local %i = 3

%i = 0
Block
  Loop proof=1
    $c = CmpLt %i %n
    $e = MaskNot $c
    BrIf $e 1
    $p = Add %a %i
    $u = RegionLoad u8x1 {buf} $p
    $q = Add %at %i
    RegionStore u8x1 {dst} $q $u
    %i = Add %i 1
    Br 0
  End
End
Return 0
End 0
"""
