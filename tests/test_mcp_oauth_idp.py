"""MCP Authorization against a real OpenID Connect provider in Docker.

    python tests/test_mcp_oauth_idp.py [--https] [--require-docker]

Starts mock-oauth2-server (pinned by digest, on a free 127.0.0.1 port, see
idp_docker.py) and the test server, then walks what a standard MCP client does:
401 -> resource_metadata -> Protected Resource Metadata -> authorization server
metadata (MCP order) -> authorization code with PKCE S256 and `resource` ->
token -> tools. Unlike the fake IdP of test_mcp_oauth.py, discovery, keys,
signatures and the code flow come from a real OAuth/OIDC implementation.

Without Docker the suite is skipped (exit 0) unless --require-docker is given.
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.parse

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import idp_docker as D  # noqa: E402
import test_mcp_oauth as T  # noqa: E402

ISSUER_ID = "mcp"
CLIENT_ID = "mcp-client"
REDIRECT = "http://127.0.0.1:53682/callback"


def idp_config() -> str:
    """The token for a request with `resource` has aud = that resource, as an
    authorization server with RFC 8707 resource indicators issues it. A request
    without `resource` gets a token without aud and without user."""
    return json.dumps({
        "interactiveLogin": False,
        "tokenCallbacks": [{
            "issuerId": ISSUER_ID,
            "tokenExpiry": 300,
            "requestMappings": [{
                "requestParam": "resource", "match": "*",
                "claims": {"sub": "u-alice", "preferred_username": "alice",
                           "aud": ["${resource}"], "roles": ["operator", "reader"]},
            }],
        }],
    })


def discover(issuer: str) -> dict:
    """The authorization server metadata, in the MCP order of the well-known URIs."""
    parsed = urllib.parse.urlsplit(issuer)
    origin, path = f"{parsed.scheme}://{parsed.netloc}", parsed.path
    for url in (f"{origin}/.well-known/oauth-authorization-server{path}",
                f"{origin}/.well-known/openid-configuration{path}",
                f"{origin}{path}/.well-known/openid-configuration"):
        resp = requests.get(url, timeout=10)
        if resp.status_code == 200 and resp.json().get("issuer") == issuer:
            return {"url": url, **resp.json()}
    raise RuntimeError("no metadata for " + issuer)


def get_tokens(meta: dict, resource: str = None) -> dict:
    """Authorization code with PKCE S256, `resource` on both requests (RFC 8707)."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    params = {"response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT, "scope": "openid",
              "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    if resource:
        params["resource"] = resource
    resp = requests.get(meta["authorization_endpoint"], params=params, allow_redirects=False, timeout=10)
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(resp.headers.get("Location", "")).query)
    if "code" not in query or query.get("state") != [state]:
        raise RuntimeError(f"no code from /authorize (HTTP {resp.status_code})")
    data = {"grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": REDIRECT,
            "client_id": CLIENT_ID, "code_verifier": verifier}
    if resource:
        data["resource"] = resource
    resp = requests.post(meta["token_endpoint"], data=data, timeout=10)
    if resp.status_code != 200:
        raise RuntimeError(f"token endpoint HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def claims(token: str) -> dict:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def run(exe: str, r: T.Result):
    resource = T.resource()
    with D.Container(D.MOCK_OAUTH2_IMAGE, 8080, f"/{ISSUER_ID}/.well-known/openid-configuration",
                     env={"JSON_CONFIG": idp_config()}, extra=["--read-only", "--tmpfs", "/tmp"],
                     memory="512m") as idp:
        issuer = f"{idp.url}/{ISSUER_ID}"
        print(f"identity provider {issuer} (container {idp.name}), MCP server {resource}")
        with T.Server(exe, "--oauth-issuer", issuer):
            print("\n--- A standard MCP client, step by step ---")
            resp = T.rpc("ping")
            ch = T.challenge(resp)
            r.check("1. no token: 401 with resource_metadata", resp.status_code == 401 and "resource_metadata" in ch,
                    f"HTTP {resp.status_code} {ch}")
            prm = requests.get(ch.get("resource_metadata", T.base()), timeout=10, verify=T.verify()).json()
            r.check("2. metadata: this resource, the identity provider as authorization server",
                    prm.get("resource") == resource and prm.get("authorization_servers") == [issuer], str(prm))
            meta = discover(prm["authorization_servers"][0])
            r.check("3. authorization server metadata found in the MCP order (OIDC, path appended)",
                    meta["url"].endswith(f"/{ISSUER_ID}/.well-known/openid-configuration"), meta["url"])
            r.check("4. PKCE S256 supported", "S256" in meta.get("code_challenge_methods_supported", []),
                    str(meta.get("code_challenge_methods_supported")))
            tokens = get_tokens(meta, resource)
            access = tokens["access_token"]
            r.check("5. the token is bound to the resource (aud)", claims(access).get("aud") in (resource, [resource]),
                    repr(claims(access).get("aud")))
            who = T.legacy_whoami(access)
            r.check("6. 2025-03-26 era: the tool sees the user (sub) and the roles",
                    who == "http|u-alice|operator,reader", who)
            who = T.modern_whoami(access)
            r.check("7. 2026-07-28 era: the tool sees the user (sub) and the roles",
                    who == "http|u-alice|operator,reader", who)

            print("\n--- Tokens the server must refuse ---")
            refused = {
                "a token requested without `resource` (no aud)": get_tokens(meta)["access_token"],
                "a token for another resource": get_tokens(meta, "https://other.example/mcp")["access_token"],
                # not the ID token: this provider gives it the claims of the access token
                # (aud = the resource); the Keycloak script checks it with a real ID token
                "the access token with one character of the signature changed":
                    access[:-2] + ("A" if access[-2] != "A" else "B") + access[-1],
            }
            for name, token in refused.items():
                resp = T.rpc("ping", token=token)
                ch = T.challenge(resp)
                r.check(f"refused: {name} (401 invalid_token)",
                        resp.status_code == 401 and ch.get("error") == "invalid_token", f"HTTP {resp.status_code} {ch}")

            print("\n--- The identity provider goes down ---")
            idp.stop()
            who = T.modern_whoami(access)
            r.check("a token already issued is still accepted (the keys are cached, the check is local)",
                    who == "http|u-alice|operator,reader", who)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", default=T.DEFAULT_EXE)
    parser.add_argument("--https", action="store_true", help="run the MCP server over TLS (sample certificate)")
    parser.add_argument("--require-docker", action="store_true", help="fail instead of skipping without Docker")
    args = parser.parse_args()
    if args.https:
        T.SCHEME = "https"
    exe = os.path.abspath(args.exe)
    print(f"MCP Authorization against a real OIDC provider in Docker ({T.SCHEME})")
    why = D.docker_available()
    if why:
        print(f"SKIPPED: {why}")
        sys.exit(1 if args.require_docker else 0)
    r = T.Result()
    run(exe, r)
    print(f"\nResults: {r.passed}/{r.passed + r.failed} passed, {r.failed} failed")
    sys.exit(1 if r.failed else 0)


if __name__ == "__main__":
    main()
