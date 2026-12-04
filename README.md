<p align="center">
  <img src="docs/mcp-server-dmvcframework-logo.png" alt="MCP Server for DMVCFramework" width="256">
</p>

# MCP for Delphi

   ### Server · Client · Agent — a full-stack MCP toolkit for [DMVCFramework](https://github.com/danieleteti/delphimvcframework)

   [![Version](https://img.shields.io/badge/version-0.11.3-brightgreen.svg)](https://github.com/danieleteti/mcp-server-delphi)
   [![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
   [![Delphi](https://img.shields.io/badge/Delphi-11%2B-purple.svg)](https://www.embarcadero.com/products/delphi)

   A production-ready [Model Context Protocol (MCP)](https://modelcontextprotocol.io) toolkit for Delphi. It is **not just a server library** — it gives Delphi the complete MCP triangle in one package.

   ## 📖 Full documentation & guide → **[www.danieleteti.it/mcp-server-delphi](https://www.danieleteti.it/mcp-server-delphi/)**

   This README is just a hook. **Every detail — getting started, API reference, the client, the agent, the REST→MCP bridge, configuration and testing — lives in the [official documentation](https://www.danieleteti.it/mcp-server-delphi/).**

   ---

   ## What is this?

   Most "MCP for X" libraries only let you build a *server* the AI calls into. This one gives Delphi **all three corners** of the MCP world:

   | | Role | What it does |
   |---|------|--------------|
   | 🟢 | **Server** | Expose your Delphi tools, resources, and prompts to AI assistants (Claude, Gemini, ChatGPT, …) over HTTP or stdio — attribute-driven, zero boilerplate. |
   | 🔵 | **Client** | Consume *any* spec-compliant MCP server from your own Delphi code with `TMCPClient` (Streamable HTTP) or `TMCPStdioClient` (spawns a server as a child process and talks over pipes). |
   | 🟣 | **Agent** | Drive an MCP server from an LLM with `TMCPOpenAIAgent` — a complete agent loop (tool discovery → LLM round-trips → tool dispatch → token accounting) that works with any OpenAI-compatible model: OpenAI, OpenRouter, Anthropic-compat, Together, Groq, Ollama, vLLM, llama.cpp `--api`. |
   | 🌉 | **REST → MCP Bridge** | Auto-expose an **existing** DMVCFramework REST API as MCP tools by scanning the engine's routes via RTTI. Make your current backend AI-ready without writing a single tool by hand. |

   In short: build AI-powered Delphi applications where Delphi is the **server**, the **client**, *and* the **agent**.

   > 🚀 **MCP with DMVCFramework? Sure — even for on-premises AI engines.**
   >
   > Expose your ERP and let a Delphi-side agent *chain* your tools. Ask:
   > *"Reorder customer C-1024's best-selling product from last March — but only if they're within their credit limit."*
   > The agent finds March's top product, reads the customer's balance, decides, and drafts the invoice — several tool calls, planned on the fly, all against **your** data. 💡

   ## Features at a glance

   - **MCP Protocol 2026-07-28 (current) and 2025-03-26**, served together on the same endpoint and on stdio: the request decides the era (see [Protocol conformance](#protocol-conformance))
   - **Server, client AND agent** in one library — plus a REST→MCP bridge
   - **Attribute-driven** tool/resource/prompt registration using RTTI — no manual wiring
   - **Dual transport**, server *and* client side: Streamable HTTP and stdio
   - **Type-safe** parameter binding with automatic JSON Schema generation
   - **Rich content types**: Text, Image, Audio, Embedded Resources — with a fluent multi-content API
   - **URI resource templates** (RFC 6570 Level 1)
   - **Session management** with automatic cleanup
   - **DMVCFramework integration** via the idiomatic `PublishObject` pattern
   - **Apache 2.0** — free for commercial and personal use

   ## A 30-second taste

   **Expose a tool (server):**

   ```pascal
   [MCPTool('reverse_string', 'Reverses a string')]
   function ReverseString(
     [MCPParam('The string to reverse')] const Value: string
   ): TMCPToolResult;
   ```

   **Call a server (client):**

   ```pascal
   LClient := TMCPClient.Create('http://localhost:8080/mcp');
   LClient.Initialize;
   WriteLn(LClient.CallTool('reverse_string',
     TJSONObject.Create.AddPair('Value', 'hello')));
   ```

   **Drive a server from an LLM (agent):**

   ```pascal
   LAgent := TMCPOpenAIAgent.Create('http://localhost:8080/mcp', LApiKey, 'gpt-4o-mini');
   LAgent.SystemPrompt := 'You are a helpful Delphi-powered assistant.';
   LResult := LAgent.Run(LUserMessages);   // tool discovery + LLM loop + dispatch
   WriteLn(LResult.Content);
   ```

   👉 **Full, runnable examples and the complete API are in the [documentation](https://www.danieleteti.it/mcp-server-delphi/).**

   ## Quick Start

   Copy a ready-to-run Quick Start project and customize it — all share the same provider units in [`quickstart/shared/`](quickstart/shared/):

   | Project | Role | Transport | Use when |
   |---------|------|-----------|----------|
   | [`quickstart/quickstart/`](quickstart/quickstart/) | Server | HTTP + stdio | You want a network server AI clients connect to via HTTP |
   | [`quickstart/quickstart_stdio/`](quickstart/quickstart_stdio/) | Server | stdio only | You want the AI client (e.g. Claude Desktop) to launch the server locally |
   | [`quickstart/quickstart_stdio_agent/`](quickstart/quickstart_stdio_agent/) | **Agent (host+client)** | stdio | You want a Delphi-side AI agent that spawns and consumes a stdio MCP server, driven by an LLM |

   Open the `.dproj` in Delphi, add DMVCFramework and this repo's `sources/` to the search path, build, run. Step-by-step instructions, IDE wiring, and how to connect Claude Desktop / Gemini CLI / Claude Code / Continue are all in the **[documentation](https://www.danieleteti.it/mcp-server-delphi/)**.

   ## Protocol conformance

The library is **dual-era**, as the specification allows (Versioning and Compatibility, "Dual-era"):

| Era | Spec | How a client opens | Sessions |
|---|---|---|---|
| Modern | **2026-07-28** (current) | Any request whose `params._meta` carries `io.modelcontextprotocol/protocolVersion`. `server/discover` is optional. | None. `Mcp-Session-Id` is ignored and never sent |
| Legacy | 2025-03-26 | `initialize`, then `notifications/initialized` | `Mcp-Session-Id`. A request without it gets `400`, one with a session the server does not know (never issued, deleted, expired) `404`, both with `-32001`: on `404` the client initializes again |

Existing clients and servers keep working with no change: a request with no version in `_meta` is a legacy request, and `TMCPClient`, `TMCPStdioClient` and `TMCPOpenAIAgent` speak the legacy era unless told otherwise.

**Implemented from 2026-07-28:** per-request `_meta` (version, client info, client capabilities); `server/discover`; `resultType` and the server info in every result; `ttlMs` and `cacheScope` on the lists and on `server/discover` (`ListCacheTTLms`, 60 s by default; `private` for an authenticated caller); tools listed in a deterministic order; the `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers validated against the body (`400` and `-32020`, `=?base64?...?=` decoded); `UnsupportedProtocolVersionError` (`400` and `-32022`, with `supported` and `requested`); `-32602` for a missing capabilities field, an unknown tool and a resource not found; a missing required tool argument answered as a tool result with `isError`, which the model can read; `404` and `-32601` for an unknown method. In the 2025-03-26 era an unknown tool or prompt and a missing argument get `-32602`, a resource not found `-32002`, an unknown method `-32601`. Authorization stands in front of both eras the same way (see [Authorization](#authorization-oauth-21-for-remote-servers)) and the tools see the same caller.

**Implemented from 2025-06-18 and later:** tool `title` and `annotations` (`[MCPToolTitle]`, `[MCPReadOnly]`, `[MCPNonDestructive]`, `[MCPIdempotent]`, `[MCPClosedWorld]`).

**Client:** `Era := mpeModern` or `mpeAuto` on `TMCPClient`, `TMCPStdioClient` and `TMCPOpenAIAgent.MCPEra`. `mpeAuto` tries the modern era and falls back to the handshake when the server does not know it. `TMCPClient.BearerToken` (agent: `MCPBearerToken`) sends the identity of the user.

**Not implemented** (none is needed for a server made of tools, resources and prompts):

- `subscriptions/listen`, `resources/subscribe` and the list-changed notifications: the registry is fixed once the server serves.
- Multi round-trip requests (`input_required`), and with them elicitation, sampling and roots. Sampling, roots and logging are deprecated by the specification.
- The tasks extension, `structuredContent` and `outputSchema`, pagination (`nextCursor`), `completion/complete`, icons, `x-mcp-header`.
- An authorization server (login pages, token issuance, client registration): the server is a resource server and relies on an identity provider. The 2025-03-26 model, where the MCP server is also the authorization server (`/authorize`, `/token`, `/register` on its own origin), is not offered.
- The HTTP+SSE transport of 2024-11-05 (deprecated).

## Authorization (OAuth 2.1, for remote servers)

A remote server follows MCP Authorization (2026-07-28): it is an **OAuth 2.1 resource server** in front of an identity provider (IdP) of your choice. A standard MCP client (Claude, VS Code, MCP Inspector, ...) finds everything by itself: the first request gets `401` with `WWW-Authenticate: Bearer resource_metadata="..."`, the Protected Resource Metadata (RFC 9728) names the IdP, the client signs the user in there (authorization code, PKCE, `resource` = the server URI) and sends the token on every request.

```pascal
uses MVCFramework.Filters, MVCFramework.MCP.Types, MVCFramework.MCP.Auth, MVCFramework.MCP.Auth.Validators;

const
  RESOURCE = 'https://mcp.example.com/mcp';          // public, canonical URI of the endpoint
  ISSUER   = 'https://idp.example.com/realms/acme';  // the IdP

var LJWT := TMCPJWTValidation.Create(ISSUER, RESOURCE);
LJWT.RolesClaim := 'realm_access.roles';             // where the IdP puts the roles
AEngine.Use(MCPProtectedResourceFilter(
  TMCPProtectedResource.Create(RESOURCE, [ISSUER], MCP_ENDPOINT).WithScopes(['mcp:tools']),
  MCPJWTValidator(LJWT)));
AEngine.Use(AllowedMethodsHTTPFilter([httpPOST, httpDELETE], MCP_ENDPOINT));
```

What the filter does, on the path given and below (the session `DELETE` and the publisher's `/describe` included):

- serves the metadata at `/.well-known/oauth-protected-resource` and at the path-suffixed `/.well-known/oauth-protected-resource/mcp`, without authentication;
- `401` with `resource_metadata` (and `scope` when scopes are required) for a request without a token; `error="invalid_token"` for a token refused; `403` with `error="insufficient_scope"` when a required scope is missing;
- reads the token only from the `Authorization` header, never from the query string, on every request (no session carries it);
- fills `Context.LoggedUser` (`UserName`, `Roles`, `Realm` = issuer, `CustomData['scope']`): providers read the caller as before.

Validators (`MVCFramework.MCP.Auth.Validators`, TaurusTLS and OpenSSL 3 at runtime). Each refuses a token not issued for this server:

| Validator | Tokens | Checks |
|---|---|---|
| `MCPJWTValidator` | JWT access tokens | signature against the IdP's JWKS (RS256/384/512, ES256/384/512, EdDSA; never `none` or HMAC), `iss`, `aud` = the resource, `exp`, `nbf`. The JWKS URL comes from the IdP metadata, discovered in the MCP order (RFC 8414, then OpenID Connect, path-inserted forms first). The keys are read again every hour (`KeysTTLSeconds`); a token naming an unknown `kid` refreshes them at most once every 10 s, by one thread, without holding up the others. A malformed token gets 401, never 500. |
| `MCPIntrospectionValidator` | opaque tokens | RFC 7662 introspection with the resource server's client credentials: `active`, `aud`, `iss`, `exp`. Results are cached (60 s, or until `exp`). |
| `MCPGoogleValidator` | Google access tokens | Google's `tokeninfo` (token in the POST body): `aud` and `azp` among your OAuth client IDs, not expired, e-mail verified, optional `AllowedDomains` / `AllowedEmails`. |

User name: `sub` by default, the identifier the IdP keeps stable and unique. `UserClaims` lists others to try first (`preferred_username`, `email`, `username`); a user can often change those, so name them only when the IdP does not let users pick one that belongs to someone else. `email` is used only when `email_verified` is not false. Roles: `RolesClaim`, a claim name (a namespaced claim such as `https://app.example.com/roles` included) or a dotted path (`realm_access.roles`). Scopes: `scope` or `scp`. `OnClaims` sees the claims of an accepted token, can change the user and roles, or refuse it.

**Choosing and configuring the IdP.**

- **Keycloak** (tested here with 26.7, `tests/test_mcp_oauth_keycloak.py`): start it with `--features=resource-indicators` and set the attribute `resource_url` of the resource-server client to the server URI; Keycloak then puts that URI in `aud` and refuses a `resource` it does not know (`invalid_target`). Roles: `realm_access.roles`; `sub` is a UUID, so set `UserClaims := ['preferred_username']` for the login name. Use `MCPJWTValidator`: Keycloak answers introspection only to a client listed in `aud`, so a token bound to the resource is reported inactive there.
- **Auth0**: create an API whose identifier is the server URI and enable the "resource parameter compatibility profile" (otherwise Auth0 ignores `resource`). The issuer ends with `/`: write it exactly so, in the metadata and in the validator. Roles come from a namespaced custom claim added by an Action.
- **Microsoft Entra ID**: set the application's Application ID URI to the server URI and `accessTokenAcceptedVersion` to 2 (v1 tokens carry another issuer). Entra has no dynamic client registration: the MCP client needs a pre-registered app. Roles: `roles`; scopes: `scp`.
- **Google**: Google access tokens are opaque and carry the OAuth client ID as audience; Google ignores `resource`. Use `MCPGoogleValidator` with the client IDs you create in the Google Cloud console, put `https://accounts.google.com` in the metadata, require the `email` scope and restrict the accounts with `AllowedDomains`/`AllowedEmails`: without them any Google account is accepted. Google has no dynamic client registration either: the MCP client is given that client ID and secret.

Auth0, Entra ID and a valid Google token were not run by the library's suites; Keycloak, the Google `tokeninfo` endpoint (with an unknown token) and a fake IdP were.

## Protecting the endpoint

Two layers.

**The endpoint's own rules, always on.** A request that carries an `Origin` not listed in `TMCPServer.Instance.AllowedOrigins` gets 403 (the protocol asks the server to validate it; the default list is empty, and native clients send no `Origin`). Only a `POST` is executed: a `GET /mcp` gets 405 with `Allow: POST, DELETE`, and the `Origin` rule holds also for a body that is not JSON (403, not a parse error). Both are checked before the body is read, through the JSON-RPC `OnBeforeParseHook` of DMVCFramework after 3.5.0 rc12; with rc12 the publisher answers a `GET /mcp` itself with 200 and an "Invalid Request" error, and a body that is not JSON with -32700, running nothing in either case. For a clean 405 on those routes mount `AllowedMethodsHTTPFilter`. A refusal is logged as a warning that names the refused `Origin` (or verb), never as an error.

**Authentication and the rest, optional.** They are the DMVC request guards of `MVCFramework.Filters`, registered with `AEngine.Use` before `PublishObject` and before any classic middleware, all given the same path:

```pascal
uses MVCFramework.Filters, MVCFramework.MCP.Types;

TMCPServer.Instance.AllowedOrigins := ['http://localhost:5173'];   // only if a browser page must call it
AEngine.Use(BearerAuthHTTPFilter(StaticBearerTokens([TPair<string, string>.Create('cli', LToken)]), MCP_ENDPOINT));
AEngine.Use(AllowedMethodsHTTPFilter([httpPOST, httpDELETE], MCP_ENDPOINT));
```

A private server on localhost with no token can run `AllowedHostHTTPFilter([], MCP_ENDPOINT)` instead of the bearer filter (403 unless the `Host` is `localhost`, `127.0.0.1` or `[::1]`: it stops DNS rebinding), or no filter at all. `AllowedMethodsHTTPFilter` limits the publisher's own `GET <path>`, `/describe` and `/proxy`, which never reach the endpoint. A static token or a JWT issued by the server itself (`BearerAuthHTTPFilter` with a validator, see `JWTBearerValidator` in `tests/testproject/TestAuthHandlerU.pas`) is fine for a private server or a known client; a standard MCP client cannot discover how to obtain such a token. For a remote server use [Authorization](#authorization-oauth-21-for-remote-servers).

**Engine path prefix.** The path given to every filter is the full routed path: under the prefix `/api`, `/api/mcp`, not `/mcp`. Use one constant everywhere. A filter given another path matches nothing and fails silently open: `POST /api/mcp`, the session `DELETE` and the catalogue at `GET /api/mcp/describe` are then served without a token. Nothing backs the filters up.

**Endpoint on another path, several servers under one host.** The endpoint can be published on any path (`/mysql`, `/postgresql` behind one host or reverse proxy). `TMCPSessionController` has `/mcp` as its own path: register it on the endpoint's path, or the session `DELETE` never reaches it, and give the filters the same path:

```pascal
AEngine.AddController(TMCPSessionController, LPath);
AEngine.PublishObject(function: TObject begin Result := TMCPServer.Instance.CreatePublishedEndpoint end, LPath);
```

One process has one registry of tools (`TMCPServer.Instance`): servers with different tools are separate processes. The sample reads the path from `mcp.path` and the listening address from `dmvc.server.address` in `sample/bin/.env`; the address defaults to `localhost`, so the sample, which has no authentication, is not reachable from the network (`0.0.0.0` listens on every interface).

Providers read the request through `Context` (the `TWebContext`: `LoggedUser`, `Session`, headers), `HasContext` and `Transport`; on stdio there is no context and reading `Context` raises `EMCPContextNotAvailable`.

## Testing ✅

   Tested by seven compliance suites: a Python HTTP suite (210 cases), a Python stdio suite (169 cases), a Python suite for the 2026-07-28 era (73 cases, over HTTP and stdio), a Python authorization suite (75 cases over HTTP, 74 over HTTPS: the Protected Resource Metadata, the 401/403 challenges, JWT, introspection and Google validation against a fake IdP; `--google-live` adds the real Google `tokeninfo`; with Docker running, `tests/test_mcp_oauth_idp.py` walks the whole flow of a standard client against a real OpenID Connect provider (mock-oauth2-server, 11 cases over HTTP and HTTPS) and `tests/test_mcp_oauth_keycloak.py` against Keycloak 26.7 (11 cases, run by `run_all.bat` when `MCP_TEST_KEYCLOAK=1`); the containers are pinned by digest, bound to 127.0.0.1, given no capabilities and always removed, and the suites are skipped without Docker), a Python security suite (234 cases: the REST-to-MCP bridge filters, the endpoint's own rules and the DMVC request guards, the caller identity and a JWT middleware in front of `/mcp`; it starts the test server itself, once per configuration), a `TMCPClient` suite (21 Delphi cases, run over HTTP and stdio, in the legacy, modern and auto eras; 23 over HTTP in the legacy era, with the recovery of a session the server no longer knows), and a `TMCPOpenAIAgent` suite (32 Delphi cases driving the agent loop, and the SSE stream reassembly, against an embedded fake LLM). The stdio suite also runs against any other stdio MCP server with `--server-independent` (70 cases against the test server; it skips the cases that name a tool, resource or prompt of the library's own test server). `tests\build_all.bat` also builds the sample and every quickstart, and compiles the unit written by the bridge code generator. See the [documentation](https://www.danieleteti.it/mcp-server-delphi/) for how to build and run them.

   ## Requirements

   - Delphi 11+ (Alexandria) or later
   - DMVCFramework master of 2026-12-04 (`a76a5573`) or later, until the release after 3.5.0 rc12. Earlier versions lack two fixes the library relies on: without them the JWT validator gets a JWKS client that can use freed memory and drops its cached keys when the identity provider is down, and the endpoint's `Origin` / verb check runs only after the body is parsed (`GET /mcp` gets 200, a body that is not JSON gets -32700).
   - For HTTPS and the token validators: TaurusTLS and the OpenSSL 3.x libraries (on Windows 64-bit: `libcrypto-3-x64.dll`, `libssl-3-x64.dll`). The test projects build for Win64.

   ## License

   Apache License 2.0 — see [LICENSE](LICENSE).

   ## Links

   - 📖 **[Official Documentation & Full Guide](https://www.danieleteti.it/mcp-server-delphi/)** ← start here
   - [Model Context Protocol Specification](https://modelcontextprotocol.io/specification/2026-07-28)
   - [DMVCFramework](https://github.com/danieleteti/delphimvcframework)
   - [Issue Tracker](https://github.com/danieleteti/delphimvcframework/issues)

---

   Built with ❤️ by Daniele Teti
