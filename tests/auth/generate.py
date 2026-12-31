#!/usr/bin/env python3
"""Writes the `tests/auth/*_test.rul` programs (Python standard library only).

    python3 tests/auth/generate.py            write the test files
    python3 tests/auth/generate.py --check    fail if a committed file is stale

Set ENZY_TEST_TRACE=1 to make a failing test return its step number instead of
trapping. Every key and secret below is made up for these tests.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "src/auth/enzy_auth.rul"
TRACE = os.environ.get("ENZY_TEST_TRACE") == "1"

IMPORTS = [
    ("init", 0), ("config", 2), ("add_scope", 1), ("add_key", 3), ("add_secret", 1),
    ("clear", 0), ("check_api_key", 1), ("check_bearer", 1), ("check_hmac", 2),
    ("authorize", 1), ("rate_limit", 4), ("tenant", 0), ("scopes", 0), ("identity", 0),
]
ARITY = dict(IMPORTS)
FID = {name: i for i, (name, _) in enumerate(IMPORTS)}

NOW = 1_900_000_000
S1 = b"test-only-signing-secret-number-one-000000"
S2 = b"test-only-signing-secret-number-two-" + b"z" * 60  # longer than one block
K1 = b"test-only-api-key-alpha-0001"
K2 = b"test-only-api-key-bravo-0002"
K3 = b"test-only-api-key-charlie-0003-" + b"c" * 70


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def sign(head, body, secret=S1):
    signed = head + b"." + body
    return signed + b"." + b64(hmac.new(secret, signed, hashlib.sha256).digest())


def token(claims=None, header=None, secret=S1, raw_header=None, raw_body=None):
    head = raw_header if raw_header is not None else json.dumps(
        {"alg": "HS256", "typ": "JWT"} if header is None else header,
        separators=(",", ":")).encode()
    body = raw_body if raw_body is not None else json.dumps(
        claims, separators=(",", ":")).encode()
    return sign(b64(head), b64(body), secret)


def bearer(tok):
    return b"Bearer " + tok


class Program:
    """A straight-line test: every step calls something and asserts on it."""

    def __init__(self):
        self.data = bytearray()
        self.offsets = {}
        self.lines = []
        self.step = 0
        self.tmp = 0
        self.top = 0  # bump pointer in the application area of enzy.buf

    def const(self, raw):
        if raw not in self.offsets:
            self.offsets[raw] = len(self.data)
            self.data += raw
        return self.offsets[raw]

    def name(self):
        self.tmp += 1
        return f"$v{self.tmp}"

    def emit(self, line):
        self.lines.append(line)

    def span(self, raw):
        """Copies bytes into enzy.buf and returns (value name, offset, length)."""
        dst = self.top
        self.top += len(raw) + 1
        assert self.top < 800_000, "test strings overflow the application area"
        var = self.name()
        self.emit(f"{var} = Call 15({dst}, {self.const(raw) if raw else 0}, {len(raw)})")
        return var, dst, len(raw)

    def fill(self, length, byte_val, extra=0):
        """Fills length + extra bytes in enzy.buf with byte_val, returning (span_var, dst)."""
        dst = self.top
        self.top += length + extra + 1
        assert self.top < 800_000, "test strings overflow the application area"
        if extra:
            self.emit(f"_ = Call 19({dst}, {length + extra}, {byte_val})")
            var = self.name()
            self.emit(f"{var} = ConstI64 {(dst << 32) | length}")
        else:
            var = self.name()
            self.emit(f"{var} = Call 19({dst}, {length}, {byte_val})")
        return var, dst

    def bearer_spaces(self, spaces):
        """Builds `Bearer` + spaces + `x` in enzy.buf and returns its span var."""
        total = 6 + spaces + 1
        var, dst = self.fill(total, 32)
        self.emit(f"_ = Call 15({dst}, {self.const(b'Bearer')}, 6)")
        self.emit(f"_ = Call 15({dst + total - 1}, {self.const(b'x')}, 1)")
        return var

    def call(self, func, *args):
        var = self.name()
        parts = [self.span(a)[0] if isinstance(a, bytes) else str(a) for a in args]
        self.emit(f"{var} = Call {FID[func]}({', '.join(parts)})")
        return var

    def check(self, got, want, op="CmpEq"):
        self.step += 1
        ok, bad = self.name(), self.name()
        self.emit(f"{ok} = {op} {got} {want}")
        self.emit(f"{bad} = MaskNot {ok}")
        self.emit(f"If {bad}")
        self.trap()
        self.emit("End")

    def trap(self):
        if TRACE:
            self.emit(f"  Return {self.step}")
        else:
            self.emit("  $trap%d = Div 1 0" % self.step)

    def differ(self, a, b):
        var = self.name()
        self.emit(f"{var} = CmpEq {a} {b}")
        self.step += 1
        self.emit(f"If {var}")
        self.trap()
        self.emit("End")

    def expect(self, want, func, *args):
        got = self.call(func, *args)
        self.check(got, want)
        return got

    def slice_is(self, span_var, raw):
        """Asserts that a span into enzy.buf holds `raw`."""
        var = self.name()
        self.emit(f"{var} = Call 18({span_var}, {self.const(raw)}, {len(raw)})")
        self.check(var, 1)

    def wiped(self, offset, length):
        var = self.name()
        self.emit(f"{var} = Call 16({offset}, {length})")
        self.check(var, 1)

    def absent(self, secret):
        """No enzy.auth word holds any four consecutive secret bytes, padded or not."""
        words = set()
        padded = [secret]
        if len(secret) <= 64:
            block = secret.ljust(64, b"\0")
            padded += [bytes(c ^ 0x36 for c in block), bytes(c ^ 0x5C for c in block)]
        for text in padded:
            for i in range(0, len(text) - 3, 4):
                chunk = text[i:i + 4]
                if len(set(chunk)) > 1:
                    words.add(int.from_bytes(chunk, "big"))
                    words.add(int.from_bytes(chunk, "little"))
        for word in sorted(words):
            var = self.name()
            self.emit(f"{var} = Call 17({word})")
            self.check(var, 1)

    def render(self, title, link):
        out = [f"# link: {link}", f"# {title}", "# Generated by tests/auth/generate.py.",
               "cap 0x0", "default fg=1 pol=simd",
               "import region enzy.buf 0", "import region enzy.auth 1"]
        out += [f"import func enzy_auth::{n} {i}" for i, (n, _) in enumerate(IMPORTS)]
        out += ["import func enzy_wire::init 14", "export func auth_test::main 20",
                "proof 1 rule=loop_bound target=0 lo=0 hi=65536 witness=0",
                "proof 2 rule=loop_bound target=0 lo=0 hi=100000 witness=0",
                f'data seg 0 hex "{bytes(self.data or b"0").hex()}"',
                "proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain",
                "proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain"]
        arity = [a for _, a in IMPORTS] + [0, 3, 2, 1, 3, 3, 0]
        for i, a in enumerate(arity):
            hi = ",".join(["i64"] * a) or "0"
            out.append(f"proof auto rule=func_sig target={i} lo={a} hi={hi} witness=i64")
        out += [f"func_region_effect func={i} slots={'0' if i == 14 else '0,1'} pre=owned post=owned"
                for i in range(len(arity))]
        out.append(HELPERS)
        out += ["Func auth_test::main", "_ = Call 14()", "_ = Call 0()"]
        out += self.lines
        out += ["End 0", "", "output 0", ""]
        return "\n".join(out)


HELPERS = """
# put(dst, const_off, len): copies test bytes into enzy.buf, returns the span
Func 15
local %dst = 0
local %src = 1
local %len = 2
local %i = 3
%i = 0
Block
Loop proof=1
  $done = CmpEq %i %len
  BrIf $done 1
  $s = Add %src %i
  $b = ConstDataLoad u8x1 0 $s
  $d = Add %dst %i
  RegionStore u8x1 0 $d $b
  %i = Add %i 1
  Br 0
