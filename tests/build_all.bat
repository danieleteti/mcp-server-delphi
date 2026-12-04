@echo off
rem ----------------------------------------------------------------------
rem Builds the test projects, the sample and the quickstarts (Win64 Debug):
rem   - tests/testproject   - the test MCP server
rem   - tests/clientproject - TMCPClient compliance test
rem   - tests/agentproject  - TMCPOpenAIAgent compliance test (with fake LLM)
rem
rem Set BDS to your RAD Studio install to override the default, e.g.
rem   set BDS=C:\Program Files (x86)\Embarcadero\Studio\23.0
rem ----------------------------------------------------------------------

setlocal
if not defined BDS SET "BDS=C:\Program Files (x86)\Embarcadero\Studio\37.0"
if not exist "%BDS%\bin\dcc64.exe" (
  echo ERROR: no Delphi compiler at "%BDS%\bin".
  echo Set BDS to your RAD Studio install directory and retry.
  exit /b 1
)
SET FrameworkDir=C:\Windows\Microsoft.NET\Framework
SET FrameworkVersion=v4.0.30319
SET PATH=%FrameworkDir%\%FrameworkVersion%;%BDS%\bin;%PATH%
SET TESTS_DIR=%~dp0

echo === testproject (Win64) ===
msbuild "%TESTS_DIR%testproject\MCPServerUnitTest.dproj" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
if errorlevel 1 exit /b 1

echo.
echo === clientproject (Win64) ===
msbuild "%TESTS_DIR%clientproject\MCPClientTest.dproj" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
if errorlevel 1 exit /b 1

echo.
echo === agentproject (Win64) ===
msbuild "%TESTS_DIR%agentproject\MCPAgentTest.dproj" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
if errorlevel 1 exit /b 1

echo.
echo === logorder probe (Win64) ===
msbuild "%TESTS_DIR%logorder\LogOrderProbe.dproj" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
if errorlevel 1 exit /b 1

rem The sample and the quickstarts are what users build first: they must build too.
for %%P in (sample\MCPServerSample.dproj quickstart\quickstart\QuickStart.dproj quickstart\quickstart_bridge\QuickStartBridge.dproj quickstart\quickstart_codegen\QuickStartCodeGen.dproj quickstart\quickstart_stdio\QuickStartStdio.dproj quickstart\quickstart_stdio_agent\QuickStartStdioAgent.dproj) do (
  echo.
  echo === %%P ^(Win64^) ===
  msbuild "%TESTS_DIR%..\%%P" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
  if errorlevel 1 exit /b 1
)

rem The bridge code generator must write Pascal that compiles.
echo.
echo === codegen check: generate, then build the generated unit (Win64) ===
"%TESTS_DIR%..\quickstart\quickstart_codegen\bin\QuickStartCodeGen.exe" > nul
if errorlevel 1 exit /b 1
msbuild "%TESTS_DIR%codegencheck\CodeGenCheck.dproj" /p:Config=Debug /p:Platform=Win64 /t:Build /v:minimal /nologo
if errorlevel 1 exit /b 1
echo.
echo === ALL TEST PROJECTS BUILT ===
endlocal
