"""MCP Authorization (OAuth 2.1 resource server) suite.

Starts the test server with --oauth-* flags in front of a fake identity
provider run by this script (OpenID discovery with the path-insertion order,
JWKS with an RSA and an EC key, RFC 7662 introspection and a Google-style
tokeninfo), then checks what the 2026-07-28 Authorization page asks of a
protected MCP server:

  - Protected Resource Metadata (RFC 9728) at the root and path-suffixed
    well-known URIs, with authorization_servers;
  - 401 with `WWW-Authenticate: Bearer resource_metadata=..., scope=...`,
    error="invalid_token" when a token was sent;
  - tokens accepted only when issued for this resource (aud), by the
    configured issuer, unexpired, correctly signed with an allowed algorithm;
  - 403 insufficient_scope;
  - the identity reaching the tools in both protocol eras.

Run: python tests/test_mcp_oauth.py [--exe path] [--https]
"""
import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import ec, rsa

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_EXE = os.path.join(HERE, "testproject", "bin", "MCPServerUnitTest.exe")
CERT = os.path.join(HERE, "..", "sample", "bin", "certificates", "localhost.crt")
KEY = os.path.join(HERE, "..", "sample", "bin", "certificates", "localhost.key")
PORT = 8087
IDP_PORT = 8099
IDP = f"http://127.0.0.1:{IDP_PORT}"
ISSUER = IDP + "/realms/test"
SCHEME = "http"
GOOGLE_CLIENT = "cid-1.apps.googleusercontent.com"


def base() -> str:
    return f"{SCHEME}://localhost:{PORT}"


def resource() -> str:
    return base() + "/mcp"


def verify():
    return os.path.abspath(CERT) if SCHEME == "https" else True


class Result:
    def __init__(self):
        self.passed = 0
        self.failed = 0

    def check(self, name: str, condition: bool, reason: str = ""):
        if condition:
            self.passed += 1
            print(f"  [PASS] {name}")
        else:
            self.failed += 1
            print(f"  [FAIL] {name}: {reason}")


# --------------------------------------------------------------------------
# Fake identity provider
# --------------------------------------------------------------------------

RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(public_key, kid: str, alg: str) -> dict:
    if alg.startswith("RS"):
        data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    else:
        data = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(public_key))
    data.update({"kid": kid, "alg": alg, "use": "sig"})
    return data


class IdP:
    hits: list = []
    introspected: dict = {}     # token -> introspection response
    google: dict = {}           # token -> tokeninfo response
    lock = threading.Lock()

    @classmethod
    def count(cls, path: str) -> int:
        with cls.lock:
            return sum(1 for h in cls.hits if h == path)


class IdPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        with IdP.lock:
            IdP.hits.append(path)
        # issuer with a path: the first two forms of the MCP order are missing,
        # the third answers, so the discovery must try them in order
        if path == "/realms/test/.well-known/openid-configuration":
            self._json(200, {"issuer": ISSUER, "jwks_uri": ISSUER + "/jwks",
                             "authorization_endpoint": ISSUER + "/auth",
                             "token_endpoint": ISSUER + "/token",
                             "code_challenge_methods_supported": ["S256"]})
        elif path == "/realms/test/jwks":
            self._json(200, {"keys": [jwk(RSA_KEY.public_key(), "rsa1", "RS256"),
                                      jwk(EC_KEY.public_key(), "ec1", "ES256")]})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        with IdP.lock:
            IdP.hits.append(path)
        if path == "/realms/test/introspect":
            expected = "Basic " + base64.b64encode(b"mcp-rs:rs-secret").decode()
            if self.headers.get("Authorization") != expected:
                self._json(401, {"error": "invalid_client"})
                return
            token = form.get("token", [""])[0]
            self._json(200, IdP.introspected.get(token, {"active": False}))
        elif path == "/tokeninfo":
            if "access_token" in self.path:
                self._json(400, {"error": "token in the query string"})
                return
            token = form.get("access_token", [""])[0]
            info = IdP.google.get(token)
            if info is None:
                self._json(400, {"error": "invalid_token", "error_description": "Invalid Value"})
            else:
                self._json(200, info)
        else:
            self._json(404, {"error": "not_found"})