End
End
$hi = Shl %dst 32
$span = BitOr $hi %len
End $span

# is_zero(off, len)
Func 16
local %off = 0
local %len = 1
local %i = 2
%i = 0
Block
Loop proof=1
  $done = CmpEq %i %len
  BrIf $done 1
  $a = Add %off %i
  $b = RegionLoad u8x1 0 $a
  $c = Cast $b
  $z = CmpEq $c 0
  $nz = MaskNot $z
  If $nz
    Return 0
  End
  %i = Add %i 1
  Br 0
End
End
End 1

# absent(word): 1 when neither half of any enzy.auth word equals it
Func 17
local %word = 0
local %i = 1
%i = 0
Block
Loop proof=1
  $done = CmpEq %i 65536
  BrIf $done 1
  $v = RegionLoad i64x1 1 %i
  $lo = BitAnd $v 4294967295
  $hi = ShrU $v 32
  $a = CmpEq $lo %word
  $b = CmpEq $hi %word
  $hit = MaskOr $a $b
  If $hit
    Return 0
  End
  %i = Add %i 1
  Br 0
End
End
End 1

# same(span, const_off, len): 1 when the span holds exactly those bytes
Func 18
local %span = 0
local %src = 1
local %len = 2
local %i = 3
local %off = 4
$n = BitAnd %span 4294967295
$eq = CmpEq $n %len
$ne = MaskNot $eq
If $ne
  Return 0
End
%off = ShrU %span 32
%i = 0
Block
Loop proof=1
  $done = CmpEq %i %len
  BrIf $done 1
  $a = Add %off %i
  $b = RegionLoad u8x1 0 $a
  $x = Cast $b
  $s = Add %src %i
  $k = ConstDataLoad u8x1 0 $s
  $y = Cast $k
  $same = CmpEq $x $y
  $diff = MaskNot $same
  If $diff
    Return 0
  End
  %i = Add %i 1
  Br 0
End
End
End 1

# fill(dst, len, byte): fills enzy.buf[dst .. dst+len] with byte, returns the span
Func 19
local %dst = 0
local %len = 1
local %byte = 2
local %i = 3
%i = 0
$b = Cast u8x1 %byte
Block
Loop proof=2
  $done = CmpEq %i %len
  BrIf $done 1
  $d = Add %dst %i
  RegionStore u8x1 0 $d $b
  %i = Add %i 1
  Br 0
