#!/usr/bin/env python3
"""Differential test of generated @schema / @body validation against a Python oracle.

Usage: schema.py --enzy build/enzy [--count N] [--seed N]

Builds a schema-rich application with `enzy gen`, links it both plain and with
`--optimize`, and compares status codes (415, 400, 422, 200) and decoded field
values on >= 2,000 random JSON payloads against an independent Python reference.
Run from the repository root.
"""

import argparse
import json
import pathlib
import random
import sys
import tempfile

from run import JSON_TAPE, ROOT, RUNTIME, Client, Server, check, free_port, message, run

I64_MIN = -(1 << 63)
I64_MAX = (1 << 63) - 1
MAX_DEPTH = 64

APP_SOURCE = '''cap 0x0

default fg=1 pol=simd

import region enzy.buf 0
import region enzy.meta 1
import region json.src 2
import region json.tape 3
import region json.out 4

import func enzy_wire::begin 0
import func enzy_wire::w_raw 1
import func enzy_wire::w_i64 2
import func enzy_wire::w_bool 3
import func enzy_schema::get_Payload_title 4
import func enzy_schema::get_Payload_count 5
import func enzy_schema::get_Payload_flag 6
import func enzy_schema::get_Payload_items 7
import func enzy_schema::has_Payload_created_at 8
import func enzy_schema::arr_len 9
import func enzy_schema::write_str 10
export func sch::init 13
export func sch::validate 14

proof 1 rule=loop_bound target=0 lo=0 hi=1000000 witness=0
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain
proof auto rule=region_decl target=2 lo=0 hi=4194304 witness=u8:plain
proof auto rule=region_decl target=3 lo=0 hi=4194304 witness=i64:plain
proof auto rule=region_decl target=4 lo=0 hi=4194304 witness=u8:plain

proof auto rule=func_sig target=0 lo=3 hi=i64,i64,i64 witness=i64
proof auto rule=func_sig target=1 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=2 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=3 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=4 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=5 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=6 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=7 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=8 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=9 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=10 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=11 lo=0 hi=0 witness=i64
proof auto rule=func_sig target=12 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=13 lo=0 hi=0 witness=i64
proof auto rule=func_sig target=14 lo=1 hi=i64 witness=i64

func_region_effect func=0 slots=0,1 pre=owned post=owned
func_region_effect func=1 slots=0,1 pre=owned post=owned
func_region_effect func=2 slots=0,1 pre=owned post=owned
func_region_effect func=3 slots=0,1 pre=owned post=owned
func_region_effect func=4 slots=2,3,4 pre=owned post=owned
func_region_effect func=5 slots=2,3,4 pre=owned post=owned
func_region_effect func=6 slots=2,3,4 pre=owned post=owned
func_region_effect func=7 slots=2,3,4 pre=owned post=owned
func_region_effect func=8 slots=2,3,4 pre=owned post=owned
func_region_effect func=9 slots=3 pre=owned post=owned
func_region_effect func=10 slots=0,1,4 pre=owned post=owned
func_region_effect func=11 slots=0 pre=owned post=owned
proof auto rule=func_region_effect func=12 slot=none pre=owned post=owned
func_region_effect func=13 slots=0 pre=owned post=owned
func_region_effect func=14 slots=0,1,2,3,4 pre=owned post=owned

# @schema Meta { tag: string, score: number?, active: boolean? }
# @schema LineItem {
#   sku: string "Item code"
#   qty: integer
#   price: number
#   note: string?
# }
# @schema Payload {
#   id: uuid
#   title: string "Display title"
#   count: integer
#   amount: number
#   flag: boolean
#   created-at: date-time?
#   due.date: date?
#   cost: decimal?
#   raw_obj: object?
#   meta: Meta?
#   tags: array<string>?
#   nums: array<integer>?
#   flags: array<boolean>?
#   floats: array<number>?
#   objs: array<object>?
#   items: array<LineItem>
# }

data seg 0 {
  K_TITLE = "{\\"title\\":"
  K_COUNT = ",\\"count\\":"
  K_FLAG = ",\\"flag\\":"
  K_ITEMS = ",\\"items\\":"
  K_HC = ",\\"has_created\\":"
  K_END = "}"
}

Func 11
local %i = 0
%i = 0
Block
  Loop proof=1
    $more = CmpLt %i 51
    $stop = MaskNot $more
    BrIf $stop 1
    $b = ConstDataLoad u8x1 0 %i
    RegionStore u8x1 0 %i $b
    %i = Add %i 1
    Br 0
  End
End
Return 0
End 0

Func 12
local %off = 0
local %len = 1
$hi = Shl %off 32
$sp = BitOr $hi %len
Return $sp
End 0

# @init
Func sch::init
$c = Call 11()
Return 0
End 0

# @route POST /validate
# @auth scheme="none"
# @body Payload
Func sch::validate
local %ctx = 0
$title = Call enzy_schema::get_Payload_title(0)
$cnt = Call enzy_schema::get_Payload_count(0)
$flg = Call enzy_schema::get_Payload_flag(0)
$iarr = Call enzy_schema::get_Payload_items(0)
$ilen = Call enzy_schema::arr_len($iarr)
$hc = Call enzy_schema::has_Payload_created_at(0)
$b = Call enzy_wire::begin(%ctx, 200, 1)
$o0 = ConstI64 K_TITLE.off
$l0 = ConstI64 K_TITLE.len
$k0 = Call 12($o0, $l0)
$w0 = Call enzy_wire::w_raw(%ctx, $k0)
$w1 = Call enzy_schema::write_str(%ctx, $title)
$o1 = ConstI64 K_COUNT.off
$l1 = ConstI64 K_COUNT.len
$k1 = Call 12($o1, $l1)
$w2 = Call enzy_wire::w_raw(%ctx, $k1)
$w3 = Call enzy_wire::w_i64(%ctx, $cnt)
$o2 = ConstI64 K_FLAG.off
$l2 = ConstI64 K_FLAG.len
$k2 = Call 12($o2, $l2)
$w4 = Call enzy_wire::w_raw(%ctx, $k2)
$w5 = Call enzy_wire::w_bool(%ctx, $flg)
$o3 = ConstI64 K_ITEMS.off
$l3 = ConstI64 K_ITEMS.len
$k3 = Call 12($o3, $l3)
$w6 = Call enzy_wire::w_raw(%ctx, $k3)
$w7 = Call enzy_wire::w_i64(%ctx, $ilen)
$o4 = ConstI64 K_HC.off
$l4 = ConstI64 K_HC.len
$k4 = Call 12($o4, $l4)
$w8 = Call enzy_wire::w_raw(%ctx, $k4)
$w9 = Call enzy_wire::w_i64(%ctx, $hc)
$o5 = ConstI64 K_END.off
$l5 = ConstI64 K_END.len
$k5 = Call 12($o5, $l5)
$w10 = Call enzy_wire::w_raw(%ctx, $k5)
Return 0
End 0
'''


