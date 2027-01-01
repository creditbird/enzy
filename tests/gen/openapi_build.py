#!/usr/bin/env python3
"""Tests of OpenAPI 3.1.0 generation, Scalar docs page, and `enzy build`.

Usage: openapi_build.py --enzy build/enzy

Verifies:
  1. `openapi.json` passes strict OpenAPI 3.1.0 structural and semantic checks
     (JSON Schema 2020-12 types, $ref resolution, path template hierarchy,
     securitySchemes, unique operationIds, parameters, requestBody, responses).
  2. `docs.html` is a valid HTML5 Scalar page with SRI and safe spec URL.
  3. Byte-for-byte determinism and zero absolute paths across all generated
     files (`enzy_entry.gen.rul`, `enzy_schema.gen.rul`, `openapi.json`,
     `docs.html`, `build.sh`).
  4. `enzy build` produces an executable `build.sh` that builds real plain and
     `--optimize` binaries for `examples/orders/` (including unsorted/glob
     module order via topological sort) and serves live TCP socket traffic.
  5. `enzy build` and CLI error handling (usage exit 2, build errors exit 1,
     no partial output files written).

Run from the repository root (standard library only).
"""

import argparse
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import time
import traceback

from run import APP, READER, ROOT, WRITER, Client, Server, check, expect, free_port, key, message, run

ROOT_KEYS = {
    "openapi", "info", "jsonSchemaDialect", "servers", "paths",
    "webhooks", "components", "security", "tags", "externalDocs",
}
PATH_ITEM_KEYS = {
    "$ref", "summary", "description", "get", "put", "post", "delete",
    "options", "head", "patch", "trace", "servers", "parameters",
}
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
OP_KEYS = {
    "tags", "summary", "description", "externalDocs", "operationId",
    "parameters", "requestBody", "responses", "callbacks", "deprecated",
    "security", "servers",
}
STATUS_RE = re.compile(r"^(?:default|[1-5](?:[0-9]{2}|XX))$")
OAS31_RE = re.compile(r"^3\.1\.\d+$")
PARAM_TMPL_RE = re.compile(r"\{([^{}]+)\}")


def validate_json_schema(schema, doc, where):
    check(isinstance(schema, dict), f"{where}: schema must be an object")
    if "$ref" in schema:
        ref = schema["$ref"]
        check(isinstance(ref, str) and ref.startswith("#/components/schemas/"),
              f"{where}: unsupported $ref {ref!r}")
        target = ref[len("#/components/schemas/"):]
        schemas = doc.get("components", {}).get("schemas", {})
        check(target in schemas, f"{where}: dangling $ref {ref!r}")
        return
    if "type" in schema:
        t = schema["type"]
        allowed = {"string", "integer", "number", "boolean", "object", "array", "null"}
        if isinstance(t, list):
            check(t and all(x in allowed for x in t), f"{where}: bad type list {t!r}")
        else:
            check(t in allowed, f"{where}: bad type {t!r}")
    if schema.get("type") == "array":
        check("items" in schema, f"{where}: array schema missing items")
        validate_json_schema(schema["items"], doc, f"{where}.items")
    if "properties" in schema:
        props = schema["properties"]
        check(isinstance(props, dict), f"{where}: properties must be an object")
        for pname, pschema in props.items():
            check(isinstance(pname, str) and pname, f"{where}: empty property name")
            validate_json_schema(pschema, doc, f"{where}.properties.{pname}")
        if "required" in schema:
            req = schema["required"]
            check(isinstance(req, list) and len(req) == len(set(req)), f"{where}: invalid required")
            for r in req:
                check(r in props, f"{where}: required field {r!r} not in properties")
    if "description" in schema:
        check(isinstance(schema["description"], str), f"{where}: description must be string")
    if "format" in schema:
        check(isinstance(schema["format"], str) and schema["format"], f"{where}: format must be non-empty string")


