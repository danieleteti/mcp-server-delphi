#!/usr/bin/env python3
"""Security and bridge-filter tests: each group starts the test server with its
own flags, so one executable covers every configuration."""
import argparse
import json
import os
import subprocess
import sys
import time
from typing import Optional

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_EXE = os.path.join(HERE, "testproject", "bin", "MCPServerUnitTest.exe")
PROTOCOL = "2025-03-26"
PORT = 8086
URL = f"http://localhost:{PORT}/mcp"
# The probe for "the endpoint served it": initialize needs no session (any
# other method without Mcp-Session-Id gets 400, with an unknown one 404).
INIT = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "sec", "version": "1"}}


# Numeric status of the last response received (requests or raw sockets); the
# HTTP.sys tolerance compares it, never a substring of the text.
LAST_STATUS = 0


def _record_status(code: int):
    global LAST_STATUS
    LAST_STATUS = code


_orig_send = requests.Session.send


def _send(self, request, **kwargs):
    resp = _orig_send(self, request, **kwargs)
    _record_status(resp.status_code)
    return resp


requests.Session.send = _send


class Result:
    def __init__(self):
        self.passed = 0
        self.failed = []

    def ok(self, name):
        self.passed += 1
        print(f"  [PASS] {name}")

    def fail(self, name, reason):
        self.failed.append(name)
        print(f"  [FAIL] {name}: {reason}")

    def check(self, name, condition, reason=""):
        if not condition and refused_by_httpsys(name, reason):
            self.passed += 1
            print(f"  [PASS*] {name} (HTTP.sys refuses it before the filters: {reason[:60]})")
            return
        self.ok(name) if condition else self.fail(name, reason)


# Flags added to every server start (--server-flag on the command line), for
# instance --httpsys to run the whole suite on the kernel-mode host.
EXTRA_FLAGS: list = []


class Server:
    """Context manager: the test server with the given flags, on PORT."""

    def __init__(self, exe: str, *flags: str, ready_headers: Optional[dict] = None):
        self.cmd = [exe, "--transport", "http", "--port", str(PORT), *EXTRA_FLAGS, *flags]
        self.ready_headers = ready_headers or {}
        self.proc = None

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, cwd=os.path.dirname(self.cmd[0]),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                requests.post(URL, json={"jsonrpc": "2.0", "method": "ping", "id": 0},
                              headers=self.ready_headers, timeout=1)
                if self.proc.poll() is not None:
                    exited = self.proc.poll()
                    self.__exit__(None, None, None)
                    raise RuntimeError(
                        f"port {PORT} is answered by another process, not by the server just started "
                        f"(it exited with code {exited}): a stale server is still running, "
                        "so the suite would test the wrong configuration: " + " ".join(self.cmd))
                return self
            except requests.exceptions.ConnectionError:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.3)
        exited = self.proc.poll()
        self.__exit__(None, None, None)
        raise RuntimeError(f"test server did not start (exit code {exited}): " + " ".join(self.cmd))

    def __exit__(self, *exc):
        if self.proc:
            self.proc.kill()
            self.proc.wait(timeout=10)


def rpc(method: str, params: dict = None, session: str = None, headers: dict = None,
        url: str = URL) -> requests.Response:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    hdrs = {"Content-Type": "application/json"}
    if session:
        hdrs["Mcp-Session-Id"] = session
    hdrs.update(headers or {})
    return requests.post(url, json=payload, headers=hdrs, timeout=10)


def open_session(headers: dict = None) -> str:
    resp = rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                              "clientInfo": {"name": "sec", "version": "1"}}, headers=headers)
    resp.raise_for_status()
    return resp.headers["Mcp-Session-Id"]


def tool_names(headers: dict = None) -> set:
    session = open_session(headers)
    body = rpc("tools/list", session=session, headers=headers).json()
    return {t["name"] for t in body["result"]["tools"]}


def test_bridge_never_exposes_internal_controllers(exe: str, r: Result):
    print("\n--- Bridge: controllers never exposed ---")
    with Server(exe, "--no-guard"):
        names = tool_names()
    r.check("bridged tools exist", any(n.startswith("get_bridge-test") for n in names), str(sorted(names))[:300])
    r.check("no system controller tool", not any("system" in n for n in names),
            str(sorted(n for n in names if "system" in n)))
    r.check("no session controller tool", "delete_mcp" not in names)
    r.check("no JSON-RPC publisher tool", not any(n.endswith("_mcp") or "_mcp_" in n for n in names),
            str(sorted(n for n in names if "mcp" in n)))


def test_bridge_filters(exe: str, r: Result):
    print("\n--- Bridge: filters ---")
    with Server(exe, "--no-guard"):
        everything = tool_names()
    r.check("unfiltered: DELETE action exposed", any(n.startswith("delete_bridge-test_item") for n in everything),
            str(sorted(everything))[:300])

    with Server(exe, "--no-guard", "--bridge-exclude-methods", "DELETE"):
        names = tool_names()
    r.check("ExcludeMethods drops the DELETE action", not any(n.startswith("delete_") for n in names), str(sorted(names))[:300])
    r.check("ExcludeMethods drops an action answering PUT and DELETE",
            not any("bridge-test_both" in n for n in names), str(sorted(names))[:300])
    r.check("ExcludeMethods keeps GET actions", any(n.startswith("get_bridge-test") for n in names))

    with Server(exe, "--no-guard", "--bridge-exclude-path", "^/BRIDGE-TEST/admin/"):
        names = tool_names()
    r.check("ExcludePath drops matching actions, case-insensitively",
            not any("admin" in n for n in names), str(sorted(names))[:300])
    r.check("ExcludePath keeps the others", any(n.startswith("get_bridge-test") for n in names))

    with Server(exe, "--no-guard", "--bridge-only", "TMCPBridgeOtherController"):
        names = tool_names()
    r.check("OnlyControllers keeps the listed controller", any("bridge-other" in n for n in names), str(sorted(names))[:300])
    r.check("OnlyControllers drops the others", not any("bridge-test" in n for n in names), str(sorted(names))[:300])

    with Server(exe, "--no-guard", "--bridge-only", "TMCPBridgeTestController",
                "--bridge-exclude-methods", "DELETE", "--bridge-exclude-path", "/admin/"):
        names = tool_names()
    bridged = {n for n in names if "bridge" in n}
    r.check("filters combine", bridged and not any(("admin" in n) or n.startswith("delete_") or ("both" in n) or ("other" in n)
                                                    for n in bridged), str(sorted(bridged)))