def start_idp() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", IDP_PORT), IdPHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def mint(claims: dict = None, key=None, alg: str = "RS256", kid: str = "rsa1",
         drop: tuple = (), headers: dict = None) -> str:
    now = int(time.time())
    body = {"iss": ISSUER, "aud": resource(), "sub": "u-alice", "preferred_username": "alice",
            "exp": now + 300, "nbf": now - 5, "iat": now,
            "realm_access": {"roles": ["operator", "admin"]}}
    body.update(claims or {})
    for name in drop:
        body.pop(name, None)
    if key is None:
        key = EC_KEY if alg.startswith("ES") else RSA_KEY
    hdrs = {"kid": kid}
    hdrs.update(headers or {})
    return jwt.encode(body, key, algorithm=alg, headers=hdrs)


def b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# --------------------------------------------------------------------------
# Server and MCP helpers
# --------------------------------------------------------------------------

def kill_with_this_process(proc: subprocess.Popen):
    """Windows: puts proc in a job object that kills it when this process ends,
    even when it is killed outright, so no test server outlives the suite. The
    handle stays open until then on purpose."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and k32.AssignProcessToJobObject(job, int(proc._handle))):
        raise OSError(ctypes.get_last_error(), "cannot tie the test server to the suite (job object)")
    _jobs.append(job)


_jobs = []


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Server:
    def __init__(self, exe: str, *flags: str):
        self.cmd = [exe, "--transport", "http", "--port", str(PORT),
                    "--oauth-resource", resource(), *flags]

    def __enter__(self):
        if port_in_use(PORT):
            # never run the cases against a server that is not the one started here
            raise RuntimeError(f"port {PORT} is already in use (a test server left by a killed run?): "
                               "stop that process and run again")
        env = dict(os.environ)
        if SCHEME == "https":
            env.update({"https.enabled": "true", "https.cert.cacert": os.path.abspath(CERT),
                        "https.cert.privkey": os.path.abspath(KEY)})
        self.proc = subprocess.Popen(self.cmd, cwd=os.path.dirname(self.cmd[0]), env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            kill_with_this_process(self.proc)
        except OSError:
            self.proc.kill()
            raise
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited with {self.proc.returncode}: {' '.join(self.cmd)}")
            try:
                requests.get(base() + "/.well-known/oauth-protected-resource", timeout=1, verify=verify())
                return self
            except requests.exceptions.ConnectionError:
                time.sleep(0.3)
        self.__exit__()
        raise RuntimeError("server did not start: " + " ".join(self.cmd))

    def __exit__(self, *exc):
        self.proc.kill()
        self.proc.wait(timeout=10)


def rpc(method: str, params: dict = None, token: str = None, session: str = None,
        headers: dict = None, url: str = None) -> requests.Response:
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    if session:
        h["Mcp-Session-Id"] = session
    h.update(headers or {})
    return requests.post(url or resource(), json=body, headers=h, timeout=15, verify=verify())


def legacy_whoami(token: str) -> str:
    resp = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                              "clientInfo": {"name": "oauth", "version": "1"}}, token=token)
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    session = resp.headers["Mcp-Session-Id"]
    resp = rpc("tools/call", {"name": "whoami", "arguments": {}}, token=token, session=session)
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    return resp.json()["result"]["content"][0]["text"]


def modern_whoami(token: str) -> str:
    params = {"name": "whoami", "arguments": {},
              "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {}}}
    resp = rpc("tools/call", params, token=token,
               headers={"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call",
                        "Mcp-Name": "whoami"})
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    return resp.json()["result"]["content"][0]["text"]


def challenge(resp: requests.Response) -> dict:
    """The parameters of the Bearer challenge."""
    value = resp.headers.get("WWW-Authenticate", "")
    if not value.startswith("Bearer "):
        return {"_scheme": value}
    params = {}
    for part in value[7:].split(", "):
        name, _, raw = part.partition("=")
        params[name.strip()] = raw.strip().strip('"')
    return params


# --------------------------------------------------------------------------
# Cases
# --------------------------------------------------------------------------

def test_metadata_and_challenge(exe: str, r: Result):
    print("\n--- Protected Resource Metadata and the 401 challenge ---")
    with Server(exe, "--oauth-issuer", ISSUER, "--oauth-roles-claim", "realm_access.roles"):
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            resp = requests.get(base() + path, timeout=5, verify=verify())
            body = resp.json() if resp.status_code == 200 else {}
            r.check(f"GET {path}: 200 JSON, no token needed",
                    resp.status_code == 200 and resp.headers.get("Content-Type", "").startswith("application/json"),
                    f"HTTP {resp.status_code}")
            r.check(f"{path}: resource is the canonical URI", body.get("resource") == resource(), str(body))
            r.check(f"{path}: authorization_servers names the issuer",
                    body.get("authorization_servers") == [ISSUER], str(body))
            r.check(f"{path}: bearer_methods_supported is header only",
                    body.get("bearer_methods_supported") == ["header"], str(body))

        resp = rpc("ping")
        ch = challenge(resp)
        r.check("no token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        r.check("no token: Bearer challenge with resource_metadata (path-suffixed)",
                ch.get("resource_metadata") == base() + "/.well-known/oauth-protected-resource/mcp", str(ch))
        r.check("no token: no error code (RFC 6750 3.1)", "error" not in ch, str(ch))

        resp = rpc("ping", token="not-a-jwt")
        ch = challenge(resp)
        r.check("garbage token: 401 error=invalid_token with resource_metadata",
                resp.status_code == 401 and ch.get("error") == "invalid_token" and "resource_metadata" in ch,
                f"HTTP {resp.status_code} {ch}")

        good = mint()
        resp = requests.post(resource() + "?access_token=" + good, json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                             timeout=10, verify=verify())
        r.check("token in the query string: not accepted (401)", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = rpc("ping", headers={"Authorization": "Basic " + base64.b64encode(b"alice:x").decode()})
        r.check("Basic credentials: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = requests.delete(resource(), headers={"Mcp-Session-Id": "x"}, timeout=5, verify=verify())
        r.check("session DELETE without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = requests.get(resource() + "/describe", timeout=5, verify=verify())
        r.check("GET /mcp/describe without token: 401", resp.status_code == 401, f"HTTP {resp.status_code}")



def test_jwt(exe: str, r: Result):
    print("\n--- JWT access tokens (JWKS) ---")
    now = int(time.time())
    discovery_before = len(IdP.hits)
    with Server(exe, "--oauth-issuer", ISSUER, "--oauth-roles-claim", "realm_access.roles"):
        r.check("RS256: legacy era, the tool sees user and roles",
                legacy_whoami(mint()) == "http|u-alice|operator,admin", legacy_whoami(mint()))
        # discovery: issuer with a path, the MCP order of the well-known URIs
        hits = [h for h in IdP.hits[discovery_before:] if ".well-known" in h]
        r.check("discovery tried RFC 8414 path-inserted, then OIDC path-inserted, then OIDC path-appended",
                hits[:3] == ["/.well-known/oauth-authorization-server/realms/test",
                             "/.well-known/openid-configuration/realms/test",
                             "/realms/test/.well-known/openid-configuration"], str(hits))
        r.check("RS256: 2026-07-28 era, the tool sees user and roles",
                modern_whoami(mint()) == "http|u-alice|operator,admin", modern_whoami(mint()))
        tok = mint(alg="ES256", kid="ec1")
        r.check("ES256 accepted", modern_whoami(tok) == "http|u-alice|operator,admin", modern_whoami(tok))
        tok = mint({"aud": ["https://other.example", resource()]})
        r.check("aud as an array containing the resource: accepted", modern_whoami(tok).startswith("http|u-alice|"),
                modern_whoami(tok))
        tok = mint({"aud": resource() + "/"})
        r.check("aud with a trailing slash: accepted", modern_whoami(tok).startswith("http|u-alice|"), modern_whoami(tok))
        tok = mint({"exp": now - 20})
        r.check("expired within the 60 s leeway: accepted", modern_whoami(tok).startswith("http|u-alice|"),
                modern_whoami(tok))
        r.check("default user claim: sub, not preferred_username",
                modern_whoami(mint()).startswith("http|u-alice|"), modern_whoami(mint()))

        refused = {
            "audience of another resource": mint({"aud": "https://other.example/mcp"}),
            "audience of the same host, another path": mint({"aud": base() + "/other"}),
            "no aud": mint(drop=("aud",)),
            "another issuer": mint({"iss": "https://evil.example"}),
            "expired": mint({"exp": now - 3600}),
            "no exp": mint(drop=("exp",)),
            "nbf in the future": mint({"nbf": now + 3600}),
            "signed by another key with the same kid": mint(key=OTHER_RSA_KEY),
            "unknown kid": mint(kid="nope"),
            "alg none": b64({"alg": "none", "kid": "rsa1"}) + "." + b64({"iss": ISSUER, "aud": resource(),
                                                                       "sub": "x", "exp": now + 300}) + ".",
            "HS256-signed token (alg confusion)":
                jwt.encode({"iss": ISSUER, "aud": resource(), "sub": "x", "exp": now + 300},
                           "secret-not-a-key-0123456789-0123456789", algorithm="HS256", headers={"kid": "rsa1"}),
            "RS256 header on the EC key": mint(alg="RS256", kid="ec1"),
            "tampered payload": (lambda t: t.split(".")[0] + "." + b64(
                {"iss": ISSUER, "aud": resource(), "sub": "mallory", "exp": now + 300}) + "." + t.split(".")[2])(mint()),
            "no user claim at all": mint(drop=("preferred_username", "sub")),
            "two segments only": ".".join(mint().split(".")[:2]),
            "alg null in the header (no 500)": b64({"alg": None, "kid": "rsa1"}) + "." + mint().split(".", 1)[1],
            "alg as an array (no 500)": b64({"alg": ["RS256"], "kid": "rsa1"}) + "." + mint().split(".", 1)[1],
            "kid as an object (no 500)": b64({"alg": "RS256", "kid": {}}) + "." + mint().split(".", 1)[1],
            "ES256 signature of 1 byte": (lambda t: t.rsplit(".", 1)[0] + ".AA")(mint(alg="ES256", kid="ec1")),
            "ES256 signature with extra bytes": (lambda t: t + "AAAA")(mint(alg="ES256", kid="ec1")),
            "aud as one string with spaces around the resource": mint({"aud": "https://other.example " + resource()}),
        }
        for name, tok in refused.items():
            resp = rpc("ping", token=tok)
            ch = challenge(resp)
            r.check(f"refused: {name} (401 invalid_token)",
                    resp.status_code == 401 and ch.get("error") == "invalid_token", f"HTTP {resp.status_code} {ch}")

        # unknown kids do not make the server fetch the JWKS on every request
        before = IdP.count("/realms/test/jwks")
        for _ in range(6):
            rpc("ping", token=mint(kid=str(uuid.uuid4())))
        fetched = IdP.count("/realms/test/jwks") - before
        r.check("six unknown kids in a row: at most one JWKS fetch", fetched <= 1, f"{fetched} fetches")

    print("\n--- Opt-in user claims, namespaced roles claim ---")
    with Server(exe, "--oauth-issuer", ISSUER, "--oauth-user-claim", "preferred_username",
                "--oauth-user-claim", "email", "--oauth-user-claim", "sub",
                "--oauth-roles-claim", "https://app.example.com/roles"):
        tok = mint({"https://app.example.com/roles": ["editor"]})
        r.check("preferred_username when configured; roles from a namespaced claim (dots in the name)",
                modern_whoami(tok) == "http|alice|editor", modern_whoami(tok))
        tok = mint({"email": "a@example.com", "email_verified": True}, drop=("preferred_username",))
        r.check("then a verified email", modern_whoami(tok).startswith("http|a@example.com|"), modern_whoami(tok))
        tok = mint({"email": "boss@example.com", "email_verified": False}, drop=("preferred_username",))
        r.check("an email with email_verified false is skipped (falls back to sub)",
                modern_whoami(tok).startswith("http|u-alice|"), modern_whoami(tok))


def test_scopes(exe: str, r: Result):
    print("\n--- Scopes: 403 insufficient_scope ---")
    with Server(exe, "--oauth-issuer", ISSUER, "--oauth-required-scope", "mcp:tools"):
        meta = requests.get(base() + "/.well-known/oauth-protected-resource/mcp", timeout=5, verify=verify()).json()
        r.check("metadata: scopes_supported", meta.get("scopes_supported") == ["mcp:tools"], str(meta))
        ch = challenge(rpc("ping"))
        r.check("401 challenge carries scope=mcp:tools", ch.get("scope") == "mcp:tools", str(ch))
        resp = rpc("ping", token=mint({"scope": "openid profile"}))
        ch = challenge(resp)
        r.check("token without the scope: 403 insufficient_scope, scope and resource_metadata",
                resp.status_code == 403 and ch.get("error") == "insufficient_scope"
                and ch.get("scope") == "mcp:tools" and "resource_metadata" in ch, f"HTTP {resp.status_code} {ch}")
        r.check("scope claim as a space-separated string: accepted",
                modern_whoami(mint({"scope": "openid mcp:tools"})).startswith("http|u-alice|"),
                modern_whoami(mint({"scope": "openid mcp:tools"})))
        r.check("scp claim as an array (Entra ID): accepted",
                modern_whoami(mint({"scp": ["mcp:tools"]})).startswith("http|u-alice|"),
                modern_whoami(mint({"scp": ["mcp:tools"]})))


def test_introspection(exe: str, r: Result):
    print("\n--- Opaque tokens, RFC 7662 introspection ---")
    now = int(time.time())
    IdP.introspected.update({
        "opaque-good": {"active": True, "iss": ISSUER, "aud": resource(), "sub": "u-carol", "username": "carol",
                        "exp": now + 300, "scope": "mcp:tools", "roles": ["reader"]},
        "opaque-inactive": {"active": False},
        "opaque-other-aud": {"active": True, "iss": ISSUER, "aud": "https://other.example", "username": "carol",
                             "exp": now + 300},
        "opaque-no-aud": {"active": True, "iss": ISSUER, "username": "carol", "exp": now + 300},
        "opaque-other-iss": {"active": True, "iss": "https://evil.example", "aud": resource(), "username": "carol",
                             "exp": now + 300},
        "opaque-expired": {"active": True, "iss": ISSUER, "aud": resource(), "username": "carol", "exp": now - 10},
    })
    with Server(exe, "--oauth-mode", "introspect", "--oauth-issuer", ISSUER,
                "--oauth-introspect-url", ISSUER + "/introspect",
                "--oauth-client-id", "mcp-rs", "--oauth-client-secret", "rs-secret"):
        r.check("active token for this resource: the tool sees user and roles",
                modern_whoami("opaque-good") == "http|u-carol|reader", modern_whoami("opaque-good"))
        before = IdP.count("/realms/test/introspect")
        modern_whoami("opaque-good")
        modern_whoami("opaque-good")
        r.check("an accepted token is cached (no new introspection)",
                IdP.count("/realms/test/introspect") == before, f"{IdP.count('/realms/test/introspect') - before} calls")
        for name in ("opaque-inactive", "opaque-other-aud", "opaque-no-aud", "opaque-other-iss",
                     "opaque-expired", "opaque-unknown"):
            resp = rpc("ping", token=name)
            r.check(f"refused: {name}", resp.status_code == 401 and challenge(resp).get("error") == "invalid_token",
                    f"HTTP {resp.status_code}")
    with Server(exe, "--oauth-mode", "introspect", "--oauth-issuer", ISSUER,
                "--oauth-introspect-url", ISSUER + "/introspect",
                "--oauth-client-id", "mcp-rs", "--oauth-client-secret", "wrong"):
        resp = rpc("ping", token="opaque-good")
        r.check("the AS refuses the resource server's credentials: token refused", resp.status_code == 401,
                f"HTTP {resp.status_code}")


def test_google(exe: str, r: Result):
    print("\n--- Google (opaque tokens, tokeninfo, client ID as audience) ---")
    scopes = "openid https://www.googleapis.com/auth/userinfo.email"
    IdP.google.update({
        "g-bob": {"aud": GOOGLE_CLIENT, "azp": GOOGLE_CLIENT, "sub": "111", "scope": scopes,
                  "email": "bob@example.com", "email_verified": "true", "expires_in": "3500"},
        "g-other-domain": {"aud": GOOGLE_CLIENT, "azp": GOOGLE_CLIENT, "sub": "222", "scope": scopes,
                           "email": "eve@gmail.com", "email_verified": "true", "expires_in": "3500"},
        "g-unverified": {"aud": GOOGLE_CLIENT, "azp": GOOGLE_CLIENT, "sub": "333", "scope": scopes,
                         "email": "bob2@example.com", "email_verified": "false", "expires_in": "3500"},
        "g-other-client": {"aud": "someone-else.apps.googleusercontent.com", "azp": "x", "sub": "444",
                           "scope": scopes, "email": "bob@example.com", "email_verified": "true",
                           "expires_in": "3500"},
        "g-expired": {"aud": GOOGLE_CLIENT, "azp": GOOGLE_CLIENT, "sub": "555", "scope": scopes,
                      "email": "bob@example.com", "email_verified": "true", "expires_in": "0"},
        "g-no-email-scope": {"aud": GOOGLE_CLIENT, "azp": GOOGLE_CLIENT, "sub": "666", "scope": "openid",
                             "expires_in": "3500"},
    })
    with Server(exe, "--oauth-mode", "google", "--oauth-google-client-id", GOOGLE_CLIENT,
                "--oauth-google-domain", "example.com", "--oauth-tokeninfo-url", IDP + "/tokeninfo",
                "--oauth-required-scope", "email"):
        meta = requests.get(base() + "/.well-known/oauth-protected-resource/mcp", timeout=5, verify=verify()).json()
        r.check("metadata: the authorization server is https://accounts.google.com",
                meta.get("authorization_servers") == ["https://accounts.google.com"], str(meta))
        r.check("token of the domain: the tool sees the e-mail", modern_whoami("g-bob") == "http|bob@example.com|",
                modern_whoami("g-bob"))
        r.check("legacy era too", legacy_whoami("g-bob") == "http|bob@example.com|", legacy_whoami("g-bob"))
        for name in ("g-other-domain", "g-unverified", "g-other-client", "g-expired", "g-unknown"):
            resp = rpc("ping", token=name)
            r.check(f"refused: {name} (401)", resp.status_code == 401 and challenge(resp).get("error") == "invalid_token",
                    f"HTTP {resp.status_code}")
        resp = rpc("ping", token="g-no-email-scope")
        r.check("token without the email scope: refused (no verified e-mail for the domain check)",
                resp.status_code == 401, f"HTTP {resp.status_code}")
    with Server(exe, "--oauth-mode", "google", "--oauth-google-client-id", GOOGLE_CLIENT,
                "--oauth-tokeninfo-url", IDP + "/tokeninfo", "--oauth-required-scope", "email"):
        resp = rpc("ping", token="g-no-email-scope")
        ch = challenge(resp)
        r.check("no domain list, token without the email scope: 403 insufficient_scope",
                resp.status_code == 403 and ch.get("error") == "insufficient_scope", f"HTTP {resp.status_code} {ch}")
        r.check("Google's URL scope userinfo.email satisfies 'email'",
                modern_whoami("g-other-domain") == "http|eve@gmail.com|", modern_whoami("g-other-domain"))


def test_stdio_untouched(exe: str, r: Result):
    print("\n--- stdio: the OAuth guard is HTTP-only ---")
    proc = subprocess.run([exe, "--transport", "stdio", "--oauth-resource", resource(), "--oauth-issuer", ISSUER],
                          input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                                       "clientInfo": {"name": "t", "version": "1"}}}) + "\n",
                          capture_output=True, text=True, timeout=30, cwd=os.path.dirname(exe))
    first = proc.stdout.splitlines()[0] if proc.stdout else ""
    r.check("stdio initialize answers without a token", '"result"' in first, first[:160])


def test_google_live(exe: str, r: Result):
    """Real Google: tokeninfo is reached over HTTPS from the server and a token
    Google does not know is refused. A valid token needs a Google account and an
    OAuth client: see README, "Google"."""
    print("\n--- Google, live: https://oauth2.googleapis.com/tokeninfo ---")
    log_dir = os.path.join(os.path.dirname(exe), "logs")
    with Server(exe, "--oauth-mode", "google",
                "--oauth-google-client-id", "000000000000-test.apps.googleusercontent.com"):
        resp = rpc("ping", token="ya29.not-a-real-token-" + uuid.uuid4().hex)
        r.check("unknown token: 401 invalid_token",
                resp.status_code == 401 and challenge(resp).get("error") == "invalid_token", f"HTTP {resp.status_code}")
        time.sleep(1)
        newest = max((os.path.join(log_dir, f) for f in os.listdir(log_dir)), key=os.path.getmtime)
        with open(newest, encoding="utf-8", errors="replace") as f:
            tail = f.read()[-4000:]
        r.check("the refusal came from Google (HTTP 400 from tokeninfo), not from a network error",
                "Google refused the token (HTTP 400)" in tail, tail[-400:])


def main():
    global SCHEME
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", default=DEFAULT_EXE)
    parser.add_argument("--https", action="store_true", help="run the server over TLS (sample certificate)")
    parser.add_argument("--google-live", action="store_true", help="also call the real Google tokeninfo")
    args = parser.parse_args()
    if args.https:
        SCHEME = "https"
    exe = os.path.abspath(args.exe)
    print(f"MCP Authorization suite against {exe} ({SCHEME})")
    idp = start_idp()
    r = Result()
    try:
        test_metadata_and_challenge(exe, r)
        test_jwt(exe, r)
        test_scopes(exe, r)
        test_introspection(exe, r)
        test_google(exe, r)
        if not args.https:
            test_stdio_untouched(exe, r)
        if args.google_live:
            test_google_live(exe, r)
    finally:
        idp.shutdown()
    print(f"\nResults: {r.passed}/{r.passed + r.failed} passed, {r.failed} failed")
    sys.exit(1 if r.failed else 0)


if __name__ == "__main__":
    main()