def validate_openapi_31(doc):
    """Strict OpenAPI 3.1.0 specification validator (RFC 8259 + OAS 3.1.0)."""
    check(isinstance(doc, dict), "root must be a JSON object")
    for k in doc:
        check(k in ROOT_KEYS or k.startswith("x-"), f"unknown root key {k!r}")
    check(isinstance(doc.get("openapi"), str) and OAS31_RE.match(doc["openapi"]),
          f"invalid openapi version: {doc.get('openapi')!r}")
    info = doc.get("info")
    check(isinstance(info, dict), "missing info object")
    check(isinstance(info.get("title"), str) and info["title"], "info.title must be non-empty string")
    check(isinstance(info.get("version"), str) and info["version"], "info.version must be non-empty string")
    check(any(k in doc for k in ("paths", "components", "webhooks")),
          "OpenAPI 3.1 document must contain paths, components, or webhooks")

    sec_schemes = {}
    if "components" in doc:
        comp = doc["components"]
        check(isinstance(comp, dict), "components must be an object")
        for sname, sobj in comp.get("schemas", {}).items():
            check(re.match(r"^[A-Za-z0-9._-]+$", sname), f"bad schema component key {sname!r}")
            validate_json_schema(sobj, doc, f"components.schemas.{sname}")
        for ssname, ssobj in comp.get("securitySchemes", {}).items():
            check(re.match(r"^[A-Za-z0-9._-]+$", ssname), f"bad securityScheme key {ssname!r}")
            check(isinstance(ssobj, dict), f"securityScheme {ssname} must be object")
            st = ssobj.get("type")
            check(st in ("apiKey", "http", "mutualTLS", "oauth2", "openIdConnect"),
                  f"securityScheme {ssname}: bad type {st!r}")
            if st == "apiKey":
                check(isinstance(ssobj.get("name"), str) and ssobj["name"], f"{ssname}: missing name")
                check(ssobj.get("in") in ("query", "header", "cookie"), f"{ssname}: bad in")
            elif st == "http":
                check(isinstance(ssobj.get("scheme"), str) and ssobj["scheme"], f"{ssname}: missing scheme")
            sec_schemes[ssname] = ssobj

    paths = doc.get("paths", {})
    check(isinstance(paths, dict), "paths must be an object")
    seen_hierarchies = {}
    seen_opids = set()
    for pkey, pitem in paths.items():
        check(isinstance(pkey, str) and pkey.startswith("/"), f"path must start with '/': {pkey!r}")
        # OpenAPI 3.1 §4.7.9: templated paths with identical hierarchy must not coexist
        norm = PARAM_TMPL_RE.sub("{}", pkey)
        check(norm not in seen_hierarchies,
              f"duplicate path template hierarchy: {pkey!r} vs {seen_hierarchies.get(norm)!r}")
        seen_hierarchies[norm] = pkey
        path_params = PARAM_TMPL_RE.findall(pkey)
        check(len(path_params) == len(set(path_params)), f"duplicate template param in {pkey!r}")
        # Verify no stray braces
        stripped = PARAM_TMPL_RE.sub("", pkey)
        check("{" not in stripped and "}" not in stripped, f"unbalanced braces in {pkey!r}")
        check(isinstance(pitem, dict), f"path item {pkey!r} must be an object")
        for k in pitem:
            check(k in PATH_ITEM_KEYS or k.startswith("x-"), f"unknown PathItem key {k!r} in {pkey!r}")
        for method in HTTP_METHODS:
            if method not in pitem:
                continue
            op = pitem[method]
            where = f"{method.upper()} {pkey}"
            check(isinstance(op, dict), f"{where}: operation must be object")
            for k in op:
                check(k in OP_KEYS or k.startswith("x-"), f"{where}: unknown Operation key {k!r}")
            if "operationId" in op:
                opid = op["operationId"]
                check(isinstance(opid, str) and opid, f"{where}: empty operationId")
                check(opid not in seen_opids, f"{where}: duplicate operationId {opid!r}")
                seen_opids.add(opid)
            # Parameters
            declared_path_params = set()
            seen_params = set()
            for param in op.get("parameters", []):
                check(isinstance(param, dict), f"{where}: parameter must be object")
                pname, pin = param.get("name"), param.get("in")
                check(isinstance(pname, str) and pname, f"{where}: parameter missing name")
                check(pin in ("query", "header", "path", "cookie"), f"{where}: bad parameter.in {pin!r}")
                check((pname, pin) not in seen_params, f"{where}: duplicate parameter {(pname, pin)}")
                seen_params.add((pname, pin))
                if pin == "path":
                    check(param.get("required") is True, f"{where}: path param {pname!r} must be required=true")
                    declared_path_params.add(pname)
                check("schema" in param, f"{where}: param {pname!r} missing schema")
                validate_json_schema(param["schema"], doc, f"{where}.param.{pname}")
            for tp in path_params:
                check(tp in declared_path_params, f"{where}: template param {{{tp}}} missing from parameters")
            # RequestBody
            if "requestBody" in op:
                rb = op["requestBody"]
                check(isinstance(rb, dict), f"{where}: requestBody must be object")
                content = rb.get("content")
                check(isinstance(content, dict) and content, f"{where}: requestBody.content required")
                for mtype, mobj in content.items():
                    check(isinstance(mobj, dict), f"{where}: media type {mtype!r} must be object")
                    if "schema" in mobj:
                        validate_json_schema(mobj["schema"], doc, f"{where}.requestBody.{mtype}")
            # Responses (required in OpenAPI 3.1)
            resps = op.get("responses")
            check(isinstance(resps, dict) and resps, f"{where}: responses must be a non-empty object")
            for st, robj in resps.items():
                check(STATUS_RE.match(st), f"{where}: invalid response status {st!r}")
                check(isinstance(robj, dict), f"{where}: response {st} must be object")
                check(isinstance(robj.get("description"), str), f"{where}: response {st} missing description")
                if "content" in robj:
                    for mtype, mobj in robj["content"].items():
                        if "schema" in mobj:
                            validate_json_schema(mobj["schema"], doc, f"{where}.responses.{st}.{mtype}")
            # Security
            if "security" in op:
                check(isinstance(op["security"], list), f"{where}: security must be list")
                for req in op["security"]:
                    check(isinstance(req, dict), f"{where}: security item must be object")
                    for sname, scopes in req.items():
                        check(sname in sec_schemes, f"{where}: unknown securityScheme {sname!r}")
                        check(isinstance(scopes, list), f"{where}: security scopes must be list")