def test_bridge_registration_is_idempotent(exe: str, r: Result):
    print("\n--- Bridge: registered twice ---")
    try:
        with Server(exe, "--no-guard", "--bridge-twice"):
            names = tool_names()
            session = open_session()
            resp = rpc("tools/call", {"name": "get_bridge-test", "arguments": {}}, session=session)
        r.check("server starts and lists the bridged tools once",
                any(n.startswith("get_bridge-test") for n in names), str(sorted(names))[:200])
        r.check("a bridged tool still answers", resp.status_code == 200 and "result" in resp.json(), resp.text[:200])
    except RuntimeError as e:
        r.fail("server starts with the bridge registered twice", str(e))


def who_header(exe: str, *flags: str) -> str:
    with Server(exe, "--no-guard", *flags):
        session = open_session()
        resp = rpc("tools/call", {"name": "get_bridge-test_whoheader", "arguments": {}}, session=session)
    return resp.json()["result"]["content"][0]["text"]


def test_bridge_header_reaches_the_api(exe: str, r: Result):
    print("\n--- Bridge: Header(...) reaches the API ---")
    got = who_header(exe, "--bridge-header", "X-Bridge-Test=hello-bridge")
    r.check("configured header is sent to the API", got == "hello-bridge", repr(got))
    got = who_header(exe)
    r.check("without Header(...) the API sees no header", got == "", repr(got))


def test_bridge_calls_non_json_actions(exe: str, r: Result):
    print("\n--- Bridge: an action with MVCProduces other than JSON ---")
    with Server(exe, "--no-guard"):
        session = open_session()
        body = rpc("tools/call", {"name": "get_bridge-test_produces_plain", "arguments": {}}, session=session).json()
    result = body.get("result", {})
    r.check("a text/plain action is called, not answered 404",
            not result.get("isError") and result.get("content", [{}])[0].get("text") == "plain-ok", str(body)[:200])


# With --server-flag=--httpsys, HTTP.sys itself answers some requests before any
# filter sees them: it routes on the Host header against the registered prefix
# (localhost:port), and it refuses unknown verbs and malformed or dot-segment
# targets. These checks expect the filters' code (401/403/405/200); there, a 400
# (or the 403 of the dot-segment target) from HTTP.sys is accepted, and nothing
# else is: a 200 never is.
HTTPSYS_REFUSALS = {
    'no token and a foreign Host: 403',
    'no token and a loopback Host: served (200)',
    'GET /mcp ?payload  HTTP/1.1 without token: 401',
    'POST mcp (no leading slash) without token: 401',
    'POST /mcp/%2e%2e/%2e%2e/x without token: 401',
    'TRACE /mcp with token: 405 with Allow: POST, DELETE',
    'token configured, foreign Host, right token: served (200)',
    'no token, Host 127.0.0.1: 200',
    'no token, Host [::1] without port: 200',
    'no token, Host [::1] with port: 200',
    'no token, Host an external name: 403',
    'no token, Host an external name that starts with localhost: 403',
    'no token, Host an external name that ends with localhost: 403',
    'no token, HTTP/1.0 with no Host header: 403',
    'order: foreign Host, GET: 403 (Host before verb)',
    'foreign Host and foreign Origin: 403',
    'unlisted Host: 403',
    'listed Host: served (200)',
    'listed Host with a port: served (200)',
    'another Host: 403',
    'nothing authenticates, no Host filter: served (200, documented opening)',
}


def refused_by_httpsys(name: str, reason: str) -> bool:
    """True when the last response received was HTTP.sys's own refusal: status 400,
    or 403 for the dot-segment target. Any other code (2xx, 5xx, 401...) fails."""
    if "--httpsys" not in EXTRA_FLAGS or name not in HTTPSYS_REFUSALS:
        return False
    return LAST_STATUS == (403 if "%2e%2e" in name else 400)


