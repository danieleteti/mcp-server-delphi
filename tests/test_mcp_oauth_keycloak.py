"""MCP Authorization against a real Keycloak (manual: needs Docker).

    docker run -d --name mcp-keycloak -p 8180:8080 ^
      -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin ^
      quay.io/keycloak/keycloak:26.7 start-dev --features=resource-indicators
    python tests/test_mcp_oauth_keycloak.py
    docker rm -f mcp-keycloak

The script creates the realm `mcp` (user alice/wonderland, role operator, the
resource-server client `mcp-server` and the public client `mcp-client`), then
walks the flow of a standard MCP client against the test server over HTTPS:
401 -> resource_metadata -> Protected Resource Metadata -> authorization
server metadata (MCP order) -> authorization code with PKCE S256 and
`resource` -> login -> token with `resource` -> tools. It does it with the
JWT validator (JWKS). Keycloak answers introspection only to a client in the
token's aud, so a resource-bound token is reported inactive there: the
introspection step checks that the server then refuses it.
"""
import base64
import hashlib
import html
import json
import os
import re
import secrets
import sys
import urllib.parse

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mcp_oauth as T  # noqa: E402

KC = os.environ.get("KEYCLOAK_URL", "http://localhost:8180")
REALM = "mcp"
ISSUER = f"{KC}/realms/{REALM}"
REDIRECT = "http://localhost:53682/callback"
RS_SECRET = "rs-secret-" + secrets.token_hex(8)


def admin_token() -> str:
    resp = requests.post(f"{KC}/realms/master/protocol/openid-connect/token",
                         data={"grant_type": "password", "client_id": "admin-cli",
                               "username": "admin", "password": "admin"}, timeout=10)
    resp.raise_for_status()
    return resp.json()["access_token"]


def setup_realm(resource: str):
    h = {"Authorization": "Bearer " + admin_token()}
    requests.delete(f"{KC}/admin/realms/{REALM}", headers=h, timeout=10)
    requests.post(f"{KC}/admin/realms", headers=h, timeout=30, json={
        "realm": REALM, "enabled": True,
        "roles": {"realm": [{"name": "operator"}]},
        "users": [{"username": "alice", "enabled": True, "email": "alice@example.com", "emailVerified": True,
                   "firstName": "Alice", "lastName": "Liddell",
                   "credentials": [{"type": "password", "value": "wonderland", "temporary": False}],
                   "realmRoles": ["operator", "default-roles-mcp"]}],
        "clients": [
            {"clientId": "mcp-server", "enabled": True, "publicClient": False, "secret": RS_SECRET,
             "standardFlowEnabled": False, "directAccessGrantsEnabled": False,
             "attributes": {"resource_url": resource}},
            {"clientId": "mcp-client", "enabled": True, "publicClient": True,
             "standardFlowEnabled": True, "directAccessGrantsEnabled": False,
             "redirectUris": [REDIRECT],
             "attributes": {"pkce.code.challenge.method": "S256"},
             "protocolMappers": [{"name": "audience-mcp-server", "protocol": "openid-connect",
                                  "protocolMapper": "oidc-audience-mapper",
                                  "config": {"included.client.audience": "mcp-server",
                                             "access.token.claim": "true", "id.token.claim": "false"}}]},
        ],
    }).raise_for_status()


def discover(issuer: str) -> dict:
    """The MCP order of the well-known URIs, for an issuer with a path."""
    parsed = urllib.parse.urlsplit(issuer)
    origin, path = f"{parsed.scheme}://{parsed.netloc}", parsed.path
    for url in (f"{origin}/.well-known/oauth-authorization-server{path}",
                f"{origin}/.well-known/openid-configuration{path}",
                f"{origin}{path}/.well-known/openid-configuration"):
        resp = requests.get(url, timeout=10)
        if resp.status_code == 200 and resp.json().get("issuer") == issuer:
            return {"url": url, **resp.json()}
    raise RuntimeError("no metadata for " + issuer)