def test_openapi_and_scalar(enzy, work):
    out = work / "oa_orders"
    out.mkdir()
    run(enzy, "gen", "--out", str(out), *APP)
    oa_bytes = (out / "openapi.json").read_bytes()
    html_bytes = (out / "docs.html").read_bytes()
    home = str(pathlib.Path.home()).encode()
    check(str(ROOT).encode() not in oa_bytes and home not in oa_bytes,
          "openapi.json leaks an absolute path")
    check(str(ROOT).encode() not in html_bytes and home not in html_bytes,
          "docs.html leaks an absolute path")

    doc = json.loads(oa_bytes.decode("utf-8"))
    validate_openapi_31(doc)
    check(doc["openapi"] == "3.1.0", f"unexpected version {doc['openapi']}")
    check(doc["info"] == {"title": "Enzy API", "version": "0.1.0"}, f"unexpected info {doc['info']}")

    # All 9 paths and 10 operations of examples/orders/
    expected_ops = {
        ("/hooks", "get"): ("hooks.report", []),
        ("/jobs", "post"): ("jobs.start", [{"ApiKeyAuth": []}]),
        ("/me", "get"): ("account.me", [{"HmacAuth": []}]),
        ("/orders", "post"): ("orders.create", [{"ApiKeyAuth": []}]),
        ("/plain", "get"): ("health.ping", []),
        ("/whoami", "get"): ("account.whoami", [{"BearerAuth": []}]),
        ("/orders/stats", "get"): ("orders.stats", [{"ApiKeyAuth": []}]),
        ("/orders/{id}", "get"): ("orders.get", [{"ApiKeyAuth": []}]),
        ("/orders/{id}", "delete"): ("orders.remove", [{"ApiKeyAuth": []}]),
        ("/orders/{id}/items", "get"): ("orders.items", [{"ApiKeyAuth": []}]),
    }
    actual_ops = {}
    for p, item in doc["paths"].items():
        for m in HTTP_METHODS:
            if m in item:
                actual_ops[(p, m)] = (item[m]["operationId"], item[m]["security"])
    check(actual_ops == expected_ops, f"operations mismatch:\n{actual_ops}\nvs\n{expected_ops}")

    # Check POST /orders requestBody, Idempotency-Key param, responses
    post_orders = doc["paths"]["/orders"]["post"]
    check(post_orders["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/CreateOrder"},
          f"bad POST /orders requestBody: {post_orders.get('requestBody')}")
    check(any(p["name"] == "Idempotency-Key" and p["in"] == "header" for p in post_orders["parameters"]),
          "POST /orders missing Idempotency-Key header parameter")
    for code in ("200", "400", "401", "403", "415", "422"):
        check(code in post_orders["responses"], f"POST /orders missing response {code}")

    # Check schemas + preserved field descriptions
    schemas = doc["components"]["schemas"]
    check(schemas["OrderItem"]["properties"]["sku"]["description"] == "Product SKU", "missing OrderItem.sku description")
    check(schemas["CreateOrder"]["properties"]["customer"]["description"] == "Customer display name", "missing CreateOrder.customer description")
    check(schemas["CreateOrder"]["required"] == ["customer", "quantity"], f"bad required {schemas['CreateOrder']}")
    check(schemas["CreateOrder"]["properties"]["items"] == {"type": "array", "items": {"$ref": "#/components/schemas/OrderItem"}},
          "bad items schema")
    check(set(doc["components"]["securitySchemes"]) == {"ApiKeyAuth", "BearerAuth", "HmacAuth"},
          f"unexpected securitySchemes {doc['components']['securitySchemes']}")

    # Scalar HTML checks
    html = html_bytes.decode("utf-8")
    check("<!doctype html>" in html.lower(), "docs.html missing doctype")
    check("<title>Enzy API</title>" in html, "docs.html missing default title")
    check('id="api-reference"' in html and 'data-url="/openapi.json"' in html, "docs.html missing Scalar mount")
    check("@scalar/api-reference@" in html and 'integrity="sha384-' in html, "docs.html missing pinned Scalar SRI")

    # Custom --title, --version, --spec-url with special chars (HTML + JSON escaping)
    out_custom = work / "oa_custom"
    out_custom.mkdir()
    run(enzy, "gen",
        "--title", 'Orders <API> "v2"',
        "--version", "2.1.0",
        "--spec-url", "./openapi.json",
        "--out", str(out_custom), *APP)
    doc2 = json.loads((out_custom / "openapi.json").read_text("utf-8"))
    validate_openapi_31(doc2)
    check(doc2["info"] == {"title": 'Orders <API> "v2"', "version": "2.1.0"}, f"bad custom info {doc2['info']}")
    html2 = (out_custom / "docs.html").read_text("utf-8")
    check("<title>Orders &lt;API&gt; &quot;v2&quot;</title>" in html2, f"title not HTML-escaped: {html2}")
    check('data-url="./openapi.json"' in html2, "custom --spec-url not emitted")