TOKEN = "s3cret-Token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_guard_token(exe: str, r: Result):
    print("\n--- Guard: bearer token ---")
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        resp = rpc("initialize", INIT)
        r.check("no token: 401", resp.status_code == 401, f"HTTP {resp.status_code} {resp.text[:120]}")
        r.check("no token: WWW-Authenticate", resp.headers.get("WWW-Authenticate", "").startswith("Bearer"),
                str(dict(resp.headers)))
        for label, value in [("wrong token", "Bearer nope"),
                             ("prefix of the token", f"Bearer {TOKEN[:-1]}"),
                             ("token plus a character", f"Bearer {TOKEN}x"),
                             ("token with different case", f"Bearer {TOKEN.swapcase()}"),
                             ("basic scheme", f"Basic {TOKEN}"),
                             ("empty bearer", "Bearer ")]:
            resp = rpc("initialize", INIT, headers={"Authorization": value})
            r.check(f"{label}: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        session = open_session(AUTH)
        resp = rpc("tools/list", session=session, headers=AUTH)
        r.check("right token: served", resp.status_code == 200 and "result" in resp.json(), resp.text[:120])
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session})
        r.check("DELETE without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session, **AUTH})
        r.check("DELETE with token: 204", resp.status_code == 204, f"HTTP {resp.status_code}")
        resp = requests.get(f"http://localhost:{PORT}/bridge-test")
        r.check("other paths are not guarded", resp.status_code == 200, f"HTTP {resp.status_code}")


VERB_TABLE = [("GET /mcp", "GET", "/mcp"),
              ("GET /mcp with a payload", "GET", "/mcp?jsonrpc=2.0&method=ping&id=1"),
              ("GET /mcp/describe", "GET", "/mcp/describe"),
              ("GET /mcp/proxy", "GET", "/mcp/proxy"),
              ("PUT /mcp", "PUT", "/mcp"),
              ("POST /mcp/describe", "POST", "/mcp/describe")]


def test_guard_verbs_and_paths(exe: str, r: Result):
    print("\n--- Guard: verbs and paths ---")
    base = f"http://localhost:{PORT}"
    with Server(exe):  # guard on, no token
        for label, method, path in VERB_TABLE:
            resp = requests.request(method, base + path, json={})
            r.check(f"{label} without token (no auth configured): 405", resp.status_code == 405,
                    f"HTTP {resp.status_code} {resp.text[:80]}")
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        for label, method, path in VERB_TABLE:
            resp = requests.request(method, base + path, headers=AUTH, json={})
            r.check(f"{label} with token: 405", resp.status_code == 405, f"HTTP {resp.status_code} {resp.text[:80]}")
        resp = rpc("initialize", INIT, url=base + "/MCP")
        r.check("POST /MCP without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = requests.get(base + "/MCP/Describe")
        r.check("GET /MCP/Describe without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")


def test_guard_origin_and_host(exe: str, r: Result):
    print("\n--- Guard: Origin and Host ---")
    with Server(exe, "--auth-token", TOKEN, "--allowed-origin", "http://localhost:5173", ready_headers=AUTH):
        resp = rpc("initialize", INIT, headers={**AUTH, "Origin": "http://evil.example"})
        r.check("Origin not in the list: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={**AUTH, "Origin": "http://localhost:5173"})
        r.check("Origin in the list: served (initialize: 200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers=AUTH)
        r.check("no Origin: served (initialize: 200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        # The Origin rule runs before the body is parsed (OnBeforeParseHook): a body
        # that is not JSON gets the same 403, not a parse error.
        not_json = {**AUTH, "Content-Type": "application/json"}
        resp = requests.post(URL, data=b"{ this is not json",
                             headers={**not_json, "Origin": "http://evil.example"})
        r.check("Origin not in the list, body not JSON: 403", resp.status_code == 403,
                f"HTTP {resp.status_code} {resp.text[:100]}")
        resp = requests.post(URL, data=b"{ this is not json", headers=not_json)
        r.check("no Origin, body not JSON: the parse error (-32700)",
                resp.status_code == 200 and '-32700' in resp.text, f"HTTP {resp.status_code} {resp.text[:100]}")
    with Server(exe):  # guard on, no token
        resp = rpc("initialize", INIT, headers={"Origin": "http://localhost:5173"})
        r.check("empty Origin list refuses every Origin: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Host": "attacker.example"})
        r.check("no token and a foreign Host: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Host": f"127.0.0.1:{PORT}"})
        r.check("no token and a loopback Host: served (200)", resp.status_code == 200, f"HTTP {resp.status_code}")


def raw_status(request_line: str, headers: dict = None, body: str = "") -> tuple:
    """Sends a hand-written request line and returns (status line, whole response)."""
    import socket
    hdrs = {"Host": f"localhost:{PORT}", "Connection": "close"}
    if body:
        hdrs.update({"Content-Type": "application/json", "Content-Length": str(len(body))})
    hdrs.update(headers or {})
    head = request_line + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    sock = socket.create_connection(("localhost", PORT), timeout=5)
    try:
        sock.sendall((head + body).encode())
        data = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
    finally:
        sock.close()
    text = data.decode(errors="replace")
    status_line = text.split("\r\n")[0]
    parts = status_line.split(" ")
    _record_status(int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0)
    return status_line, text


def test_guard_request_target_variants(exe: str, r: Result):
    print("\n--- Guard: request targets that differ from /mcp only by whitespace ---")
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT})
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        for label, line, body in [
                ("POST /mcp<2 spaces>HTTP/1.1", "POST /mcp  HTTP/1.1", ping),
                ("POST /mcp<TAB> HTTP/1.1", "POST /mcp\t HTTP/1.1", ping),
                ("GET /mcp ?payload  HTTP/1.1", "GET /mcp ?jsonrpc=2.0&method=ping&id=1  HTTP/1.1", ""),
                ("DELETE /mcp  HTTP/1.1", "DELETE /mcp  HTTP/1.1", ""),
                ("POST /mcp/  HTTP/1.1", "POST /mcp/  HTTP/1.1", ping)]:
            status, text = raw_status(line, {"Mcp-Session-Id": "x"}, body)
            r.check(f"{label} without token: 401", " 401 " in status, status + " | " + text[-100:])
        status, text = raw_status("POST mcp HTTP/1.1", {}, ping)
        r.check("POST mcp (no leading slash) without token: 401",
                " 401 " in status, status + " | " + text[-100:])
        print(f"    (recorded: POST mcp -> {status})")


def raw_http(lines: list, body: str = "") -> tuple:
    """Sends the given lines as they are (no Host added, duplicates kept) and
    returns (status line, whole response)."""
    import socket
    head = "\r\n".join(lines) + "\r\n"
    if body:
        head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
    sock = socket.create_connection(("localhost", PORT), timeout=5)
    try:
        sock.sendall((head + "Connection: close\r\n\r\n" + body).encode())
        data = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
    finally:
        sock.close()
    text = data.decode(errors="replace")
    status_line = text.split("\r\n")[0]
    parts = status_line.split(" ")
    _record_status(int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0)
    return status_line, text


def code_of(status_line: str) -> int:
    parts = status_line.split(" ")
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0


PING = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT})