def login_and_get_token(meta: dict, resource: str, send_resource: bool = True) -> dict:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    params = {"response_type": "code", "client_id": "mcp-client", "redirect_uri": REDIRECT,
              "scope": "openid", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    if send_resource:
        params["resource"] = resource
    browser = requests.Session()
    page = browser.get(meta["authorization_endpoint"], params=params, timeout=10)
    # Keycloak marks its login cookies Secure; this dev instance is plain http
    for cookie in browser.cookies:
        cookie.secure = False
    form = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', page.text)
    if not form:
        raise RuntimeError(f"no login form (HTTP {page.status_code}): {page.text[:300]}")
    resp = browser.post(html.unescape(form.group(1)), data={"username": "alice", "password": "wonderland"},
                        allow_redirects=False, timeout=10)
    location = resp.headers.get("Location", "")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    if "code" not in query or query.get("state") != [state]:
        raise RuntimeError(f"no code after login (HTTP {resp.status_code}) {location[:200]}")
    data = {"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT,
            "client_id": "mcp-client", "code_verifier": verifier}
    if send_resource:
        data["resource"] = resource
    resp = requests.post(meta["token_endpoint"], data=data, timeout=10)
    if resp.status_code != 200:
        raise RuntimeError(f"token endpoint HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def main():
    T.SCHEME = "https"
    T.PORT = int(os.environ.get("MCP_PORT", "8443"))
    exe = os.path.abspath(T.DEFAULT_EXE)
    resource = T.resource()
    r = T.Result()
    print(f"Keycloak {KC}, MCP server {resource}")
    setup_realm(resource)

    print("\n--- A standard MCP client, step by step (JWT validator) ---")
    with T.Server(exe, "--oauth-issuer", ISSUER, "--oauth-roles-claim", "realm_access.roles",
                  "--oauth-user-claim", "preferred_username"):
        resp = T.rpc("ping")
        ch = T.challenge(resp)
        r.check("1. no token: 401 with resource_metadata", resp.status_code == 401 and "resource_metadata" in ch,
                f"HTTP {resp.status_code} {ch}")
        prm = requests.get(ch["resource_metadata"], timeout=10, verify=T.verify()).json()
        r.check("2. metadata: resource and the Keycloak issuer",
                prm.get("resource") == resource and prm.get("authorization_servers") == [ISSUER], str(prm))
        meta = discover(prm["authorization_servers"][0])
        print(f"    (authorization server metadata from {meta['url']})")
        r.check("3. the authorization server supports PKCE S256",
                "S256" in meta.get("code_challenge_methods_supported", []), str(meta.get("code_challenge_methods_supported")))
        tokens = login_and_get_token(meta, resource)
        access = tokens["access_token"]
        aud = claims(access).get("aud")
        print(f"    (access token aud = {aud!r}, iss = {claims(access).get('iss')})")
        r.check("4. Keycloak bound the token to the resource (aud)",
                aud == resource or aud == [resource], repr(aud))
        who = T.legacy_whoami(access)
        r.check("5. legacy era: the tool sees alice and her roles",
                who.startswith("http|alice|") and "operator" in who.split("|")[2].split(","), who)
        who = T.modern_whoami(access)
        r.check("6. 2026-07-28 era: the tool sees alice and her roles",
                who.startswith("http|alice|") and "operator" in who.split("|")[2].split(","), who)
        id_token = tokens.get("id_token", "")
        resp = T.rpc("ping", token=id_token)
        r.check("7. the ID token (aud = client) is refused", resp.status_code == 401, f"HTTP {resp.status_code}")
        try:
            other = login_and_get_token(meta, resource, send_resource=False)["access_token"]
            print(f"    (token without resource: aud = {claims(other).get('aud')!r})")
            resp = T.rpc("ping", token=other)
            r.check("8. a token requested without `resource` (aud not this server) is refused",
                    resp.status_code == 401, f"HTTP {resp.status_code}")
        except RuntimeError as e:
            r.check("8. a token requested without `resource`", False, str(e))
        try:
            login_and_get_token(meta, "https://other.example/mcp")
            r.check("9. Keycloak refuses a resource it does not know (invalid_target)", False, "a token was issued")
        except RuntimeError as e:
            r.check("9. Keycloak refuses a resource it does not know (invalid_target)", "invalid_target" in str(e),
                    str(e))

    print("\n--- The same token through RFC 7662 introspection ---")
    with T.Server(exe, "--oauth-mode", "introspect", "--oauth-issuer", ISSUER,
                  "--oauth-introspect-url", ISSUER + "/protocol/openid-connect/token/introspect",
                  "--oauth-client-id", "mcp-server", "--oauth-client-secret", RS_SECRET,
                  "--oauth-roles-claim", "realm_access.roles", "--oauth-user-claim", "preferred_username"):
        resp = T.rpc("ping", token=access)
        r.check("introspection: Keycloak reports the resource-bound token inactive, the server refuses it (401)",
                resp.status_code == 401, f"HTTP {resp.status_code}")
        resp = T.rpc("ping", token=id_token)
        r.check("introspection: the ID token is refused", resp.status_code == 401, f"HTTP {resp.status_code}")

    print(f"\nResults: {r.passed}/{r.passed + r.failed} passed, {r.failed} failed")
    sys.exit(1 if r.failed else 0)


if __name__ == "__main__":
    main()