def verify_orders_live(exe, port):
    """Drives real HTTP requests over TCP against a binary produced by `build.sh`."""
    server = Server(exe, port)
    try:
        expect(server.ask("GET", "/plain"), 200, b'{"ok":true}')
        expect(server.ask("GET", "/orders/stats"), 401)
        expect(server.ask("GET", "/orders/stats", key(READER)), 200, b'{"created":0}')
        expect(server.ask("OPTIONS", "/orders/1"), 204, b"", allow="GET, HEAD, DELETE, OPTIONS")
        expect(server.ask("DELETE", "/orders/1", key(WRITER)), 409)
        ct = [("Content-Type", "application/json")]
        valid = b'{"customer":"Ada","quantity":4,"items":[{"sku":"X1","qty":2}]}'
        expect(server.ask("POST", "/orders", key(WRITER), valid), 415)
        expect(server.ask("POST", "/orders", key(WRITER) + ct, b"{"), 400)
        expect(server.ask("POST", "/orders", key(WRITER) + ct, b'{"customer":"Ada"}'), 422)
        expect(server.ask("POST", "/orders", key(WRITER) + ct + [("Idempotency-Key", "k1")], valid), 201,
               b'{"created":1,"customer":"Ada","quantity":4,"urgent":false,"items":1}')
        expect(server.ask("GET", "/orders/stats", key(READER)), 200, b'{"created":1}')
        expect(server.ask("POST", "/jobs", key(WRITER)), 200, b'{"done":true}')
        check(server.proc.poll() is None, "server exited unexpectedly")
    finally:
        server.stop()


def test_build_determinism_and_live_sockets(enzy, work):
    port = free_port()
    files = ("enzy_entry.gen.rul", "enzy_schema.gen.rul", "openapi.json", "docs.html", "build.sh")
    snaps = []
    for name in ("b1", "b2"):
        out = work / name
        out.mkdir()
        run(enzy, "build", "--listen", f"127.0.0.1:{port}", "--bin", "orders", "--out", str(out), *APP)
        snap = {}
        home = str(pathlib.Path.home()).encode()
        for fn in files:
            data = (out / fn).read_bytes()
            check(str(ROOT).encode() not in data and home not in data,
                  f"{fn} contains an absolute or host path")
            snap[fn] = data
        snaps.append(snap)
    for fn in files:
        check(snaps[0][fn] == snaps[1][fn], f"two runs of `enzy build` differ in {fn}")

    bdir = work / "b1"
    bsh = bdir / "build.sh"
    check(os.access(bsh, os.X_OK), "build.sh is not executable")

    # 1) Plain build via generated build.sh (default --bin orders -> bdir/orders)
    run(str(bsh))
    plain_bin = bdir / "orders"
    check(plain_bin.is_file() and os.access(plain_bin, os.X_OK), "plain binary missing")
    verify_orders_live(str(plain_bin), port)

    # 2) --optimize build via generated build.sh -o
    opt_bin = bdir / "orders-opt"
    run(str(bsh), "--optimize", "-o", str(opt_bin))
    check(opt_bin.is_file() and os.access(opt_bin, os.X_OK), "optimized binary missing")
    verify_orders_live(str(opt_bin), port)

    # 3) Unsorted / alphabetical glob order (hooks.rul BEFORE jobs.rul and orders.rul)
    glob_app = sorted(APP)
    check(glob_app.index("examples/orders/hooks.rul") < glob_app.index("examples/orders/orders.rul"),
          "expected hooks.rul before orders.rul alphabetically")
    port2 = free_port()
    gdir = work / "b_glob"
    gdir.mkdir()
    run(enzy, "build", "--listen", f"127.0.0.1:{port2}", "--optimize", "--out", str(gdir), *glob_app)
    gsh = (gdir / "build.sh").read_text("utf-8")
    check('OPT="--optimize"' in gsh, "--optimize default not recorded in build.sh")
    check(gsh.index("orders.rul") < gsh.index("hooks.rul") and gsh.index("jobs.rul") < gsh.index("hooks.rul"),
          f"topological sort failed in build.sh:\n{gsh}")
    run(str(gdir / "build.sh"))
    verify_orders_live(str(gdir / "app"), port2)
    # Also verify --plain override works when build.sh defaults to --optimize
    run(str(gdir / "build.sh"), "--plain", "-o", str(gdir / "app-plain"))
    verify_orders_live(str(gdir / "app-plain"), port2)


