unit TestAuthHandlerU;

interface

uses
  System.Generics.Collections, MVCFramework, MVCFramework.Filters, MVCFramework.JWT;

const
  TEST_JWT_SECRET = 'a-secret-long-enough-not-to-be-refused-at-startup';

// A JWT in front of the endpoint with the generic DMVC bearer filter: the token
// made by the JWT middleware's /login is verified here, by path, so no handler
// has to know the MCP classes. A new TJWT per call (it is not thread-safe); the
// claims to check are explicit; a token with no user name is refused.
function JWTBearerValidator(const ASecret: string; const AChecks: TJWTCheckableClaims): TMVCBearerValidator;

type
  { Requires a JWT for everything except the login URL. With ALax set it
    requires nothing: the misconfiguration of a handler that does not know the
    MCP endpoint (a valid token is still read when one is presented). }
  TTestAuthHandler = class(TInterfacedObject, IMVCAuthenticationHandler)
  private
    FLax: Boolean;
  public
    constructor Create(ALax: Boolean = False);
  protected
    procedure OnRequest(const AContext: TWebContext; const AControllerQualifiedClassName: string;
      const AActionName: string; var AAuthenticationRequired: Boolean);
    procedure OnAuthentication(const AContext: TWebContext; const AUserName: string;
      const APassword: string; AUserRoles: TList<string>; var AIsValid: Boolean;
      const ASessionData: TSessionData);
    procedure OnAuthorization(const AContext: TWebContext; AUserRoles: TList<string>;
      const AControllerQualifiedClassName: string; const AActionName: string;
      var AIsAuthorized: Boolean);
  end;

implementation

uses
  System.SysUtils;

function JWTBearerValidator(const ASecret: string; const AChecks: TJWTCheckableClaims): TMVCBearerValidator;
begin
  Result :=
    function(const AToken: string; out AUserName: string; var ARoles: TArray<string>): Boolean
    var
      LJWT: TJWT;
      LError: string;
    begin
      Result := False;
      AUserName := '';
      LJWT := TJWT.Create(ASecret);
      try
        LJWT.RegClaimsToChecks := AChecks;
        if not LJWT.LoadToken(AToken, LError) then
          Exit;
        AUserName := LJWT.CustomClaims['username'];
        if AUserName.IsEmpty then
          Exit;
        if not LJWT.CustomClaims['roles'].IsEmpty then
          ARoles := LJWT.CustomClaims['roles'].Split([',']);
        Result := True;
      finally
        LJWT.Free;
      end;
    end;
end;

constructor TTestAuthHandler.Create(ALax: Boolean);
begin
  inherited Create;
  FLax := ALax;
end;

procedure TTestAuthHandler.OnRequest(const AContext: TWebContext;
  const AControllerQualifiedClassName, AActionName: string; var AAuthenticationRequired: Boolean);
begin
  AAuthenticationRequired := not FLax;
end;

procedure TTestAuthHandler.OnAuthentication(const AContext: TWebContext; const AUserName,
  APassword: string; AUserRoles: TList<string>; var AIsValid: Boolean; const ASessionData: TSessionData);
begin
  AIsValid := (AUserName = 'alice') and (APassword = 'wonderland');
  if AIsValid then
    AUserRoles.Add('operator');
end;

procedure TTestAuthHandler.OnAuthorization(const AContext: TWebContext; AUserRoles: TList<string>;
  const AControllerQualifiedClassName, AActionName: string; var AIsAuthorized: Boolean);
begin
  AIsAuthorized := True;
end;

end.
