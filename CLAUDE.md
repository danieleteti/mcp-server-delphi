# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MCP (Model Context Protocol) Server for DMVCFramework, using the idiomatic `PublishObject` JSON-RPC pattern. Allows DMVCFramework applications to expose MCP tools, resources, and prompts via the `/mcp` endpoint.

- **Language:** Object Pascal (Delphi 11+)
- **Protocol:** MCP 2026-07-28 and 2025-03-26 (dual-era, the request decides; see README "Protocol conformance")
- **License:** Apache 2.0

## Build

```bash
# Compile the sample application (requires Delphi compiler)
dcc64.exe sample/MCPServerSample.dpr -Esample/bin

# Compile the test server
dcc64.exe tests/testproject/MCPServerUnitTest.dpr -Etests/testproject/bin
```

The project files can also be opened and built directly in the Delphi IDE.

## Tests

```bash
tests\build_all.bat   # builds testproject, clientproject, agentproject, the logorder probe, the sample, every quickstart and tests/codegencheck (the unit written by quickstart_codegen must compile) (Win64 Debug; set BDS to override the RAD Studio path). The projects need DMVCFramework master a76a5573 or later (earlier versions lack the JWKS client fix and the pre-parse hook for the Origin/verb check) (`AEngine.Use`, `*HTTPFilter`); HTTPS and the OAuth validators load the 64-bit OpenSSL 3 DLLs (`libcrypto-3-x64.dll`, `libssl-3-x64.dll`)
tests\run_all.bat     # starts the test server, then runs every suite and propagates the first failure
```

Seven suites run: the Python HTTP compliance suite, the Python stdio suite, the Python security suite, the Python authorization suite (`tests/test_mcp_oauth.py`, run over HTTP and HTTPS), the Delphi `TMCPClient` suite over HTTP and over stdio, and the `TMCPOpenAIAgent` suite driven by an embedded fake LLM.

Last counts: HTTP 210, stdio 169, 2026-07-28 era 73 (HTTP + stdio, `tests/test_mcp_modern.py`), security 234, authorization 75 (HTTP) and 74 (HTTPS), real IdP 11 (HTTP and HTTPS), Keycloak 11, `TMCPClient` 21 each over HTTP and stdio and in the legacy, modern (`--era modern`) and auto eras (23 over HTTP in the legacy era: the session recovery after a 404), agent 32.

The security suite (`tests/test_mcp_security.py`) starts the test server itself, on port 8086, once per configuration. The configuration is chosen with flags read by `tests/testproject/TestFlagsU.pas` (`--auth-token`, `--jwt`, `--jwt-lax`, `--auth-elsewhere`, `--guard-path`, `--mcp-path` (the endpoint, the session controller and the guards on another path), `--bridge-*`, ...).

The stdio suite has a subset for any stdio MCP server: `python tests/test_mcp_server_stdio.py --cmd "<server command>" --server-independent`. It runs the handshake, framing, error-code and list cases and skips every case that names a tool, resource or prompt of the library's own test server (70 cases against the test server, 34 against `tests/logorder/bin/LogOrderProbe.exe`). A case that names a tool, resource or prompt must stay out of that subset.