# ---- Independent Python reference oracle -----------------------------------

def _reject_constant(token):
    raise ValueError(f"non-RFC8259 constant: {token}")


def _first_key_dict(pairs):
    out = {}
    for k, v in pairs:
        if k not in out:
            out[k] = v
    return out


def _max_depth(val):
    if type(val) is dict:
        if not val:
            return 1
        return 1 + max(_max_depth(v) for v in val.values())
    if type(val) is list:
        if not val:
            return 1
        return 1 + max(_max_depth(v) for v in val)
    return 0


def _is_str(v):
    if type(v) is not str:
        return False
    try:
        v.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _is_int(v):
    return type(v) is int and I64_MIN <= v <= I64_MAX


def _is_num(v):
    return type(v) in (int, float)


def _is_bool(v):
    return type(v) is bool


def _is_obj(v):
    return type(v) is dict


def _check_meta(v):
    if not _is_obj(v):
        return False
    if "tag" not in v or not _is_str(v["tag"]):
        return False
    if "score" in v and not _is_num(v["score"]):
        return False
    if "active" in v and not _is_bool(v["active"]):
        return False
    return True


def _check_item(v):
    if not _is_obj(v):
        return False
    if "sku" not in v or not _is_str(v["sku"]):
        return False
    if "qty" not in v or not _is_int(v["qty"]):
        return False
    if "price" not in v or not _is_num(v["price"]):
        return False
    if "note" in v and not _is_str(v["note"]):
        return False
    return True