def test_guard_edge_cases(exe: str, r: Result):
    print("\n--- Guard: edge cases of path, verb, Authorization, Origin, Host, order ---")
    ORIGIN = "http://localhost:5173"
    host = f"Host: localhost:{PORT}"
    with Server(exe, "--auth-token", TOKEN, "--allowed-origin", ORIGIN, ready_headers=AUTH):
        # Request targets. Without a token every target that names the endpoint
        # (the router's shape, raw or decoded) is a 401; the others are not served.
        for target in ["/mcp", "/mcp/", "/MCP", "/mcp//", "/mcp?x=1", "/mcp%2f", "/mcp%2F", "/MCP%2f",
                       "/mcp/%2e%2e/%2e%2e/x", "/mcp/sub", "/mcp/sub/deeper"]:
            status, text = raw_http([f"POST {target} HTTP/1.1", host], PING)
            r.check(f"POST {target} without token: 401", code_of(status) == 401, status)
        for target in ["//mcp", "/mcpx", "/mcp%252f", "/mcp%zz", "/mcp%", "/%mcp", "/mcp%00", "/mcp%2"]:
            status, text = raw_http([f"POST {target} HTTP/1.1", host], PING)
            code = code_of(status)
            r.check(f"POST {target} without token: never served, never a 5xx",
                    code != 0 and code != 200 and code < 500, status)
            print(f"    (recorded: POST {target} -> {status})")
        # Sub-paths and a path that only starts with the endpoint's name.
        resp = requests.post(f"http://localhost:{PORT}/mcp/sub", json={}, headers=AUTH)
        r.check("POST /mcp/sub with token: 405 (not the exact path)", resp.status_code == 405, f"HTTP {resp.status_code}")
        r.check("POST /mcp/sub: Allow lists POST, DELETE", resp.headers.get("Allow") == "POST, DELETE",
                str(dict(resp.headers)))
        resp = requests.post(f"http://localhost:{PORT}/mcpx", json={}, headers=AUTH)
        r.check("POST /mcpx is not the endpoint (not 200, not 401, no 5xx)",
                resp.status_code not in (200, 401) and resp.status_code < 500, f"HTTP {resp.status_code}")
        for target in ["/mcp/", "/MCP", "/mcp?x=1", "/mcp%2f"]:
            status, text = raw_http([f"POST {target} HTTP/1.1", host, f"Authorization: Bearer {TOKEN}"], PING)
            r.check(f"POST {target} with token: not refused by the guard (not 401/403/405)",
                    code_of(status) not in (401, 403, 405) and 0 < code_of(status) < 500, status)
        # Verbs on the exact endpoint.
        for verb in ["GET", "PUT", "PATCH", "HEAD", "OPTIONS", "QUERY", "TRACE"]:
            try:
                resp = requests.request(verb, URL, headers=AUTH, json={})
            except requests.exceptions.RequestException as e:
                r.fail(f"{verb} /mcp with token: 405", str(e))
                continue
            r.check(f"{verb} /mcp with token: 405 with Allow: POST, DELETE",
                    resp.status_code == 405 and resp.headers.get("Allow") == "POST, DELETE",
                    f"HTTP {resp.status_code} {dict(resp.headers)}")
        resp = rpc("initialize", INIT, headers=AUTH)
        r.check("POST /mcp with token: served (200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        # Authorization header shapes.
        for label, headers, expected in [
                ("empty value", {"Authorization": ""}, 401),
                ("scheme only, no space", {"Authorization": "Bearer"}, 401),
                ("scheme and a space", {"Authorization": "Bearer "}, 401),
                ("scheme and two spaces", {"Authorization": "Bearer  "}, 401),
                ("lower-case scheme", {"Authorization": f"bearer {TOKEN}"}, 200),
                ("upper-case scheme", {"Authorization": f"BEARER {TOKEN}"}, 200),
                ("token followed by a space", {"Authorization": f"Bearer {TOKEN} "}, 200),
                ("wrong scheme", {"Authorization": f"Token {TOKEN}"}, 401),
                ("token alone", {"Authorization": TOKEN}, 401),
                ("token one char shorter", {"Authorization": f"Bearer {TOKEN[:-1]}"}, 401),
                ("token one char longer", {"Authorization": f"Bearer {TOKEN}0"}, 401),
                ("token with its first char changed", {"Authorization": f"Bearer x{TOKEN[1:]}"}, 401),
                ("token in the query string", {}, 401)]:
            if label == "token in the query string":
                resp = requests.post(URL + f"?access_token={TOKEN}", json={"jsonrpc": "2.0", "method": "initialize", "params": INIT, "id": 1})
            else:
                resp = rpc("initialize", INIT, headers=headers)
            r.check(f"Authorization {label}: {expected}", resp.status_code == expected, f"HTTP {resp.status_code}")
        # Duplicated headers: the server may read either one. Whatever it does, it
        # must not fail, and two wrong values must be refused.
        status, _ = raw_http(["POST /mcp HTTP/1.1", host, "Authorization: Bearer nope", "Authorization: Bearer nope2"], PING)
        r.check("two wrong Authorization headers: refused (400 from the HTTP layer, or 401)", code_of(status) in (400, 401), status)
        for label, first, second in [("wrong then right", "nope", TOKEN), ("right then wrong", TOKEN, "nope")]:
            status, _ = raw_http(["POST /mcp HTTP/1.1", host, f"Authorization: Bearer {first}",
                                  f"Authorization: Bearer {second}"], PING)
            r.check(f"two Authorization headers, {label}: 400 (HTTP layer), 401 or 200, no 5xx", code_of(status) in (200, 400, 401), status)
            print(f"    (recorded: {label} -> {status})")
        # Origin shapes (token given, so the Origin rule is the one under test).
        for label, origin, expected in [
                ("listed", ORIGIN, 200),
                ("listed, upper case", ORIGIN.upper(), 200),
                ("listed with a trailing slash", ORIGIN + "/", 403),
                ("'null'", "null", 403),
                ("a prefix of the listed one", "http://localhost", 403),
                ("the listed one plus a suffix", ORIGIN + ".evil.example", 403),
                ("the listed one as a subdomain label", "http://evil." + ORIGIN[7:], 403),
                ("another scheme", "https://localhost:5173", 403)]:
            resp = rpc("initialize", INIT, headers={**AUTH, "Origin": origin})
            r.check(f"Origin {label}: {expected}", resp.status_code == expected, f"HTTP {resp.status_code}")
        status, _ = raw_http(["POST /mcp HTTP/1.1", host, f"Authorization: Bearer {TOKEN}",
                              "Origin: http://evil.example", "Origin: http://evil2.example"], PING)
        r.check("two foreign Origin headers: 403", code_of(status) == 403, status)
        for label, first, second in [("foreign then listed", "http://evil.example", ORIGIN),
                                     ("listed then foreign", ORIGIN, "http://evil.example")]:
            status, _ = raw_http(["POST /mcp HTTP/1.1", host, f"Authorization: Bearer {TOKEN}",
                                  f"Origin: {first}", f"Origin: {second}"], PING)
            r.check(f"two Origin headers, {label}: 200 or 403, no 5xx", code_of(status) in (200, 403), status)
            print(f"    (recorded: {label} -> {status})")
        # With a token the Host rule is not applied.
        status, _ = raw_http(["POST /mcp HTTP/1.1", "Host: attacker.example", f"Authorization: Bearer {TOKEN}"], PING)
        r.check("token configured, foreign Host, right token: served (200)", code_of(status) == 200, status)
        # Order of the codes: bearer (401), verb filter (405), then the endpoint's own Origin rule (403).
        evil = {"Origin": "http://evil.example"}
        for label, method, headers, expected in [
                ("no token, foreign Origin, GET", "GET", evil, 401),
                ("no token, foreign Origin, POST", "POST", evil, 401),
                ("no token, no Origin, GET", "GET", {}, 401),
                ("token, foreign Origin, GET", "GET", {**AUTH, **evil}, 405),
                ("token, foreign Origin, POST", "POST", {**AUTH, **evil}, 403),
                ("token, no Origin, GET", "GET", AUTH, 405),
                ("token, listed Origin, GET", "GET", {**AUTH, "Origin": ORIGIN}, 405),
                ("token, listed Origin, POST", "POST", {**AUTH, "Origin": ORIGIN}, 200)]:
            resp = requests.request(method, URL, headers=headers, json={"jsonrpc": "2.0", "method": "initialize", "params": INIT, "id": 1})
            r.check(f"order: {label}: {expected}", resp.status_code == expected, f"HTTP {resp.status_code}")

    with Server(exe):  # no token: the Host rule applies
        for label, hostline, expected in [
                ("localhost", f"Host: localhost:{PORT}", 200),
                ("localhost without port", "Host: localhost", 200),
                ("LOCALHOST", f"Host: LOCALHOST:{PORT}", 200),
                ("127.0.0.1", f"Host: 127.0.0.1:{PORT}", 200),
                ("[::1] without port", "Host: [::1]", 200),
                ("[::1] with port", f"Host: [::1]:{PORT}", 200),
                ("an external name", f"Host: attacker.example:{PORT}", 403),
                ("an external name that starts with localhost", "Host: localhost.attacker.example", 403),
                ("an external name that ends with localhost", "Host: attacker-localhost", 403),
                ("an empty value", "Host: ", None)]:
            status, _ = raw_http(["POST /mcp HTTP/1.1", hostline], PING)
            ok = code_of(status) in (400, 403) if expected is None else code_of(status) == expected
            r.check(f"no token, Host {label}: {expected or '400 (HTTP layer) or 403'}", ok, status)
        status, _ = raw_http(["POST /mcp HTTP/1.0"], PING)
        r.check("no token, HTTP/1.0 with no Host header: 403", code_of(status) == 403, status)
        print(f"    (recorded: HTTP/1.0 without Host -> {status})")
        status, _ = raw_http(["POST /mcp HTTP/1.1", f"Host: localhost:{PORT}", "Host: attacker.example"], PING)
        r.check("two Host headers (localhost, then foreign): no 5xx", 0 < code_of(status) < 500, status)
        print(f"    (recorded: two Host headers -> {status})")
        resp = requests.get(URL, headers={"Host": "attacker.example"})
        r.check("order: foreign Host, GET: 403 (Host before verb)", resp.status_code == 403, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Host": "attacker.example", "Origin": "http://evil.example"})
        r.check("foreign Host and foreign Origin: 403", resp.status_code == 403, f"HTTP {resp.status_code}")

    # No DMVC guard at all: the endpoint still applies the protocol rules itself.
    ORIGIN = "http://localhost:5173"
    with Server(exe, "--no-guard", "--allowed-origin", ORIGIN):
        resp = rpc("initialize", INIT)
        r.check("nothing mounted: served without any check (200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Origin": "http://evil.example"})
        r.check("nothing mounted, foreign Origin: 403 from the endpoint", resp.status_code == 403, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Origin": ORIGIN.upper()})
        r.check("nothing mounted, listed Origin (other case): 200", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Origin": ""})
        r.check("nothing mounted, empty Origin: 200 (same as none)", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = requests.delete(URL, headers={"Origin": "http://evil.example", "Mcp-Session-Id": "x"})
        r.check("nothing mounted, foreign Origin: DELETE 403 too", resp.status_code == 403, f"HTTP {resp.status_code}")
        # The publisher's own GET routes never reach the endpoint's hook: only
        # AllowedMethodsFilter limits them. Documented, not guarded.
        resp = requests.request("GET", URL, headers={"Origin": ORIGIN}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        r.check("nothing mounted, GET with a body and a listed Origin: nothing is executed (no result)",
                "result" not in resp.text, f"HTTP {resp.status_code} {resp.text[:120]}")
        print(f"    (recorded: GET /mcp with a body, nothing mounted -> HTTP {resp.status_code})")
        resp = requests.get(URL + "/describe")
        r.check("nothing mounted: GET /mcp/describe serves the catalogue (documented opening)",
                resp.status_code == 200, f"HTTP {resp.status_code}")
    with Server(exe, "--no-guard"):
        resp = rpc("initialize", INIT, headers={"Origin": ORIGIN})
        r.check("no origin allowed by default: any Origin is 403", resp.status_code == 403, f"HTTP {resp.status_code}")


def test_guard_identity_and_names(exe: str, r: Result):
    print("\n--- Guard: identity of the caller ---")
    with Server(exe, "--auth-token", TOKEN, "--echo-user", ready_headers=AUTH):
        resp = rpc("initialize", INIT, headers=AUTH)
        r.check("valid token: logged user is the token name (test-client)",
                resp.headers.get("X-Test-User") == "test-client", str(dict(resp.headers)))
        resp = rpc("initialize", INIT)
        r.check("no token: 401 and no logged user", resp.status_code == 401 and "X-Test-User" not in resp.headers,
                str(dict(resp.headers)))
    t1, t2 = "alice-token-0123456789", "bob-token-9876543210"
    with Server(exe, "--auth-token", f"alice={t1}", "--auth-token", f"bob={t2}", "--echo-user",
                ready_headers={"Authorization": f"Bearer {t1}"}):
        resp = rpc("initialize", INIT, headers={"Authorization": f"Bearer {t1}"})
        r.check("first token: served as alice", resp.status_code == 200 and resp.headers.get("X-Test-User") == "alice",
                f"HTTP {resp.status_code} {dict(resp.headers)}")
        resp = rpc("initialize", INIT, headers={"Authorization": f"Bearer {t2}"})
        r.check("second token: served as bob", resp.status_code == 200 and resp.headers.get("X-Test-User") == "bob",
                f"HTTP {resp.status_code} {dict(resp.headers)}")
        resp = rpc("initialize", INIT, headers={"Authorization": "Bearer a-third-value"})
        r.check("a third value: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
    try:
        with Server(exe, "--auth-token", "alice="):
            started = True
    except RuntimeError as e:
        started = False
        print(f"    (recorded: {e})")
    r.check("an empty token value: the server refuses to start", not started)


def log_file(exe: str) -> Optional[str]:
    folder = os.path.join(os.path.dirname(exe), "logs")
    candidates = [os.path.join(folder, f) for f in os.listdir(folder)
                  if f.startswith("MCPServerUnitTest.") and "stdio" not in f and f.endswith(".log")]
    return max(candidates, key=os.path.getmtime) if candidates else None


def log_size(exe: str) -> int:
    path = log_file(exe)
    return os.path.getsize(path) if path else 0


def log_since(exe: str, offset: int) -> str:
    path = log_file(exe)
    if not path:
        return ""
    with open(path, "rb") as f:
        if os.path.getsize(path) < offset:  # rotated
            offset = 0
        f.seek(offset)
        return f.read().decode("utf-8", errors="replace")


def test_guard_hosts_and_auth_elsewhere(exe: str, r: Result):
    print("\n--- Guard: AllowedHosts, nothing authenticating ---")
    with Server(exe):
        resp = rpc("initialize", INIT, headers={"Host": "myhost.example"})
        r.check("unlisted Host: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
    with Server(exe, "--allowed-host", "myhost.example"):
        resp = rpc("initialize", INIT, headers={"Host": "myhost.example"})
        r.check("listed Host: served (200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Host": f"myhost.example:{PORT}"})
        r.check("listed Host with a port: served (200)", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Host": "other.example"})
        r.check("another Host: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
    # --auth-elsewhere: no Host filter and no authentication mounted. The
    # request is served whatever its Host (the application chose to leave it
    # open); Origin and verb are still the endpoint's rules.
    with Server(exe, "--auth-elsewhere", "--allowed-origin", "http://localhost:5173"):
        resp = rpc("initialize", INIT, headers={"Host": "attacker.example"})
        r.check("nothing authenticates, no Host filter: served (200, documented opening)",
                resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Origin": "http://evil.example"})
        r.check("nothing authenticates: Origin not in the list: 403", resp.status_code == 403,
                f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Origin": "http://localhost:5173"})
        r.check("nothing authenticates: listed Origin: 200", resp.status_code == 200, f"HTTP {resp.status_code}")
        resp = requests.get(URL)
        r.check("nothing authenticates: GET /mcp: 405", resp.status_code == 405, f"HTTP {resp.status_code}")


def test_filter_on_the_wrong_path_leaves_the_endpoint_open(exe: str, r: Result):
    print("\n--- Filters given another path than the routed one: documented opening ---")
    with Server(exe, "--auth-token", TOKEN, "--guard-path", "/somewhere-else", ready_headers=AUTH):
        resp = rpc("initialize", INIT)
        r.check("POST /mcp without token, filters on another path: served (200)", resp.status_code == 200,
                f"HTTP {resp.status_code} {resp.text[:100]}")
        resp = requests.get(URL + "/describe")
        r.check("GET /mcp/describe, filters on another path: serves the catalogue (200)",
                resp.status_code == 200, f"HTTP {resp.status_code}")
        # The endpoint's own rules do not depend on the filters' path.
        resp = rpc("initialize", INIT, headers={"Origin": "http://evil.example"})
        r.check("foreign Origin, filters on another path: 403 from the endpoint", resp.status_code == 403,
                f"HTTP {resp.status_code}")
        resp = requests.get(f"http://localhost:{PORT}/bridge-test")
        r.check("other paths still answer (200)", resp.status_code == 200, f"HTTP {resp.status_code}")
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        resp = rpc("initialize", INIT, headers=AUTH)
        r.check("filters on the routed path: served with the token (200)", resp.status_code == 200,
                f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT)
        r.check("filters on the routed path: refused without it (401)", resp.status_code == 401,
                f"HTTP {resp.status_code}")


def test_guard_leaves_other_paths_alone(exe: str, r: Result):
    print("\n--- Guard: malformed paths elsewhere behave as without the guard ---")
    lines = ["GET /bridge-test/%zz HTTP/1.1", "GET /bridge-test/100% HTTP/1.1", "GET /bridge-test/caf%E9 HTTP/1.1"]
    with Server(exe, "--no-guard"):
        expected = {line: raw_status(line)[0] for line in lines}
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        for line in lines:
            status = raw_status(line)[0]
            r.check(f"{line}: same as without the guard ({expected[line]})", status == expected[line],
                    f"guarded: {status!r}, unguarded: {expected[line]!r}")
        ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT})
        status, text = raw_status("POST /%6dcp HTTP/1.1", {}, ping)
        r.check("POST /%6dcp without token: not served (never 200)", " 200 " not in status, status)
        print(f"    (recorded: POST /%6dcp -> {status})")


def tool_text(resp: requests.Response) -> str:
    return resp.json()["result"]["content"][0]["text"]


def test_caller(exe: str, r: Result):
    print("\n--- Caller identity ---")
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        session = open_session(AUTH)
        resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, session=session, headers=AUTH)
        r.check("token: the provider sees the token name", tool_text(resp) == "http|test-client|", resp.text[:160])
        resp = rpc("resources/read", {"uri": "caller://whoami"}, session=session, headers=AUTH)
        text = resp.json().get("result", {}).get("contents", [{}])[0].get("text")
        r.check("token: a resource sees the token name", text == "http|test-client|", resp.text[:160])
        resp = rpc("prompts/get", {"name": "whoami"}, session=session, headers=AUTH)
        text = resp.json().get("result", {}).get("messages", [{}])[0].get("content", {}).get("text")
        r.check("token: a prompt sees the token name", text == "http|test-client|", resp.text[:160])
    with Server(exe):
        session = open_session()
        resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, session=session)
        r.check("no authentication: empty user", tool_text(resp) == "http||", resp.text[:160])


def test_jwt_in_front_of_mcp(exe: str, r: Result):
    print("\n--- JWT middleware in front of /mcp ---")
    with Server(exe, "--jwt"):
        base = f"http://localhost:{PORT}"
        resp = rpc("initialize", INIT)
        r.check("no JWT: refused", resp.status_code == 401, f"HTTP {resp.status_code} {resp.text[:120]}")
        login = requests.post(base + "/login", headers={"jwtusername": "alice", "jwtpassword": "wonderland"})
        r.check("login", login.status_code == 200 and "token" in login.json(), login.text[:160])
        if login.status_code != 200:
            return
        jwt = {"Authorization": "Bearer " + login.json()["token"]}
        session = open_session(jwt)
        resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, session=session, headers=jwt)
        r.check("JWT: the provider sees user and roles", tool_text(resp) == "http|alice|operator", resp.text[:160])
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session})
        r.check("DELETE without token: 401 (from the bearer filter)", resp.status_code == 401, f"HTTP {resp.status_code}")
        # Forged tokens: the validator is the only authority on /mcp.
        import base64, hmac, hashlib, time as _t

        def b64(data: bytes) -> str:
            return base64.urlsafe_b64encode(data).decode().rstrip("=")

        def forge(alg: str, secret: bytes = b"", claims: dict = None, sign: bool = True) -> str:
            head = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
            now = int(_t.time())
            body = b64(json.dumps(claims if claims is not None else
                                  {"username": "mallory", "roles": "operator", "exp": now + 600,
                                   "nbf": now - 10, "iat": now}).encode())
            sig = b64(hmac.new(secret, f"{head}.{body}".encode(), hashlib.sha512).digest()) if sign else ""
            return f"{head}.{body}.{sig}"

        for label, token in [("alg none", forge("none", sign=False)),
                             ("alg none with the signature of a guess", forge("none")),
                             ("HS512 signed with another secret", forge("HS512", b"another-secret-long-enough-xxxxxxxx")),
                             ("HS256 header on an HS512 server", forge("HS256", b"a-secret-long-enough-not-to-be-refused-at-startup")),
                             ("no username claim", forge("HS512", b"a-secret-long-enough-not-to-be-refused-at-startup",
                                                        {"roles": "operator", "exp": int(_t.time()) + 600})),
                             ("expired", forge("HS512", b"a-secret-long-enough-not-to-be-refused-at-startup",
                                               {"username": "mallory", "exp": int(_t.time()) - 3600,
                                                "nbf": int(_t.time()) - 7200, "iat": int(_t.time()) - 7200}))]:
            resp = rpc("initialize", INIT, headers={"Authorization": "Bearer " + token})
            r.check(f"forged JWT ({label}): 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = rpc("initialize", INIT, headers={"Authorization": "Bearer " + forge(
            "HS512", b"a-secret-long-enough-not-to-be-refused-at-startup")})
        r.check("control: the same claims signed with the right secret: 200 (the forging helper is sound)",
                resp.status_code == 200, f"HTTP {resp.status_code}")


def modern_call(method: str, params: dict = None, headers: dict = None) -> requests.Response:
    """A 2026-07-28 request: no session, version and capabilities in _meta,
    routing headers mirroring the body."""
    p = dict(params or {})
    p["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                  "io.modelcontextprotocol/clientCapabilities": {}}
    h = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
    if method == "tools/call":
        h["Mcp-Name"] = p["name"]
    h.update(headers or {})
    return rpc(method, p, headers=h)


def test_modern_era_identity(exe: str, r: Result):
    print("\n--- 2026-07-28 era: authentication is not bypassed, identity reaches the tools ---")
    with Server(exe, "--auth-token", TOKEN, ready_headers=AUTH):
        resp = modern_call("tools/list")
        r.check("token: a modern request with no token is refused", resp.status_code == 401,
                f"HTTP {resp.status_code} {resp.text[:120]}")
        resp = modern_call("tools/list", headers={"Authorization": "Bearer wrong-token"})
        r.check("token: a modern request with a wrong token is refused", resp.status_code == 401,
                f"HTTP {resp.status_code}")
        resp = modern_call("tools/call", {"name": "whoami", "arguments": {}}, headers=AUTH)
        r.check("token: a modern request sees the token name", tool_text(resp) == "http|test-client|",
                resp.text[:160])
        resp = modern_call("tools/list", headers=AUTH)
        r.check("token: the list is cacheable only privately for an authenticated caller",
                resp.json()["result"].get("cacheScope") == "private", resp.text[:200])
    with Server(exe, "--jwt"):
        base = f"http://localhost:{PORT}"
        resp = modern_call("tools/list")
        r.check("JWT: a modern request with no JWT is refused", resp.status_code == 401, f"HTTP {resp.status_code}")
        login = requests.post(base + "/login", headers={"jwtusername": "alice", "jwtpassword": "wonderland"})
        if login.status_code != 200:
            r.fail("JWT login", login.text[:160])
            return
        jwt = {"Authorization": "Bearer " + login.json()["token"]}
        resp = modern_call("tools/call", {"name": "whoami", "arguments": {}}, headers=jwt)
        r.check("JWT: a modern request sees user and roles", tool_text(resp) == "http|alice|operator", resp.text[:160])
    with Server(exe):
        resp = modern_call("tools/call", {"name": "whoami", "arguments": {}})
        r.check("no authentication: a modern request has an empty user", tool_text(resp) == "http||", resp.text[:160])
        resp = modern_call("tools/list")
        r.check("no authentication: the list is public", resp.json()["result"].get("cacheScope") == "public",
                resp.text[:200])


def test_guard_option_errors(exe: str, r: Result):
    print("\n--- Guard: options that can never work are refused at startup ---")
    for label, flags in [("a token with leading whitespace", ["--auth-token", "alice= padded-token-0123"]),
                         ("a token with trailing whitespace", ["--auth-token", "alice=padded-token-0123 "]),
                         ("EndpointPath ''", ["--guard-path", ""]),
                         ("EndpointPath '/'", ["--guard-path", "/"]),
                         ("EndpointPath '//'", ["--guard-path", "//"]),
                         ("EndpointPath '///'", ["--guard-path", "///"]),
                         ("EndpointPath '/?x'", ["--guard-path", "/?x"])]:
        try:
            with Server(exe, *flags):
                started = True
        except RuntimeError as e:
            started = False
            print(f"    (recorded: {str(e)[:90]})")
        r.check(f"{label}: the server refuses to start", not started)
    with Server(exe, "--auth-token", f"alice={TOKEN}", ready_headers=AUTH):
        resp = rpc("initialize", INIT, headers=AUTH)
        r.check("a token without whitespace still works", resp.status_code == 200, f"HTTP {resp.status_code}")


def bridged_names(names) -> list:
    return sorted(n for n in names if "bridge" in n)


def test_bridge_concurrent_registration(exe: str, r: Result):
    print("\n--- Bridge: registered from 8 threads at once ---")
    with Server(exe, "--no-guard"):
        expected = bridged_names(tool_names())
    for attempt in range(1, 4):
        try:
            with Server(exe, "--no-guard", "--bridge-concurrent", "8"):
                body = rpc("tools/list", session=open_session()).json()
                names = [t["name"] for t in body["result"]["tools"]]
                resp = rpc("tools/call", {"name": "get_bridge-test", "arguments": {}}, session=open_session())
            r.check(f"run {attempt}: server starts, every bridged tool listed exactly once",
                    len(names) == len(set(names)) and bridged_names(names) == expected,
                    f"{len(names)} names, {len(set(names))} distinct")
            r.check(f"run {attempt}: a bridged call answers", resp.status_code == 200 and "result" in resp.json(),
                    resp.text[:160])
        except RuntimeError as e:
            r.fail(f"run {attempt}: server starts with concurrent bridge registration", str(e))


def test_jwt_handler_that_requires_nothing(exe: str, r: Result):
    print("\n--- JWT middleware whose handler does not require authentication for the MCP classes: documented opening ---")
    with Server(exe, "--jwt", "--jwt-lax"):
        base = f"http://localhost:{PORT}"
        # The endpoint no longer backs up the handler: a handler that requires
        # nothing for the MCP classes leaves the endpoint open. Documented.
        resp = rpc("initialize", INIT)
        r.check("handler requires nothing: POST /mcp without token is served (200, documented opening)",
                resp.status_code == 200, f"HTTP {resp.status_code} {resp.text[:120]}")
        login = requests.post(base + "/login", headers={"jwtusername": "alice", "jwtpassword": "wonderland"})
        r.check("login", login.status_code == 200 and "token" in login.json(), login.text[:160])
        if login.status_code != 200:
            return
        jwt = {"Authorization": "Bearer " + login.json()["token"]}
        session = open_session(jwt)
        resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, session=session, headers=jwt)
        r.check("valid JWT: served, the provider sees user and roles", tool_text(resp) == "http|alice|operator",
                resp.text[:160])
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session, **jwt})
        r.check("DELETE with a valid JWT: 204", resp.status_code == 204, f"HTTP {resp.status_code}")


