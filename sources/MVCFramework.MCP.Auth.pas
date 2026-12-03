// ***************************************************************************
//
// MCP Server Library for DMVCFramework
//
// Copyright (c) 2010-2026 Daniele Teti
//
// https://github.com/danieleteti/delphimvcframework
//
// ***************************************************************************
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
// http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
//
// ***************************************************************************
//
// MCP Authorization (2026-07-28, "Authorization"): the MCP server as an
// OAuth 2.1 resource server.
//
//   - Protected Resource Metadata (RFC 9728) served at
//     /.well-known/oauth-protected-resource and at the path-suffixed form
//     /.well-known/oauth-protected-resource/<path of the resource>.
//   - 401 with `WWW-Authenticate: Bearer resource_metadata="...", scope="..."`
//     (plus error="invalid_token" when a token was sent and refused).
//   - 403 with error="insufficient_scope" when the token lacks a required scope.
//   - The token is read only from the Authorization header, never from the
//     query string; it is checked on every request (no session carries it).
//
// The token itself is checked by an IMCPTokenValidator: see
// MVCFramework.MCP.Auth.Validators for JWT (JWKS), RFC 7662 introspection and
// Google. This unit has no TaurusTLS and no HTTP client dependency.
//
//   AEngine.Use(MCPProtectedResourceFilter(
//     TMCPProtectedResource.Create('https://mcp.example.com/mcp',
//       ['https://idp.example.com/realms/acme'], '/mcp'),
//     MCPJWTValidator(TMCPJWTValidation.Create(
//       'https://idp.example.com/realms/acme', 'https://mcp.example.com/mcp'))));
//
// Register it before PublishObject, like the other request guards.
// ***************************************************************************

unit MVCFramework.MCP.Auth;

interface

uses
  System.SysUtils,
  System.Generics.Collections,
  System.SyncObjs,
  MVCFramework,
  MVCFramework.Commons,
  JsonDataObjects;

const
  MCP_PRM_WELL_KNOWN = '/.well-known/oauth-protected-resource';
  // LoggedUser.CustomData key holding the granted scopes, space-separated.
  MCP_AUTH_SCOPE_KEY = 'scope';

type
  EMCPAuthConfigError = class(Exception);

  /// <summary>What a validator learned from an accepted access token.</summary>
  TMCPTokenInfo = record
    UserName: string;          // never empty for an accepted token
    Roles: TArray<string>;
    Scopes: TArray<string>;
    Issuer: string;
    ExpiresAt: TDateTime;      // UTC; 0 when the validator does not know it
  end;

  /// <summary>
  /// Called with the claims of a token the validator accepted (the JWT payload,
  /// the introspection response or Google's tokeninfo response). Change AInfo
  /// (roles from a custom claim, a different user name) or return False to
  /// refuse the token (a tenant or an e-mail domain not allowed).
  /// </summary>
  TMCPClaimsHook = reference to function(const AClaims: TJsonObject;
    var AInfo: TMCPTokenInfo): Boolean;

  /// <summary>
  /// Checks an access token. True and AInfo filled: accepted. False: refused;
  /// AError says why, for the log only (never sent to the client).
  /// Called concurrently: implementations must be thread-safe.
  /// </summary>
  IMCPTokenValidator = interface
    ['{6E0C2A7B-5D51-4C55-9A8F-1B5E3C9D2F40}']
    function Validate(const AToken: string; out AInfo: TMCPTokenInfo;
      out AError: string): Boolean;
  end;

  /// <summary>The protected resource: the MCP endpoint and its metadata.</summary>
  TMCPProtectedResource = record
    /// Canonical URI of the MCP server (RFC 8707 resource identifier), the
    /// value clients send as `resource` and the audience tokens must carry:
    /// scheme, host, port and path, no fragment, no trailing slash.
    /// Behind a reverse proxy it is the public URI, not the local one.
    Resource: string;
    /// Routed path of the endpoint on this engine (engine prefix included).
    Path: string;
    /// Issuer identifiers of the authorization servers (at least one).
    AuthorizationServers: TArray<string>;
    /// Advertised in the metadata (scopes_supported). Optional.
    ScopesSupported: TArray<string>;
    /// Every one of them must be granted, otherwise 403 insufficient_scope.
    /// Also sent as `scope` in the 401 challenge. Optional.
    RequiredScopes: TArray<string>;
    ResourceName: string;            // optional, resource_name
    ResourceDocumentation: string;   // optional, resource_documentation (URL)
    class function Create(const AResource: string;
      const AAuthorizationServers: TArray<string>;
      const APath: string = '/mcp'): TMCPProtectedResource; static;
    function WithScopes(const ARequired: TArray<string>;
      const ASupported: TArray<string> = nil): TMCPProtectedResource;
    /// Path-suffixed metadata URL (RFC 9728 section 3.1), the one put in
    /// the resource_metadata parameter of the challenges.
    function MetadataURL: string;
    function MetadataJSON: string;
  end;

  /// <summary>
  /// Thread-safe cache of validation results keyed by the SHA-256 of the
  /// token, for validators that ask a server (introspection, tokeninfo).
  /// An accepted token is kept until min(TTL, its expiry); a refused one for
  /// a short time, so a flood of bad tokens does not become a flood of calls
  /// to the authorization server. Bounded in size.
  /// </summary>
  TMCPTokenCache = class
  private type
    TEntry = record
      Accepted: Boolean;
      Info: TMCPTokenInfo;
      Error: string;
      ValidUntil: TDateTime;   // UTC
    end;
  private
    FLock: TCriticalSection;
    FItems: TDictionary<string, TEntry>;
    FAcceptedTTLSeconds: Integer;
    FRefusedTTLSeconds: Integer;
    FMaxEntries: Integer;
    function KeyOf(const AToken: string): string;
    procedure Purge(const ANow: TDateTime);
  public
    constructor Create(AAcceptedTTLSeconds: Integer = 60;
      ARefusedTTLSeconds: Integer = 10; AMaxEntries: Integer = 10000);
    destructor Destroy; override;
    function TryGet(const AToken: string; out AAccepted: Boolean;
      out AInfo: TMCPTokenInfo; out AError: string): Boolean;
    procedure Put(const AToken: string; AAccepted: Boolean;
      const AInfo: TMCPTokenInfo; const AError: string);
  end;