def test_build_manual_schema_without_body(enzy, work):
    """App with @schema + import func enzy_schema::validate_* (no @body) initializes json.* and works live."""
    rel = pathlib.Path("build") / work.name / "manual_schema.rul"
    (ROOT / rel).write_text('''cap 0x0
default fg=1 pol=simd
import region enzy.buf 0
import region enzy.meta 1
import region json.src 2
import region json.tape 3
import region json.stack 4
import region json.out 5
import func enzy_wire::begin 0
import func enzy_wire::w_i64 1
import func json::parse 2
import func enzy_schema::validate_ManualItem 3
import func enzy_schema::get_ManualItem_qty 4
export func man::post 5
proof 1 rule=loop_bound target=0 lo=0 hi=1000000 witness=0
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain
proof auto rule=region_decl target=2 lo=0 hi=4194304 witness=u8:plain
proof auto rule=region_decl target=3 lo=0 hi=4194304 witness=i64:plain
proof auto rule=region_decl target=4 lo=0 hi=256 witness=i64:plain
proof auto rule=region_decl target=5 lo=0 hi=4194304 witness=u8:plain
proof auto rule=func_sig target=0 lo=3 hi=i64,i64,i64 witness=i64
proof auto rule=func_sig target=1 lo=2 hi=i64,i64 witness=i64
proof auto rule=func_sig target=2 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=3 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=4 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=5 lo=1 hi=i64 witness=i64
func_region_effect func=0 slots=0,1 pre=owned post=owned
func_region_effect func=1 slots=0,1 pre=owned post=owned
func_region_effect func=2 slots=2,3,4 pre=owned post=owned
func_region_effect func=3 slots=2,3,5 pre=owned post=owned
func_region_effect func=4 slots=2,3,5 pre=owned post=owned
func_region_effect func=5 slots=0,1,2,3,4,5 pre=owned post=owned
# @schema ManualItem { code: string, qty: integer }
# @route POST /manual
# @auth scheme="none"
Func man::post
local %ctx = 0
local %boff = 1
local %blen = 2
local %i = 3
$m = Add %ctx 3
$sp = RegionLoad i64x1 1 $m
%boff = ShrU $sp 32
%blen = BitAnd $sp 4294967295
$n = RegionLen 2
$need = CmpLt $n %blen
If $need
  $d = Sub %blen $n
  RegionGrow 2 $d
End
%i = 0
Block
  Loop proof=1
    $ok = CmpLt %i %blen
    $done = MaskNot $ok
    BrIf $done 1
    $p = Add %boff %i
    $b = RegionLoad u8x1 0 $p
    RegionStore u8x1 2 %i $b
    %i = Add %i 1
    Br 0
  End
End
$cnt = Call json::parse(%blen)
$bad = CmpLt $cnt 1
If $bad
  Return 400
End
$v = Call enzy_schema::validate_ManualItem(0)
$inv = CmpEq $v 0
If $inv
  Return 422
End
$q = Call enzy_schema::get_ManualItem_qty(0)
$b0 = Call enzy_wire::begin(%ctx, 200, 0)
$b1 = Call enzy_wire::w_i64(%ctx, $q)
Return 0
End 0
''')
    port = free_port()
    out = work / "manual_out"
    out.mkdir()
    run(enzy, "build", "--listen", f"127.0.0.1:{port}", "--out", str(out), str(rel))
    entry_text = (out / "enzy_entry.gen.rul").read_text("utf-8")
    check("import func enzy_schema::init " in entry_text and "Call enzy_schema::init()" in entry_text,
          "enzy_entry.gen.rul must import and call enzy_schema::init() when enzy_schema::* is used without @body")
    check("enzy_schema::check_ManualItem" not in entry_text,
          "enzy_entry.gen.rul must not import check_ManualItem when @body is unused")
    bsh_text = (out / "build.sh").read_text("utf-8")
    check("json_tape.rul" in bsh_text and "enzy_schema.gen.rul" in bsh_text,
          f"build.sh must link json_tape and enzy_schema:\n{bsh_text}")
    for mode, extra in (("plain", []), ("opt", ["--optimize"])):
        exe = out / f"manual-{mode}"
        run(str(out / "build.sh"), *extra, "-o", str(exe))
        server = Server(str(exe), port)
        try:
            expect(server.ask("POST", "/manual", [], b'{"code":"X1","qty":42}'), 200, b"42")
            expect(server.ask("POST", "/manual", [], b'{"code":"X1"}'), 422)
            expect(server.ask("POST", "/manual", [], b'{"code":123,"qty":42}'), 422)
            expect(server.ask("POST", "/manual", [], b'{bad'), 400)
        finally:
            server.stop()

    # App with @schema ONLY (no @body, no import enzy_schema::*) still keeps 5 runtime regions and no json_tape
    rel_unused = pathlib.Path("build") / work.name / "unused_schema.rul"
    (ROOT / rel_unused).write_text('''cap 0x0
default fg=1 pol=simd
import region enzy.buf 0
import region enzy.meta 1
import func enzy_wire::begin 0
export func un::ping 1
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain
proof auto rule=func_sig target=0 lo=3 hi=i64,i64,i64 witness=i64
proof auto rule=func_sig target=1 lo=1 hi=i64 witness=i64
func_region_effect func=0 slots=0,1 pre=owned post=owned
func_region_effect func=1 slots=0,1 pre=owned post=owned
# @schema Unused { x: string }
# @route GET /ping
# @auth scheme="none"
Func un::ping
local %ctx = 0
$b = Call enzy_wire::begin(%ctx, 204, 0)
Return 0
End 0
''')
    out_u = work / "unused_out"
    out_u.mkdir()
    run(enzy, "build", "--out", str(out_u), str(rel_unused))
    u_entry = (out_u / "enzy_entry.gen.rul").read_text("utf-8")
    u_bsh = (out_u / "build.sh").read_text("utf-8")
    check("json.src" not in u_entry and "enzy_schema::" not in u_entry,
          "unused @schema without @body or enzy_schema import must keep 5 regions")
    check("json_tape.rul" not in u_bsh and "enzy_schema.gen.rul" not in u_bsh,
          "unused @schema without @body or enzy_schema import must not link json_tape")


