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
// Token validators for MCPProtectedResourceFilter (MVCFramework.MCP.Auth):
//
//   MCPJWTValidator            JWT access tokens (RFC 9068 and the like),
//                              checked locally against the issuer's JWKS:
//                              Keycloak, Auth0, Okta, Microsoft Entra ID,
//                              AWS Cognito, Zitadel, Authentik, ...
//   MCPIntrospectionValidator  opaque tokens, RFC 7662 token introspection.
//   MCPGoogleValidator         Google: access tokens are opaque and carry the
//                              OAuth client ID as audience (Google ignores
//                              RFC 8707 `resource`), checked with tokeninfo.
//
// Every validator refuses a token whose audience is not this server (or, for
// Google, one of its OAuth clients): MCP Authorization forbids accepting
// tokens issued for something else.
//
// The user name defaults to `sub`, the identifier the issuer guarantees
// stable and unique; `preferred_username` and `email` can be changed by the
// user or an administrator, so they are opt-in (UserClaims), and `email` is
// used only when `email_verified` is not false.
//
// Requires TaurusTLS (OpenSSL 3.x) at runtime for the JWT signatures.
// ***************************************************************************

unit MVCFramework.MCP.Auth.Validators;

interface

uses
  System.SysUtils,
  MVCFramework.MCP.Auth,
  JsonDataObjects;

const
  GOOGLE_ISSUER = 'https://accounts.google.com';
  GOOGLE_TOKENINFO_URL = 'https://oauth2.googleapis.com/tokeninfo';
  MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS = 10000;

type
  /// <summary>Options of MCPJWTValidator. Start from Create.</summary>
  TMCPJWTValidation = record
    /// `iss` must be exactly this (Auth0: with the trailing '/'). Also the
    /// base of the metadata discovery.
    Issuer: string;
    /// `aud` (string or array) must contain one of them: normally the
    /// canonical URI of the MCP server (TMCPProtectedResource.Resource).
    Audiences: TArray<string>;
    /// Optional: the JWKS URL. Empty: read from the authorization server
    /// metadata (RFC 8414 or OpenID Connect Discovery, the MCP order).
    JWKSURI: string;
    /// The user name is the first usable of these claims. Default: sub.
    UserClaims: TArray<string>;
    /// Roles: a claim name ('roles', Entra ID; a namespaced claim, Auth0) or a
    /// dotted path ('realm_access.roles', Keycloak). Default 'roles'.
    RolesClaim: string;
    /// Accepted `alg` values. Default: RS256/384/512, ES256/384/512, EdDSA.
    /// 'none' and the HMAC algorithms are never accepted.
    Algorithms: TArray<string>;
    LeewaySeconds: Integer;          // clock skew on exp/nbf; default 60
    HTTPTimeoutMS: Integer;          // discovery and JWKS calls
    /// The keys are fetched again after this many seconds (default 3600),
    /// and at most every 10 s when a token names a key not in the set.
    KeysTTLSeconds: Integer;
    OnClaims: TMCPClaimsHook;        // optional
    class function Create(const AIssuer, AAudience: string): TMCPJWTValidation; static;
  end;

  /// <summary>Options of MCPIntrospectionValidator (RFC 7662).</summary>
  TMCPIntrospection = record
    Endpoint: string;                // the introspection endpoint
    ClientId: string;                // credentials of this resource server at the AS
    ClientSecret: string;
    Issuer: string;                  // optional: checked when the response has `iss`
    Audiences: TArray<string>;       // `aud` must contain one of them (required)
    UserClaims: TArray<string>;      // default: sub
    RolesClaim: string;              // default 'roles'
    CacheSeconds: Integer;           // accepted tokens; default 60
    HTTPTimeoutMS: Integer;
    OnClaims: TMCPClaimsHook;
    class function Create(const AEndpoint, AClientId, AClientSecret,
      AAudience: string): TMCPIntrospection; static;
  end;

  /// <summary>Options of MCPGoogleValidator.</summary>
  TMCPGoogleValidation = record
    /// OAuth client IDs (Google Cloud console) whose tokens are accepted:
    /// the token's `aud` must be one of them. Required.
    ClientIds: TArray<string>;
    /// Who may use the server. Without both lists ANY Google account that
    /// signs in through one of the clients is accepted.
    AllowedDomains: TArray<string>;  // e-mail domains, e.g. 'example.com'
    AllowedEmails: TArray<string>;
    TokenInfoURL: string;            // default GOOGLE_TOKENINFO_URL
    CacheSeconds: Integer;           // default 60
    HTTPTimeoutMS: Integer;
    OnClaims: TMCPClaimsHook;        // roles are not in Google tokens: map them here
    class function Create(const AClientIds: TArray<string>): TMCPGoogleValidation; static;
  end;