def test_jwt_without_iat_claim(exe: str, r: Result):
    print("\n--- JWT whose claims setup has no iat claim ---")
    with Server(exe, "--jwt", "--jwt-no-iat"):
        base = f"http://localhost:{PORT}"
        resp = rpc("initialize", INIT)
        r.check("no token: 401", resp.status_code == 401, f"HTTP {resp.status_code} {resp.text[:120]}")
        login = requests.post(base + "/login", headers={"jwtusername": "alice", "jwtpassword": "wonderland"})
        r.check("login", login.status_code == 200 and "token" in login.json(), login.text[:160])
        if login.status_code != 200:
            return
        jwt = {"Authorization": "Bearer " + login.json()["token"]}
        resp = rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                  "clientInfo": {"name": "sec", "version": "1"}}, headers=jwt)
        r.check("initialize with the JWT: served", resp.status_code == 200 and "result" in resp.json(),
                f"HTTP {resp.status_code} {resp.text[:160]}")
        print(f"    (wire: initialize -> {resp.status_code} {resp.reason}, body {resp.text[:120]!r})")
        if resp.status_code != 200:
            return
        session = resp.headers["Mcp-Session-Id"]
        resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, session=session, headers=jwt)
        r.check("whoami: the provider sees user and roles", tool_text(resp) == "http|alice|operator", resp.text[:160])
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session, **jwt})
        r.check("DELETE with the JWT: 204", resp.status_code == 204, f"HTTP {resp.status_code}")