def test_array_prefix_schema_name(enzy, work):
    """Schema names starting with 'array' (e.g. array<arrayItem>) work in both gen and OpenAPI."""
    rel = pathlib.Path("build") / work.name / "array_item.rul"
    (ROOT / rel).write_text('''cap 0x0
export func ai::post 0
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
# @schema arrayItem { sku: string }
# @schema Batch { items: array<arrayItem> }
# @route POST /batch
# @auth scheme="none"
# @body Batch
Func ai::post
local %ctx = 0
Return 0
End 0
''')
    out = work / "array_item_out"
    out.mkdir()
    run(enzy, "build", "--out", str(out), str(rel))
    doc = json.loads((out / "openapi.json").read_text("utf-8"))
    validate_openapi_31(doc)
    schemas = doc["components"]["schemas"]
    check("arrayItem" in schemas, f"missing arrayItem in openapi.json: {schemas}")
    check(schemas["Batch"]["properties"]["items"] == {"type": "array", "items": {"$ref": "#/components/schemas/arrayItem"}},
          f"bad Batch.items schema: {schemas['Batch']}")
    run(str(out / "build.sh"))


def test_build_no_schema_app(enzy, work):
    """App without @schema/@body omits json_tape.rul and enzy_schema.gen.rul in build.sh."""
    rel = pathlib.Path("build") / work.name / "minimal.rul"
    (ROOT / rel).write_text('''cap 0x0
default fg=1 pol=simd
import region enzy.buf 0
import region enzy.meta 1
import func enzy_wire::begin 0
export func mini::ping 1
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=region_decl target=1 lo=65536 hi=65536 witness=i64:plain
proof auto rule=func_sig target=0 lo=3 hi=i64,i64,i64 witness=i64
proof auto rule=func_sig target=1 lo=1 hi=i64 witness=i64
func_region_effect func=0 slots=0,1 pre=owned post=owned
func_region_effect func=1 slots=0,1 pre=owned post=owned
# @route GET /ping
# @auth scheme="none"
Func mini::ping
local %ctx = 0
$b = Call enzy_wire::begin(%ctx, 204, 0)
Return 0
End 0
''')
    port = free_port()
    out = work / "mini_out"
    out.mkdir()
    run(enzy, "build", "--listen", f"127.0.0.1:{port}", "--out", str(out), str(rel))
    check(not (out / "enzy_schema.gen.rul").exists(), "unexpected enzy_schema.gen.rul")
    bsh_text = (out / "build.sh").read_text("utf-8")
    check("json_tape.rul" not in bsh_text and "enzy_schema.gen.rul" not in bsh_text,
          f"build.sh should not link json_tape/schema for minimal app:\n{bsh_text}")
    doc = json.loads((out / "openapi.json").read_text("utf-8"))
    validate_openapi_31(doc)
    run(str(out / "build.sh"), "--optimize")
    server = Server(str(out / "app"), port)
    try:
        expect(server.ask("GET", "/ping"), 204, b"")
    finally:
        server.stop()