function MCPJWTValidator(const AOptions: TMCPJWTValidation): IMCPTokenValidator;
function MCPIntrospectionValidator(const AOptions: TMCPIntrospection): IMCPTokenValidator;
/// The user name is the verified e-mail (the allow-lists are by e-mail),
/// otherwise `sub`.
function MCPGoogleValidator(const AOptions: TMCPGoogleValidation): IMCPTokenValidator;

/// <summary>
/// The authorization server metadata of AIssuer, discovered in the order of
/// MCP Authorization (RFC 8414 first, then OpenID Connect Discovery, with the
/// path-insertion forms for an issuer with a path). The document's `issuer`
/// must be identical to AIssuer. The caller frees the result. Raises on failure.
/// </summary>
function MCPDiscoverAuthorizationServer(const AIssuer: string;
  ATimeoutMS: Integer = MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS): TJsonObject;

implementation

uses
  System.Classes,
  System.DateUtils,
  System.NetEncoding,
  System.StrUtils,
  System.SyncObjs,
  System.Generics.Collections,
  MVCFramework.JWT,
  MVCFramework.OIDC.JWKS,
  MVCFramework.RESTClient,
  MVCFramework.RESTClient.Intf,
  MVCFramework.Logger;

const
  // after a refresh of the keys (or a failed one), none is started for this long
  KEYS_REFRESH_MIN_SECONDS = 10;
  // the JWKS client never refetches on its own: this validator decides when
  NEVER_EXPIRES_SECONDS = 10 * 365 * 24 * 3600;

function UtcNow: TDateTime;
begin
  Result := TTimeZone.Local.ToUniversalTime(Now);
end;

function UnixNow: Int64;
begin
  Result := DateTimeToUnix(Now, False);
end;

// A numeric claim: number or numeric string (Google sends strings).
function NumClaim(const AClaims: TJsonObject; const AName: string; out AValue: Int64): Boolean;
begin
  Result := False;
  AValue := 0;
  if not AClaims.Contains(AName) then
    Exit;
  case AClaims.Types[AName] of
    jdtInt, jdtLong, jdtULong:
      begin
        AValue := AClaims.L[AName];
        Result := True;
      end;
    jdtFloat:
      begin
        AValue := Trunc(AClaims.F[AName]);
        Result := True;
      end;
    jdtString:
      Result := TryStrToInt64(AClaims.S[AName], AValue);
  end;
end;

// A boolean claim: true/false or "true"/"false"; ADefault when missing or else.
function BoolClaim(const AClaims: TJsonObject; const AName: string; ADefault: Boolean): Boolean;
begin
  Result := ADefault;
  if not AClaims.Contains(AName) then
    Exit;
  case AClaims.Types[AName] of
    jdtBool:
      Result := AClaims.B[AName];
    jdtString:
      if SameText(AClaims.S[AName], 'true') then
        Result := True
      else if SameText(AClaims.S[AName], 'false') then
        Result := False;
  end;
end;

function Base64URLDecode(const AValue: string; out ABytes: TBytes): Boolean;
var
  LValue: string;
  I: Integer;
begin
  Result := False;
  for I := 1 to AValue.Length do
    if not CharInSet(AValue[I], ['A' .. 'Z', 'a' .. 'z', '0' .. '9', '-', '_']) then
      Exit;
  LValue := AValue.Replace('-', '+').Replace('_', '/');
  case LValue.Length mod 4 of
    1: Exit;
    2: LValue := LValue + '==';
    3: LValue := LValue + '=';
  end;
  try
    ABytes := TNetEncoding.Base64.DecodeStringToBytes(LValue);
    Result := True;
  except
    Result := False;
  end;
end;

function ParseObject(const AText: string): TJsonObject;
var
  LValue: TJsonBaseObject;
begin
  Result := nil;
  try
    LValue := TJsonBaseObject.Parse(AText);
  except
    Exit;
  end;
  if LValue is TJsonObject then
    Result := TJsonObject(LValue)
  else
    LValue.Free;
end;

function DecodeSegment(const ASegment: string): TJsonObject;
var
  LBytes: TBytes;
begin
  Result := nil;
  if Base64URLDecode(ASegment, LBytes) then
    try
      Result := ParseObject(TEncoding.UTF8.GetString(LBytes));
    except
      Result := nil;
    end;
end;

function DefaultIfEmpty(const AValues, ADefault: TArray<string>): TArray<string>;
begin
  if Length(AValues) = 0 then
    Result := ADefault
  else
    Result := AValues;
end;

// Length in bytes of a JWS signature for the algorithm (RFC 7518 3.4, RFC 8037);
// 0 when it depends on the key (RSA).
function SignatureLength(const AAlg: string): Integer;
begin
  if SameText(AAlg, 'ES256') then
    Result := 64
  else if SameText(AAlg, 'ES384') then
    Result := 96
  else if SameText(AAlg, 'ES512') then
    Result := 132
  else if SameText(AAlg, 'EdDSA') then
    Result := 64
  else
    Result := 0;