/// <summary>
/// The MCP resource-server guard: serves the Protected Resource Metadata and
/// requires a valid bearer token on AResource.Path and below (the session
/// DELETE included). Register with AEngine.Use, before PublishObject.
/// </summary>
function MCPProtectedResourceFilter(const AResource: TMCPProtectedResource;
  const AValidator: IMCPTokenValidator): TMVCHTTPFilter;

// Helpers shared by the validators.

/// Scopes from `scope` (space-separated string) or `scp` (string or array).
function MCPScopesFromClaims(const AClaims: TJsonObject): TArray<string>;
/// Strings at a dotted path ('roles', 'realm_access.roles'): an array of
/// strings, or one string split on spaces and commas.
function MCPStringsAtPath(const AClaims: TJsonObject; const APath: string): TArray<string>;
/// The first non-empty string claim among ANames.
function MCPFirstClaim(const AClaims: TJsonObject; const ANames: TArray<string>): string;
/// The string value of a claim; '' when missing or not a string (never raises).
function MCPStrClaim(const AClaims: TJsonObject; const AName: string): string;
/// `aud` as RFC 7519 defines it: one string, or an array of strings.
function MCPAudienceValues(const AClaims: TJsonObject): TArray<string>;
/// Text from a request or a token, made safe for a log line: control
/// characters replaced, length capped.
function MCPLogSafe(const AValue: string; AMaxLength: Integer = 200): string;
/// True when `aud` (string or array) contains one of AAudiences.
function MCPAudienceMatches(const AClaims: TJsonObject; const AAudiences: TArray<string>): Boolean;
/// Resource identifiers compared as RFC 8707 asks: one trailing slash ignored.
function MCPSameResource(const A, B: string): Boolean;

implementation

uses
  System.DateUtils,
  System.Hash,
  System.StrUtils,
  MVCFramework.Filters,
  MVCFramework.Logger;

{ helpers }

function TrimSlash(const AValue: string): string;
begin
  Result := AValue;
  if Result.EndsWith('/') then
    Result := Result.Substring(0, Result.Length - 1);
end;

function MCPSameResource(const A, B: string): Boolean;
begin
  Result := (A <> '') and SameStr(TrimSlash(A), TrimSlash(B));