End
End
$hi = Shl %dst 32
$span = BitOr $hi %len
End $span
"""


def add_key(p, key, tenant, scopes, want):
    tvar = p.span(tenant)[0]
    kvar, off, length = p.span(key)
    got = p.name()
    p.emit(f"{got} = Call {FID['add_key']}({kvar}, {tvar}, {scopes})")
    p.check(got, want)
    p.wiped(off, length)
    return tvar


def add_secret(p, secret, want):
    svar, off, length = p.span(secret)
    got = p.name()
    p.emit(f"{got} = Call {FID['add_secret']}({svar})")
    p.check(got, want)
    p.wiped(off, length)


def nobody(p):
    p.expect(-1, "tenant")
    p.expect(0, "scopes")
    p.expect(0, "identity")
    p.expect(403, "authorize", 0)
    p.expect(403, "authorize", 1)


def keys_test():
    p = Program()
    # Nothing configured.
    p.expect(401, "check_api_key", K1)
    p.expect(401, "check_bearer", bearer(K1))
    p.expect(401, "check_hmac", bearer(token({"exp": NOW + 60, "tenant_id": "t"})), NOW)
    nobody(p)
    p.expect(1, "rate_limit", 1, 5, 1000, 0)

    p.expect(0, "config", 1, 30)
    p.expect(-1, "config", 1, 301)
    p.expect(-1, "config", 1, -1)
    p.expect(-1, "config", 2, 1)

    p.expect(0, "add_scope", b"read")
    p.expect(1, "add_scope", b"write")
    p.expect(0, "add_scope", b"read")
    p.expect(2, "add_scope", b"admin")
    p.expect(-1, "add_scope", b"")
    p.expect(-1, "add_scope", -1)

    t1 = b"tenant-one"
    add_key(p, K1, t1, 3, 0)
    add_key(p, K2, b"tenant-two", 4, 1)
    add_key(p, K3, t1, 0, 2)
    add_key(p, K1, t1, 1, -1)          # duplicate
    add_key(p, b"short-key-15ch.", t1, 1, -1)
    add_key(p, b"exactly-16-bytes", t1, 1, 3)
    add_key(p, b"test-only-key-no-tenant", b"", 1, -1)
    add_key(p, b"test-only-key-long-tenant", b"t" * 129, 1, -1)
    add_key(p, b"test-only-key-bad-scopes", t1, -1, -1)
    p.expect(-1, "add_key", 0, p.span(t1)[0], 1)
    p.expect(-1, "add_key", -1, p.span(t1)[0], 1)
    p.expect(-1, "add_key", 204472320 * 4294967296 + 32, p.span(t1)[0], 1)
    for key in (K1, K2, K3):
        p.absent(key)

    # Missing, repeated header (negative), empty, unknown, near misses.
    for cred in (-1, -2, b"", b"nope-nope-nope-nope", K1[:-1], K1 + b"x", K1.upper()):
        p.expect(401, "check_api_key", cred)
        nobody(p)

    p.expect(0, "check_api_key", K1)
    p.slice_is(p.call("tenant"), t1)
    p.expect(3, "scopes")
    p.expect(0, "authorize", 0)
    p.expect(0, "authorize", 1)
    p.expect(0, "authorize", 3)
    p.expect(403, "authorize", 4)
    p.expect(403, "authorize", 7)
    id1 = p.call("identity")
    p.check(id1, 0, "CmpGt")

    p.expect(0, "check_api_key", K2)
    p.slice_is(p.call("tenant"), b"tenant-two")
    p.expect(4, "scopes")
    id2 = p.call("identity")
    p.check(id2, 0, "CmpGt")
    p.differ(id1, id2)

    # A failed check forgets the previous identity.
    p.expect(401, "check_api_key", b"wrong-wrong-wrong-wrong")
    nobody(p)
    p.expect(0, "check_api_key", K3)
    p.expect(0, "clear")
    nobody(p)

    p.expect(0, "check_bearer", bearer(K1))
    again = p.call("identity")
    p.check(again, id1)
    p.expect(0, "check_bearer", b"bEaReR    " + K2)
    for bad in (K1, b"Bearer" + K1, b"Bearer ", b"Bearer      ", b"Basic " + K1,
                b"Bearer " + K1 + b" ", b"", b"Bearer\t" + K1):
        p.expect(401, "check_bearer", bad)
        nobody(p)
    p.expect(401, "check_bearer", -1)

    # Re-running init forgets everything.
    p.expect(0, "init")
    p.expect(401, "check_api_key", K1)

    # Oversized spans (> MAX_CRED / > MAX_BEARER): reject without trapping or clobbering.
    over_k, over_off = p.fill(16385, 0x41, extra=16)
    p.expect(-1, "add_key", over_k, p.span(t1)[0], 1)
    p.slice_is(((over_off + 16384) << 32) | 17, b"A" * 17)
    p.slice_is((over_off << 32) | 16, b"A" * 16)
    huge_k, huge_off = p.fill(65537, 0x41)
    p.expect(-1, "add_key", huge_k, p.span(t1)[0], 1)
    p.slice_is(((huge_off + 65536) << 32) | 1, b"A")
    add_key(p, K1, t1, 3, 0)
    p.expect(0, "check_bearer", bearer(K1))
    p.expect(401, "check_bearer", p.bearer_spaces(65537))
    nobody(p)
    return p


def table_test():
    p = Program()
    tvar = p.span(b"tenant-full")[0]
    keys = [b"test-only-table-key-%04d" % i for i in range(257)]
    for i, key in enumerate(keys):
        got = p.name()
        p.emit(f"{got} = Call {FID['add_key']}({p.span(key)[0]}, {tvar}, {i % 7})")
        p.check(got, i if i < 256 else -1)
    for i in (0, 1, 127, 254, 255):
        p.expect(0, "check_api_key", keys[i])
        p.expect(i % 7, "scopes")
    p.expect(401, "check_api_key", keys[256])
    for i in range(64):
        got = p.name()
        p.emit(f"{got} = Call {FID['add_scope']}({p.span(b'scope%02d' % i)[0]})")
        p.check(got, i if i < 63 else -1)
    p.expect(62, "add_scope", b"scope62")
    return p


def jwt_test():
    p = Program()
    ok = {"exp": NOW + 600, "tenant_id": "acme-test"}
    add_secret(p, b"x" * 31, -1)
    p.expect(0, "add_scope", b"read")
    p.expect(1, "add_scope", b"write")
    p.expect(2, "add_scope", b"admin")
    add_secret(p, S1, 0)
    p.absent(S1)

    def accept(tok, now=NOW):
        p.expect(0, "check_hmac", bearer(tok), now)

    def reject(tok, now=NOW, raw=False):
        p.expect(401, "check_hmac", tok if raw else bearer(tok), now)
        nobody(p)

    good = token(ok)
    accept(good)
    p.slice_is(p.call("tenant"), b"acme-test")
    p.expect(0, "scopes")
    p.expect(0, "authorize", 0)
    p.expect(403, "authorize", 1)

    accept(token(dict(ok, scope="read admin unknown  read")))
    p.expect(5, "scopes")
    p.expect(0, "authorize", 5)
    p.expect(403, "authorize", 2)
    accept(token(dict(ok, scope="")))
    p.expect(0, "scopes")

    # Every payload length, so that the decoder and the padding see each residue.
    for n in range(0, 70):
        accept(token(dict(ok, pad="p" * n)))
    accept(token(dict(ok, n=[1, -2.5e+3, True, False, None, {"a": {"b": []}}], o={})))
    accept(token(raw_body=b' { "exp" : %d ,\r\n\t"tenant_id" : "acme-test" } ' % (NOW + 9)))
    accept(token(ok, header={"typ": "JWT", "kid": "k", "alg": "HS256"}))
    # dots inside the decoded header must not be taken for segment separators
    for extra in ({"kid": "key.1"}, {"kid": "2026.12.27"}, {"typ": "application/vnd.x+jwt"}):
        accept(token(ok, header={"alg": "HS256", **extra}))
        p.slice_is(p.call("tenant"), b"acme-test")

    # Second secret: rotation, both accepted.
    other = token(ok, secret=S2)
    reject(other)
    add_secret(p, S2, 1)
    p.absent(S2)
    accept(other)
    accept(good)
    add_secret(p, b"test-only-third-secret-000000000000", 2)
    add_secret(p, b"test-only-fourth-secret-00000000000", 3)
    add_secret(p, b"test-only-fifth-secret-000000000000", -1)
    reject(token(ok, secret=b"test-only-fifth-secret-000000000000"))
    accept(token(ok, secret=b"test-only-fourth-secret-00000000000"))

    # alg
    for header in ({"alg": "none"}, {"alg": "HS512"}, {"alg": "RS256"}, {"alg": "hs256"},
                   {"typ": "JWT"}, {}, {"alg": None}, {"alg": 256}, {"alg": ["HS256"]},
                   {"alg": "HS256 "}, {"alg": "HS256", "crit": ["x"]}):
        reject(token(ok, header=header))
    head, body, sig = token(ok, header={"alg": "none"}).split(b".")
    reject(head + b"." + body + b".")
    for raw in (b'{"alg":"HS256","alg":"HS256"}', b'{"alg":"none","alg":"HS256"}',
                b'{"alg":"HS\\u0032\\u0035\\u0036"}', b'{"\\u0061lg":"HS256"}',
                b'["HS256"]', b'"HS256"', b'{"alg":"HS256"}x', b'{"alg":"HS256",}', b''):
        reject(token(ok, raw_header=raw))

    # duplicate members and broken JSON in the payload
    exp = b'"exp":%d' % (NOW + 600)
    tid = b'"tenant_id":"acme-test"'
    for raw in (b"{" + exp + b"," + exp + b"," + tid + b"}",
                b"{" + exp + b"," + tid + b"," + tid + b"}",
                b"{" + exp + b"," + tid + b',"a":1,"a":2}',
                b"{" + exp + b"," + tid + b"}}",
                b"{" + exp + b"," + tid + b",}",
                b"{" + exp + b"," + tid + b',"a":[1,]}',
                b"{" + exp + b"," + tid + b',"a":{"b"}}',
                b"{" + exp + b"," + tid + b',"a":01}',
                b"{" + exp + b"," + tid + b',"a":"\x01"}',
                b"{" + exp + b"," + tid + b',"a":"\\x"}',
                b"{" + exp + b"," + tid + b',"a":' + b"[" * 33 + b"]" * 33 + b"}",
                b"{" + exp + b"," + tid + b',"a":tru}',
                b"{" + exp + b"," + tid,
                b"[]", b"{}", b"",
                b"{" + exp + b"," + tid + b"".join(b',"m%d":1' % i for i in range(31)) + b"}"):
        reject(token(raw_body=raw))
    accept(token(raw_body=b"{" + exp + b"," + tid
                 + b"".join(b',"m%d":1' % i for i in range(30)) + b"}"))
    accept(token(raw_body=b"{" + exp + b"," + tid + b',"a":' + b"[" * 32 + b"]" * 32 + b"}"))

    # base64url: padding, non-canonical tail bits, foreign alphabet, segments
    head, body, sig = good.split(b".")
    alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    loose = sig[:-1] + bytes([alphabet[alphabet.index(sig[-1]) | 1]])
    reject(head + b"." + body + b"." + loose)
    reject(head + b"." + body + b"." + sig + b"=")
    reject(head + b"." + body + b"." + sig[:-1])
    reject(head + b"." + body + b"." + sig + b"A")
    reject(head + b"." + body + b".")
    reject(head + b"." + body)
    reject(good + b".")
    reject(good + b".x")
    reject(b"." + head + b"." + body + b"." + sig)
    reject(b"")
    reject(b"..")
    # correctly signed, but the segments themselves are not canonical base64url
    short = b64(b'{"alg":"HS256" }')
    assert len(short) % 4 == 2
    reject(sign(short + b"==", body))
    reject(sign(short[:-1] + bytes([alphabet[alphabet.index(short[-1]) | 1]]), body))
    reject(sign(head, body + b"="))
    reject(sign(head, body.replace(body[5:6], b"+", 1)))
    reject(sign(head, body + b"A" * ((5 - len(body) % 4) % 4 or 4)))
    reject(sign(b"", body))
    reject(sign(head, b""))
    # changed content or signature
    flip = bytes([alphabet[(alphabet.index(body[10]) + 1) % 64]])
    reject(head + b"." + body[:10] + flip + body[11:] + b"." + sig)
    for i in (0, 20, 41):
        c = bytes([alphabet[(alphabet.index(sig[i]) + 4) % 64]])
        reject(head + b"." + body + b"." + sig[:i] + c + sig[i + 1:])
    reject(good, raw=True)
    p.expect(401, "check_hmac", -1, NOW)
    p.expect(401, "check_hmac", bearer(good), -1)

    # length limit: 4096 accepted, 4097 and above refused
    def sized(n):
        for pad in range(2500, 3100):
            for extra in ({}, {"q": 1}, {"qq": 1}, {"qqq": 1}):
                t = token(dict(ok, pad="p" * pad, **extra))
                if len(t) == n:
                    return t
        raise AssertionError(n)
    accept(sized(4096))
    reject(sized(4097))
    reject(token(dict(ok, pad="p" * 4000)))

    # exp, nbf and clock skew
    for claims in ({"tenant_id": "a"},
                   {"tenant_id": "a", "exp": NOW - 31},
                   {"tenant_id": "a", "exp": NOW - 30},
                   {"tenant_id": "a", "exp": str(NOW + 60)},
                   {"tenant_id": "a", "exp": NOW + 0.5},
                   {"tenant_id": "a", "exp": 1.9e9},
                   {"tenant_id": "a", "exp": -5},
                   {"tenant_id": "a", "exp": None},
                   {"tenant_id": "a", "exp": 2 ** 63},
                   {"tenant_id": "a", "exp": 10 ** 30},
                   dict(ok, nbf=NOW + 31),
                   dict(ok, nbf=str(NOW)),
                   dict(ok, nbf=NOW + 0.5),
                   dict(ok, nbf=2 ** 63)):
        reject(token(claims))
    accept(token({"tenant_id": "a", "exp": NOW - 29}))
    accept(token({"tenant_id": "a", "exp": 2 ** 63 - 1}))
    accept(token(dict(ok, nbf=NOW + 30)))
    accept(token(dict(ok, nbf=0)))
    p.expect(0, "config", 1, 0)
    reject(token({"tenant_id": "a", "exp": NOW}))
    accept(token({"tenant_id": "a", "exp": NOW + 1}))
    reject(token(dict(ok, nbf=NOW + 1)))
    p.expect(0, "config", 1, 30)

    # tenant_id, sub, scope types
    for tenant in ("", "t" * 129, 'a"b', "a\\b", "a\nb", "é", 7, None, ["a"]):
        if tenant == "é":
            raw = b'{"exp":%d,"tenant_id":"\\u00e9"}' % (NOW + 60)
            reject(token(raw_body=raw))
        else:
            reject(token({"exp": NOW + 60, "tenant_id": tenant}))
    reject(token({"exp": NOW + 60}))
    accept(token({"exp": NOW + 60, "tenant_id": "t" * 128}))
    reject(token(dict(ok, sub=5)))
    reject(token(dict(ok, scope=["read"])))
    reject(token(dict(ok, scope=3)))

    # identity: same (tenant, sub) is stable across tokens, anything else differs
    seen = []
    for claims in (dict(ok, sub="u1"), dict(ok, sub="u2"), dict(ok, sub=""),
                   dict(ok, tenant_id="other", sub="u1"), ok, dict(ok, exp=NOW + 601)):
        accept(token(claims))
        ident = p.call("identity")
        p.check(ident, 0, "CmpGt")
        for old in seen:
            p.differ(ident, old)
        seen.append(ident)
    accept(token(dict(ok, sub="u1", exp=NOW + 999, extra=1)))
    p.check(p.call("identity"), seen[0])
    accept(token(ok))
    p.check(p.call("identity"), seen[4])
    reject(token(dict(ok, sub="u1"), secret=b"test-only-unregistered-secret-00000"))

    # Oversized spans (> MAX_CRED / > MAX_BEARER): reject without trapping or clobbering.
    accept(good)
    p.expect(401, "check_hmac", p.bearer_spaces(65537), NOW)
    nobody(p)
    p.expect(0, "init")
    over_s, over_off = p.fill(16385, 0x42, extra=16)
    p.expect(-1, "add_secret", over_s)
    p.slice_is(((over_off + 16384) << 32) | 17, b"B" * 17)
    p.slice_is((over_off << 32) | 16, b"B" * 16)
    huge_s, huge_off = p.fill(65537, 0x42)
    p.expect(-1, "add_secret", huge_s)
    p.slice_is(((huge_off + 65536) << 32) | 1, b"B")
    return p


def rate_fixed_test():
    """Keys, tenants and rule numbers count separately; full table; clock."""
    p = Program()
    tvar = p.span(b"shared-tenant")[0]
    keys = [b"test-only-rate-key-%04d" % i for i in range(3)]
    for i, key in enumerate(keys):
        got = p.name()
        other = p.span(b"lonely-tenant")[0] if i == 2 else tvar
        p.emit(f"{got} = Call {FID['add_key']}({p.span(key)[0]}, {other}, 0)")
        p.check(got, i)

    def login(i):
        p.expect(0, "check_api_key", keys[i])

    def limit(want, rule, lim=2, window=8000, now=0):
        p.expect(want, "rate_limit", rule, lim, window, now)

    login(0)
    # bad arguments
    for args in ((0, 2, 8000, 0), (3, 2, 8000, 0), (-3, 2, 8000, 0), (1, 0, 8000, 0),
                 (1, 1000001, 8000, 0), (1, 2, 999, 0), (1, 2, 3600001, 0), (1, 2, 8000, -1)):
        p.expect(1, "rate_limit", *args)
    limit(0, 1)
    limit(0, 1)
    limit(9, 1)                      # oldest bin 0 leaves at bin 9, 9000 ms
    limit(0, 5)                      # another rule number
    limit(0, 2)                      # tenant bucket
    login(1)
    limit(0, 1)                      # another key
    limit(0, 2)
    limit(9, 2)                      # tenant quota shared by both keys
    login(2)
    limit(0, 2)                      # another tenant
    p.expect(0, "clear")
    p.expect(1, "rate_limit", 1, 2, 8000, 0)
    login(0)                         # reconnecting does not reset the quota
    limit(9, 1)
    limit(1, 1, now=8999)
    limit(0, 1, now=9000)
    limit(0, 1, now=9000)
    limit(9, 1, now=9000)
    limit(9, 1, now=0)               # clock went back: held at 9000
    limit(9, 1, now=500)
    limit(0, 1, now=18000)
    limit(0, 1, now=17000)
    limit(9, 1, now=1)

    # fill the table: 2048 buckets, the next one is refused
    p.expect(0, "init")
    for i, key in enumerate(keys[:1]):
        got = p.name()
        p.emit(f"{got} = Call {FID['add_key']}({p.span(key)[0]}, {p.span(b't')[0]}, 0)")
        p.check(got, 0)
    login(0)
    for n in range(2048):
        limit(0, n * 4 + 1, lim=1, window=1000, now=100)
    limit(1, 2048 * 4 + 1, lim=1, window=1000, now=100)
    limit(1, 9999 * 4 + 1, lim=1, window=1000, now=100)
    for n in (0, 1000, 2047):
        limit(2, n * 4 + 1, lim=1, window=1000, now=100)
    limit(0, 2048 * 4 + 1, lim=1, window=1000, now=3000)   # expired buckets are reused
    limit(0, 1, lim=1, window=1000, now=3000)
    return p


def rate_model_test():
    """Random call times checked against a full log of admitted times."""
    configs = [(1, 1000, 1), (3, 1000, 2), (5, 8000, 3), (10, 1001, 4), (7, 60000, 5),
               (50, 2000, 6), (2, 3600000, 7), (20, 8191, 8)]
    lines = ["# link: tests/support/buf_stub.rul src/auth/enzy_auth.rul tests/auth/rate_model_test.rul",
             "# Random request times checked against a full log of admitted requests.",
             "# Generated by tests/auth/generate.py.",
             "cap 0x0", "default fg=1 pol=simd",
             "import region enzy.buf 0", "import region enzy.auth 1",
             "export region test.log 2",
             "import func enzy_auth::init 0", "import func enzy_auth::add_key 1",
             "import func enzy_auth::check_api_key 2", "import func enzy_auth::rate_limit 3",
             "import func enzy_wire::init 4", "export func auth_test::main 8",
             "proof 1 rule=loop_bound target=0 lo=0 hi=65536 witness=0",
             f'data seg 0 hex "{(b"test-only-model-key-000000t").hex()}"',
             "proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain",
             "proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain",
             "proof auto rule=region_decl target=2 lo=0 hi=65536 witness=i64:plain"]
    for i, a in enumerate([0, 3, 1, 4, 0, 0, 2, 4, 0]):
        hi = ",".join(["i64"] * a) or "0"
        lines.append(f"proof auto rule=func_sig target={i} lo={a} hi={hi} witness=i64")
    for i, slots in enumerate(["0,1"] * 4 + ["0"] + ["0,1,2"] * 4):
        lines.append(f"func_region_effect func={i} slots={slots} pre=owned post=owned")
    lines.append(MODEL)
    lines += ["Func auth_test::main", "_ = Call 4()", "RegionNew i64x1 2 65536", "_ = Call 0()", "%i = 0",
              "Block", "Loop proof=1", "  $done = CmpEq %i 27", "  BrIf $done 1",
              "  $b = ConstDataLoad u8x1 0 %i", "  RegionStore u8x1 0 %i $b",
              "  %i = Add %i 1", "  Br 0", "End", "End",
              "$tenant = ConstI64 111669149697", "$key = ConstI64 26",
              "$id = Call 1($key, $tenant, 0)"]
    lines[lines.index("Func auth_test::main") + 1:lines.index("Func auth_test::main") + 1] = [
        "local %i = 0"]
    # the key was wiped by add_key: write it again for the login
    lines += ["%i = 0", "Block", "Loop proof=1", "  $done2 = CmpEq %i 26", "  BrIf $done2 1",
              "  $b2 = ConstDataLoad u8x1 0 %i", "  RegionStore u8x1 0 %i $b2",
              "  %i = Add %i 1", "  Br 0", "End", "End",
              "$login = Call 2($key)", "$in = CmpEq $login 0", "$notin = MaskNot $in",
              "If $notin", "  $t0 = Div 1 0", "End"]
    for n, (limit, window, rule) in enumerate(configs):
        # Start far after the previous run: the module clock never goes back.
        start = (n + 1) * 100_000_000_000
        lines.append(f"$r{n} = Call 7({rule * 4 + 1}, {limit}, {window}, {start})")
    lines += ["End 0", "", "output 0", ""]
    return "\n".join(lines)


MODEL = """
# count(since, n): admitted times >= since among the first n log entries
Func 5
End 0

