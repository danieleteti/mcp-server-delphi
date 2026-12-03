// ***************************************************************************
//
// MCP Server for Delphi and Delphi MVC Framework
//
// Copyright (c) 2025-2026 Daniele Teti
//
// https://github.com/danieleteti/mcp-server-delphi
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
// http://www.apache.org/licenses/LICENSE-2.0
//
// ***************************************************************************

unit EngineConfigU;

interface

uses
  MVCFramework;

procedure ConfigureEngine(AEngine: TMVCEngine);
{ The path of the MCP endpoint (.env mcp.path, default /mcp): several servers
  behind one host or reverse proxy each get their own (/mysql, /postgresql). }
function MCPPath: string;

implementation

uses
  MVCFramework.Commons,
  MVCFramework.MCP.Server,
  // Provider units self-register in their `initialization` sections: just
  // listing them here is enough to activate them.
  MyToolsU,
  MyResourcesU,
  MyPromptsU;

procedure ConfigureEngine(AEngine: TMVCEngine);
var
  LPath: string;
begin
  LPath := MCPPath;
  // Controllers
  // MCP session termination controller (HTTP DELETE on the endpoint) per spec
  // 2025-03-26. Given the endpoint's path: its own default is /mcp.
  AEngine.AddController(TMCPSessionController, LPath);
  // Controllers - END

  // Published objects
  // MCP endpoint at mcp.path (default "/mcp"). The factory creates a fresh
  // TMCPEndpoint per request; registered tools / resources / prompts are
  // discovered automatically via RTTI at startup (see MyToolsU).
  AEngine.PublishObject(
    function: TObject
    begin
      Result := TMCPServer.Instance.CreatePublishedEndpoint;
    end, LPath);
  // Published objects - END
end;

function MCPPath: string;
begin
  Result := dotEnv.Env('mcp.path', '/mcp');
end;

end.