end;

// The first usable user claim: a non-empty string; `email` only when
// `email_verified` is not false.
function UserFromClaims(const AClaims: TJsonObject; const ANames: TArray<string>): string;
var
  LName: string;
begin
  for LName in ANames do
  begin
    if SameText(LName, 'email') and not BoolClaim(AClaims, 'email_verified', True) then
      Continue;
    Result := MCPStrClaim(AClaims, LName).Trim;
    if Result <> '' then
      Exit;
  end;
  Result := '';
end;

// Builds the info from the claims common to every token format and runs the hook.
function FillInfo(const AClaims: TJsonObject; const AUserClaims: TArray<string>;
  const ARolesClaim, AIssuer: string; const AHook: TMCPClaimsHook;
  out AInfo: TMCPTokenInfo; out AError: string): Boolean;
var
  LExp: Int64;
begin
  AInfo := Default(TMCPTokenInfo);
  AInfo.UserName := UserFromClaims(AClaims, AUserClaims);
  AInfo.Roles := MCPStringsAtPath(AClaims, ARolesClaim);
  AInfo.Scopes := MCPScopesFromClaims(AClaims);
  AInfo.Issuer := AIssuer;
  if NumClaim(AClaims, 'exp', LExp) then
    AInfo.ExpiresAt := UnixToDateTime(LExp, True);
  if Assigned(AHook) and not AHook(AClaims, AInfo) then
  begin
    AError := 'refused by the claims hook';
    Exit(False);
  end;
  if AInfo.UserName.Trim.IsEmpty then
  begin
    AError := 'no user claim among ' + string.Join(', ', AUserClaims);
    Exit(False);
  end;
  Result := True;
end;

function TimeoutOf(ATimeoutMS: Integer): Integer;
begin
  if ATimeoutMS <= 0 then
    Result := MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS
  else
    Result := ATimeoutMS;
end;

function NewClient(const AURL: string; ATimeoutMS: Integer): IMVCRESTClient;
begin
  Result := TMVCRESTClient.New.BaseURL(AURL)
    .ConnectTimeout(TimeoutOf(ATimeoutMS)).ReadTimeout(TimeoutOf(ATimeoutMS));
end;

function AudienceText(const AClaims: TJsonObject): string;
begin
  Result := string.Join(',', MCPAudienceValues(AClaims));
  if Result = '' then
    Result := '(none)';
end;

{ discovery }

function MCPDiscoverAuthorizationServer(const AIssuer: string; ATimeoutMS: Integer): TJsonObject;
var
  LIssuer, LTrimmed, LOrigin, LPath, LURL, LErrors, LDocIssuer: string;
  LURLs: TArray<string>;
  LStart, LSlash: Integer;
  LResponse: IMVCRESTResponse;
  LDoc: TJsonObject;
begin
  LIssuer := AIssuer.Trim;
  LTrimmed := LIssuer;
  // RFC 8414 3.1: a terminating '/' is removed before the well-known suffix
  if LTrimmed.EndsWith('/') then
    LTrimmed := LTrimmed.Substring(0, LTrimmed.Length - 1);
  LStart := LTrimmed.IndexOf('://');
  if LStart < 0 then
    raise EMCPAuthConfigError.CreateFmt('MCP auth: the issuer "%s" is not an absolute URI', [AIssuer]);
  LSlash := LTrimmed.IndexOf('/', LStart + 3);
  if LSlash < 0 then
  begin
    LOrigin := LTrimmed;
    LPath := '';
  end
  else
  begin
    LOrigin := LTrimmed.Substring(0, LSlash);
    LPath := LTrimmed.Substring(LSlash);
  end;
  if LPath = '' then
    LURLs := [LOrigin + '/.well-known/oauth-authorization-server',
      LOrigin + '/.well-known/openid-configuration']
  else
    LURLs := [LOrigin + '/.well-known/oauth-authorization-server' + LPath,
      LOrigin + '/.well-known/openid-configuration' + LPath,
      LOrigin + LPath + '/.well-known/openid-configuration'];
  LErrors := '';
  for LURL in LURLs do
  begin
    try
      LResponse := NewClient(LURL, ATimeoutMS).Get;
    except
      on E: Exception do
      begin
        LErrors := LErrors + Format(' %s: %s;', [LURL, E.Message]);
        Continue;
      end;
    end;
    if LResponse.StatusCode <> 200 then
    begin
      LErrors := LErrors + Format(' %s: HTTP %d;', [LURL, LResponse.StatusCode]);
      Continue;
    end;
    LDoc := ParseObject(LResponse.Content);
    if LDoc = nil then
    begin
      LErrors := LErrors + Format(' %s: not a JSON object;', [LURL]);
      Continue;
    end;
    // RFC 8414 3.3 and MCP: identical to the issuer the URL was built from
    LDocIssuer := MCPStrClaim(LDoc, 'issuer');
    if not SameStr(LDocIssuer, LIssuer) then
    begin
      LErrors := LErrors + Format(' %s: issuer "%s" is not "%s";', [LURL, MCPLogSafe(LDocIssuer), LIssuer]);
      LDoc.Free;
      Continue;
    end;
    Exit(LDoc);
  end;
  raise EMCPAuthConfigError.Create('MCP auth: no authorization server metadata for ' + AIssuer + ':' + LErrors);