end;

procedure SplitURI(const AURI: string; out AOrigin, APath: string);
var
  LStart, LSlash: Integer;
begin
  LStart := AURI.IndexOf('://');
  if LStart < 0 then
    raise EMCPAuthConfigError.CreateFmt('"%s" is not an absolute URI', [AURI]);
  LSlash := AURI.IndexOf('/', LStart + 3);
  if LSlash < 0 then
  begin
    AOrigin := AURI;
    APath := '';
  end
  else
  begin
    AOrigin := AURI.Substring(0, LSlash);
    APath := TrimSlash(AURI.Substring(LSlash));
  end;
end;

function JoinScopes(const AScopes: TArray<string>): string;
begin
  Result := string.Join(' ', AScopes);
end;

function MCPScopesFromClaims(const AClaims: TJsonObject): TArray<string>;
var
  LName: string;
begin
  Result := nil;
  for LName in ['scope', 'scp'] do
    if AClaims.Contains(LName) then
      Exit(MCPStringsAtPath(AClaims, LName));
end;

function MCPStringsAtPath(const AClaims: TJsonObject; const APath: string): TArray<string>;
var
  LParts: TArray<string>;
  LNode: TJsonObject;
  I: Integer;
  LValue: TJsonDataValueHelper;
  LItem: string;
begin
  Result := nil;
  if APath.IsEmpty then
    Exit;
  // a namespaced claim ('https://app.example.com/roles') is a key, not a path
  if AClaims.Contains(APath) then
    LParts := [APath]
  else
    LParts := APath.Split(['.']);
  LNode := AClaims;
  for I := 0 to High(LParts) - 1 do
  begin
    if (not LNode.Contains(LParts[I])) or (LNode.Types[LParts[I]] <> jdtObject) then
      Exit;
    LNode := LNode.O[LParts[I]];
  end;
  if not LNode.Contains(LParts[High(LParts)]) then
    Exit;
  LValue := LNode.Values[LParts[High(LParts)]];
  case LValue.Typ of
    jdtArray:
      for I := 0 to LValue.ArrayValue.Count - 1 do
        if LValue.ArrayValue.Types[I] = jdtString then
          Result := Result + [LValue.ArrayValue.S[I]];
    jdtString:
      for LItem in LValue.Value.Split([' ', ','], TStringSplitOptions.ExcludeEmpty) do
        Result := Result + [LItem];
  end;
end;

function MCPFirstClaim(const AClaims: TJsonObject; const ANames: TArray<string>): string;
var
  LName: string;
begin
  for LName in ANames do
    if AClaims.Contains(LName) and (AClaims.Types[LName] = jdtString)
      and (AClaims.S[LName].Trim <> '') then
      Exit(AClaims.S[LName].Trim);
  Result := '';
end;

function MCPStrClaim(const AClaims: TJsonObject; const AName: string): string;
begin
  if AClaims.Contains(AName) and (AClaims.Types[AName] = jdtString) then
    Result := AClaims.S[AName]
  else
    Result := '';
end;

function MCPAudienceValues(const AClaims: TJsonObject): TArray<string>;
var
  LArray: TJsonArray;
  I: Integer;
begin
  Result := nil;
  if not AClaims.Contains('aud') then
    Exit;
  case AClaims.Types['aud'] of
    jdtString:
      Result := [AClaims.S['aud']];
    jdtArray:
      begin
        LArray := AClaims.A['aud'];
        for I := 0 to LArray.Count - 1 do
          if LArray.Types[I] = jdtString then
            Result := Result + [LArray.S[I]];
      end;
  end;
end;

function MCPLogSafe(const AValue: string; AMaxLength: Integer): string;
var
  I: Integer;
begin
  Result := AValue;
  if Result.Length > AMaxLength then
    Result := Result.Substring(0, AMaxLength) + '...';
  for I := 1 to Result.Length do
    if Result[I] < ' ' then
      Result[I] := '?';
end;

function MCPAudienceMatches(const AClaims: TJsonObject; const AAudiences: TArray<string>): Boolean;
var
  LAud, LExpected: string;
begin
  for LAud in MCPAudienceValues(AClaims) do
    for LExpected in AAudiences do
      if MCPSameResource(LAud, LExpected) then
        Exit(True);
  Result := False;