The authorization suite (`tests/test_mcp_oauth.py`) runs a fake identity provider in-process on port 8099 (OpenID discovery reachable only at the third well-known form, so the MCP discovery order is checked; JWKS with an RSA and an EC key; RFC 7662 introspection; a Google-style `tokeninfo`) and starts the test server on port 8087 with `--oauth-*` flags. `--https` runs it over TLS with the sample certificate; `--google-live` adds a call to the real Google `tokeninfo` with an unknown token. Two suites use a real identity provider in Docker, started and removed by the suite itself through `tests/idp_docker.py` (image pinned by digest, a free port on 127.0.0.1 only, `--cap-drop ALL`, `no-new-privileges`, memory and process limits, label `mcp-server-delphi.test-idp`; containers left by a killed run are removed by the next one). Without Docker they print SKIPPED and exit 0; `--require-docker` makes that a failure. `tests/test_mcp_oauth_idp.py` uses mock-oauth2-server (starts in about 2 s; no login page; `aud` = the `resource` of the token request) and walks the flow of a standard MCP client: 401, `resource_metadata`, metadata, PKCE S256 with `resource`, token, tools, the refusals, and a token still accepted once the IdP is down. Its ID token carries the claims of the access token, so the ID token case is Keycloak's. `tests/test_mcp_oauth_keycloak.py` imports a realm written for the run (random passwords and secret, no admin) into Keycloak 26.7 with `--features=resource-indicators` and walks the same flow with a real login over HTTPS; `run_all.bat` runs it only with `MCP_TEST_KEYCLOAK=1` (about 25 s). The test server started by the authorization suites is tied to the Python process by a Windows job object, so it dies with it even on a hard kill, and a suite refuses to start when port 8087 is already in use.

`tests/logorder/` is a probe program with two tools, one of them with a dot in its name, built by `build_all.bat`. It registers a provider unit before any logging unit; the stdio suite checks that registration (the dotted name included) writes nothing to stdout.

The agent suite additionally contains a **live provider suite** that talks to a real OpenAI-compatible endpoint. It is skipped unless a key is present, so the default run stays offline and free:

```bash
set OPENROUTER_API_KEY=sk-or-...
tests\run_all.bat
rem or, directly: MCPAgentTest.exe --api-key <key> [--llm-base-url <url>] [--model <id>]
```

It covers what a fake LLM cannot: that a real provider accepts the generated `inputSchema`, dispatches the tools, streams SSE into `OnContentDelta`, still reports usage on a streamed run, and reads a `TMCPDataSetFormat.Table` result correctly. Run it after touching tool descriptors, the agent loop or the tool-name generation - a fake server accepts payloads that Anthropic, OpenAI, Azure and Bedrock reject outright.

## Architecture

### Core Library (`Sources/`)

The library follows an **attribute-driven, RTTI-based discovery** pattern with DMVCFramework's `PublishObject` for JSON-RPC dispatch:

- **MVCFramework.MCP.Server.pas** — Contains `TMCPServer` (shared registry, created once at startup, scans providers via RTTI) and `TMCPEndpoint` (published object, created per request via `PublishObject` factory). MCP method names with `/` are stripped in `OnBeforeRoutingHook` (e.g. `tools/list` → `ToolsList`).
- **Protection of the endpoint** — two layers. The endpoint (`TMCPEndpoint`, `TMCPSessionController`) applies the protocol rules itself, always, whatever filters are mounted: a request that carries an `Origin` not listed in `TMCPServer.Instance.AllowedOrigins` gets 403 (default: none listed; native clients send no `Origin`), and only a `POST` is executed (`GET /mcp` gets 405 with `Allow: POST, DELETE`; the session controller refuses a `DELETE` with a foreign `Origin`). Origin and verb are checked in `OnBeforeParseHook`, before the body is read (DMVCFramework after 3.5.0 rc12), so a body that is not JSON gets the same 403; with rc12 the publisher answers a `GET` with 200 "Invalid Request" and a non-JSON body with -32700, running nothing. Authentication and the rest are the optional DMVC request guards of `MVCFramework.Filters`, registered with `AEngine.Use` before `PublishObject` and before any classic middleware, each given the same path: `BearerAuthHTTPFilter(StaticBearerTokens([...]), path)` (401 with `WWW-Authenticate: Bearer`; each token has a name, which becomes `LoggedUser.UserName`), `AllowedHostHTTPFilter` (403 unless `localhost`, `127.0.0.1`, `[::1]` or a declared host; for a server without authentication), `AllowedMethodsHTTPFilter([httpPOST, httpDELETE], path)` (405 for the publisher's own `GET <path>`, `/describe` and `/proxy`, which never reach the endpoint's hook). No filter is required: a private server may run with none. There is no "vetted" mark and no fail-closed: what the filters let through is executed. `StaticBearerTokens` refuses a token that is empty or has leading or trailing whitespace. `MCPGuard` (0.9.0) and `MCPEndpoint` no longer exist.
- **MVCFramework.MCP.Auth.pas / MVCFramework.MCP.Auth.Validators.pas** — MCP Authorization (2026-07-28): the server as an OAuth 2.1 resource server. `MCPProtectedResourceFilter(TMCPProtectedResource, IMCPTokenValidator)`, registered with `AEngine.Use` like the other guards, serves the Protected Resource Metadata (RFC 9728, root and path-suffixed well-known URIs, no token needed), answers `401` with `WWW-Authenticate: Bearer resource_metadata="...", scope="..."` (`error="invalid_token"` when a token was sent), `403` `insufficient_scope`, reads the token only from the header, and fills `LoggedUser` (`UserName`, `Roles`, `Realm` = issuer, `CustomData['scope']`). Validators: `MCPJWTValidator` (JWKS from the metadata discovered in the MCP order; `iss`, `aud` = the resource, `exp`, `nbf`; asymmetric algorithms only; an unknown `kid` refetches the JWKS at most every 10 s), `MCPIntrospectionValidator` (RFC 7662, cached), `MCPGoogleValidator` (`tokeninfo` by POST; `aud`/`azp` among the OAuth client IDs, since Google ignores `resource`; e-mail domain or address allow-lists). The Validators unit needs TaurusTLS; `MVCFramework.MCP.Auth` does not. Keycloak answers introspection only to a client in `aud`: with Keycloak and resource indicators use the JWT validator. The user name defaults to `sub` (`UserClaims` adds others). The test server turns it on with `--oauth-resource` (see `EngineConfigU.pas`; `--oauth-user-claim` is repeatable).
- **MVCFramework.MCP.Attributes.pas** — Custom attributes: `MCPToolAttribute` and `MCPParamAttribute` (placed on parameters) for tools, `MCPResourceAttribute`, `MCPPromptAttribute`, `MCPPromptArgAttribute`. Parameter presence is expressed via `TMCPParamPresence = (Required, Optional)` (scoped enum, `{$SCOPEDENUMS ON}`) — the second argument of `[MCPParam]` and `[MCPPromptArg]`, defaulting to `Required` and `Optional` respectively.
- **MVCFramework.MCP.Session.pas** — Thread-safe in-memory session manager with 30-minute timeout using `TCriticalSection`. Over HTTP (legacy era) a request other than `initialize` without `Mcp-Session-Id` gets 400, one with an unknown, deleted or expired session 404 (Streamable HTTP, 2025-03-26), both with the JSON-RPC error -32001.
- **MVCFramework.MCP.ToolProvider.pas / MVCFramework.MCP.ResourceProvider.pas / MVCFramework.MCP.PromptProvider.pas** — Base classes and result record types. Result types use factory methods (`TMCPToolResult.Text()`, `.Error()`, `.JSON()`, `.Image()`). `FromDataSet` takes an optional `TMCPDataSetFormat`: `Json` (default, one JSON object per row) or `Table` (pipe-separated, header written once). Prefer `Table` for anything a model reads — a tool result is re-sent on every later turn of the run, so repeating the field names on every row is paid for once per turn.
- **MVCFramework.MCP.Types.pas** — Protocol constants and capability records.

### Operational limits of the endpoint protection