def _check_arr(v, elem_fn):
    return type(v) is list and all(elem_fn(x) for x in v)


def _check_payload(v):
    if not _is_obj(v):
        return False
    for k in ("id", "title"):
        if k not in v or not _is_str(v[k]):
            return False
    if "count" not in v or not _is_int(v["count"]):
        return False
    if "amount" not in v or not _is_num(v["amount"]):
        return False
    if "flag" not in v or not _is_bool(v["flag"]):
        return False
    if "items" not in v or not _check_arr(v["items"], _check_item):
        return False
    for k in ("created-at", "due.date", "cost"):
        if k in v and not _is_str(v[k]):
            return False
    if "raw_obj" in v and not _is_obj(v["raw_obj"]):
        return False
    if "meta" in v and not _check_meta(v["meta"]):
        return False
    if "tags" in v and not _check_arr(v["tags"], _is_str):
        return False
    if "nums" in v and not _check_arr(v["nums"], _is_int):
        return False
    if "flags" in v and not _check_arr(v["flags"], _is_bool):
        return False
    if "floats" in v and not _check_arr(v["floats"], _is_num):
        return False
    if "objs" in v and not _check_arr(v["objs"], _is_obj):
        return False
    return True


def _valid_ct(headers):
    cts = [v for k, v in headers if k.lower() == "content-type"]
    if len(cts) != 1:
        return False
    media = cts[0].split(";", 1)[0].strip(" \t").lower()
    return media == "application/json"


def reference(headers, body_bytes):
    if not _valid_ct(headers):
        return 415, None
    if len(body_bytes) == 0 or len(body_bytes) > 524288:
        return 400, None
    try:
        text = body_bytes.decode("utf-8")
        parsed = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_first_key_dict)
    except (UnicodeDecodeError, ValueError):
        return 400, None
    if _max_depth(parsed) > MAX_DEPTH:
        return 400, None
    if type(parsed) is not dict:
        return 400, None
    if not _check_payload(parsed):
        return 422, None
    return 200, {
        "title": parsed["title"],
        "count": parsed["count"],
        "flag": parsed["flag"],
        "items": len(parsed["items"]),
        "has_created": 1 if "created-at" in parsed else 0,
    }


# ---- Random JSON corpus generator (>= 2,000 cases) -------------------------

STRINGS = [
    "",
    "hello",
    "a\"b\\c/d",
    "line1\nline2\r\t\b\f",
    "Tiếng Việt có dấu",
    "日本語テスト",
    "emoji 🚀🔥✨",
    "quotes '\"' and slash \\\\",
    "0",
    "true",
    "null",
]

INTS = [
    0, 1, -1, 42, -42, 1000000, -1000000,
    I64_MAX, I64_MIN, I64_MAX - 1, I64_MIN + 1,
]

NUMS = [
    0, -1, 42, 0.0, -0.0, 1.5, -3.14159, 1e10, -2.5e-4, 1e100,
    I64_MAX, I64_MIN, I64_MAX + 1, I64_MIN - 1,
]

BAD_VALUES = [
    None, True, False, 0, -7, 1.25, "str", "", [], {}, [1], {"k": "v"},
    I64_MAX + 1, I64_MIN - 1,
]


def rand_str(rng):
    if rng.random() < 0.7:
        return rng.choice(STRINGS)
    alphabet = "abcXYZ0123_- \"\\\n\téà中🚀"
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 16)))


def rand_int(rng):
    return rng.choice(INTS) if rng.random() < 0.6 else rng.randint(-10**12, 10**12)


def rand_num(rng):
    return rng.choice(NUMS) if rng.random() < 0.6 else round(rng.uniform(-1e6, 1e6), 4)


def rand_meta(rng):
    m = {"tag": rand_str(rng)}
    if rng.random() < 0.5:
        m["score"] = rand_num(rng)
    if rng.random() < 0.5:
        m["active"] = rng.choice([True, False])
    if rng.random() < 0.25:
        m["extra_m"] = rng.choice(BAD_VALUES)
    return m