end;

{ the keys of the issuer }

type
  // One fetch of the JWKS, never changed after it is built: the request threads
  // that hold it keep using it while a newer one replaces it.
  IMCPKeySet = interface
    ['{3F7B5C1E-2A64-4E0B-9D6E-7C1A0B2E4D18}']
    function Provider: IJWKSProvider;
    function HasKid(const AKid: string): Boolean;
    function FetchedAt: TDateTime;
  end;

  TMCPKeySet = class(TInterfacedObject, IMCPKeySet)
  private
    FProvider: IJWKSProvider;
    FKids: TDictionary<string, Boolean>;
    FFetchedAt: TDateTime;
  public
    constructor Create(const AJWKSURI: string; ATimeoutMS: Integer);
    destructor Destroy; override;
    function Provider: IJWKSProvider;
    function HasKid(const AKid: string): Boolean;
    function FetchedAt: TDateTime;
  end;

constructor TMCPKeySet.Create(const AJWKSURI: string; ATimeoutMS: Integer);
var
  LResponse: IMVCRESTResponse;
  LJWKS: TJsonObject;
  LKeys: TJsonArray;
  LClient: TMVCJWKSClient;
  I: Integer;
begin
  inherited Create;
  FKids := TDictionary<string, Boolean>.Create;
  // the key ids, read here: a token naming another kid is refused without
  // asking the JWKS client, which would fetch the keys again on every miss
  LResponse := NewClient(AJWKSURI, ATimeoutMS).Get;
  if LResponse.StatusCode <> 200 then
    raise EMCPAuthConfigError.CreateFmt('JWKS %s answered HTTP %d', [AJWKSURI, LResponse.StatusCode]);
  LJWKS := ParseObject(LResponse.Content);
  if LJWKS = nil then
    raise EMCPAuthConfigError.CreateFmt('JWKS %s is not a JSON object', [AJWKSURI]);
  try
    if LJWKS.Types['keys'] <> jdtArray then
      raise EMCPAuthConfigError.CreateFmt('JWKS %s has no "keys" array', [AJWKSURI]);
    LKeys := LJWKS.A['keys'];
    for I := 0 to LKeys.Count - 1 do
      if LKeys.Types[I] = jdtObject then
        FKids.AddOrSetValue(MCPStrClaim(LKeys.O[I], 'kid'), True);
  finally
    LJWKS.Free;
  end;
  LClient := TMVCJWKSClient.Create(AJWKSURI, NEVER_EXPIRES_SECONDS);
  FProvider := LClient;
  LClient.SetTimeouts(TimeoutOf(ATimeoutMS), TimeoutOf(ATimeoutMS));
  LClient.RefreshKeys;   // loaded before it is published: no fetch on a request
  FFetchedAt := UtcNow;
end;

destructor TMCPKeySet.Destroy;
begin
  FKids.Free;
  inherited;
end;

function TMCPKeySet.FetchedAt: TDateTime;
begin
  Result := FFetchedAt;
end;

function TMCPKeySet.HasKid(const AKid: string): Boolean;
begin
  Result := FKids.ContainsKey(AKid);
end;

function TMCPKeySet.Provider: IJWKSProvider;
begin
  Result := FProvider;
end;

{ JWT validator }

type
  TMCPJWTValidator = class(TInterfacedObject, IMCPTokenValidator)
  private
    FOptions: TMCPJWTValidation;
    FLock: TCriticalSection;
    FKeySet: IMCPKeySet;
    FJWKSURI: string;
    FRefreshing: Boolean;
    FLastRefresh: TDateTime;
    function CurrentKeySet: IMCPKeySet;
    procedure TryRefresh;
  public
    constructor Create(const AOptions: TMCPJWTValidation);
    destructor Destroy; override;
    function Validate(const AToken: string; out AInfo: TMCPTokenInfo; out AError: string): Boolean;
  end;