- **Browser clients.** A real browser preflight (`OPTIONS`) carries `Origin` and no `Authorization`: it gets 401 when a token is configured, 403 when the origin is not listed and 404 or 405 otherwise. A cross-origin browser client therefore cannot pass its preflight: browser-based MCP clients are not supported.
- **The path given to the filters is the routed path, engine path prefix included** (`PublishObject(..., '/mcp')` under the prefix `/api` is `/api/mcp`). Use one constant for every filter. A filter given another path matches nothing and fails silently open: under `/api`, filters on `/mcp` leave `POST /api/mcp` (`tools/call` included), the session `DELETE` and `GET /api/mcp/describe` and `/proxy` (the catalogue of published methods) served without a token. The endpoint's own rules (`Origin`, verb) still apply. `tests/test_mcp_security.py` documents this opening.
- **Nothing backs up the filters.** A server with no authentication mounted, or with a JWT middleware whose handler does not require authentication for the MCP classes, serves every request. `--jwt-lax` and the "nothing authenticates" cases of the security suite document it.
- **Hosts.** The library's own suites run on Indy Direct and, for the security suite, on HTTP.sys (`--server-flag=--httpsys`; HTTP.sys itself refuses some requests with 400 before any filter, and the suite accepts that only for the cases it lists). WebBroker was not run by the library's suites.
- **JWT in front of `/mcp`.** Use the generic bearer filter with a validator that checks the token, so the check is by path and no handler has to know the MCP classes: `AEngine.Use(BearerAuthHTTPFilter(JWTBearerValidator(LSecret, LChecks), '/mcp'))`. `JWTBearerValidator` is in `tests/testproject/TestAuthHandlerU.pas`: one `TJWT` per call (it is not thread-safe), the claims to check named explicitly (`TJWT` is not told by the filter), a token with no `username` claim refused, the roles read from the comma-joined `roles` claim. `TJWT` refuses a token whose `alg` differs from the signer's (`alg=none` included; the security suite forges them). The JWT middleware is then only the `/login` that issues the tokens, with a handler that requires nothing:

```pascal
AEngine.Use(BearerAuthHTTPFilter(JWTBearerValidator(LSecret, LChecks), MCP_ENDPOINT));
AEngine.Use(AllowedMethodsHTTPFilter([httpPOST, httpDELETE], MCP_ENDPOINT));
AEngine.AddMiddleware(TMVCJWTAuthenticationMiddleware.Create(
  TLoginOnlyHandler.Create, LClaimsSetup, LSecret, '/login', LChecks, 300));
```

### Request context

`TMCPToolProvider`, `TMCPResourceProvider` and `TMCPPromptProvider` derive from `TMCPProviderBase` (`MVCFramework.MCP.Types.pas`): `Context` is the `TWebContext` of the request (`LoggedUser`, `Session`, headers, `Data`), `HasContext` says whether there is one, and `Transport` is `Http` or `Stdio`. The request handler binds them on each per-call provider instance. Over HTTP the user and roles come from `Context.LoggedUser` (the bearer filter's token name, or the JWT's user and roles). On stdio there is no context: reading `Context` raises `EMCPContextNotAvailable` (it explains why) instead of returning `nil`; check `HasContext` first. The shared bridge provider does not get a context. `TMCPCaller` no longer exists.

### REST-to-MCP bridge

`MVCFramework.MCP.Bridge.pas` turns the routes of a `TMVCEngine` into MCP tools: `TMCPServer.Instance.RegisterFromEngine(AEngine, ABaseURL[, AOptions])`. Each call to a tool is an HTTP request to `ABaseURL` made by the library.

- `TMCPBridgeOptions` narrows what is exposed. Applied in this order: `OnlyControllers([...])`, `ExcludeMethods([...])`, `ExcludePath(regex)`. `Header(name, value)` adds a header to every bridged call (an API key, for instance).
- `ExcludePath` is matched against the path built from the controller and action `MVCPath` attributes only. It does not include the engine's path prefix or a custom URL segment given at `AddController`: with the prefix `/api`, `.ExcludePath('^/api/admin/')` excludes nothing; write `'^/admin/'`.
- The bridge does not forward the identity of the MCP caller: every MCP caller acts on the API with the fixed `Header(...)` credential.
- The scanner keeps every verb of an action.
- Never exposed, whatever the options: the system controller, the JSON-RPC publisher (the MCP endpoint itself) and `TMCPSessionController`.
- A second registration for the same base URL is ignored (hosts that build one engine per worker call the configuration procedure more than once). The check, the scan and the registration run under one monitor on the server instance, so two threads registering together (WebBroker runs the configuration procedure on request threads) register once. The test server's `--bridge-concurrent N` flag registers from N threads at once.
- Bridged calls reach the API from loopback. A protection of the API based on the client address does not apply to MCP callers: the API sees the loopback address for all of them. `https` base URLs work only with a certificate the machine trusts.