def wait_log(exe: str, offset: int, needle: str, seconds: float = 5) -> str:
    """The log written since offset, once it contains needle (LoggerPro writes asynchronously)."""
    deadline = time.time() + seconds
    text = log_since(exe, offset)
    while needle not in text and time.time() < deadline:
        time.sleep(0.2)
        text = log_since(exe, offset)
    return text


def test_log_of_refusals_and_identity(exe: str, r: Result):
    print("\n--- Log: a refusal is a warning, an explicit identity is not reported ---")
    with Server(exe, "--auth-token", TOKEN, "--allowed-origin", "http://localhost:5173", ready_headers=AUTH):
        # The readiness ping (no session) logs a warning, asynchronously: wait for
        # a later line, so it is written before the offset is taken.
        offset = log_size(exe)
        open_session(AUTH)
        wait_log(exe, offset, "Session created")
        offset = log_size(exe)
        resp = rpc("initialize", INIT, headers={**AUTH, "Origin": "http://evil.example"})
        r.check("foreign Origin: 403", resp.status_code == 403, f"HTTP {resp.status_code}")
        text = wait_log(exe, offset, "http://evil.example")
        r.check("foreign Origin: a warning naming it",
                any("[WARNING]" in line and "http://evil.example" in line for line in text.splitlines()), text[-600:])
        r.check("foreign Origin: no method-not-found and no error in the log",
                "has not be found" not in text and "__mcp" not in text and "[ERROR" not in text, text[-600:])
        offset = log_size(exe)
        open_session(AUTH)
        text = wait_log(exe, offset, "Session created", 2)
        # MCPServerUnitTest.dpr sets ServerName and ServerVersion ('1.0.0') explicitly
        r.check("explicit ServerVersion '1.0.0': no warning about it",
                "ServerVersion" not in text and "ServerName" not in text, text[-600:])
    with Server(exe, "--no-guard"):
        resp = rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                  "clientInfo": {"name": "sec", "version": "1"}})
        name = resp.json()["result"]["serverInfo"]["name"]
        r.check("bridge on: the server name says so in ASCII",
                name.isascii() and name.endswith("[bootstrap proxy - not for production]"), name)