constructor TMCPJWTValidator.Create(const AOptions: TMCPJWTValidation);
begin
  inherited Create;
  if AOptions.Issuer.Trim.IsEmpty then
    raise EMCPAuthConfigError.Create('MCP auth: the JWT validator needs the issuer');
  if Length(AOptions.Audiences) = 0 then
    raise EMCPAuthConfigError.Create('MCP auth: the JWT validator needs the audience ' +
      '(the canonical URI of the MCP server): a token for another resource must be refused');
  FOptions := AOptions;
  FOptions.UserClaims := DefaultIfEmpty(FOptions.UserClaims, ['sub']);
  FOptions.Algorithms := DefaultIfEmpty(FOptions.Algorithms,
    ['RS256', 'RS384', 'RS512', 'ES256', 'ES384', 'ES512', 'EdDSA']);
  if FOptions.LeewaySeconds < 0 then
    FOptions.LeewaySeconds := 0;
  if FOptions.KeysTTLSeconds <= 0 then
    FOptions.KeysTTLSeconds := 3600;
  FJWKSURI := FOptions.JWKSURI;
  FLock := TCriticalSection.Create;
end;

destructor TMCPJWTValidator.Destroy;
begin
  FLock.Free;
  inherited;
end;

function TMCPJWTValidator.CurrentKeySet: IMCPKeySet;
begin
  FLock.Enter;
  try
    Result := FKeySet;
  finally
    FLock.Leave;
  end;
end;

// One thread at a time, at most every KEYS_REFRESH_MIN_SECONDS, and the HTTP
// calls outside the lock: the other threads go on with the keys they have.
procedure TMCPJWTValidator.TryRefresh;
var
  LURI: string;
  LMeta: TJsonObject;
  LKeySet: IMCPKeySet;
begin
  FLock.Enter;
  try
    if FRefreshing or (SecondsBetween(UtcNow, FLastRefresh) < KEYS_REFRESH_MIN_SECONDS) then
      Exit;
    FRefreshing := True;
    FLastRefresh := UtcNow;
    LURI := FJWKSURI;
  finally
    FLock.Leave;
  end;
  LKeySet := nil;
  try
    try
      if LURI.IsEmpty then
      begin
        LMeta := MCPDiscoverAuthorizationServer(FOptions.Issuer, FOptions.HTTPTimeoutMS);
        try
          LURI := MCPStrClaim(LMeta, 'jwks_uri');
        finally
          LMeta.Free;
        end;
        if LURI.IsEmpty then
          raise EMCPAuthConfigError.Create('the metadata of ' + FOptions.Issuer + ' has no jwks_uri');
      end;
      LKeySet := TMCPKeySet.Create(LURI, FOptions.HTTPTimeoutMS);
    except
      on E: Exception do
        LogE('MCP auth: the keys of ' + FOptions.Issuer + ' could not be read: ' + E.Message);
    end;
  finally
    FLock.Enter;
    try
      if LKeySet <> nil then
      begin
        FKeySet := LKeySet;
        FJWKSURI := LURI;
      end;
      FRefreshing := False;
    finally
      FLock.Leave;
    end;
  end;
end;

function TMCPJWTValidator.Validate(const AToken: string; out AInfo: TMCPTokenInfo;
  out AError: string): Boolean;
var
  LParts: TArray<string>;
  LHeader, LPayload: TJsonObject;
  LAlg, LKid, LIss: string;
  LKeySet: IMCPKeySet;
  LSigner: IJWTSigner;
  LSignature: TBytes;
  LExp, LNbf, LNow: Int64;