### Provider Pattern

To add MCP capabilities, create a class extending `TMCPToolProvider`, decorate methods with `[MCPTool]` and parameters with `[MCPParam]`, and register via `TMCPServer.RegisterToolProvider()`. See `Sample/MyToolsU.pas` for examples.

### Sample Application (`sample/`)

Organized like a DMVCFramework wizard-generated project (BootConfigU + EngineConfigU + slim .dpr):

- **MCPServerSample.dpr** — Console entry point. Calls `Boot`, then runs HTTP (Indy Direct) or stdio transport based on `--transport`.
- **BootConfigU.pas** — `Boot` configures dotEnv + LoggerPro + profiler. Picks `loggerpro.json` (console + file) or `loggerpro.stdio.json` (file only) via `MCPTransportIsStdio`.
- **EngineConfigU.pas** — `ConfigureEngine` adds `TMCPSessionController` and publishes the MCP endpoint via `PublishObject`, both on `MCPPath` (`.env` `mcp.path`, default `/mcp`). `TMCPSessionController`'s own path is `/mcp`: an endpoint elsewhere registers it with `AddController(TMCPSessionController, LPath)`, or the session `DELETE` never reaches it.
- **MyToolsU.pas** — Example tools: `reverse_string`, `string_length`, `echo`.
- **bin/loggerpro.json, bin/loggerpro.stdio.json** — LoggerPro appender configs.

The engine is built with `TMVCEngine.Create(AConfigAction)` then wrapped by `TMVCServerFactory.CreateIndyDirect`. HTTPS is opt-in through `TaurusTLSIndyConfigurator`. No WebBroker / TWebModule.

### HTTP transport

All HTTP/HTTPS samples and the test server run on DMVCFramework's Indy Direct backend. There is no `TWebModule` / `Web.WebBroker` / `TIdHTTPWebBrokerBridge` in the uses chain: the engine owns the request pipeline. To enable HTTPS on a server, add `MVCFramework.Server.HTTPS.TaurusTLS` to the uses clause, then:

```pascal
LServer.HTTPSConfigurator := TaurusTLSIndyConfigurator();
LServer.UseHTTPS := True;
LServer.CertFile := '...';
LServer.KeyFile  := '...';
LServer.CertPassword := '...';
LServer.Listen(APort);
```

### stdio transport

`MVCFramework.MCP.Stdio.pas` (`TMCPStdioTransport`) is the line-delimited JSON-RPC transport used when an MCP client (Claude Desktop, Claude Code, MCP Inspector) launches the server as a child process. `Run` blocks reading stdin until EOF, then exits — that is the correct lifecycle, not a bug.

Two invariants keep it stable, and both must be preserved:

- **stdout is UTF-8, LF-framed, and reserved for JSON-RPC only.** `Run` calls `SetTextCodePage(Input/Output, CP_UTF8)` at startup: without it, Windows text-mode `ReadLn`/`WriteLn` use the console/ANSI code page, so any non-ASCII byte (accented text, `€`, emoji, CJK) is emitted as e.g. Windows-1252 and the UTF-8 client rejects it with an invalid-continuation-byte error. All-ASCII payloads still work, so the defect is latent — regression-guarded by `test_utf8_roundtrip` in `tests/test_mcp_server_stdio.py`. All responses go through the private `WriteResponse`, which appends a single LF (`#10`) rather than `WriteLn`'s platform CRLF. Never `Write`/`WriteLn` to stdout from tool/provider code, and let no unhandled exception print there — a single stray byte breaks the client.
- **Logs never touch stdout.** Registration no longer logs: `TMCPServer` writes one summary of the registry when a transport starts (the first HTTP request, or `Run` of the stdio transport; `AddSummaryLine` adds lines to it), so the position of provider units in the `uses` clause does not matter. Warnings found while registering (a tool name outside `[A-Za-z0-9_-]`) are collected and written by the same summary, at warning level; `AddSummaryLine` and the summary are safe against each other across threads. The console logger still has to be off in stdio mode: `TransportConf` and `StdioOnly` are still the way to switch it off. Stdio-only servers include `MVCFramework.MCP.StdioOnly`, which unconditionally disables the console logger; dual-transport servers use `MVCFramework.MCP.TransportConf`, which leaves it on for HTTP mode. A dual-transport server whose default is stdio calls `MCPDefaultTransportStdio` (same unit) as the first statement of its `.dpr`: from then on `MCPTransportIsStdio` is True unless the command line says `--transport http`, and a start with no `--transport` at all writes one line on stderr saying so. Diagnostics go to stderr/file via LoggerPro.

stdio does not use the session manager — `Run` calls `HandleRequest` directly, so `Mcp-Session-Id` and the whole session/timeout machinery are HTTP-only.

**What a provider may rely on in stdio:** nothing the HTTP pipeline sets up — no engine, no middleware, no filter, no request context. A provider that needs a database connection, or anything a middleware gives it over HTTP, acquires it itself. `HasContext` is False (reading `Context` raises `EMCPContextNotAvailable`); `Transport` is `Stdio`.

### Test Application (`tests/testproject/`)

Same wizard-style layout as `sample/` (BootConfigU + EngineConfigU + slim .dpr).

- **MCPServerUnitTest.dpr** — Test server with comprehensive providers.
- **BootConfigU.pas / EngineConfigU.pas** — Boot + engine wiring (conformance providers registered via unit `initialization` sections).
- **MCPTestToolsU.pas** — 21 tools (36 in `tools/list` with the conformance and bridge providers) exercising all `TMCPToolResult` factory methods and parameter types, including both `FromDataSet` wire formats (`get_dataset_json` / `get_dataset_table`) and `whoami`, which returns the caller as `transport|user|roles`.
- **MCPTestResourcesU.pas** — 6 resources (text, blob, two templated, and `caller://whoami`, which returns the caller like `whoami`).
- **MCPTestPromptsU.pas** — 4 prompts with required/optional arguments (`whoami` returns the caller).
- **MCPConformanceProvidersU.pas** — Conformance providers registering tools, resources, and prompts.
- **TestFlagsU.pas / TestAuthHandlerU.pas** — Command-line flags that switch the DMVC request guards (`--auth-token`, `--allowed-host`, `--allowed-origin`, `--guard-path`, `--no-guard`), the bridge options and the JWT filter on (`--jwt`; `--jwt-lax` leaves it out), the `JWTBearerValidator` and the login-only handler used by `--jwt`.

## Configuration

Environment variables in `Sample/bin/.env`: `dmvc.server.port`, `dmvc.server.address` (listening address, default `localhost`; `0.0.0.0` = every interface), `mcp.path` (endpoint path, default `/mcp`), `https.enabled`, `https.cert.*`, other `dmvc.*` settings.

## Conventions

- Delphi naming: `T`-prefixed classes, `F`-prefixed fields, `I`-prefixed interfaces
- Session header: `Mcp-Session-Id`
- Logging via `MVCFramework.Logger` (`LogI`, `LogE`, `LogW`)
- Optional JSON-RPC params use `[MVCJSONRPCOptional]` attribute on method parameters