def rand_item(rng):
    it = {"sku": rand_str(rng), "qty": rand_int(rng), "price": rand_num(rng)}
    if rng.random() < 0.45:
        it["note"] = rand_str(rng)
    if rng.random() < 0.2:
        it["unknown"] = [1, {"z": True}]
    return it


def rand_valid_payload(rng):
    p = {
        "id": rand_str(rng),
        "title": rand_str(rng),
        "count": rand_int(rng),
        "amount": rand_num(rng),
        "flag": rng.choice([True, False]),
        "items": [rand_item(rng) for _ in range(rng.randint(0, 4))],
    }
    if rng.random() < 0.5:
        p["created-at"] = rand_str(rng)
    if rng.random() < 0.4:
        p["due.date"] = rand_str(rng)
    if rng.random() < 0.4:
        p["cost"] = rand_str(rng)
    if rng.random() < 0.4:
        p["raw_obj"] = {"a": 1, "b": [True, None, "x"]} if rng.random() < 0.5 else {}
    if rng.random() < 0.5:
        p["meta"] = rand_meta(rng)
    if rng.random() < 0.4:
        p["tags"] = [rand_str(rng) for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.4:
        p["nums"] = [rand_int(rng) for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.4:
        p["flags"] = [rng.choice([True, False]) for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.4:
        p["floats"] = [rand_num(rng) for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.4:
        p["objs"] = [{} if rng.random() < 0.5 else {"k": rng.randint(0, 9)} for _ in range(rng.randint(0, 3))]
    if rng.random() < 0.4:
        p["extra_top"] = rng.choice(BAD_VALUES)
    return p


def encode_json(obj, rng):
    ensure_ascii = rng.choice([True, False])
    sep = rng.choice([(",", ":"), (", ", ": "), (" , ", " : ")])
    s = json.dumps(obj, ensure_ascii=ensure_ascii, separators=sep)
    if rng.random() < 0.15:
        s = " \t\n " + s + " \r\n"
    return s.encode("utf-8")


def mutate_422(rng):
    p = rand_valid_payload(rng)
    kind = rng.choice([
        "drop_req", "bad_top", "bad_opt", "bad_meta", "bad_item",
        "bad_arr_elem", "overflow_int", "float_for_int", "lone_surrogate",
    ])
    if kind == "drop_req":
        del p[rng.choice(["id", "title", "count", "amount", "flag", "items"])]
    elif kind == "bad_top":
        field = rng.choice(["id", "title", "count", "amount", "flag", "items"])
        p[field] = rng.choice(BAD_VALUES)
    elif kind == "bad_opt":
        field = rng.choice([
            "created-at", "due.date", "cost", "raw_obj", "meta",
            "tags", "nums", "flags", "floats", "objs",
        ])
        p[field] = rng.choice(BAD_VALUES)
    elif kind == "bad_meta":
        m = rand_meta(rng)
        if rng.random() < 0.35:
            del m["tag"]
        else:
            m[rng.choice(["tag", "score", "active"])] = rng.choice(BAD_VALUES)
        p["meta"] = m
    elif kind == "bad_item":
        it = rand_item(rng)
        if rng.random() < 0.35:
            del it[rng.choice(["sku", "qty", "price"])]
        else:
            it[rng.choice(["sku", "qty", "price", "note"])] = rng.choice(BAD_VALUES)
        p["items"].insert(rng.randint(0, len(p["items"])), it)
    elif kind == "bad_arr_elem":
        field = rng.choice(["tags", "nums", "flags", "floats", "objs", "items"])
        arr = list(p.get(field, []))
        arr.append(rng.choice(BAD_VALUES))
        p[field] = arr
    elif kind == "overflow_int":
        val = rng.choice([I64_MAX + 1, I64_MIN - 1, 10**30, -10**30])
        if rng.random() < 0.5:
            p["count"] = val
        else:
            p["nums"] = [1, val]
    elif kind == "float_for_int":
        val = rng.choice([1.0, -0.0, 2.5, 1e5])
        if rng.random() < 0.5:
            p["count"] = val
        else:
            p["items"] = [{"sku": "A", "qty": val, "price": 1}]
    elif kind == "lone_surrogate":
        raw = json.dumps(p).encode("utf-8")
        return raw.replace(b'"title":', b'"title":"\\uD800","__old":', 1)
    return encode_json(p, rng)


def mutate_400(rng):
    valid = encode_json(rand_valid_payload(rng), rng)
    kind = rng.choice([
        "empty", "ws", "truncate", "trailing_comma", "trailing_junk",
        "bad_escape", "ctrl_char", "bad_utf8", "non_object",
        "nan_inf", "leading_zero", "unquoted_key", "deep_65",
    ])
    if kind == "empty":
        return b""
    if kind == "ws":
        return b"   \t\r\n  "
    if kind == "truncate":
        return valid[: rng.randint(1, max(1, len(valid) - 1))]
    if kind == "trailing_comma":
        return b'{"id":"a","title":"b","count":1,"amount":1,"flag":true,"items":[],}'
    if kind == "trailing_junk":
        return valid + rng.choice([b"{}", b" 0", b",", b"]"])
    if kind == "bad_escape":
        return b'{"id":"\\x41","title":"b","count":1,"amount":1,"flag":true,"items":[]}'
    if kind == "ctrl_char":
        return b'{"id":"a\x01b","title":"b","count":1,"amount":1,"flag":true,"items":[]}'
    if kind == "bad_utf8":
        return b'{"id":"\xff\xfe","title":"b","count":1,"amount":1,"flag":true,"items":[]}'
    if kind == "non_object":
        return rng.choice([b"[]", b"[1,2]", b'"hello"', b"123", b"-4.5", b"true", b"false", b"null"])
    if kind == "nan_inf":
        tok = rng.choice([b"NaN", b"Infinity", b"-Infinity"])
        return b'{"id":"a","title":"b","count":1,"amount":' + tok + b',"flag":true,"items":[]}'
    if kind == "leading_zero":
        return b'{"id":"a","title":"b","count":01,"amount":1,"flag":true,"items":[]}'
    if kind == "unquoted_key":
        return b'{id:"a","title":"b","count":1,"amount":1,"flag":true,"items":[]}'
    # Nesting depth 65 (json_tape MAX_DEPTH = 64)
    return (b'{"a":' * 65) + b"1" + (b"}" * 65)


def make_corpus(rng, count):
    cases = []
    ok_ct = [("Content-Type", "application/json")]

    # Deterministic edge cases first (escaped keys, duplicate keys, depth 64/65, -0, i64 bounds, CT variants)
    edge_valid = b'{"id":"u","title":"t","count":0,"amount":1,"flag":false,"items":[]}'
    cases += [
        ([("Content-Type", "APPLICATION/JSON")], edge_valid),
        ([("Content-Type", "Application/Json; charset=utf-8")], edge_valid),
        ([("Content-Type", "application/json ; charset=\"utf-8\"")], edge_valid),
        ([], edge_valid),
        ([("Content-Type", "text/plain")], edge_valid),
        ([("Content-Type", "application/json+ld")], edge_valid),
        ([("Content-Type", "application/json"), ("Content-Type", "application/json")], edge_valid),
        (ok_ct, b'{"\\u0069d":"u","title":"\\uD83D\\uDE80","\\u0063ount":-0,"amount":1e0,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"first","title":123,"count":5,"amount":1,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":123,"title":"second","count":5,"amount":1,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"deep64","count":1,"amount":1,"flag":true,"items":[],"raw_obj":'
                + (b'{"a":' * 63) + b'1' + (b'}' * 63) + b'}'),
        (ok_ct, b'{"id":"u","title":"deep65","count":1,"amount":1,"flag":true,"items":[],"raw_obj":'
                + (b'{"a":' * 64) + b'1' + (b'}' * 64) + b'}'),
        (ok_ct, b'{"id":"u","title":"\\uD800","count":1,"amount":1,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"ok","count":1,"amount":1,"flag":true,"items":[],"extra":"\\uD800"}'),
        (ok_ct, b'{"id":"u","title":"max","count":9223372036854775807,"amount":1,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"min","count":-9223372036854775808,"amount":1,"flag":false,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"ovf+","count":9223372036854775808,"amount":1,"flag":true,"items":[]}'),
        (ok_ct, b'{"id":"u","title":"ovf-","count":-9223372036854775809,"amount":1,"flag":true,"items":[]}'),
        # Large (> 8 KiB) valid payload to exercise RegionGrow on json.src and json.out
        (ok_ct, json.dumps({
            "id": "large",
            "title": "x" * 9000,
            "count": 77,
            "amount": 12.5,
            "flag": True,
            "items": [{"sku": f"S{i}", "qty": i, "price": 1.5} for i in range(40)],
        }).encode("utf-8")),
    ]

    ct_choices = [
        [("Content-Type", "application/json")],
        [("Content-Type", "APPLICATION/JSON; charset=utf-8")],
        [("Content-Type", "application/json ; charset=UTF-8")],
        [],
        [("Content-Type", "text/plain")],
        [("Content-Type", "application/xml")],
        [("Content-Type", "application/jsonx")],
    ]

    while len(cases) < count:
        r = rng.random()
        if r < 0.06:
            ct = rng.choice(ct_choices[3:])
            body = encode_json(rand_valid_payload(rng), rng)
        elif r < 0.44:
            ct = rng.choice(ct_choices[:3])
            body = encode_json(rand_valid_payload(rng), rng)
        elif r < 0.78:
            ct = rng.choice(ct_choices[:3])
            body = mutate_422(rng)
        else:
            ct = rng.choice(ct_choices[:3])
            body = mutate_400(rng)
        cases.append((ct, body))
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    parser.add_argument("--count", type=int, default=2500)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    check(args.count >= 2000, "count must be at least 2000")
    enzy = str(pathlib.Path(args.enzy).resolve())
    rng = random.Random(args.seed)
    cases = make_corpus(rng, args.count)
    expected = [reference(ct, body) for ct, body in cases]
    failed = 0

    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        app = work / "s.rul"
        app.write_text(APP_SOURCE)
        port = free_port()
        out_a, out_b = work / "a", work / "b"
        out_a.mkdir()
        out_b.mkdir()
        run(enzy, "gen", "--listen", f"127.0.0.1:{port}", "--out", str(out_a), str(app))
        run(enzy, "gen", "--listen", f"127.0.0.1:{port}", "--out", str(out_b), str(app))
        check((out_a / "enzy_schema.gen.rul").read_bytes() == (out_b / "enzy_schema.gen.rul").read_bytes(),
              "enzy_schema.gen.rul is not deterministic")
        check((out_a / "enzy_entry.gen.rul").read_bytes() == (out_b / "enzy_entry.gen.rul").read_bytes(),
              "enzy_entry.gen.rul is not deterministic")
        run("rul", "check", "--module", str(out_a / "enzy_schema.gen.rul"))
        run("rul", "check", "--module", str(out_a / "enzy_entry.gen.rul"))
        run("rul", "check", "--module", str(app))

        for mode, flags in (("plain", []), ("optimize", ["--optimize"])):
            rl = str(work / f"s_{mode}.rl")
            exe = str(work / f"s_{mode}")
            run("rul", "link", *flags, *RUNTIME, JSON_TAPE,
                str(out_a / "enzy_schema.gen.rul"), str(app), str(out_a / "enzy_entry.gen.rul"),
                "-o", rl, "--entry", "app::main")
            run("rul", "build", rl, "-o", exe)
            server = Server(exe, port)
            wrong, counts = [], {}
            try:
                client = Client(port)
                for idx, ((ct, body), (want_st, want_obj)) in enumerate(zip(cases, expected)):
                    client.send(message("POST", "/validate", ct, body))
                    reply = client.read()
                    counts[want_st] = counts.get(want_st, 0) + 1
                    if reply.status != want_st:
                        wrong.append((idx, "status", want_st, reply.status, ct, body[:120]))
                    elif want_st == 200:
                        got_obj = json.loads(reply.body)
                        if got_obj != want_obj:
                            wrong.append((idx, "fields", want_obj, got_obj, ct, body[:120]))
                check(server.proc.poll() is None, "server exited during differential test")
                client.sock.close()
            finally:
                server.stop()
            failed += bool(wrong)
            print(f"{'FAIL' if wrong else 'PASS'} schema {mode}: {len(cases)} JSON cases, "
                  f"{len(wrong)} differ, {dict(sorted(counts.items()))}")
            for row in wrong[:10]:
                print("    ", row)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