begin
  Result := False;
  AInfo := Default(TMCPTokenInfo);
  AError := '';
  LParts := AToken.Split(['.']);
  if Length(LParts) <> 3 then
  begin
    AError := 'not a JWT';
    Exit;
  end;
  LHeader := DecodeSegment(LParts[0]);
  LPayload := nil;
  try
    if LHeader = nil then
    begin
      AError := 'unreadable JWT header';
      Exit;
    end;
    LAlg := MCPStrClaim(LHeader, 'alg');
    LKid := MCPStrClaim(LHeader, 'kid');
    if (LAlg = '') or SameText(LAlg, 'none') or LAlg.StartsWith('HS', True)
      or not MatchStr(LAlg, FOptions.Algorithms) then
    begin
      AError := 'algorithm not accepted: "' + LAlg + '"';
      Exit;
    end;
    if LHeader.Contains('kid') and (LHeader.Types['kid'] <> jdtString) then
    begin
      AError := 'kid is not a string';
      Exit;
    end;
    if not Base64URLDecode(LParts[2], LSignature) or (Length(LSignature) = 0) then
    begin
      AError := 'unreadable signature';
      Exit;
    end;
    if (SignatureLength(LAlg) > 0) and (Length(LSignature) <> SignatureLength(LAlg)) then
    begin
      AError := Format('a %s signature is %d bytes, not %d', [LAlg, SignatureLength(LAlg), Length(LSignature)]);
      Exit;
    end;

    LKeySet := CurrentKeySet;
    if (LKeySet = nil) or (SecondsBetween(UtcNow, LKeySet.FetchedAt) >= FOptions.KeysTTLSeconds)
      or ((LKid <> '') and not LKeySet.HasKid(LKid)) then
    begin
      TryRefresh;
      LKeySet := CurrentKeySet;
    end;
    if LKeySet = nil then
    begin
      AError := 'the keys of the issuer are not available';
      Exit;
    end;
    if (LKid <> '') and not LKeySet.HasKid(LKid) then
    begin
      AError := 'no key "' + LKid + '" in the JWKS of the issuer';
      Exit;
    end;
    LSigner := LKeySet.Provider.GetSignerForToken(LHeader.ToJSON);
    if LSigner = nil then
    begin
      AError := 'no signing key for kid "' + LKid + '" and alg ' + LAlg;
      Exit;
    end;
    if not SameText(LSigner.GetAlgorithm, LAlg) then
    begin
      AError := 'the key is for ' + LSigner.GetAlgorithm + ', the token says ' + LAlg;
      Exit;
    end;
    if not LSigner.Verify(LParts[0] + '.' + LParts[1], LSignature) then
    begin
      AError := 'bad signature';
      Exit;
    end;

    LPayload := DecodeSegment(LParts[1]);
    if LPayload = nil then
    begin
      AError := 'unreadable JWT payload';
      Exit;
    end;
    LIss := MCPStrClaim(LPayload, 'iss');
    if not SameStr(LIss, FOptions.Issuer) then
    begin
      AError := 'issuer "' + LIss + '" is not ' + FOptions.Issuer;
      Exit;
    end;
    if not MCPAudienceMatches(LPayload, FOptions.Audiences) then
    begin
      AError := 'audience ' + AudienceText(LPayload) + ' is not ' + string.Join(',', FOptions.Audiences);
      Exit;
    end;
    LNow := UnixNow;
    if not NumClaim(LPayload, 'exp', LExp) then
    begin
      AError := 'no exp';
      Exit;
    end;
    if LExp + FOptions.LeewaySeconds < LNow then
    begin
      AError := 'expired';
      Exit;
    end;
    if NumClaim(LPayload, 'nbf', LNbf) and (LNbf - FOptions.LeewaySeconds > LNow) then
    begin
      AError := 'not valid yet (nbf)';
      Exit;
    end;
    Result := FillInfo(LPayload, FOptions.UserClaims, FOptions.RolesClaim,
      FOptions.Issuer, FOptions.OnClaims, AInfo, AError);
  finally
    LPayload.Free;
    LHeader.Free;
  end;
end;

{ introspection validator }

type
  TMCPIntrospectionValidator = class(TInterfacedObject, IMCPTokenValidator)
  private
    FOptions: TMCPIntrospection;
    FCache: TMCPTokenCache;
  public
    constructor Create(const AOptions: TMCPIntrospection);
    destructor Destroy; override;
    function Validate(const AToken: string; out AInfo: TMCPTokenInfo; out AError: string): Boolean;
  end;

constructor TMCPIntrospectionValidator.Create(const AOptions: TMCPIntrospection);
begin
  inherited Create;
  if AOptions.Endpoint.Trim.IsEmpty then
    raise EMCPAuthConfigError.Create('MCP auth: the introspection endpoint is empty');
  if Length(AOptions.Audiences) = 0 then
    raise EMCPAuthConfigError.Create('MCP auth: introspection needs the audience ' +
      '(the canonical URI of the MCP server)');
  FOptions := AOptions;
  FOptions.UserClaims := DefaultIfEmpty(FOptions.UserClaims, ['sub']);
  if FOptions.CacheSeconds <= 0 then
    FOptions.CacheSeconds := 60;
  FCache := TMCPTokenCache.Create(FOptions.CacheSeconds);
end;

destructor TMCPIntrospectionValidator.Destroy;
begin
  FCache.Free;
  inherited;
end;

function TMCPIntrospectionValidator.Validate(const AToken: string;
  out AInfo: TMCPTokenInfo; out AError: string): Boolean;
var
  LResponse: IMVCRESTResponse;
  LClaims: TJsonObject;
  LExp: Int64;
  LClient: IMVCRESTClient;
  LIss: string;