def test_endpoint_on_another_path(exe: str, r: Result):
    print("\n--- Endpoint on another path (several servers behind one host) ---")
    url = f"http://localhost:{PORT}/db/one"
    init = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "sec", "version": "1"}}
    with Server(exe, "--no-guard", "--mcp-path", "/db/one"):
        resp = rpc("initialize", init, url=url)
        session = resp.headers.get("Mcp-Session-Id", "")
        r.check("initialize on /db/one: 200 with a session", resp.status_code == 200 and session != "",
                f"HTTP {resp.status_code}")
        resp = rpc("tools/list", session=session, url=url)
        r.check("tools/list on /db/one: served", resp.status_code == 200 and "result" in resp.json(), resp.text[:120])
        r.check("POST /mcp: not the endpoint (404)", rpc("initialize", INIT).status_code == 404, f"HTTP {LAST_STATUS}")
        resp = requests.delete(URL, headers={"Mcp-Session-Id": session})
        r.check("DELETE /mcp: does not close the session", resp.status_code != 204, f"HTTP {resp.status_code}")
        resp = requests.delete(url, headers={"Mcp-Session-Id": session})
        r.check("DELETE /db/one: the session controller is there (204)", resp.status_code == 204,
                f"HTTP {resp.status_code}")
        resp = rpc("tools/list", session=session, url=url)
        r.check("the closed session is gone (404)", resp.status_code == 404 and "error" in resp.json(),
                f"HTTP {resp.status_code} {resp.text[:120]}")
    with Server(exe, "--auth-token", TOKEN, "--mcp-path", "/db/one", ready_headers=AUTH):
        r.check("the guard follows the endpoint: POST /db/one without token is 401",
                rpc("initialize", INIT, url=url).status_code == 401, f"HTTP {LAST_STATUS}")
        resp = rpc("initialize", init, url=url, headers=AUTH)
        session = resp.headers.get("Mcp-Session-Id", "")
        r.check("with the token: served", resp.status_code == 200 and session != "", f"HTTP {resp.status_code}")
        resp = requests.delete(url, headers={"Mcp-Session-Id": session})
        r.check("DELETE /db/one without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")