def test_build_and_cli_errors(enzy, work):
    base = '''cap 0x0
import region enzy.buf 0
export func m::h 0
proof auto rule=region_decl target=0 lo=204472320 hi=204472320 witness=u8:plain
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
func_region_effect func=0 slot=0 pre=owned post=owned
# @route GET /a
# @auth scheme="none"
Func m::h
local %ctx = 0
Return 0
End 0
'''
    p_ok = work / "ok.rul"
    p_ok.write_text(base)

    # Help flags (exit 0 on stdout)
    for argv in (["-h"], ["--help"], ["gen", "--help"], ["build", "--help"]):
        done = subprocess.run([enzy, *argv], cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 0 and "usage:" in done.stdout, f"{argv}: got {done.returncode} {done.stdout!r}")
        if argv[0] in ("gen", "build"):
            check("[--reuseport]" in done.stdout, f"{argv}: missing [--reuseport] in {done.stdout!r}")

    # Usage errors (exit 2)
    usage_cases = [
        [],
        ["bogus"],
        ["build"],
        ["build", "--nope", str(p_ok)],
        ["gen", "--bin", "x", str(p_ok)],
        ["gen", "--optimize", str(p_ok)],
        ["gen", "--reuseport", "--reuseport", str(p_ok)],
        ["build", "--reuseport", "--reuseport", str(p_ok)],
        ["build", "--bin", "", str(p_ok)],
        ["build", "--bin", "..", str(p_ok)],
        ["build", "--bin", "-bad", str(p_ok)],
        ["build", "--bin", "a/b", str(p_ok)],
        ["build", "--bin", "a b", str(p_ok)],
        ["build", "--bin", "a", "--bin", "b", str(p_ok)],
        ["build", "--optimize", "--optimize", str(p_ok)],
        ["gen", "--title", "", str(p_ok)],
        ["gen", "--title", "a\nb", str(p_ok)],
        ["gen", "--version", "1\r0", str(p_ok)],
        ["gen", "--spec-url", "javascript:alert(1)", str(p_ok)],
        ["gen", "--spec-url", "//evil.example/a.json", str(p_ok)],
        ["gen", "--spec-url", "data:text/plain,x", str(p_ok)],
        ["gen", "--title", "A", "--title", "B", str(p_ok)],
        ["gen", "--version", "1", "--version", "2", str(p_ok)],
        ["gen", "--spec-url", "/a", "--spec-url", "/b", str(p_ok)],
    ]
    for argv in usage_cases:
        out = work / "uerr"
        out.mkdir(exist_ok=True)
        # Ensure unsafe --spec-url also writes nothing when --out is given
        extra = ["--out", str(out)] if "--spec-url" in argv and argv.count("--spec-url") == 1 else []
        done = subprocess.run([enzy, *argv[:1], *extra, *argv[1:]] if extra else [enzy, *argv],
                              cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 2, f"usage {argv}: want exit 2, got {done.returncode} {done.stderr!r}")
        check(not list(out.iterdir()), f"usage {argv}: unexpected file written")

    # Build errors (exit 1, zero files written)
    err_cases = []

    # 1) Duplicate helper input file (including repeated leading ./ normalization)
    p_hlp = work / "hlp.rul"
    p_hlp.write_text("cap 0x0\n")
    rel_hlp = str(p_hlp.relative_to(ROOT))
    err_cases.append(("dup input file", [str(p_ok), rel_hlp, "./" + rel_hlp], "duplicate input file"))
    err_cases.append(("dup input file nested dotslash", [str(p_ok), rel_hlp, "././" + rel_hlp], "duplicate input file"))
    err_cases.append(("dup input file both dotslash", [str(p_ok), "./" + rel_hlp, "./././" + rel_hlp], "duplicate input file"))

    # 2) App exporting runtime region enzy.buf
    p_rt = work / "rt_exp.rul"
    p_rt.write_text(base.replace("import region enzy.buf 0", "export region enzy.buf 0"))
    err_cases.append(("export runtime region", [str(p_rt)], "runtime region cannot be exported"))

    # 3) Two modules exporting the same custom region
    p_r1 = work / "r1.rul"
    p_r2 = work / "r2.rul"
    p_r1.write_text(base.replace("import region enzy.buf 0", "import region enzy.buf 0\nexport region app.shared 1")
                        .replace("witness=u8:plain", "witness=u8:plain\nproof auto rule=region_decl target=1 lo=0 hi=64 witness=i64:plain"))
    p_r2.write_text('''cap 0x0
export region app.shared 0
export func m2::noop 0
proof auto rule=region_decl target=0 lo=0 hi=64 witness=i64:plain
proof auto rule=func_sig target=0 lo=0 hi=0 witness=i64
func_region_effect func=0 slot=0 pre=owned post=owned
Func m2::noop
Return 0
End 0
''')
    err_cases.append(("dup export region", [str(p_r1), str(p_r2)], "region exported by more than one module"))

    # 4) Imported custom region not exported by any input module
    p_miss = work / "miss_rgn.rul"
    p_miss.write_text(base.replace("import region enzy.buf 0", "import region enzy.buf 0\nimport region ghost.data 1")
                          .replace("witness=u8:plain", "witness=u8:plain\nproof auto rule=region_decl target=1 lo=0 hi=64 witness=i64:plain"))
    err_cases.append(("unexported region", [str(p_miss)], "not exported by any input module"))

    # 5) Importing enzy_schema::* with no @schema declared
    p_nosch = work / "nosch.rul"
    p_nosch.write_text(base.replace("export func m::h 0", "import func enzy_schema::arr_len 0\nexport func m::h 1")
                           .replace("target=0 lo=1", "target=0 lo=1 hi=i64 witness=i64\nproof auto rule=func_sig target=1 lo=1")
                           .replace("func=0 slot=0", "func=0 slot=0 pre=owned post=owned\nfunc_region_effect func=1 slot=0"))
    err_cases.append(("schema import without schema", [str(p_nosch)], "no '# @schema'"))

    # 6) Duplicate non-handler exported function across modules
    p_d1 = work / "d1.rul"
    p_d2 = work / "d2.rul"
    p_d1.write_text(base + "\nexport func util::dup 1\nproof auto rule=func_sig target=1 lo=0 hi=0 witness=i64\nproof auto rule=func_region_effect func=1 slot=none pre=owned post=owned\nFunc util::dup\nReturn 0\nEnd 0\n")
    p_d2.write_text("cap 0x0\nexport func util::dup 0\nproof auto rule=func_sig target=0 lo=0 hi=0 witness=i64\nproof auto rule=func_region_effect func=0 slot=none pre=owned post=owned\nFunc util::dup\nReturn 0\nEnd 0\n")
    err_cases.append(("dup exported func", [str(p_d1), str(p_d2)], "duplicate exported function"))

    # 7) Cyclic dependency between two modules
    p_c1 = work / "c1.rul"
    p_c2 = work / "c2.rul"
    p_c1.write_text('''cap 0x0
import func c2::f 0
export func c1::f 1
proof auto rule=func_sig target=0 lo=0 hi=0 witness=i64
proof auto rule=func_sig target=1 lo=1 hi=i64 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
proof auto rule=func_region_effect func=1 slot=none pre=owned post=owned
# @route GET /c
# @auth scheme="none"
Func c1::f
local %ctx = 0
Return 0
End 0
''')
    p_c2.write_text('''cap 0x0
import func c1::f 0
export func c2::f 1
proof auto rule=func_sig target=0 lo=1 hi=i64 witness=i64
proof auto rule=func_sig target=1 lo=0 hi=0 witness=i64
proof auto rule=func_region_effect func=0 slot=none pre=owned post=owned
proof auto rule=func_region_effect func=1 slot=none pre=owned post=owned
Func c2::f
Return 0
End 0
''')
    err_cases.append(("cyclic modules", [str(p_c1), str(p_c2)], "cyclic module dependency"))

    # 8) Colon inside static path segment
    p_col = work / "colon.rul"
    p_col.write_text(base.replace("/a", "/v1/foo:bar"))
    err_cases.append(("colon in static segment", [str(p_col)], "character not allowed"))

    for name, files, want in err_cases:
        out = work / "berr"
        out.mkdir(exist_ok=True)
        done = subprocess.run([enzy, "build", "--out", str(out), *files],
                              cwd=ROOT, capture_output=True, text=True)
        check(done.returncode == 1, f"{name}: want exit 1, got {done.returncode} {done.stderr!r}")
        check(want in done.stderr, f"{name}: want {want!r} in {done.stderr!r}")
        check(not list(out.iterdir()), f"{name}: partial file left in {out}")

    return len(usage_cases) + len(err_cases) + 4