# count(n, since)
Func 6
local %n = 0
local %since = 1
local %i = 2
local %c = 3
%i = 0
%c = 0
Block
Loop proof=1
  $done = CmpEq %i %n
  BrIf $done 1
  $t = RegionLoad i64x1 2 %i
  $old = CmpLt $t %since
  If $old
  Else
    %c = Add %c 1
  End
  %i = Add %i 1
  Br 0
End
End
End %c

# run(rule, limit, window, start): 3000 requests at random times. Traps on a
# violation; returns the number refused.
Func 7
local %rule = 0
local %limit = 1
local %window = 2
local %now = 3
local %n = 4
local %k = 5
local %seed = 6
local %refused = 7
local %hold = 8
local %step = 9
local %forced = 10
%n = 0
%k = 0
%refused = 0
%forced = 0
$wx = Mul %window 1103515245
%seed = BitAnd $wx 2147483647
# mean gap near window / limit, so that the limit is reached often
$per = Div %window %limit
%step = Add $per 1
# ceil(9 * window / 8)
$w9 = Mul %window 9
$w9u = Add $w9 7
%hold = Div $w9u 8
Block
Loop proof=1
  $done = CmpEq %k 3000
  BrIf $done 1
  $m = Mul %seed 1103515245
  $a = Add $m 12345
  %seed = BitAnd $a 2147483647
  $hi = ShrU %seed 8
  $kind = Rem $hi 16
  $gap = Rem $hi %step
  $burst = CmpLt $kind 6
  If $burst
  Else
    $long = CmpEq $kind 15
    If $long
      $g2 = Rem $hi %window
      $g3 = Shl $g2 1
      %now = Add %now $g3
    Else
      %now = Add %now $gap
    End
  End
  $from = Sub %now %window
  $exact = Call 6(%n, $from)
  $from2 = Sub %now %hold
  $wide = Call 6(%n, $from2)
  $r = Call enzy_auth::rate_limit(%rule, %limit, %window, %now)
  $admitted = CmpEq $r 0
  If $admitted
    # never more than `limit` in any closed window
    $fits = CmpLt $exact %limit
    $over = MaskNot $fits
    If $over
      $t1 = Div 1 0
    End
    RegionStore i64x1 2 %n %now
    %n = Add %n 1
    %forced = 0
  Else
    %refused = Add %refused 1
    # refused only when the last ceil(9/8 window) already hold `limit`
    $full = CmpLt $wide %limit
    If $full
      $t2 = Div 1 0
    End
    $neg = CmpLt $r 1
    If $neg
      $t3 = Div 1 0
    End
    # a request that waited as told must get in
    $was = CmpEq %forced 1
    If $was
      $t4 = Div 1 0
    End
    $odd = CmpEq $kind 7
    If $odd
      $ms = Mul $r 1000
      %now = Add %now $ms
      %forced = 1
    End
  End
  %k = Add %k 1
  Br 0
