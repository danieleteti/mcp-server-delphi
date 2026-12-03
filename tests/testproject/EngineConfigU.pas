// ***************************************************************************
//
// MCP Server for Delphi and Delphi MVC Framework - Test Server
//
// Copyright (c) 2025-2026 Daniele Teti
//
// https://github.com/danieleteti/mcp-server-delphi
//
// Licensed under the Apache License, Version 2.0 (the "License");
//
// ***************************************************************************

unit EngineConfigU;

interface

uses
  MVCFramework;

procedure ConfigureEngine(AEngine: TMVCEngine);

implementation

uses
  System.SysUtils, System.Classes, System.SyncObjs, System.Generics.Collections,
  TestFlagsU,
  TestAuthHandlerU,
  MVCFramework.JWT,
  MVCFramework.Middleware.JWT,
  System.TypInfo,
  MVCFramework.Commons,
  MVCFramework.MinimalAPI,
  MVCFramework.Filters,
  MVCFramework.MCP.Types,
  MVCFramework.MCP.Server,
  MVCFramework.MCP.Bridge,
  MVCFramework.MCP.Auth,
  MVCFramework.MCP.Auth.Validators,
  // Test provider units self-register in their initialization sections.
  // Just listing them here is enough to activate the providers.
  MCPTestToolsU,
  MCPTestResourcesU,
  MCPTestPromptsU,
  MCPConformanceProvidersU,
  MCPBridgeTestControllerU;

function BridgeOptionsFromFlags: TMCPBridgeOptions;
var
  LValue: string;
  LMethods: TMVCHTTPMethods;
begin
  Result := TMCPBridgeOptions.Create;
  LMethods := [];
  for LValue in FlagValues('--bridge-exclude-methods') do
    Include(LMethods, TMVCHTTPMethodType(GetEnumValue(TypeInfo(TMVCHTTPMethodType), 'http' + LValue.ToUpper)));
  if LMethods <> [] then
    Result := Result.ExcludeMethods(LMethods);
  for LValue in FlagValues('--bridge-exclude-path') do
    Result := Result.ExcludePath(LValue);
  for LValue in FlagValues('--bridge-header') do
    Result := Result.Header(LValue.Substring(0, LValue.IndexOf('=')),
      LValue.Substring(LValue.IndexOf('=') + 1));
  for LValue in FlagValues('--bridge-only') do
    if SameText(LValue, 'TMCPBridgeOtherController') then
      Result := Result.OnlyControllers([TMCPBridgeOtherController])
    else
      Result := Result.OnlyControllers([TMCPBridgeTestController]);
end;

function BridgeThread(AEngine: TMVCEngine; const ABaseURL: string; AGate: TEvent;
  var AError: string): TThread;
var
  LErrorRef: PString;
begin
  LErrorRef := @AError;
  Result := TThread.CreateAnonymousThread(
    procedure
    begin
      AGate.WaitFor(INFINITE);
      try
        TMCPServer.Instance.RegisterFromEngine(AEngine, ABaseURL, BridgeOptionsFromFlags);
      except
        on E: Exception do
          LErrorRef^ := E.ClassName + ': ' + E.Message;
      end;
    end);
  Result.FreeOnTerminate := False;
end;

// Test only: the bridge registered from N threads at once (the WebBroker host
// runs the configuration procedure on request threads). Waits for all of them;
// if one raised, the first exception is raised again so the server fails to start.
procedure RegisterBridgeConcurrently(AEngine: TMVCEngine; ACount: Integer);
var
  LThreads: array of TThread;
  LErrors: array of string;
  LGate: TEvent;
  LBaseURL: string;
  I: Integer;
begin
  LBaseURL := 'http://localhost:' + FlagValue('--port', '8080');
  SetLength(LThreads, ACount);
  SetLength(LErrors, ACount);
  LGate := TEvent.Create(nil, True, False, '');
  try
    for I := 0 to ACount - 1 do
      LThreads[I] := BridgeThread(AEngine, LBaseURL, LGate, LErrors[I]);
    for I := 0 to ACount - 1 do
      LThreads[I].Start;
    LGate.SetEvent;
    for I := 0 to ACount - 1 do
      LThreads[I].WaitFor;
  finally
    for I := 0 to ACount - 1 do
      LThreads[I].Free;
    LGate.Free;
  end;
  for I := 0 to ACount - 1 do
    if LErrors[I] <> '' then
      raise Exception.Create('concurrent bridge registration failed: ' + LErrors[I]);
end;