begin
  if FCache.TryGet(AToken, Result, AInfo, AError) then
    Exit;
  Result := False;
  AInfo := Default(TMCPTokenInfo);
  try
    LClient := NewClient(FOptions.Endpoint, FOptions.HTTPTimeoutMS)
      .Accept('application/json')
      .AddBodyFieldURLEncoded('token', AToken)
      .AddBodyFieldURLEncoded('token_type_hint', 'access_token');
    if FOptions.ClientId <> '' then
      LClient.SetBasicAuthorization(FOptions.ClientId, FOptions.ClientSecret);
    LResponse := LClient.Post;
  except
    on E: Exception do
    begin
      // not cached: the AS may be back in a moment
      AError := 'introspection failed: ' + E.Message;
      Exit;
    end;
  end;
  if LResponse.StatusCode <> 200 then
  begin
    AError := 'introspection answered HTTP ' + LResponse.StatusCode.ToString;
    Exit; // not cached: a configuration or server problem, not this token
  end;
  LClaims := ParseObject(LResponse.Content);
  if LClaims = nil then
  begin
    AError := 'introspection answered no JSON object';
    Exit;
  end;
  try
    LIss := MCPStrClaim(LClaims, 'iss');
    // `iss` is optional in RFC 7662: the audience binds the token to this server
    if not BoolClaim(LClaims, 'active', False) or (LClaims.Types['active'] <> jdtBool) then
      AError := 'token not active'
    else if (FOptions.Issuer <> '') and LClaims.Contains('iss') and not SameStr(LIss, FOptions.Issuer) then
      AError := 'issuer "' + LIss + '" is not ' + FOptions.Issuer
    else if not MCPAudienceMatches(LClaims, FOptions.Audiences) then
      AError := 'audience ' + AudienceText(LClaims) + ' is not ' + string.Join(',', FOptions.Audiences)
    else if NumClaim(LClaims, 'exp', LExp) and (LExp < UnixNow) then
      AError := 'expired'
    else
      Result := FillInfo(LClaims, FOptions.UserClaims, FOptions.RolesClaim,
        IfThen(LIss <> '', LIss, FOptions.Issuer), FOptions.OnClaims, AInfo, AError);
  finally
    LClaims.Free;
  end;
  FCache.Put(AToken, Result, AInfo, AError);
end;

{ Google validator }

type
  TMCPGoogleValidator = class(TInterfacedObject, IMCPTokenValidator)
  private
    FOptions: TMCPGoogleValidation;
    FCache: TMCPTokenCache;
    function Check(const AClaims: TJsonObject; out AInfo: TMCPTokenInfo; out AError: string): Boolean;
  public
    constructor Create(const AOptions: TMCPGoogleValidation);
    destructor Destroy; override;
    function Validate(const AToken: string; out AInfo: TMCPTokenInfo; out AError: string): Boolean;
  end;

constructor TMCPGoogleValidator.Create(const AOptions: TMCPGoogleValidation);
begin
  inherited Create;
  if Length(AOptions.ClientIds) = 0 then
    raise EMCPAuthConfigError.Create('MCP auth: the Google validator needs the OAuth client IDs ' +
      'whose tokens it accepts: Google tokens carry the client ID as audience');
  FOptions := AOptions;
  if FOptions.TokenInfoURL.IsEmpty then
    FOptions.TokenInfoURL := GOOGLE_TOKENINFO_URL;
  if FOptions.CacheSeconds <= 0 then
    FOptions.CacheSeconds := 60;
  if (Length(FOptions.AllowedDomains) = 0) and (Length(FOptions.AllowedEmails) = 0) then
    LogW('MCP auth: Google validator without AllowedDomains/AllowedEmails: ' +
      'any Google account signing in through the client is accepted');
  FCache := TMCPTokenCache.Create(FOptions.CacheSeconds);
end;

destructor TMCPGoogleValidator.Destroy;
begin
  FCache.Free;
  inherited;
end;

function TMCPGoogleValidator.Check(const AClaims: TJsonObject; out AInfo: TMCPTokenInfo;
  out AError: string): Boolean;
const
  // Google reports these scopes by URL; the short names are what clients request
  ALIASES: array [0 .. 1, 0 .. 1] of string = (
    ('https://www.googleapis.com/auth/userinfo.email', 'email'),
    ('https://www.googleapis.com/auth/userinfo.profile', 'profile'));
var
  LExpiresIn: Int64;
  LAud, LAzp, LEmail, LDomain, LScope: string;
  I: Integer;