End
End
$some = CmpGt %refused 0
$none = MaskNot $some
If $none
  $t5 = Div 1 0
End
$adm = CmpGt %n 0
$noadm = MaskNot $adm
If $noadm
  $t6 = Div 1 0
End
End %refused
"""


def hash_test():
    """FIPS 180-4 and RFC 4231 vectors and stdlib parity for the internal SHA-256."""
    source = MODULE.read_text()
    names = ["iv", "compress", "hash", "save_h", "hmac", "load_block", "pad_state"]
    blocks, old_ids = {}, {}
    for name in names:
        m = re.search(rf"^# {name}\nFunc (\d+)\n.*?^End \S+\n", source, re.M | re.S)
        blocks[name], old_ids[name] = m[0], int(m[1])
    new = {old_ids[n]: i for i, n in enumerate(names)}
    code = "\n".join(
        re.sub(r"Call (\d+)\(", lambda m: f"Call {new[int(m[1])]}(",
               re.sub(r"^Func (\d+)$", lambda m: f"Func {new[int(m[1])]}", blocks[n], flags=re.M))
        for n in names)
    consts = "\n".join(re.findall(r"^const .*$", source, re.M))
    ktable = re.search(r'^data seg 0 hex "[0-9a-f]+"$', source, re.M)[0]

    data = bytearray()

    def const(raw):
        off = len(data)
        data.extend(raw)
        return off

    body, step = [], 0

    def check_digest(expected_hex):
        nonlocal step
        step += 1
        off = const(bytes.fromhex(expected_hex))
        body.append(f"$c{step} = Call 8({off}, {len(expected_hex) // 2})")

    fips = [b"", b"abc",
            b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
            b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmno"
            b"ijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
            b"a" * 1_000_000]
    literal = [
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
        "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1",
        "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
    ]
    for i, (msg, want) in enumerate(zip(fips, literal)):
        assert hashlib.sha256(msg).hexdigest() == want
        if len(msg) > 1000:
            body.append(f"_ = Call 9(0, {len(msg)}, {msg[0]})")
        else:
            body.append(f"_ = Call 10(0, {const(msg)}, {len(msg)})")
        body += ["_ = Call 0()", f"_ = Call 2(0, {len(msg)}, 0)"]
        check_digest(want)

    rfc = [
        (b"\x0b" * 20, b"Hi There",
         "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"),
        (b"Jefe", b"what do ya want for nothing?",
         "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"),
        (b"\xaa" * 20, b"\xdd" * 50,
         "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"),
        (bytes(range(1, 26)), b"\xcd" * 50,
         "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b"),
        (b"\x0c" * 20, b"Test With Truncation", "a3b6167473100ee06e0c796c2955552b"),
        (b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First",
         "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"),
        (b"\xaa" * 131,
         b"This is a test using a larger than block-size key and a larger than block-size "
         b"data. The key needs to be hashed before being used by the HMAC algorithm.",
         "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2"),
    ]
    for key, msg, want in rfc:
        assert hmac.new(key, msg, hashlib.sha256).hexdigest().startswith(want)
        body.append(f"_ = Call 10(100000, {const(key)}, {len(key)})")
        body.append(f"_ = Call 10(0, {const(msg)}, {len(msg)})")
        body.append(f"_ = Call 11(100000, {len(key)})")
        body.append(f"_ = Call 4(0, {len(msg)}, R_SECRETS)")
        check_digest(want)

    out = ["# link: ${RUL_STDLIB}/sha256.rul tests/support/buf_stub.rul tests/auth/hash_test.rul",
           "# FIPS 180-4 and RFC 4231 vectors, and parity with stdlib sha256 for lengths 0..200,",
           "# run on a verbatim copy of the SHA-256/HMAC functions of src/auth/enzy_auth.rul.",
           "# Generated by tests/auth/generate.py.",
           "cap 0x0", "default fg=1 pol=simd", consts,
           "import region enzy.buf 0", "export region enzy.auth 1",
           "import region sha256.msg 2", "import region sha256.key 3",
           "import region sha256.out 4", "import region sha256.state 5",
           "import func sha256::init 14", "import func sha256::digest 15",
           "import func sha256::hmac 16", "import func enzy_wire::init 17",
           "export func auth_test::main 13",
           "proof 1 rule=loop_bound target=0 lo=0 hi=64 witness=0",
           "proof 2 rule=loop_bound target=0 lo=0 hi=4096 witness=0",
           "proof 3 rule=loop_bound target=0 lo=0 hi=1000000 witness=0",
           "proof 4 rule=region_index_in_bounds target=1 lo=0 hi=65536 witness=0",
           ktable, f'data seg 1 hex "{bytes(data).hex()}"',
           "proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain",
           "proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain",
           "proof auto rule=region_decl target=2 lo=0 hi=67108864 witness=u8:plain",
           "proof auto rule=region_decl target=3 lo=0 hi=65536 witness=u8:plain",
           "proof auto rule=region_decl target=4 lo=0 hi=4096 witness=u8:plain",
           "proof auto rule=region_decl target=5 lo=0 hi=256 witness=i64:plain"]
    arity = {0: 0, 1: 0, 2: 3, 3: 1, 4: 3, 5: 3, 6: 2, 7: 0, 8: 2, 9: 3, 10: 3, 11: 2,
             12: 0, 13: 0, 14: 0, 15: 3, 16: 4, 17: 0}
    for i, a in arity.items():
        hi = ",".join(["i64"] * a) or "0"
        out.append(f"proof auto rule=func_sig target={i} lo={a} hi={hi} witness=i64")
    # imported functions declare exactly their exporter's regions
    used = {14: "2,3,4,5", 15: "2,4,5", 16: "2,3,4,5", 17: "0"}
    out += [f"func_region_effect func={i} slots={used.get(i, '0,1,2,3,4,5')} pre=owned post=owned"
            for i in arity]
    out += [code, HASH_HELPERS, "Func auth_test::main", "_ = Call enzy_wire::init()",
            "RegionNew i64x1 1 65536", "RegionNew u8x1 2 4096", "RegionNew u8x1 3 4096", "_ = Call sha256::init()"]
    out += body
    out += ["_ = Call 12()", "End 0", "", "output 0", ""]
    return "\n".join(out)


HASH_HELPERS = """
# unused slot
Func 7
End 0