// The DMVC request guards the flags describe: bearer token (401), or the Host
// check when nothing authenticates (403), then the verbs (405). Origin and verb are the endpoint's own
// (TMCPServer.AllowedOrigins), set from --allowed-origin whatever the guards.
// MCP Authorization (OAuth 2.1 resource server): --oauth-resource <canonical URI>
// turns it on, in place of the other authentication guards.
//   --oauth-mode jwt (default) | introspect | google
//   --oauth-issuer <iss>            authorization server (and iss for jwt/introspect)
//   --oauth-jwks-uri <url>          jwt: skip the metadata discovery
//   --oauth-audience <aud>          default: the resource
//   --oauth-roles-claim <path>      default: roles
//   --oauth-required-scope <scope>  repeatable
//   --oauth-introspect-url, --oauth-client-id, --oauth-client-secret
//   --oauth-google-client-id <id>   repeatable; --oauth-google-domain <domain> repeatable;
//   --oauth-tokeninfo-url <url>     google: a fake tokeninfo for the tests
function OAuthValidatorFromFlags(const AResource: string): IMCPTokenValidator;
var
  LMode, LAudience: string;
  LJWT: TMCPJWTValidation;
  LIntro: TMCPIntrospection;
  LGoogle: TMCPGoogleValidation;
begin
  LMode := FlagValue('--oauth-mode', 'jwt');
  LAudience := FlagValue('--oauth-audience', AResource);
  if SameText(LMode, 'google') then
  begin
    LGoogle := TMCPGoogleValidation.Create(FlagValues('--oauth-google-client-id'));
    LGoogle.AllowedDomains := FlagValues('--oauth-google-domain');
    if FlagPresent('--oauth-tokeninfo-url') then
      LGoogle.TokenInfoURL := FlagValue('--oauth-tokeninfo-url');
    Exit(MCPGoogleValidator(LGoogle));
  end;
  if SameText(LMode, 'introspect') then
  begin
    LIntro := TMCPIntrospection.Create(FlagValue('--oauth-introspect-url'),
      FlagValue('--oauth-client-id'), FlagValue('--oauth-client-secret'), LAudience);
    LIntro.Issuer := FlagValue('--oauth-issuer');
    LIntro.RolesClaim := FlagValue('--oauth-roles-claim', 'roles');
    LIntro.UserClaims := FlagValues('--oauth-user-claim');
    Exit(MCPIntrospectionValidator(LIntro));
  end;
  LJWT := TMCPJWTValidation.Create(FlagValue('--oauth-issuer'), LAudience);
  LJWT.JWKSURI := FlagValue('--oauth-jwks-uri');
  LJWT.RolesClaim := FlagValue('--oauth-roles-claim', 'roles');
  LJWT.UserClaims := FlagValues('--oauth-user-claim');
  Result := MCPJWTValidator(LJWT);
end;

procedure MountOAuth(AEngine: TMVCEngine; const APath: string);
var
  LResource: TMCPProtectedResource;
  LIssuer: string;
begin
  LIssuer := FlagValue('--oauth-issuer');
  if (LIssuer = '') and SameText(FlagValue('--oauth-mode', 'jwt'), 'google') then
    LIssuer := GOOGLE_ISSUER;
  LResource := TMCPProtectedResource.Create(FlagValue('--oauth-resource'), [LIssuer], APath);
  LResource.ResourceName := 'MCP test server';
  if FlagPresent('--oauth-required-scope') then
    LResource := LResource.WithScopes(FlagValues('--oauth-required-scope'));
  AEngine.Use(MCPProtectedResourceFilter(LResource, OAuthValidatorFromFlags(LResource.Resource)));
end;

// --mcp-path: the endpoint elsewhere than /mcp (several servers behind one host)
function EndpointPath: string;
begin
  Result := FlagValue('--mcp-path', MCP_ENDPOINT);
end;

procedure MountGuards(AEngine: TMVCEngine);
var
  LPath, LValue: string;
  LTokens: TArray<TPair<string, string>>;
  LChecks: TJWTCheckableClaims;