end;

function QuoteParam(const AValue: string): string;
begin
  Result := '"' + AValue.Replace('\', '\\').Replace('"', '\"') + '"';
end;

{ TMCPProtectedResource }

class function TMCPProtectedResource.Create(const AResource: string;
  const AAuthorizationServers: TArray<string>; const APath: string): TMCPProtectedResource;
begin
  Result := Default(TMCPProtectedResource);
  Result.Resource := TrimSlash(AResource.Trim);
  Result.AuthorizationServers := AAuthorizationServers;
  Result.Path := APath;
end;

function TMCPProtectedResource.WithScopes(const ARequired, ASupported: TArray<string>): TMCPProtectedResource;
begin
  Result := Self;
  Result.RequiredScopes := ARequired;
  if ASupported <> nil then
    Result.ScopesSupported := ASupported
  else if Result.ScopesSupported = nil then
    Result.ScopesSupported := ARequired;
end;

function TMCPProtectedResource.MetadataURL: string;
var
  LOrigin, LPath: string;
begin
  SplitURI(Resource, LOrigin, LPath);
  Result := LOrigin + MCP_PRM_WELL_KNOWN + LPath;
end;

function TMCPProtectedResource.MetadataJSON: string;
var
  LJSON: TJsonObject;
  LValue: string;
begin
  LJSON := TJsonObject.Create;
  try
    LJSON.S['resource'] := Resource;
    for LValue in AuthorizationServers do
      LJSON.A['authorization_servers'].Add(LValue);
    for LValue in ScopesSupported do
      LJSON.A['scopes_supported'].Add(LValue);
    LJSON.A['bearer_methods_supported'].Add('header');
    if ResourceName <> '' then
      LJSON.S['resource_name'] := ResourceName;
    if ResourceDocumentation <> '' then
      LJSON.S['resource_documentation'] := ResourceDocumentation;
    Result := LJSON.ToJSON(True);
  finally
    LJSON.Free;
  end;
end;

procedure CheckResource(const AResource: TMCPProtectedResource);
var
  LOrigin, LPath, LServer: string;
begin
  if AResource.Resource.IsEmpty then
    raise EMCPAuthConfigError.Create('MCP auth: the resource URI is empty');
  if AResource.Resource.Contains('#') then
    raise EMCPAuthConfigError.Create('MCP auth: the resource URI must not have a fragment (RFC 8707)');
  if not (AResource.Resource.StartsWith('https://', True) or AResource.Resource.StartsWith('http://', True)) then
    raise EMCPAuthConfigError.CreateFmt('MCP auth: the resource "%s" is not an http(s) URI', [AResource.Resource]);
  SplitURI(AResource.Resource, LOrigin, LPath);
  if Length(AResource.AuthorizationServers) = 0 then
    raise EMCPAuthConfigError.Create('MCP auth: the protected resource metadata needs at least ' +
      'one authorization server (RFC 9728, MCP Authorization)');
  for LServer in AResource.AuthorizationServers do
    if not LServer.StartsWith('https://', True) and not LServer.StartsWith('http://localhost', True)
      and not LServer.StartsWith('http://127.0.0.1', True) then
      raise EMCPAuthConfigError.CreateFmt('MCP auth: the authorization server "%s" must be https', [LServer]);
  if AResource.Path.Trim.IsEmpty then
    raise EMCPAuthConfigError.Create('MCP auth: the routed path of the endpoint is empty');
  if AResource.Resource.StartsWith('http://', True) and not LOrigin.Contains('://localhost')
    and not LOrigin.Contains('://127.0.0.1') and not LOrigin.Contains('://[::1]') then
    LogW('MCP auth: the resource ' + AResource.Resource + ' is not https: bearer tokens travel in clear');
end;

procedure RefuseRequest(const AContext: TWebContext; AStatus: Integer;
  const AMetadataURL, AError, ADescription, AScope: string);
var
  LChallenge: string;
  LBody: TJsonObject;
begin
  LChallenge := 'Bearer resource_metadata=' + QuoteParam(AMetadataURL);
  if AScope <> '' then
    LChallenge := LChallenge + ', scope=' + QuoteParam(AScope);
  if AError <> '' then
    LChallenge := LChallenge + ', error=' + QuoteParam(AError);
  if ADescription <> '' then
    LChallenge := LChallenge + ', error_description=' + QuoteParam(ADescription);
  AContext.Response.SetCustomHeader('WWW-Authenticate', LChallenge);
  AContext.Response.StatusCode := AStatus;
  AContext.Response.ContentType := TMVCMediaType.APPLICATION_JSON;
  LBody := TJsonObject.Create;
  try
    LBody.S['error'] := IfThen(AError = '', 'unauthorized', AError);
    if ADescription <> '' then
      LBody.S['error_description'] := ADescription;
    AContext.Response.Content := LBody.ToJSON;
  finally
    LBody.Free;
  end;
end;

function MCPProtectedResourceFilter(const AResource: TMCPProtectedResource;
  const AValidator: IMCPTokenValidator): TMVCHTTPFilter;
var
  LResource: TMCPProtectedResource;
  LMetadataJSON, LMetadataURL, LOrigin, LResourcePath, LRequired: string;
  LWellKnownPaths: TArray<string>;
begin
  if AValidator = nil then
    raise EMCPAuthConfigError.Create('MCP auth: no token validator');
  CheckResource(AResource);
  LResource := AResource;
  LMetadataJSON := LResource.MetadataJSON;
  LMetadataURL := LResource.MetadataURL;
  LRequired := JoinScopes(LResource.RequiredScopes);
  SplitURI(LResource.Resource, LOrigin, LResourcePath);
  // root, path-suffixed with the public path, and with the routed path
  // (they differ behind a reverse proxy that rewrites the path)
  LWellKnownPaths := [MCP_PRM_WELL_KNOWN, MCP_PRM_WELL_KNOWN + LResourcePath,
    MCP_PRM_WELL_KNOWN + TrimSlash(LResource.Path)];

  Result :=
    procedure(const AContext: TWebContext; const ANext: TMVCHTTPFilterNext)
    var
      LExact, LAccepted: Boolean;
      LPath, LAuth, LToken, LError, LScope: string;
      LInfo: TMCPTokenInfo;
      LMissing: TArray<string>;
      LData: TMVCCustomData;
    begin
      // Protected Resource Metadata: public, GET only
      if AContext.Request.HTTPMethod = httpGET then
        for LPath in LWellKnownPaths do
          if MVCRequestTargetsPath(AContext, LPath, LExact) and LExact then
          begin
            AContext.Response.StatusCode := 200;
            AContext.Response.ContentType := TMVCMediaType.APPLICATION_JSON;
            AContext.Response.SetCustomHeader('Cache-Control', 'public, max-age=3600');
            AContext.Response.Content := LMetadataJSON;
            Exit;
          end;

      if not MVCRequestTargetsPath(AContext, LResource.Path, LExact) then
      begin
        ANext();
        Exit;
      end;

      LAuth := AContext.Request.Headers['Authorization'];
      if not LAuth.StartsWith('Bearer ', True) then
      begin
        // no credentials: no error code (RFC 6750 section 3.1)
        RefuseRequest(AContext, 401, LMetadataURL, '', '', LRequired);
        Exit;
      end;
      LToken := LAuth.Substring(7).Trim;
      LAccepted := False;
      LError := '';
      if not LToken.IsEmpty then
        try
          LAccepted := AValidator.Validate(LToken, LInfo, LError) and not LInfo.UserName.Trim.IsEmpty;
          if not LAccepted and LError.IsEmpty then
            LError := 'the token names no user';
        except
          on E: Exception do
          begin
            // malformed input must not become a 500: refused, like any bad token
            LAccepted := False;
            LError := 'validator error ' + E.ClassName + ': ' + E.Message;
          end;
        end
      else
        LError := 'empty bearer token';
      if not LAccepted then
      begin
        LogW(Format('MCP auth: token refused for %s %s: %s',
          [AContext.Request.HTTPMethodAsString, MCPLogSafe(AContext.Request.PathInfo), MCPLogSafe(LError)]));
        RefuseRequest(AContext, 401, LMetadataURL, 'invalid_token', 'The access token is invalid, expired or not issued for this resource', LRequired);
        Exit;
      end;

      LMissing := nil;
      for LScope in LResource.RequiredScopes do
        if not MatchText(LScope, LInfo.Scopes) then
          LMissing := LMissing + [LScope];
      if LMissing <> nil then
      begin
        LogW(Format('MCP auth: user "%s" lacks the scopes %s', [MCPLogSafe(LInfo.UserName), JoinScopes(LMissing)]));
        RefuseRequest(AContext, 403, LMetadataURL, 'insufficient_scope', 'The access token lacks the scopes this resource requires', LRequired);
        Exit;
      end;

      AContext.LoggedUser.UserName := LInfo.UserName;
      AContext.LoggedUser.Realm := LInfo.Issuer;
      AContext.LoggedUser.LoggedSince := Now;
      AContext.LoggedUser.Roles.Clear;
      AContext.LoggedUser.Roles.AddRange(LInfo.Roles);
      LData := TMVCCustomData.Create;
      LData.Add(MCP_AUTH_SCOPE_KEY, JoinScopes(LInfo.Scopes));
      AContext.LoggedUser.CustomData := LData;
      ANext();
    end;
end;

{ TMCPTokenCache }

constructor TMCPTokenCache.Create(AAcceptedTTLSeconds, ARefusedTTLSeconds, AMaxEntries: Integer);
begin
  inherited Create;
  FLock := TCriticalSection.Create;
  FItems := TDictionary<string, TEntry>.Create;
  FAcceptedTTLSeconds := AAcceptedTTLSeconds;
  FRefusedTTLSeconds := ARefusedTTLSeconds;
  FMaxEntries := AMaxEntries;
end;

destructor TMCPTokenCache.Destroy;
begin
  FItems.Free;
  FLock.Free;
  inherited;
end;

function TMCPTokenCache.KeyOf(const AToken: string): string;
begin
  Result := THashSHA2.GetHashString(AToken, SHA256);
end;

procedure TMCPTokenCache.Purge(const ANow: TDateTime);
var
  LKeys: TArray<string>;
  LKey: string;
begin
  // expired first, then the refused ones (a flood of bad tokens must not
  // push the accepted ones out), and only then everything
  LKeys := FItems.Keys.ToArray;
  for LKey in LKeys do
    if FItems[LKey].ValidUntil <= ANow then
      FItems.Remove(LKey);
  if FItems.Count >= FMaxEntries * 9 div 10 then
    for LKey in LKeys do
      if FItems.ContainsKey(LKey) and not FItems[LKey].Accepted then
        FItems.Remove(LKey);
  if FItems.Count >= FMaxEntries * 9 div 10 then
    FItems.Clear;
end;

function TMCPTokenCache.TryGet(const AToken: string; out AAccepted: Boolean;
  out AInfo: TMCPTokenInfo; out AError: string): Boolean;
var
  LEntry: TEntry;
begin
  AAccepted := False;
  AInfo := Default(TMCPTokenInfo);
  AError := '';
  FLock.Enter;
  try
    Result := FItems.TryGetValue(KeyOf(AToken), LEntry) and (LEntry.ValidUntil > TTimeZone.Local.ToUniversalTime(Now));
  finally
    FLock.Leave;
  end;
  if Result then
  begin
    AAccepted := LEntry.Accepted;
    AInfo := LEntry.Info;
    AError := LEntry.Error;
  end;
end;

procedure TMCPTokenCache.Put(const AToken: string; AAccepted: Boolean;
  const AInfo: TMCPTokenInfo; const AError: string);
var
  LEntry: TEntry;
  LNow: TDateTime;
begin
  LNow := TTimeZone.Local.ToUniversalTime(Now);
  LEntry.Accepted := AAccepted;
  LEntry.Info := AInfo;
  LEntry.Error := AError;
  if AAccepted then
  begin
    LEntry.ValidUntil := IncSecond(LNow, FAcceptedTTLSeconds);
    if (AInfo.ExpiresAt > 0) and (AInfo.ExpiresAt < LEntry.ValidUntil) then
      LEntry.ValidUntil := AInfo.ExpiresAt;
  end
  else
    LEntry.ValidUntil := IncSecond(LNow, FRefusedTTLSeconds);
  FLock.Enter;
  try
    if FItems.Count >= FMaxEntries then
      Purge(LNow);
    FItems.AddOrSetValue(KeyOf(AToken), LEntry);
  finally
    FLock.Leave;
  end;
end;

end.