GROUPS = [test_log_of_refusals_and_identity, test_bridge_never_exposes_internal_controllers, test_bridge_filters,
          test_bridge_registration_is_idempotent, test_bridge_header_reaches_the_api, test_bridge_calls_non_json_actions,
          test_guard_token, test_guard_verbs_and_paths, test_guard_origin_and_host,
          test_guard_request_target_variants, test_guard_edge_cases, test_guard_identity_and_names,
          test_guard_hosts_and_auth_elsewhere, test_filter_on_the_wrong_path_leaves_the_endpoint_open,
          test_guard_leaves_other_paths_alone, test_caller, test_jwt_in_front_of_mcp,
          test_modern_era_identity,
          test_jwt_handler_that_requires_nothing, test_guard_option_errors,
          test_bridge_concurrent_registration, test_jwt_without_iat_claim, test_endpoint_on_another_path]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", default=DEFAULT_EXE)
    parser.add_argument("--only", default="", help="run only the groups whose name contains this text")
    parser.add_argument("--server-flag", action="append", default=[],
                        help="a flag for every test server started, e.g. --server-flag=--httpsys")
    args = parser.parse_args()
    EXTRA_FLAGS.extend(args.server_flag)
    if not os.path.isfile(args.exe):
        print(f"ERROR: test server not built: {args.exe}")
        sys.exit(1)
    r = Result()
    for group in GROUPS:
        if args.only in group.__name__:
            group(args.exe, r)
    print(f"\n{r.passed} passed, {len(r.failed)} failed")
    for name in r.failed:
        print(f"  FAILED: {name}")
    sys.exit(1 if r.failed else 0)


if __name__ == "__main__":
    main()
