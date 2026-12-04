// ***************************************************************************
//
// MCP Server for DMVCFramework - build check of the bridge code generator
//
// Copyright (c) 2010-2026 Daniele Teti
//
// ***************************************************************************
//
// build_all.bat runs quickstart_codegen, then builds this program with the
// unit it generated: a generator that writes Pascal which does not compile
// fails the build.
//
// ***************************************************************************
program CodeGenCheck;

{$APPTYPE CONSOLE}

uses
  System.SysUtils,
  MVCFramework.MCP.Server,
  MCPTBooksProviderU in '..\..\quickstart\quickstart_codegen\bin\generated\MCPTBooksProviderU.pas';

begin
  WriteLn(TBooksMCPProvider.ClassName);
end.