begin
  LPath := EndpointPath;
  if FlagPresent('--guard-path') then
    LPath := FlagValue('--guard-path', '');
  for LValue in FlagValues('--auth-token') do
    if LValue.Contains('=') then
      LTokens := LTokens + [TPair<string, string>.Create(
        LValue.Substring(0, LValue.IndexOf('=')), LValue.Substring(LValue.IndexOf('=') + 1))]
    else
      LTokens := LTokens + [TPair<string, string>.Create('test-client', LValue)];
  if FlagPresent('--oauth-resource') then
    MountOAuth(AEngine, LPath)
  else if Length(LTokens) > 0 then
    AEngine.Use(BearerAuthHTTPFilter(StaticBearerTokens(LTokens), LPath))
  else if FlagPresent('--jwt') and not FlagPresent('--jwt-lax') then
  begin
    LChecks := [TJWTCheckableClaim.ExpirationTime, TJWTCheckableClaim.NotBefore];
    if not FlagPresent('--jwt-no-iat') then
      Include(LChecks, TJWTCheckableClaim.IssuedAt);
    AEngine.Use(BearerAuthHTTPFilter(JWTBearerValidator(TEST_JWT_SECRET, LChecks), LPath));
  end
  else if not (FlagPresent('--jwt') or FlagPresent('--auth-elsewhere')) then
    AEngine.Use(AllowedHostHTTPFilter(FlagValues('--allowed-host'), LPath));
  // GET <path>/describe and /proxy of the JSON-RPC publisher never reach the
  // endpoint's hook: only a filter limits them.
  AEngine.Use(AllowedMethodsHTTPFilter([httpPOST, httpDELETE], LPath));
end;

// Test only: reports who the guard authenticated, after the rest of the pipeline.
function EchoUserFilter: TMVCHTTPFilter;
begin
  Result :=
    procedure(const AContext: TWebContext; const ANext: TMVCHTTPFilterNext)
    begin
      ANext();
      if AContext.LoggedUserExists and (AContext.LoggedUser.UserName <> '') then
        AContext.Response.SetCustomHeader('X-Test-User', AContext.LoggedUser.UserName);
    end;
end;

procedure ConfigureEngine(AEngine: TMVCEngine);
begin
  TMCPServer.Instance.AllowedOrigins := FlagValues('--allowed-origin');
  if not FlagPresent('--no-guard') then
    MountGuards(AEngine);
  // After the guard (which marks the request), before the endpoint.
  if FlagPresent('--jwt') and FlagPresent('--jwt-no-iat') then
    // A claims setup without IssuedAt, and no check of it.
    AEngine.AddMiddleware(TMVCJWTAuthenticationMiddleware.Create(
      TTestAuthHandler.Create(True),
      procedure(const JWT: TJWT)
      begin
        JWT.Claims.Issuer := 'mcp-tests';
        JWT.Claims.ExpirationTime := Now + 1;
        JWT.Claims.NotBefore := Now - 1;
      end,
      TEST_JWT_SECRET,
      '/login',
      [TJWTCheckableClaim.ExpirationTime, TJWTCheckableClaim.NotBefore],
      300))
  else if FlagPresent('--jwt') then
    AEngine.AddMiddleware(TMVCJWTAuthenticationMiddleware.Create(
      TTestAuthHandler.Create(True),
      procedure(const JWT: TJWT)
      begin
        JWT.Claims.Issuer := 'mcp-tests';
        JWT.Claims.ExpirationTime := Now + 1;
        JWT.Claims.NotBefore := Now - 1;
        JWT.Claims.IssuedAt := Now;
      end,
      TEST_JWT_SECRET,
      '/login',
      [TJWTCheckableClaim.ExpirationTime, TJWTCheckableClaim.NotBefore, TJWTCheckableClaim.IssuedAt],
      300));
  if FlagPresent('--echo-user') then
    AEngine.Use(EchoUserFilter());
  // Controllers
  // MCP session termination controller (HTTP DELETE on the endpoint) per spec 2025-03-26.
  AEngine.AddController(TMCPSessionController, EndpointPath);
  AEngine.AddController(TMCPBridgeTestController);
  AEngine.AddController(TMCPBridgeOtherController);
  // Controllers - END

  // Published objects
  AEngine.PublishObject(
    function: TObject
    begin
      Result := TMCPServer.Instance.CreatePublishedEndpoint;
    end, EndpointPath);
  // Published objects - END

  if FlagPresent('--bridge-concurrent') then
    RegisterBridgeConcurrently(AEngine, StrToIntDef(FlagValue('--bridge-concurrent'), 8))
  else
    TMCPServer.Instance.RegisterFromEngine(AEngine,
      'http://localhost:' + FlagValue('--port', '8080'), BridgeOptionsFromFlags);
  // A host that builds one engine per worker (WebBroker web modules) runs the
  // configuration procedure again: the second registration must be a no-op.
  if FlagPresent('--bridge-twice') then
    TMCPServer.Instance.RegisterFromEngine(AEngine,
      'http://localhost:' + FlagValue('--port', '8080'), BridgeOptionsFromFlags);
end;

end.