begin
  Result := False;
  AInfo := Default(TMCPTokenInfo);
  LAud := MCPStrClaim(AClaims, 'aud');
  LAzp := MCPStrClaim(AClaims, 'azp');
  if not MatchStr(LAud, FOptions.ClientIds) then
  begin
    AError := 'audience "' + LAud + '" is not one of the accepted OAuth clients';
    Exit;
  end;
  if AClaims.Contains('azp') and not MatchStr(LAzp, FOptions.ClientIds) then
  begin
    AError := 'authorized party "' + LAzp + '" is not one of the accepted OAuth clients';
    Exit;
  end;
  if not NumClaim(AClaims, 'expires_in', LExpiresIn) or (LExpiresIn <= 0) then
  begin
    AError := 'expired';
    Exit;
  end;
  LEmail := MCPStrClaim(AClaims, 'email').Trim;
  if not BoolClaim(AClaims, 'email_verified', False) then
    LEmail := '';
  if (Length(FOptions.AllowedDomains) > 0) or (Length(FOptions.AllowedEmails) > 0) then
  begin
    if LEmail = '' then
    begin
      AError := 'no verified e-mail (request the "email" scope)';
      Exit;
    end;
    LDomain := LEmail.Substring(LEmail.LastIndexOf('@') + 1);
    if not MatchText(LEmail, FOptions.AllowedEmails) and not MatchText(LDomain, FOptions.AllowedDomains) then
    begin
      AError := 'the account ' + LEmail + ' is not allowed';
      Exit;
    end;
  end;
  AInfo.UserName := IfThen(LEmail <> '', LEmail, MCPStrClaim(AClaims, 'sub'));
  AInfo.Issuer := GOOGLE_ISSUER;
  AInfo.ExpiresAt := IncSecond(UtcNow, LExpiresIn);
  for LScope in MCPScopesFromClaims(AClaims) do
  begin
    AInfo.Scopes := AInfo.Scopes + [LScope];
    for I := Low(ALIASES) to High(ALIASES) do
      if SameStr(LScope, ALIASES[I, 0]) then
        AInfo.Scopes := AInfo.Scopes + [ALIASES[I, 1]];
  end;
  if Assigned(FOptions.OnClaims) and not FOptions.OnClaims(AClaims, AInfo) then
  begin
    AError := 'refused by the claims hook';
    Exit;
  end;
  if AInfo.UserName.Trim.IsEmpty then
  begin
    AError := 'no user (sub or email) in the token info';
    Exit;
  end;
  Result := True;
end;

function TMCPGoogleValidator.Validate(const AToken: string; out AInfo: TMCPTokenInfo;
  out AError: string): Boolean;
var
  LResponse: IMVCRESTResponse;
  LClaims: TJsonObject;
begin
  if FCache.TryGet(AToken, Result, AInfo, AError) then
    Exit;
  Result := False;
  AInfo := Default(TMCPTokenInfo);
  try
    // in the body, not the query string: the token stays out of access logs
    LResponse := NewClient(FOptions.TokenInfoURL, FOptions.HTTPTimeoutMS)
      .Accept('application/json')
      .AddBodyFieldURLEncoded('access_token', AToken)
      .Post;
  except
    on E: Exception do
    begin
      AError := 'tokeninfo failed: ' + E.Message;
      Exit;
    end;
  end;
  if LResponse.StatusCode >= 500 then
  begin
    AError := 'tokeninfo answered HTTP ' + LResponse.StatusCode.ToString;
    Exit; // not cached
  end;
  if LResponse.StatusCode <> 200 then
    AError := 'Google refused the token (HTTP ' + LResponse.StatusCode.ToString + ')'
  else
  begin
    LClaims := ParseObject(LResponse.Content);
    if LClaims = nil then
      AError := 'tokeninfo answered no JSON object'
    else
      try
        Result := Check(LClaims, AInfo, AError);
      finally
        LClaims.Free;
      end;
  end;
  FCache.Put(AToken, Result, AInfo, AError);
end;

{ options }

class function TMCPJWTValidation.Create(const AIssuer, AAudience: string): TMCPJWTValidation;
begin
  Result := Default(TMCPJWTValidation);
  Result.Issuer := AIssuer;
  Result.Audiences := [AAudience];
  Result.RolesClaim := 'roles';
  Result.LeewaySeconds := 60;
  Result.HTTPTimeoutMS := MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS;
  Result.KeysTTLSeconds := 3600;
end;

class function TMCPIntrospection.Create(const AEndpoint, AClientId, AClientSecret,
  AAudience: string): TMCPIntrospection;
begin
  Result := Default(TMCPIntrospection);
  Result.Endpoint := AEndpoint;
  Result.ClientId := AClientId;
  Result.ClientSecret := AClientSecret;
  Result.Audiences := [AAudience];
  Result.RolesClaim := 'roles';
  Result.CacheSeconds := 60;
  Result.HTTPTimeoutMS := MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS;
end;

class function TMCPGoogleValidation.Create(const AClientIds: TArray<string>): TMCPGoogleValidation;
begin
  Result := Default(TMCPGoogleValidation);
  Result.ClientIds := AClientIds;
  Result.TokenInfoURL := GOOGLE_TOKENINFO_URL;
  Result.CacheSeconds := 60;
  Result.HTTPTimeoutMS := MCP_AUTH_DEFAULT_HTTP_TIMEOUT_MS;
end;

function MCPJWTValidator(const AOptions: TMCPJWTValidation): IMCPTokenValidator;
begin
  Result := TMCPJWTValidator.Create(AOptions);
end;

function MCPIntrospectionValidator(const AOptions: TMCPIntrospection): IMCPTokenValidator;
begin
  Result := TMCPIntrospectionValidator.Create(AOptions);
end;

function MCPGoogleValidator(const AOptions: TMCPGoogleValidation): IMCPTokenValidator;
begin
  Result := TMCPGoogleValidator.Create(AOptions);
end;

end.