def test_build_reuseport(enzy, work):
    """enzy build --reuseport generates config(7, 1) before listen and runs 2 workers on one port (plain + --optimize)."""
    port = free_port()
    out1, out2 = work / "rp_b1", work / "rp_b2"
    out1.mkdir()
    out2.mkdir()
    run(enzy, "build", "--listen", f"127.0.0.1:{port}", "--reuseport", "--bin", "orders-rp", "--out", str(out1), *APP)
    run(enzy, "build", "--listen", f"127.0.0.1:{port}", "--reuseport", "--bin", "orders-rp", "--out", str(out2), *APP)
    entry1 = (out1 / "enzy_entry.gen.rul").read_text("utf-8")
    check(entry1 == (out2 / "enzy_entry.gen.rul").read_text("utf-8"), "enzy build --reuseport not deterministic")
    check("import func enzy_reactor::config " in entry1, "missing import func enzy_reactor::config")
    cfg_pos = entry1.find("Call enzy_reactor::config(7, 1)")
    lst_pos = entry1.find(f"Call enzy_reactor::listen(2130706433, {port})")
    check(cfg_pos >= 0 and lst_pos > cfg_pos, "config(7, 1) not emitted before listen() in enzy build --reuseport")

    bsh = str(out1 / "build.sh")
    for mode, extra in (("plain", []), ("opt", ["--optimize"])):
        exe = str(out1 / f"orders-rp-{mode}")
        run(bsh, *extra, "-o", exe)
        p1 = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p2 = None
        try:
            deadline = time.time() + 5
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                except OSError:
                    check(p1.poll() is None, f"build --reuseport worker 1 ({mode}) exited at start")
                    check(time.time() < deadline, f"build --reuseport worker 1 ({mode}) did not listen")
                    time.sleep(0.02)
            p2 = subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.15)
            check(p1.poll() is None and p2.poll() is None, f"build --reuseport worker 2 ({mode}) failed to share port")
            for _ in range(32):
                c = Client(port)
                c.send(message("GET", "/plain"))
                expect(c.read(), 200, b'{"ok":true}')
                c.sock.close()
            check(p1.poll() is None and p2.poll() is None, f"build --reuseport workers ({mode}) exited during requests")
        finally:
            for p in (p1, p2):
                if p is not None:
                    p.kill()
                    p.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--enzy", default="build/enzy")
    args = parser.parse_args()
    enzy = str(pathlib.Path(args.enzy).resolve())
    failed = 0
    (ROOT / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
        work = pathlib.Path(tmp)
        for label, fn in (
            ("OpenAPI 3.1.0 + Scalar HTML", lambda: test_openapi_and_scalar(enzy, work)),
            ("enzy build determinism + real build.sh + live sockets (plain & --optimize & glob)",
             lambda: test_build_determinism_and_live_sockets(enzy, work)),
            ("enzy build minimal app without @schema/@body", lambda: test_build_no_schema_app(enzy, work)),
            ("enzy build manual @schema + enzy_schema::validate_* without @body",
             lambda: test_build_manual_schema_without_body(enzy, work)),
            ("array<arrayItem> schema prefix in gen + openapi.json",
             lambda: test_array_prefix_schema_name(enzy, work)),
            ("enzy build --reuseport 2 workers on one port (plain & --optimize)",
             lambda: test_build_reuseport(enzy, work)),
            ("enzy build & CLI errors", lambda: test_build_and_cli_errors(enzy, work)),
        ):
            try:
                res = fn()
                extra = f" ({res} cases)" if isinstance(res, int) else ""
                print(f"PASS {label}{extra}")
            except Exception:
                failed += 1
                print(f"FAIL {label}")
                traceback.print_exc()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