# expect(const_off, bytes): the hash state starts with that digest prefix
Func 8
local %off = 0
local %n = 1
local %i = 2
%i = 0
Block
Loop proof=1
  $done = CmpEq %i %n
  BrIf $done 1
  $w = ShrU %i 2
  $at = Add R_H $w
  $v = RegionLoad i64x1 1 $at
  $r = BitAnd %i 3
  $lanes = Sub 3 $r
  $sh = Shl $lanes 3
  $s = ShrU $v $sh
  $byte = BitAnd $s 255
  $ci = Add %off %i
  $cb = ConstDataLoad u8x1 1 $ci
  $c = Cast $cb
  $eq = CmpEq $byte $c
  $ne = MaskNot $eq
  If $ne
    $trap = Div 1 0
  End
  %i = Add %i 1
  Br 0
End
End
End 0

# fill(dst, len, byte)
Func 9
local %dst = 0
local %len = 1
local %byte = 2
local %i = 3
%i = 0
$b = Cast u8x1 %byte
Block
Loop proof=3
  $done = CmpEq %i %len
  BrIf $done 1
  $d = Add %dst %i
  RegionStore u8x1 0 $d $b
  %i = Add %i 1
  Br 0
End
End
End 0

# put(dst, const_off, len)
Func 10
local %dst = 0
local %src = 1
local %len = 2
local %i = 3
%i = 0
Block
Loop proof=2
  $done = CmpEq %i %len
  BrIf $done 1
  $s = Add %src %i
  $b = ConstDataLoad u8x1 1 $s
  $d = Add %dst %i
  RegionStore u8x1 0 $d $b
  %i = Add %i 1
  Br 0
