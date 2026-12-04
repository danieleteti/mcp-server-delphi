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

unit MVCFramework.MCP.Server;

interface

uses
  System.SysUtils, System.Classes, System.Rtti, System.TypInfo,
  System.Generics.Collections, System.RegularExpressions,
  JsonDataObjects,
  MVCFramework, MVCFramework.Commons, MVCFramework.JSONRPC,
  MVCFramework.MCP.Types, MVCFramework.MCP.Attributes,
  MVCFramework.MCP.ToolProvider, MVCFramework.MCP.ResourceProvider, MVCFramework.MCP.PromptProvider,
  MVCFramework.MCP.Session, MVCFramework.MCP.RequestHandler;

type
  { Cached parameter descriptor - built once at registration }
  TMCPParamInfo = record
    Name: string;
    JsonSchemaType: string;
    Description: string;
    Required: Boolean;
    TypeKind: TTypeKind;
  end;

  { Cached tool descriptor }
  TMCPToolInfo = class
  public
    Name: string;
    Description: string;
    ProviderClass: TMCPToolProviderClass;
    RttiMethod: TRttiMethod;
    Params: TArray<TMCPParamInfo>;
    InputSchema: TJDOJsonObject;
    { Presentation hints, see MCPToolTitle / MCPReadOnly / ... }
    Title: string;
    ReadOnly, NonDestructive, Idempotent, ClosedWorld: Boolean;
    { Non-nil for dynamic tools (bridge proxy). When set, DoToolsCall calls
      HandlerInstance.InvokeDynamic instead of RTTI dispatch. Not owned here —
      ownership is in TMCPServer.FDynamicProviders. }
    HandlerInstance: TMCPToolProvider;
    function HasAnnotations: Boolean;
    destructor Destroy; override;
  end;

  (* Cached resource descriptor.
     A resource is either:
     - STATIC: URI is a fixed string, IsTemplate=False. Listed in resources/list.
       Method signature: function(const URI: string): TMCPResourceResult;
     - TEMPLATED: URI contains {var} placeholders per RFC 6570 (Level 1),
       IsTemplate=True. Listed in resources/templates/list. Concrete URIs from
       the client are matched at request time via the cached regex Pattern,
       and the captured variable values are passed positionally to the method.
       Method signature: function(const URI, var1, var2, ...: string): TMCPResourceResult;
       Variable order in the signature must match the order of {var} occurrences
       in the template URI; names must match (case-insensitive). *)
  TMCPResourceInfo = class
  public
    URI: string;            // Original URI string from the attribute (with {var} for templates)
    Name: string;
    Description: string;
    MimeType: string;
    ProviderClass: TMCPResourceProviderClass;
    RttiMethod: TRttiMethod;

    IsTemplate: Boolean;
    // Compiled regex for templates. Matches a concrete URI and captures one
    // group per template variable, in declaration order. Unused when not a template.
    Pattern: TRegEx;
    // Variable names extracted from {var} placeholders, in declaration order.
    // Used both for resources/templates/list output and for sanity-checking the
    // method signature at scan time. Empty for static resources.
    VariableNames: TArray<string>;
  end;

  { Cached prompt argument descriptor }
  TMCPPromptArgInfo = record
    Name: string;
    Description: string;
    Required: Boolean;
  end;

  { Cached prompt descriptor }
  TMCPPromptInfo = class
  public
    Name: string;
    Description: string;
    ProviderClass: TMCPPromptProviderClass;
    RttiMethod: TRttiMethod;
    Args: TArray<TMCPPromptArgInfo>;
  end;

  { -----------------------------------------------------------------------
    TMCPServer - shared registry, created once at startup.
    Scans providers via RTTI and caches all metadata.
    Thread-safe for reads (populated at startup, immutable after).
    ----------------------------------------------------------------------- }
  TMCPServer = class
  private class var
    FInstance: TMCPServer;
    FInstanceLock: TObject;
  private
    FServerName: string;
    FServerVersion: string;
    { True once the application assigns them: the defaults are reported, an explicit value is not }
    FServerNameAssigned: Boolean;
    FServerVersionAssigned: Boolean;
    FServerInstructions: string;
    FSessionManager: IMCPSessionManager;
    FTools: TObjectDictionary<string, TMCPToolInfo>;
    FResources: TObjectDictionary<string, TMCPResourceInfo>;
    FPrompts: TObjectDictionary<string, TMCPPromptInfo>;
    FRttiContext: TRttiContext;
    FDynamicProviders: TObjectList<TMCPToolProvider>;
    FSummaryWritten: Boolean;
    FSummaryExtra: TArray<string>;
    FSummaryWarnings: TArray<string>;
    FAllowedOrigins: TArray<string>;
    FListCacheTTLms: Integer;

    procedure AddSummaryWarning(const AText: string);
    procedure SetServerName(const AValue: string);
    procedure SetServerVersion(const AValue: string);
    procedure CheckToolName(const AName: string);
    procedure ScanToolProvider(AProviderClass: TMCPToolProviderClass);
    procedure ScanResourceProvider(AProviderClass: TMCPResourceProviderClass);
    procedure ScanPromptProvider(AProviderClass: TMCPPromptProviderClass);

    class function DelphiTypeToJsonSchema(ATypeKind: TTypeKind; ATypeHandle: PTypeInfo): string;
    function BuildInputSchemaFromParams(const AParams: TArray<TMCPParamInfo>): TJDOJsonObject;
  public
    constructor Create(ASessionManager: IMCPSessionManager = nil);
    destructor Destroy; override;
    class constructor ClassCreate;
    class destructor ClassDestroy;

    { Singleton accessor. Thread-safe, creates the instance on first call. }
    class function Instance: TMCPServer;

    { Writes the registry summary to the log the first time it is called.
      Registration itself never logs: a provider unit registers in its
      initialization section, before the program has configured logging.
      Warnings found while registering (a tool name outside the provider
      alphabet) are written here too, at warning level. A line added after the
      summary is out is logged at once. Safe to call from several threads. }
    procedure LogRegistrySummaryOnce;
    procedure AddSummaryLine(const ALine: string);

    procedure RegisterToolProvider(AProviderClass: TMCPToolProviderClass);
    procedure RegisterResourceProvider(AProviderClass: TMCPResourceProviderClass);
    procedure RegisterPromptProvider(AProviderClass: TMCPPromptProviderClass);

    { Registers a pre-built provider instance. Tools come from
      AProvider.GetDynamicToolDefs. TMCPServer takes ownership of AProvider.
      Must be called during startup before serving requests (same constraint
      as RegisterToolProvider — registry is immutable once requests begin). }
    procedure RegisterDynamicProvider(AProvider: TMCPToolProvider);

    { Creates a published endpoint for use with TMVCEngine.PublishObject }
    function CreatePublishedEndpoint: TObject;

    { Origins a request may carry (case-insensitive, exact). The protocol asks
      the server to validate Origin: a request with an Origin that is not
      listed gets 403. A request with none (native clients) passes. Default:
      no origin allowed. }
    property AllowedOrigins: TArray<string> read FAllowedOrigins write FAllowedOrigins;
    property ServerName: string read FServerName write SetServerName;
    property ServerVersion: string read FServerVersion write SetServerVersion;
    property ServerNameAssigned: Boolean read FServerNameAssigned;
    property ServerVersionAssigned: Boolean read FServerVersionAssigned;
    property ServerInstructions: string read FServerInstructions write FServerInstructions;
    { Modern era: how long a client may keep tools/list, prompts/list,
      resources/list and server/discover (ttlMs). The registry is fixed once the
      server serves, so the default is a minute; 0 = do not cache. }
    property ListCacheTTLms: Integer read FListCacheTTLms write FListCacheTTLms;
    property SessionManager: IMCPSessionManager read FSessionManager;
    property Tools: TObjectDictionary<string, TMCPToolInfo> read FTools;
    property Resources: TObjectDictionary<string, TMCPResourceInfo> read FResources;
    property Prompts: TObjectDictionary<string, TMCPPromptInfo> read FPrompts;
    { Read-only access to dynamic providers — used by TMCPBridgeCodeGen. }
    property DynamicProviders: TObjectList<TMCPToolProvider> read FDynamicProviders;
  end;

  { -----------------------------------------------------------------------
    TMCPEndpoint - published object, created per request by PublishObject.
    Methods are exposed as JSON-RPC by DMVCFramework.
    Slashes are stripped from MCP method names in OnBeforeRoutingHook
    (e.g. tools/list -> ToolsList) for case-insensitive RTTI dispatch.
    ----------------------------------------------------------------------- }
  TMCPEndpoint = class
  private
    FServer: TMCPServer;
    FSessionId: string;
    FHandler: TMCPRequestHandler;
    FRefusedStatus: Integer;
    FRefusedReason: string;
    { Modern era: the protocol error found before routing, answered in
      OnAfterCallHook; the method that was asked (with its slash). }
    FProtoError: Boolean;
    FProtoCode: Integer;
    FProtoStatus: Integer;
    FProtoMessage: string;
    FProtoData: TJDOJsonObject;
    FMcpMethod: string;
    procedure ValidateModernHeaders(const AContext: TWebContext;
      const AMethod: string; AParams: TJDOJsonObject);
    procedure RouteToAnswered(const JSON: TJDOJsonObject);
    procedure LogAnswered;
  public
    constructor Create(AServer: TMCPServer);
    destructor Destroy; override;

    { Hooks called by DMVCFramework JSONRPC publisher }
    procedure OnBeforeParseHook(const Context: TWebContext; const JSON: TJDOJsonObject);
    procedure OnBeforeRoutingHook(const Context: TWebContext; const JSON: TJDOJsonObject);
    procedure OnAfterCallHook(const Context: TWebContext; const JSONResponse: TJDOJsonObject);

    { MCP protocol methods.
      Slashes in MCP method names (e.g. tools/list) are stripped by OnBeforeRoutingHook
      so that tools/list -> ToolsList. The dispatcher uses SameText (case-insensitive). }
    function Initialize(const ProtocolVersion: string;
      [MVCJSONRPCOptional] const Capabilities: TJDOJsonObject;
      [MVCJSONRPCOptional] const ClientInfo: TJDOJsonObject;
      [MVCJSONRPCRestParams] const ExtraParams: TJDOJsonArray): TJDOJsonObject;
    procedure NotificationsInitialized;
    function Ping: TJDOJsonObject;
    function ServerDiscover: TJDOJsonObject;
    function ToolsList: TJDOJsonObject;
    function ToolsCall(const Name: string;
      [MVCJSONRPCOptional] const Arguments: TJDOJsonObject;
      [MVCJSONRPCRestParams] const ExtraParams: TJDOJsonArray): TJDOJsonObject;
    function ResourcesList: TJDOJsonObject;
    function ResourcesTemplatesList: TJDOJsonObject;
    function ResourcesRead(const URI: string;
      [MVCJSONRPCRestParams] const ExtraParams: TJDOJsonArray): TJDOJsonObject;
    function PromptsList: TJDOJsonObject;
    function PromptsGet(const Name: string;
      [MVCJSONRPCOptional] const Arguments: TJDOJsonObject;
      [MVCJSONRPCRestParams] const ExtraParams: TJDOJsonArray): TJDOJsonObject;

    { Where OnBeforeRoutingHook sends a request it has already answered (refused,
      or a protocol error): the publisher finds a method and logs no "method not
      found". Called by a client directly they are an unknown method, like any other. }
    [MVCJSONRPCAllowGET]
    function MCPAnswered: TJDOJsonObject;
    [MVCJSONRPCAllowGET]
    procedure MCPAnsweredNotification;
  end;

  { -----------------------------------------------------------------------
    TMCPSessionController - handles DELETE on the MCP endpoint for session
    cleanup as required by the MCP transport specification.
    Ref: https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#session-management
    Its own path is MCP_ENDPOINT. An endpoint published elsewhere (several
    MCP servers under one host, /mysql, /postgresql, ...) registers it on
    the same path, or the DELETE never reaches it:
      AEngine.AddController(TMCPSessionController, LPath);
      AEngine.PublishObject(..., LPath);
    ----------------------------------------------------------------------- }
  [MVCPath(MCP_ENDPOINT)]
  TMCPSessionController = class(TMVCController)
  public
    [MVCPath]
    [MVCHTTPMethod([httpDELETE])]
    procedure DestroySession;
  end;

implementation

uses
  System.Generics.Defaults, System.NetEncoding, MVCFramework.Logger;

{ 0 when the request may be served; 403 when it carries an Origin that is
  not allowed (the protocol asks the server to validate it); 405 when it is
  not a POST (the JSON-RPC messages of the Streamable HTTP transport). }
function MCPEndpointRefusal(const AContext: TWebContext; AVerbs: TMVCHTTPMethods): Integer;
var
  LOrigin, LAllowed: string;
  LOriginOk: Boolean;
begin
  LOrigin := AContext.Request.Headers['Origin'].Trim;
  LOriginOk := LOrigin.IsEmpty;
  for LAllowed in TMCPServer.Instance.AllowedOrigins do
    if SameText(LOrigin, LAllowed.Trim) then
      LOriginOk := True;
  if not LOriginOk then
    Exit(HTTP_STATUS.Forbidden);
  if AContext.Request.HTTPMethod in AVerbs then
    Result := 0
  else
    Result := HTTP_STATUS.MethodNotAllowed;
end;

{ TMCPToolInfo }

function TMCPToolInfo.HasAnnotations: Boolean;
begin
  Result := (not Title.IsEmpty) or ReadOnly or NonDestructive or Idempotent or
    ClosedWorld;
end;

destructor TMCPToolInfo.Destroy;
begin
  InputSchema.Free;
  inherited;
end;

{ =========================================================================
  TMCPServer - Registry
  ========================================================================= }

procedure TMCPServer.SetServerName(const AValue: string);
begin
  FServerName := AValue;
  FServerNameAssigned := True;
end;

procedure TMCPServer.SetServerVersion(const AValue: string);
begin
  FServerVersion := AValue;
  FServerVersionAssigned := True;
end;

constructor TMCPServer.Create(ASessionManager: IMCPSessionManager);
begin
  inherited Create;
  FServerName    := 'MCPServer';
  FServerVersion := '1.0.0';
  FListCacheTTLms := 60000;
  FTools := TObjectDictionary<string, TMCPToolInfo>.Create([doOwnsValues]);
  FResources := TObjectDictionary<string, TMCPResourceInfo>.Create([doOwnsValues]);
  FPrompts := TObjectDictionary<string, TMCPPromptInfo>.Create([doOwnsValues]);
  FRttiContext := TRttiContext.Create;
  FDynamicProviders := TObjectList<TMCPToolProvider>.Create(True); // owns objects
  if ASessionManager <> nil then
    FSessionManager := ASessionManager
  else
    FSessionManager := TMCPInMemorySessionManager.Create;
end;

class constructor TMCPServer.ClassCreate;
begin
  FInstanceLock := TObject.Create;
end;

class function TMCPServer.Instance: TMCPServer;
begin
  if not Assigned(FInstance) then
  begin
    TMonitor.Enter(FInstanceLock);
    try
      if not Assigned(FInstance) then
        FInstance := TMCPServer.Create;
    finally
      TMonitor.Exit(FInstanceLock);
    end;
  end;
  Result := FInstance;
end;

class destructor TMCPServer.ClassDestroy;
begin
  FreeAndNil(FInstance);
  FreeAndNil(FInstanceLock);
end;

destructor TMCPServer.Destroy;
begin
  FDynamicProviders.Free;
  FTools.Free;
  FResources.Free;
  FPrompts.Free;
  FRttiContext.Free;
  inherited;
end;

procedure TMCPServer.AddSummaryLine(const ALine: string);
var
  LLogNow: Boolean;
begin
  TMonitor.Enter(FInstanceLock);
  try
    LLogNow := FSummaryWritten;
    if not LLogNow then
      FSummaryExtra := FSummaryExtra + [ALine];
  finally
    TMonitor.Exit(FInstanceLock);
  end;
  if LLogNow then
    LogI(ALine);
end;

procedure TMCPServer.AddSummaryWarning(const AText: string);
var
  LLogNow: Boolean;
begin
  TMonitor.Enter(FInstanceLock);
  try
    LLogNow := FSummaryWritten;
    if not LLogNow then
      FSummaryWarnings := FSummaryWarnings + [AText];
  finally
    TMonitor.Exit(FInstanceLock);
  end;
  if LLogNow then
    LogW(AText);
end;

// A tool name outside ^[a-zA-Z0-9_-]{1,128}$ is legal MCP but is rejected by
// every OpenAI-compatible provider, and they reject the whole tools payload
// rather than the single tool - so one bad name silences the entire server for
// any LLM client. The name is the developer's to choose, so this warns
// (later, from the summary) instead of rewriting it.
procedure TMCPServer.CheckToolName(const AName: string);
begin
  if not MCPIsValidToolName(AName) then
    AddSummaryWarning(Format('MCP: tool name "%s" does not match ^[a-zA-Z0-9_-]{1,128}$ - ' +
      'OpenAI/Anthropic-compatible clients will reject the whole tools/list payload. ' +
      'Suggested name: "%s"', [AName, MCPSanitizeToolName(AName)]));
end;

procedure TMCPServer.LogRegistrySummaryOnce;
var
  LNames: TArray<string>;
  LLine: string;
  LExtra, LWarnings: TArray<string>;
begin
  // The flag only goes from False to True: the unlocked read keeps the
  // per-request path off the lock once the summary is out.
  if FSummaryWritten then
    Exit;
  TMonitor.Enter(FInstanceLock);
  try
    if FSummaryWritten then
      Exit;
    FSummaryWritten := True;
    LExtra := FSummaryExtra;
    LWarnings := FSummaryWarnings;
    FSummaryExtra := nil;
    FSummaryWarnings := nil;
  finally
    TMonitor.Exit(FInstanceLock);
  end;
  LNames := FTools.Keys.ToArray;
  TArray.Sort<string>(LNames);
  LogI(Format('MCP: %d tool(s): %s', [Length(LNames), string.Join(', ', LNames)]));
  LNames := FResources.Keys.ToArray;
  TArray.Sort<string>(LNames);
  LogI(Format('MCP: %d resource(s): %s', [Length(LNames), string.Join(', ', LNames)]));
  LNames := FPrompts.Keys.ToArray;
  TArray.Sort<string>(LNames);
  LogI(Format('MCP: %d prompt(s): %s', [Length(LNames), string.Join(', ', LNames)]));
  for LLine in LExtra do
    LogI(LLine);
  for LLine in LWarnings do
    LogW(LLine);
end;

function TMCPServer.CreatePublishedEndpoint: TObject;
begin
  Result := TMCPEndpoint.Create(Self);
end;

procedure TMCPServer.RegisterToolProvider(AProviderClass: TMCPToolProviderClass);
begin
  ScanToolProvider(AProviderClass);
end;

procedure TMCPServer.RegisterResourceProvider(AProviderClass: TMCPResourceProviderClass);
begin
  ScanResourceProvider(AProviderClass);
end;

procedure TMCPServer.RegisterPromptProvider(AProviderClass: TMCPPromptProviderClass);
begin
  ScanPromptProvider(AProviderClass);
end;

procedure TMCPServer.RegisterDynamicProvider(AProvider: TMCPToolProvider);
var
  LDefs: TArray<TMCPDynamicToolDef>;
  LDef: TMCPDynamicToolDef;
  LToolInfo: TMCPToolInfo;
  I: Integer;
  LKey: string;
  LParamInfo: TMCPParamInfo;
begin
  LDefs := AProvider.GetDynamicToolDefs;
  for LDef in LDefs do
  begin
    LToolInfo := TMCPToolInfo.Create;
    try
      LToolInfo.Name := LDef.Name;
      CheckToolName(LToolInfo.Name);
      LToolInfo.Description := LDef.Description;
      LToolInfo.ProviderClass := nil;
      LToolInfo.RttiMethod := nil;
      LToolInfo.HandlerInstance := AProvider;

      SetLength(LToolInfo.Params, Length(LDef.Params));
      for I := 0 to High(LDef.Params) do
      begin
        LParamInfo.Name         := LDef.Params[I].Name;
        LParamInfo.Description  := LDef.Params[I].Description;
        LParamInfo.Required     := LDef.Params[I].Required;
        LParamInfo.TypeKind     := LDef.Params[I].TypeKind;
        LParamInfo.JsonSchemaType := LDef.Params[I].JsonSchemaType;
        LToolInfo.Params[I] := LParamInfo;
      end;

      LToolInfo.InputSchema := BuildInputSchemaFromParams(LToolInfo.Params);

      LKey := LowerCase(LToolInfo.Name);
      if FTools.ContainsKey(LKey) then
        raise Exception.CreateFmt('Duplicate tool name: "%s"', [LToolInfo.Name]);
      FTools.Add(LKey, LToolInfo);
    except
      LToolInfo.Free;
      raise;
    end;
  end;
  FDynamicProviders.Add(AProvider); // take ownership
end;

{ --- RTTI scanning at startup --- }

class function TMCPServer.DelphiTypeToJsonSchema(ATypeKind: TTypeKind; ATypeHandle: PTypeInfo): string;
begin
  case ATypeKind of
    tkUString, tkString, tkLString, tkWString, tkChar, tkWChar:
      Result := 'string';
    tkInteger, tkInt64:
      Result := 'integer';
    tkFloat:
      Result := 'number';
    tkEnumeration:
      if ATypeHandle = TypeInfo(Boolean) then
        Result := 'boolean'
      else
        Result := 'string';
  else
    Result := 'object';
  end;
end;

function TMCPServer.BuildInputSchemaFromParams(const AParams: TArray<TMCPParamInfo>): TJDOJsonObject;
var
  LProperties: TJDOJsonObject;
  LRequired: TJDOJsonArray;
  I: Integer;
begin
  Result := TJDOJsonObject.Create;
  Result.S['type'] := 'object';
  LProperties := Result.O['properties'];
  LRequired := nil;

  for I := 0 to High(AParams) do
  begin
    LProperties.O[AParams[I].Name].S['type'] := AParams[I].JsonSchemaType;
    if not AParams[I].Description.IsEmpty then
      LProperties.O[AParams[I].Name].S['description'] := AParams[I].Description;
    if AParams[I].Required then
    begin
      if LRequired = nil then
        LRequired := Result.A['required'];
      LRequired.Add(AParams[I].Name);
    end;
  end;
end;

procedure TMCPServer.ScanToolProvider(AProviderClass: TMCPToolProviderClass);
var
  LRttiType: TRttiType;
  LMethod: TRttiMethod;
  LAttr: TCustomAttribute;
  LToolAttr: MCPToolAttribute;
  LToolInfo: TMCPToolInfo;
  LRttiParams: TArray<TRttiParameter>;
  LParamAttr: MCPParamAttribute;
  I: Integer;
  LParamInfo: TMCPParamInfo;
  LKey: string;
begin
  LRttiType := FRttiContext.GetType(AProviderClass);
  if LRttiType = nil then
    Exit;

  for LMethod in LRttiType.GetMethods do
  begin
    LToolAttr := nil;
    for LAttr in LMethod.GetAttributes do
    begin
      if LAttr is MCPToolAttribute then
      begin
        LToolAttr := MCPToolAttribute(LAttr);
        Break;
      end;
    end;

    if LToolAttr = nil then
      Continue;

    LToolInfo := TMCPToolInfo.Create;
    try
      LToolInfo.Name := LToolAttr.Name;
      CheckToolName(LToolInfo.Name);
      LToolInfo.Description := LToolAttr.Description;
      LToolInfo.ProviderClass := AProviderClass;
      LToolInfo.RttiMethod := LMethod;
      for LAttr in LMethod.GetAttributes do
      begin
        if LAttr is MCPToolTitleAttribute then
          LToolInfo.Title := MCPToolTitleAttribute(LAttr).Title
        else if LAttr is MCPReadOnlyAttribute then
          LToolInfo.ReadOnly := True
        else if LAttr is MCPNonDestructiveAttribute then
          LToolInfo.NonDestructive := True
        else if LAttr is MCPIdempotentAttribute then
          LToolInfo.Idempotent := True
        else if LAttr is MCPClosedWorldAttribute then
          LToolInfo.ClosedWorld := True;
      end;

      LRttiParams := LMethod.GetParameters;
      SetLength(LToolInfo.Params, Length(LRttiParams));

      for I := 0 to High(LRttiParams) do
      begin
        LParamInfo.Name := LRttiParams[I].Name;
        LParamInfo.TypeKind := LRttiParams[I].ParamType.TypeKind;
        LParamInfo.JsonSchemaType := DelphiTypeToJsonSchema(
          LRttiParams[I].ParamType.TypeKind,
          LRttiParams[I].ParamType.Handle);

        LParamAttr := nil;
        for LAttr in LRttiParams[I].GetAttributes do
        begin
          if LAttr is MCPParamAttribute then
          begin
            LParamAttr := MCPParamAttribute(LAttr);
            Break;
          end;
        end;

        if LParamAttr = nil then
          raise Exception.CreateFmt(
            'Tool "%s": parameter "%s" is missing [MCPParam] attribute',
            [LToolAttr.Name, LParamInfo.Name]);

        LParamInfo.Description := LParamAttr.Description;
        LParamInfo.Required := LParamAttr.Required;
        LToolInfo.Params[I] := LParamInfo;
      end;

      LToolInfo.InputSchema := BuildInputSchemaFromParams(LToolInfo.Params);

      LKey := LowerCase(LToolInfo.Name);
      if FTools.ContainsKey(LKey) then
        raise Exception.CreateFmt('Duplicate tool name: "%s"', [LToolInfo.Name]);
      FTools.Add(LKey, LToolInfo);
    except
      LToolInfo.Free;
      raise;
    end;

  end;
end;

(* Parses an MCP resource URI for RFC 6570 Level 1 placeholders ({var}).

   Returns True if the URI contains at least one {var} placeholder (it is then
   a template). Outputs the list of variable names in declaration order and a
   compiled anchored regex with one capture group per variable.

   The regex semantics for Level 1: each {var} matches one or more characters
   excluding '/' (path separator). This is the standard interpretation used by
   reference MCP implementations and is sufficient for path-segment templates
   like 'erp://customers/{id}' or 'weather://forecast/{city}/{date}'.

   Returns False when the URI has no placeholders — the URI is treated as a
   static resource and the regex is not used. *)
function ParseURITemplate(const ATemplate: string;
  out AVarNames: TArray<string>; out APattern: TRegEx): Boolean;
var
  LSB: TStringBuilder;
  I, LStart: Integer;
  LVarName: string;
  LLiteral: string;
  LVarList: TList<string>;
begin
  AVarNames := nil;
  Result := False;

  if Pos('{', ATemplate) = 0 then
    Exit;

  LVarList := TList<string>.Create;
  LSB := TStringBuilder.Create;
  try
    LSB.Append('^');
    I := 1;
    LStart := 1;
    while I <= Length(ATemplate) do
    begin
      if ATemplate[I] = '{' then
      begin
        // Flush literal segment, escaped for regex
        if I > LStart then
        begin
          LLiteral := Copy(ATemplate, LStart, I - LStart);
          LSB.Append(TRegEx.Escape(LLiteral));
        end;

        // Read until matching '}' — we accept simple Level 1 names only.
        // Reject empty placeholders and operator forms like {+var}, {#var}, {?var}:
        // these are higher RFC 6570 levels not supported by this implementation.
        Inc(I);
        LStart := I;
        while (I <= Length(ATemplate)) and (ATemplate[I] <> '}') do
          Inc(I);
        if I > Length(ATemplate) then
          raise Exception.CreateFmt(
            'Invalid URI template "%s": unmatched "{" at position %d',
            [ATemplate, LStart - 1]);

        LVarName := Copy(ATemplate, LStart, I - LStart);
        if LVarName = '' then
          raise Exception.CreateFmt(
            'Invalid URI template "%s": empty placeholder "{}" at position %d',
            [ATemplate, LStart - 1]);
        if CharInSet(LVarName[1], ['+', '#', '.', '/', ';', '?', '&']) then
          raise Exception.CreateFmt(
            'Invalid URI template "%s": operator "%s" is RFC 6570 Level 2+ ' +
            'and not supported. Use plain {name} (Level 1).',
            [ATemplate, LVarName[1]]);

        LVarList.Add(LVarName);
        LSB.Append('([^/]+)');

        Inc(I);          // skip closing brace
        LStart := I;
      end
      else
        Inc(I);
    end;

    // Trailing literal
    if LStart <= Length(ATemplate) then
      LSB.Append(TRegEx.Escape(Copy(ATemplate, LStart, MaxInt)));
    LSB.Append('$');

    AVarNames := LVarList.ToArray;
    APattern := TRegEx.Create(LSB.ToString);
    Result := True;
  finally
    LSB.Free;
    LVarList.Free;
  end;
end;

{ Validates that a resource method's signature is compatible with the
  registered URI (template or static). Static resources expect exactly one
  string parameter (the URI). Templated resources expect one URI parameter
  plus one string parameter per template variable; parameter names must
  match the variable names case-insensitively, in template-declaration order. }
procedure ValidateResourceSignature(const AInfo: TMCPResourceInfo);
var
  LRttiParams: TArray<TRttiParameter>;
  I: Integer;
  LExpected: Integer;
begin
  LRttiParams := AInfo.RttiMethod.GetParameters;

  if not AInfo.IsTemplate then
  begin
    if Length(LRttiParams) <> 1 then
      raise Exception.CreateFmt(
        'Resource "%s" (URI "%s") must have exactly one parameter (the URI), got %d. ' +
        'Use a templated URI like "scheme://path/{var}" if you need variables.',
        [AInfo.Name, AInfo.URI, Length(LRttiParams)]);
    Exit;
  end;

  LExpected := 1 + Length(AInfo.VariableNames);
  if Length(LRttiParams) <> LExpected then
    raise Exception.CreateFmt(
      'Resource "%s" (URI template "%s") declares %d variable(s) but method ' +
      'has %d parameter(s). Expected %d (URI + one per variable).',
      [AInfo.Name, AInfo.URI, Length(AInfo.VariableNames),
       Length(LRttiParams), LExpected]);

  // First parameter is the URI itself (any string-typed name) — no name check.
  // Subsequent parameters must match the template variable names by name
  // (case-insensitive), preserving order. This way the method signature is
  // self-documenting: parameter "city" binds to placeholder "city" in the template.
  for I := 0 to High(AInfo.VariableNames) do
  begin
    if not SameText(LRttiParams[I + 1].Name, AInfo.VariableNames[I]) then
      raise Exception.CreateFmt(
        'Resource "%s": method parameter #%d is named "%s" but the template ' +
        'expects "%s" at this position. Rename the parameter to match the ' +
        '{%s} placeholder (case-insensitive).',
        [AInfo.Name, I + 2, LRttiParams[I + 1].Name,
         AInfo.VariableNames[I], AInfo.VariableNames[I]]);
  end;
end;

procedure TMCPServer.ScanResourceProvider(AProviderClass: TMCPResourceProviderClass);
var
  LRttiType: TRttiType;
  LMethod: TRttiMethod;
  LAttr: TCustomAttribute;
  LResAttr: MCPResourceAttribute;
  LInfo: TMCPResourceInfo;
  LKey: string;
begin
  LRttiType := FRttiContext.GetType(AProviderClass);
  if LRttiType = nil then
    Exit;

  for LMethod in LRttiType.GetMethods do
  begin
    for LAttr in LMethod.GetAttributes do
    begin
      if LAttr is MCPResourceAttribute then
      begin
        LResAttr := MCPResourceAttribute(LAttr);
        LInfo := TMCPResourceInfo.Create;
        try
          LInfo.URI := LResAttr.URI;
          LInfo.Name := LResAttr.Name;
          LInfo.Description := LResAttr.Description;
          LInfo.MimeType := LResAttr.MimeType;
          LInfo.ProviderClass := AProviderClass;
          LInfo.RttiMethod := LMethod;

          LInfo.IsTemplate := ParseURITemplate(LInfo.URI,
            LInfo.VariableNames, LInfo.Pattern);

          ValidateResourceSignature(LInfo);

          LKey := LowerCase(LInfo.URI);
          if FResources.ContainsKey(LKey) then
            raise Exception.CreateFmt('Duplicate resource URI: "%s"', [LInfo.URI]);
          FResources.Add(LKey, LInfo);
        except
          LInfo.Free;
          raise;
        end;
      end;
    end;
  end;
end;

procedure TMCPServer.ScanPromptProvider(AProviderClass: TMCPPromptProviderClass);
var
  LRttiType: TRttiType;
  LMethod: TRttiMethod;
  LAttr, LInnerAttr: TCustomAttribute;
  LPromptAttr: MCPPromptAttribute;
  LArgAttr: MCPPromptArgAttribute;
  LInfo: TMCPPromptInfo;
  LKey: string;
begin
  LRttiType := FRttiContext.GetType(AProviderClass);
  if LRttiType = nil then
    Exit;

  for LMethod in LRttiType.GetMethods do
  begin
    LPromptAttr := nil;
    for LAttr in LMethod.GetAttributes do
    begin
      if LAttr is MCPPromptAttribute then
      begin
        LPromptAttr := MCPPromptAttribute(LAttr);
        Break;
      end;
    end;

    if LPromptAttr = nil then
      Continue;

    LInfo := TMCPPromptInfo.Create;
    try
      LInfo.Name := LPromptAttr.Name;
      LInfo.Description := LPromptAttr.Description;
      LInfo.ProviderClass := AProviderClass;
      LInfo.RttiMethod := LMethod;

      for LInnerAttr in LMethod.GetAttributes do
      begin
        if LInnerAttr is MCPPromptArgAttribute then
        begin
          LArgAttr := MCPPromptArgAttribute(LInnerAttr);
          SetLength(LInfo.Args, Length(LInfo.Args) + 1);
          LInfo.Args[High(LInfo.Args)].Name := LArgAttr.Name;
          LInfo.Args[High(LInfo.Args)].Description := LArgAttr.Description;
          LInfo.Args[High(LInfo.Args)].Required := LArgAttr.Required;
        end;
      end;

      LKey := LowerCase(LInfo.Name);
      if FPrompts.ContainsKey(LKey) then
        raise Exception.CreateFmt('Duplicate prompt name: "%s"', [LInfo.Name]);
      FPrompts.Add(LKey, LInfo);
    except
      LInfo.Free;
      raise;
    end;
  end;
end;

{ =========================================================================
  TMCPEndpoint - Published object (one per request)
  ========================================================================= }

constructor TMCPEndpoint.Create(AServer: TMCPServer);
begin
  inherited Create;
  FServer := AServer;
  FHandler := TMCPRequestHandler.Create(AServer);
  AServer.LogRegistrySummaryOnce;
end;

destructor TMCPEndpoint.Destroy;
begin
  FProtoData.Free;
  FHandler.Free;
  inherited;
end;

{ --- Hooks --- }

procedure TMCPEndpoint.OnBeforeParseHook(const Context: TWebContext; const JSON: TJDOJsonObject);
begin
  { Called before the body is parsed (DMVCFramework after 3.5.0 rc12; JSON
    is nil): a body that is not JSON gets the same 403 or 405 as one that is,
    from OnAfterCallHook. A valid body is checked again in OnBeforeRoutingHook. }
  FRefusedStatus := MCPEndpointRefusal(Context, [httpPOST]);
end;

procedure TMCPEndpoint.OnBeforeRoutingHook(const Context: TWebContext; const JSON: TJDOJsonObject);
var
  LMethod: string;
  LParams: TJDOJsonObject;
begin
  { Protocol rules, always on: Origin and verb. Nothing is looked up or
    dispatched; the method is replaced by one that does not exist and
    OnAfterCallHook turns the outcome into the refusal. }
  FRefusedStatus := MCPEndpointRefusal(Context, [httpPOST]);
  if FRefusedStatus <> 0 then
  begin
    if FRefusedStatus = HTTP_STATUS.Forbidden then
      FRefusedReason := Format('Origin "%s" is not in AllowedOrigins',
        [Context.Request.Headers['Origin'].Trim])
    else
      FRefusedReason := Format('verb %s is not allowed', [Context.Request.HTTPMethodAsString]);
    RouteToAnswered(JSON);
    Exit;
  end;

  LMethod := JSON.S[JSONRPC_METHOD];
  FMcpMethod := LMethod;
  JSON.S[JSONRPC_METHOD] := LMethod.Replace('/', '');
  if JSON.Contains('params') and (JSON.Types['params'] = jdtObject) then
    LParams := JSON.O['params']
  else
    LParams := nil;

  { Always capture the incoming session id. It is empty for the very first
    `initialize` call (that is how the client signals "give me a session")
    but present on every subsequent request - including `ping`. Storing it
    here unconditionally lets OnAfterCallHook echo it back via
    `Mcp-Session-Id`, which the MCP spec requires on every response
    after initialize. }
  FSessionId := Context.Request.Headers[MCP_SESSION_HEADER];
  FHandler.SessionId := FSessionId;
  FHandler.Context := Context;
  FHandler.Transport := TMCPTransportKind.Http;

  { Modern request (2026-07-28): no session, version and capabilities in
    params._meta, mirrored in the MCP-Protocol-Version / Mcp-Method / Mcp-Name
    headers. Legacy request: validation is skipped only for methods that can
    legitimately arrive without a session (`initialize` creates one,
    `notifications/initialized` is its ack); every other method - `ping`
    included - must carry a valid session or the server replies with a
    JSON-RPC error. PrepareRequest does both. }
  try
    FHandler.PrepareRequest(LMethod, LParams);
    if FHandler.Modern then
      ValidateModernHeaders(Context, LMethod, LParams);
  except
    on E: EMCPSessionError do
    begin
      { Streamable HTTP (2025-03-26): a request without Mcp-Session-Id gets
        400 Bad Request; one with a session the server does not know (never
        issued, deleted, expired) MUST get 404 Not Found, which tells the
        client to initialize again. The body is the JSON-RPC session error. }
      FProtoError := True;
      FProtoCode := MCP_ERR_SESSION;
      if FSessionId.IsEmpty then
        FProtoStatus := HTTP_STATUS.BadRequest
      else
        FProtoStatus := HTTP_STATUS.NotFound;
      FProtoMessage := E.Message;
      RouteToAnswered(JSON);
      Exit;
    end;
    on E: EMCPProtocolError do
    begin
      { Answered in OnAfterCallHook with the HTTP status the spec asks for;
        nothing is dispatched. }
      FProtoError := True;
      FProtoCode := E.Code;
      FProtoStatus := E.HTTPStatus;
      FProtoMessage := E.Message;
      if E.Data <> nil then
        FProtoData := TJDOJsonObject.Parse(E.Data.ToJSON(False)) as TJDOJsonObject;
      RouteToAnswered(JSON);
      Exit;
    end;
  end;

  if FHandler.Modern then
  begin
    { No sessions in this era: an Mcp-Session-Id is ignored and never echoed. }
    FSessionId := '';
    FHandler.SessionId := '';
  end;

  { _meta (any era: progressToken and the like) is not a parameter of the
    method, and neither is the cursor of a */list: there is no pagination,
    every list is one page. The dispatcher must not see them, or a method
    without parameters answers -32602 (MCP Inspector then shows no tools). }
  if LParams <> nil then
  begin
    LParams.Remove('_meta');
    if LMethod.EndsWith('/list') then
      LParams.Remove('cursor');
  end;
end;

procedure TMCPEndpoint.RouteToAnswered(const JSON: TJDOJsonObject);
begin
  { a notification has no id and must reach a procedure, a request a function }
  if JSON.Contains(JSONRPC_ID) then
    JSON.S[JSONRPC_METHOD] := 'MCPAnswered'
  else
    JSON.S[JSONRPC_METHOD] := 'MCPAnsweredNotification';
  JSON.Remove('params');
end;

procedure TMCPEndpoint.LogAnswered;
begin
  if FRefusedStatus <> 0 then
    LogW(Format('MCP: request refused with %d: %s', [FRefusedStatus, FRefusedReason]))
  else if FProtoError then
    LogW(Format('MCP: protocol error %d (HTTP %d): %s', [FProtoCode, FProtoStatus, FProtoMessage]))
  else
    raise EMVCJSONRPCMethodNotFound.Create('MCPAnswered');
end;

function TMCPEndpoint.MCPAnswered: TJDOJsonObject;
begin
  LogAnswered;
  Result := TJDOJsonObject.Create; // replaced by OnAfterCallHook
end;

procedure TMCPEndpoint.MCPAnsweredNotification;
begin
  LogAnswered;
end;

{ Spec 2026-07-28, Streamable HTTP, "Server Validation": the headers that
  intermediaries route on must say what the body says. }
procedure TMCPEndpoint.ValidateModernHeaders(const AContext: TWebContext;
  const AMethod: string; AParams: TJDOJsonObject);

  function Mismatch(const AMessage: string): EMCPProtocolError;
  begin
    Result := EMCPProtocolError.Create(MCP_ERR_HEADER_MISMATCH, 400,
      'Header mismatch: ' + AMessage);
  end;

  { =?base64?...?= carries a value that is not plain ASCII. }
  function DecodeHeader(const AValue: string): string;
  begin
    if AValue.StartsWith('=?base64?') and AValue.EndsWith('?=') then
      Result := TEncoding.UTF8.GetString(TNetEncoding.Base64.DecodeStringToBytes(
        Copy(AValue, 10, Length(AValue) - 11)))
    else
      Result := AValue;
  end;

var
  LHeader, LExpected: string;
begin
  LHeader := AContext.Request.Headers['MCP-Protocol-Version'];
  if LHeader <> MCP_PROTOCOL_VERSION_MODERN then
    raise Mismatch('MCP-Protocol-Version is "' + LHeader + '", the body says "' +
      MCP_PROTOCOL_VERSION_MODERN + '"');

  LHeader := AContext.Request.Headers['Mcp-Method'];
  if LHeader <> AMethod then
    raise Mismatch('Mcp-Method is "' + LHeader + '", the body says "' + AMethod + '"');

  LExpected := '';
  if SameText(AMethod, 'tools/call') or SameText(AMethod, 'prompts/get') then
    LExpected := AParams.S['name']
  else if SameText(AMethod, 'resources/read') then
    LExpected := AParams.S['uri']
  else
    Exit;
  LHeader := AContext.Request.Headers['Mcp-Name'];
  try
    LHeader := DecodeHeader(LHeader);
  except
    raise Mismatch('Mcp-Name is not valid base64');
  end;
  if LHeader <> LExpected then
    raise Mismatch('Mcp-Name is "' + LHeader + '", the body says "' + LExpected + '"');
end;

procedure TMCPEndpoint.OnAfterCallHook(const Context: TWebContext; const JSONResponse: TJDOJsonObject);
var
  LBody: TJDOJsonObject;
begin
  if (FRefusedStatus <> 0) or FProtoError then
  begin
    { A notification has no response object: the error body is written here }
    if Assigned(JSONResponse) then
      LBody := JSONResponse
    else
      LBody := TJDOJsonObject.Create;
    try
      if FRefusedStatus <> 0 then
      begin
        Context.Response.StatusCode := FRefusedStatus;
        if FRefusedStatus = HTTP_STATUS.MethodNotAllowed then
          Context.Response.SetCustomHeader('Allow', 'POST, DELETE');
        LBody.Clear;
        LBody.S['jsonrpc'] := '2.0';
        LBody.O['error'].I['code'] := -32600;
        if FRefusedStatus = HTTP_STATUS.MethodNotAllowed then
          LBody.O['error'].S['message'] := 'Method Not Allowed'
        else
          LBody.O['error'].S['message'] := 'Forbidden';
      end
      else
      begin
        if FProtoStatus <> 0 then
          Context.Response.StatusCode := FProtoStatus;
        { Keep the id the dispatcher copied from the request. }
        LBody.Remove('result');
        LBody.Remove('error');
        LBody.S['jsonrpc'] := '2.0';
        LBody.O['error'].I['code'] := FProtoCode;
        LBody.O['error'].S['message'] := FProtoMessage;
        if FProtoData <> nil then
          LBody.O['error'].O['data'] :=
            TJDOJsonObject.Parse(FProtoData.ToJSON(False)) as TJDOJsonObject;
      end;
      if LBody <> JSONResponse then
      begin
        Context.Response.ContentType := TMVCMediaType.APPLICATION_JSON;
        Context.Response.Content := LBody.ToJSON;
      end;
    finally
      if LBody <> JSONResponse then
        LBody.Free;
    end;
    Exit;
  end;

  if FHandler.Modern and Assigned(JSONResponse) then
  begin
    if JSONResponse.Contains('result') and (JSONResponse.Types['result'] = jdtObject) then
      FHandler.DecorateResult(FMcpMethod, JSONResponse.O['result'])
    else if JSONResponse.Contains('error') and
            (JSONResponse.O['error'].I['code'] = -32601) then
      { Unknown method: the spec tells it from a legacy server by the 404 and
        this JSON-RPC body. }
      Context.Response.StatusCode := 404;
  end;

  { Set session header on every response }
  if not FSessionId.IsEmpty then
    Context.Response.SetCustomHeader(MCP_SESSION_HEADER, FSessionId);

  { MCP Streamable HTTP transport: notifications must return 202 Accepted
    (JSON-RPC framework returns 204 No Content by default).
    Ref: https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#sending-notifications-1 }
  if Context.Response.StatusCode = 204 then
    Context.Response.StatusCode := 202;
end;

{ --- MCP protocol methods --- }

function TMCPEndpoint.Initialize(const ProtocolVersion: string;
  const Capabilities: TJDOJsonObject; const ClientInfo: TJDOJsonObject;
  const ExtraParams: TJDOJsonArray): TJDOJsonObject;
var
  LParams: TJDOJsonObject;
begin
  LParams := TJDOJsonObject.Create;
  try
    LParams.S['protocolVersion'] := ProtocolVersion;
    if Capabilities <> nil then
      LParams.O['capabilities'] :=
        TJDOJsonObject.Parse(Capabilities.ToJSON(False)) as TJDOJsonObject;
    if ClientInfo <> nil then
      LParams.O['clientInfo'] :=
        TJDOJsonObject.Parse(ClientInfo.ToJSON(False)) as TJDOJsonObject;
    Result := FHandler.DoInitialize(LParams);
    FSessionId := FHandler.SessionId;
  finally
    LParams.Free;
  end;
end;

procedure TMCPEndpoint.NotificationsInitialized;
begin
  FHandler.DoNotificationsInitialized;
end;

function TMCPEndpoint.Ping: TJDOJsonObject;
begin
  Result := FHandler.DoPing;
end;

function TMCPEndpoint.ServerDiscover: TJDOJsonObject;
begin
  Result := FHandler.DoServerDiscover;
end;

function TMCPEndpoint.ToolsList: TJDOJsonObject;
begin
  Result := FHandler.DoToolsList;
end;

function TMCPEndpoint.ToolsCall(const Name: string; const Arguments: TJDOJsonObject;
  const ExtraParams: TJDOJsonArray): TJDOJsonObject;
var
  LParams: TJDOJsonObject;
begin
  LParams := TJDOJsonObject.Create;
  try
    LParams.S['name'] := Name;
    if Arguments <> nil then
      LParams.O['arguments'] :=
        TJDOJsonObject.Parse(Arguments.ToJSON(False)) as TJDOJsonObject;
    try
      Result := FHandler.DoToolsCall(LParams);
    except
      on E: EMCPProtocolError do
        raise EMVCJSONRPCError.Create(E.Code, E.Message);
    end;
  finally
    LParams.Free;
  end;
end;

function TMCPEndpoint.ResourcesList: TJDOJsonObject;
begin
  Result := FHandler.DoResourcesList;
end;

function TMCPEndpoint.ResourcesTemplatesList: TJDOJsonObject;
begin
  Result := FHandler.DoResourcesTemplatesList;
end;

function TMCPEndpoint.ResourcesRead(const URI: string;
  const ExtraParams: TJDOJsonArray): TJDOJsonObject;
var
  LParams: TJDOJsonObject;
begin
  LParams := TJDOJsonObject.Create;
  try
    LParams.S['uri'] := URI;
    try
      Result := FHandler.DoResourcesRead(LParams);
    except
      on E: EMCPProtocolError do
        raise EMVCJSONRPCError.Create(E.Code, E.Message);
    end;
  finally
    LParams.Free;
  end;
end;

function TMCPEndpoint.PromptsList: TJDOJsonObject;
begin
  Result := FHandler.DoPromptsList;
end;

function TMCPEndpoint.PromptsGet(const Name: string; const Arguments: TJDOJsonObject;
  const ExtraParams: TJDOJsonArray): TJDOJsonObject;
var
  LParams: TJDOJsonObject;
begin
  LParams := TJDOJsonObject.Create;
  try
    LParams.S['name'] := Name;
    if Arguments <> nil then
      LParams.O['arguments'] :=
        TJDOJsonObject.Parse(Arguments.ToJSON(False)) as TJDOJsonObject;
    try
      Result := FHandler.DoPromptsGet(LParams);
    except
      on E: EMCPProtocolError do
        raise EMVCJSONRPCError.Create(E.Code, E.Message);
    end;
  finally
    LParams.Free;
  end;
end;

{ TMCPSessionController }

procedure TMCPSessionController.DestroySession;
var
  LSessionId: string;
  LErr: TJDOJsonObject;
  LStatus: Integer;
begin
  LStatus := MCPEndpointRefusal(Context, [httpDELETE]);
  if LStatus <> 0 then
  begin
    ResponseStatus(LStatus);
    Exit;
  end;
  LSessionId := Context.Request.Headers[MCP_SESSION_HEADER];
  if LSessionId.IsEmpty then
  begin
    ResponseStatus(400);
    LErr := TJDOJsonObject.Create;
    LErr.S['error'] := 'Missing session id';
    Render(LErr, True);
    Exit;
  end;

  if not TMCPServer.Instance.SessionManager.SessionExists(LSessionId) then
  begin
    ResponseStatus(404);
    LErr := TJDOJsonObject.Create;
    LErr.S['error'] := 'Session not found';
    Render(LErr, True);
    Exit;
  end;

  TMCPServer.Instance.SessionManager.DestroySession(LSessionId);
  LogI('MCP: Session destroyed ' + LSessionId);
  ResponseStatus(204);
end;

end.