End
End
End 0

# secret(off, len): the module's key-block and pad steps into R_SECRETS
Func 11
local %off = 0
local %len = 1
local %i = 2
$long = CmpGt %len 64
If $long
  _ = Call 0()
  _ = Call 2(%off, %len, 0)
  %i = 0
  Block
  Loop proof=1
    $done = CmpEq %i 16
    BrIf $done 1
    $dst = Add R_KB %i
    $inside = CmpLt %i 8
    If $inside
      $src = Add R_H %i
      $v = RegionLoad i64x1 1 $src
      RegionStore i64x1 1 $dst $v
    Else
      RegionStore i64x1 1 $dst 0
    End
    %i = Add %i 1
    Br 0
  End
  End
Else
  _ = Call 5(%off, %len, R_KB)
End
_ = Call 6(909522486, R_SECRETS)
$outer = Add R_SECRETS 8
_ = Call 6(1549556828, $outer)
End 0

# parity: every message length 0..200 at a moving offset, and HMAC for key
# lengths 1..200, against stdlib sha256
Func 12
local %len = 0
local %i = 1
local %off = 2
local %klen = 3
%i = 0
Block
Loop proof=2
  $done = CmpEq %i 512
  BrIf $done 1
  $m = Mul %i 37
  $m2 = Add $m 11
  $v = BitAnd $m2 255
  $b = Cast u8x1 $v
  $d = Add 1000 %i
  RegionStore u8x1 0 $d $b
  RegionStore u8x1 2 %i $b
  RegionStore u8x1 3 %i $b
  %i = Add %i 1
  Br 0
End
End
%len = 0
Block
Loop proof=2
  $done2 = CmpEq %len 201
  BrIf $done2 1
  _ = Call 0()
  _ = Call 2(1000, %len, 0)
  _ = Call sha256::digest(0, %len, 0)
  %i = 0
  Block
  Loop proof=1
    $cd = CmpEq %i 32
    BrIf $cd 1
    $w = ShrU %i 2
    $at = Add R_H $w
    $hv = RegionLoad i64x1 1 $at
    $r = BitAnd %i 3
    $lanes = Sub 3 $r
    $sh = Shl $lanes 3
    $s = ShrU $hv $sh
    $mine = BitAnd $s 255
    $ob = RegionLoad u8x1 4 %i
    $theirs = Cast $ob
    $eq = CmpEq $mine $theirs
    $ne = MaskNot $eq
    If $ne
      $trap = Div 1 0
    End
    %i = Add %i 1
    Br 0
  End
  End
  # HMAC with key length len + 1 over the same message
  %klen = Add %len 1
  _ = Call 11(1000, %klen)
  _ = Call 4(1000, %len, R_SECRETS)
  _ = Call sha256::hmac(0, %klen, 0, %len)
  %i = 0
  Block
  Loop proof=1
    $cd2 = CmpEq %i 32
    BrIf $cd2 1
    $w2 = ShrU %i 2
    $at2 = Add R_H $w2
    $hv2 = RegionLoad i64x1 1 $at2
    $r2 = BitAnd %i 3
    $lanes2 = Sub 3 $r2
    $sh2 = Shl $lanes2 3
    $s2 = ShrU $hv2 $sh2
    $mine2 = BitAnd $s2 255
    $ob2 = RegionLoad u8x1 4 %i
    $theirs2 = Cast $ob2
    $eq2 = CmpEq $mine2 $theirs2
    $ne2 = MaskNot $eq2
    If $ne2
      $trap2 = Div 1 0
    End
    %i = Add %i 1
    Br 0
  End
  End
  %len = Add %len 1
  Br 0
End
End
End 0
"""


def files():
    link = "tests/support/buf_stub.rul src/auth/enzy_auth.rul tests/auth/{}.rul"
    yield "hash_test", hash_test()
    for name, title, make in (
            ("keys_test", "Static keys, scopes, identity, wiping and fail-closed answers.", keys_test),
            ("table_test", "Full key table and scope table.", table_test),
            ("jwt_test", "HS256 tokens built with the Python standard library.", jwt_test),
            ("rate_test", "Separate counters, full bucket table and clock handling.", rate_fixed_test)):
        yield name, make().render(title, link.format(name))
    yield "rate_model_test", rate_model_test()


def main():
    stale = []
    for name, text in files():
        path = ROOT / "tests/auth" / f"{name}.rul"
        if "--check" in sys.argv:
            if not path.exists() or path.read_text() != text:
                stale.append(path.name)
        else:
            path.write_text(text)
    if stale:
        sys.exit("stale: " + ", ".join(stale))


if __name__ == "__main__":
    main()
