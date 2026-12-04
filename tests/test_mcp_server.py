#!/usr/bin/env python3
"""
Comprehensive MCP Server compliance test suite.
Tests all MCP protocol methods, JSON-RPC 2.0 compliance, session management,
tool/resource/prompt execution, and all TMCPToolResult content types
against a running MCP test server.

Usage:
    python test_mcp_server.py [--url http://localhost:8080/mcp] [--verbose]
"""

import argparse
import base64
import json
import re
import sys
import uuid
import requests
from typing import Optional

# --- Configuration ---

DEFAULT_URL = "http://localhost:8080/mcp"
MCP_PROTOCOL_VERSION = "2025-03-26"
SESSION_HEADER = "Mcp-Session-Id"

# --- Helpers ---

class MCPTestClient:
    def __init__(self, base_url: str, verbose: bool = False):
        self.base_url = base_url
        self.verbose = verbose
        self.session_id: Optional[str] = None
        self.request_id = 0

    def next_id(self) -> int:
        self.request_id += 1
        return self.request_id

    def post(self, payload: dict | list, include_session: bool = True) -> requests.Response:
        headers = {"Content-Type": "application/json"}
        if include_session and self.session_id:
            headers[SESSION_HEADER] = self.session_id
        if self.verbose:
            print(f"  >>> POST {json.dumps(payload, indent=2)}")
        resp = requests.post(self.base_url, json=payload, headers=headers)
        if self.verbose:
            print(f"  <<< {resp.status_code} {resp.text[:500]}")
        return resp

    def rpc_request(self, method: str, params: dict = None,
                    include_session: bool = True) -> requests.Response:
        payload = {
            "jsonrpc": "2.0",
            "id": self.next_id(),
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        return self.post(payload, include_session)

    def rpc_notification(self, method: str, params: dict = None,
                         include_session: bool = True) -> requests.Response:
        payload = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        return self.post(payload, include_session)

    def delete(self) -> requests.Response:
        headers = {}
        if self.session_id:
            headers[SESSION_HEADER] = self.session_id
        return requests.delete(self.base_url, headers=headers)

    def call_tool(self, name: str, arguments: dict = None) -> requests.Response:
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        return self.rpc_request("tools/call", params)


# --- Test infrastructure ---

class TestResult:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.errors: list[str] = []

    def ok(self, name: str):
        self.passed += 1
        print(f"  [PASS] {name}")

    def fail(self, name: str, reason: str):
        self.failed += 1
        self.errors.append(f"{name}: {reason}")
        print(f"  [FAIL] {name} -- {reason}")

    def summary(self):
        total = self.passed + self.failed
        print(f"\n{'='*60}")
        print(f"Results: {self.passed}/{total} passed, {self.failed} failed")
        if self.errors:
            print("\nFailures:")
            for e in self.errors:
                print(f"  - {e}")
        print(f"{'='*60}")
        return self.failed == 0


def assert_jsonrpc(result: TestResult, name: str, resp: requests.Response,
                   expect_status: int = 200, expect_error: bool = False) -> Optional[dict]:
    """Validate JSON-RPC response structure and return parsed body."""
    if expect_error:
        if resp.status_code != expect_status:
            result.fail(name, f"HTTP {resp.status_code}, expected {expect_status} for JSON-RPC error")
            return None
    elif resp.status_code != expect_status:
        result.fail(name, f"HTTP {resp.status_code}, expected {expect_status}")
        return None

    if expect_status == 202:
        result.ok(name)
        return None

    try:
        body = resp.json()
    except Exception:
        result.fail(name, "Response is not valid JSON")
        return None

    if isinstance(body, list):
        return body

    if body.get("jsonrpc") != "2.0":
        result.fail(name, f"Missing or wrong jsonrpc version: {body.get('jsonrpc')}")
        return None

    if expect_error:
        if "error" not in body:
            result.fail(name, "Expected error response but got success")
            return None
    else:
        if "error" in body:
            result.fail(name, f"Unexpected error: {body['error']}")
            return None
        if "result" not in body:
            result.fail(name, "Missing 'result' in success response")
            return None

    return body


def get_tool_text(body: dict) -> Optional[str]:
    """Extract first text content from a tool result."""
    content = body.get("result", {}).get("content", [])
    if content and content[0].get("type") == "text":
        return content[0].get("text")
    return None


# --- Test suites ---

def test_initialize(client: MCPTestClient, result: TestResult):
    """Test the initialize handshake."""
    print("\n--- Initialize ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "TestClient", "version": "1.0.0"}
    }, include_session=False)

    body = assert_jsonrpc(result, "initialize: basic", resp)
    if not body:
        return False

    r = body["result"]

    if r.get("protocolVersion") != MCP_PROTOCOL_VERSION:
        result.fail("initialize: protocolVersion",
                    f"Got {r.get('protocolVersion')}, expected {MCP_PROTOCOL_VERSION}")
    else:
        result.ok("initialize: protocolVersion matches")

    if "capabilities" not in r:
        result.fail("initialize: capabilities", "Missing capabilities object")
    else:
        result.ok("initialize: capabilities present")

    if "serverInfo" not in r:
        result.fail("initialize: serverInfo", "Missing serverInfo object")
    elif "name" not in r["serverInfo"] or "version" not in r["serverInfo"]:
        result.fail("initialize: serverInfo", "Missing name or version in serverInfo")
    else:
        result.ok(f"initialize: serverInfo = {r['serverInfo']['name']}/{r['serverInfo']['version']}")

    session_id = resp.headers.get(SESSION_HEADER)
    if not session_id:
        result.fail("initialize: session header", f"Missing {SESSION_HEADER} response header")
        return False
    else:
        result.ok(f"initialize: session created ({session_id[:16]}...)")

    client.session_id = session_id

    resp = client.rpc_notification("notifications/initialized")
    if resp.status_code in (200, 202, 204):
        result.ok("notifications/initialized: accepted")
    else:
        result.fail("notifications/initialized", f"HTTP {resp.status_code}")

    return True


def test_initialize_minimal(client: MCPTestClient, result: TestResult):
    """Test initialize with minimal params (optional fields missing)."""
    print("\n--- Initialize (minimal params) ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
    }, include_session=False)

    body = assert_jsonrpc(result, "initialize: minimal params", resp)
    if body:
        session_id = resp.headers.get(SESSION_HEADER)
        if session_id:
            result.ok("initialize: minimal params accepted, session created")
        else:
            result.fail("initialize: minimal params", "No session header")


def test_session_management(client: MCPTestClient, result: TestResult):
    """Test session validation and error handling."""
    print("\n--- Session Management ---")

    saved_session = client.session_id
    client.session_id = None
    resp = client.rpc_request("ping", include_session=True)
    # Streamable HTTP (2025-03-26): no Mcp-Session-Id is 400 Bad Request
    body = assert_jsonrpc(result, "no session: error response", resp, expect_status=400, expect_error=True)
    if body and body.get("error"):
        result.ok("no session: HTTP 400 with a JSON-RPC error")
    client.session_id = saved_session

    client.session_id = "invalid-session-id-12345"
    resp = client.rpc_request("ping")
    # an unknown session MUST get 404 Not Found: the client initializes again
    body = assert_jsonrpc(result, "invalid session: error response", resp, expect_status=404, expect_error=True)
    if body and body.get("error"):
        result.ok("invalid session: HTTP 404 with a JSON-RPC error")
    client.session_id = saved_session


def test_ping(client: MCPTestClient, result: TestResult):
    """Test the ping method."""
    print("\n--- Ping ---")

    resp = client.rpc_request("ping")
    body = assert_jsonrpc(result, "ping: success", resp)
    if body:
        result.ok("ping: returns empty result")


def test_meta_and_cursor_params(client: MCPTestClient, result: TestResult):
    """Every request may carry params._meta (progressToken), the list methods a
    cursor. MCP Inspector sends them: a server that refuses them shows no tools."""
    print("\n--- _meta and cursor in params ---")

    meta = {"_meta": {"progressToken": 1}}
    for method in ("ping", "tools/list", "resources/list",
                   "resources/templates/list", "prompts/list"):
        assert_jsonrpc(result, f"{method} with _meta: accepted",
                       client.rpc_request(method, meta))
    for method in ("tools/list", "resources/list",
                   "resources/templates/list", "prompts/list"):
        assert_jsonrpc(result, f"{method} with cursor: accepted",
                       client.rpc_request(method, {"cursor": "abc", **meta}))
    body = assert_jsonrpc(result, "tools/call with _meta: accepted",
                          client.rpc_request("tools/call", {"name": "echo",
                                             "arguments": {"message": "hi"}, **meta}))
    if body and get_tool_text(body) is not None:
        result.ok("tools/call with _meta: tool ran")


def test_tools_list(client: MCPTestClient, result: TestResult):
    """Test tools/list method."""
    print("\n--- Tools List ---")

    resp = client.rpc_request("tools/list")
    body = assert_jsonrpc(result, "tools/list: success", resp)
    if not body:
        return

    tools = body["result"].get("tools", [])
    if not isinstance(tools, list):
        result.fail("tools/list: tools field", "Expected array")
        return

    result.ok(f"tools/list: returned {len(tools)} tool(s)")

    # Check minimum expected count (18 tools in test project)
    if len(tools) >= 18:
        result.ok(f"tools/list: expected 18+ tools, got {len(tools)}")
    else:
        result.fail(f"tools/list: tool count", f"Expected 18+, got {len(tools)}")

    # Validate tool structure
    for tool in tools:
        name = tool.get("name", "<unnamed>")
        if "name" not in tool:
            result.fail(f"tool structure: {name}", "Missing 'name'")
        elif "description" not in tool:
            result.fail(f"tool structure: {name}", "Missing 'description'")
        elif "inputSchema" not in tool:
            result.fail(f"tool structure: {name}", "Missing 'inputSchema'")
        else:
            schema = tool["inputSchema"]
            if schema.get("type") != "object":
                result.fail(f"tool schema: {name}", "inputSchema.type must be 'object'")
            elif "properties" not in schema:
                result.fail(f"tool schema: {name}", "Missing 'properties' in inputSchema")
            else:
                result.ok(f"tool structure: {name} OK")


def test_tool_names_provider_compatible(client: MCPTestClient, result: TestResult):
    """Every tool name must match ^[a-zA-Z0-9_-]{1,128}$.

    MCP itself allows any name, but OpenAI, Anthropic, Azure and Bedrock all
    reject the *entire* tools payload when one name falls outside that pattern.
    A single dotted route name (e.g. an auto-bridged /system/describeserver.info)
    is therefore enough to make the server unusable from any real model.
    """
    print("\n--- Tool Name Provider Compatibility ---")

    resp = client.rpc_request("tools/list")
    body = assert_jsonrpc(result, "tools/list (names)", resp)
    if not body:
        return

    tools = body.get("result", {}).get("tools", [])
    pattern = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
    offenders = [t.get("name") for t in tools if not pattern.match(t.get("name", ""))]

    if offenders:
        result.fail("tool-names: provider-compatible",
                    f"names rejected by OpenAI/Anthropic function calling: {offenders}")
    else:
        result.ok(f"tool-names: all {len(tools)} names match ^[a-zA-Z0-9_-]{{1,128}}$")


# --- Text tools ---

def test_text_tools(client: MCPTestClient, result: TestResult):
    """Test TTextTools: reverse_string, string_length, echo, concat_strings."""
    print("\n--- Text Tools ---")

    # reverse_string
    resp = client.call_tool("reverse_string", {"Value": "hello"})
    body = assert_jsonrpc(result, "reverse_string", resp)
    if body:
        text = get_tool_text(body)
        if text == "olleh":
            result.ok("reverse_string: returned 'olleh'")
        else:
            result.fail("reverse_string", f"Expected 'olleh', got '{text}'")

    # string_length (uses FromValue(Integer))
    resp = client.call_tool("string_length", {"Value": "test"})
    body = assert_jsonrpc(result, "string_length", resp)
    if body:
        text = get_tool_text(body)
        if text == "4":
            result.ok("string_length: returned '4'")
        else:
            result.fail("string_length", f"Expected '4', got '{text}'")

    # echo
    resp = client.call_tool("echo", {"Message": "hello world"})
    body = assert_jsonrpc(result, "echo", resp)
    if body:
        text = get_tool_text(body)
        if text == "hello world":
            result.ok("echo: returned 'hello world'")
        else:
            result.fail("echo", f"Expected 'hello world', got '{text}'")

    # concat_strings with optional separator
    resp = client.call_tool("concat_strings", {"A": "hello", "B": "world", "Separator": "-"})
    body = assert_jsonrpc(result, "concat_strings: with separator", resp)
    if body:
        text = get_tool_text(body)
        if text == "hello-world":
            result.ok("concat_strings: returned 'hello-world'")
        else:
            result.fail("concat_strings", f"Expected 'hello-world', got '{text}'")

    # concat_strings without optional separator (should default to space)
    resp = client.call_tool("concat_strings", {"A": "hello", "B": "world"})
    body = assert_jsonrpc(result, "concat_strings: default separator", resp)
    if body:
        text = get_tool_text(body)
        if text == "hello world":
            result.ok("concat_strings: default separator works")
        else:
            result.fail("concat_strings: default separator", f"Expected 'hello world', got '{text}'")


# --- Numeric tools ---

def test_numeric_tools(client: MCPTestClient, result: TestResult):
    """Test TNumericTools: add_integers, add_floats, divide, is_even, negate_bool, factorial."""
    print("\n--- Numeric Tools ---")

    # add_integers (Integer params, FromValue(Integer))
    resp = client.call_tool("add_integers", {"A": 3, "B": 7})
    body = assert_jsonrpc(result, "add_integers", resp)
    if body:
        text = get_tool_text(body)
        if text == "10":
            result.ok("add_integers: 3 + 7 = 10")
        else:
            result.fail("add_integers", f"Expected '10', got '{text}'")

    # add_floats (Double params, FromValue(Double))
    resp = client.call_tool("add_floats", {"A": 1.5, "B": 2.5})
    body = assert_jsonrpc(result, "add_floats", resp)
    if body:
        text = get_tool_text(body)
        try:
            val = float(text.replace(",", "."))
            if abs(val - 4.0) < 0.001:
                result.ok(f"add_floats: 1.5 + 2.5 = {text}")
            else:
                result.fail("add_floats", f"Expected ~4.0, got '{text}'")
        except ValueError:
            result.fail("add_floats", f"Not a number: '{text}'")

    # divide - success
    # Note: Delphi's FloatToStr uses locale-dependent decimal separator (e.g. ',' in Italian)
    resp = client.call_tool("divide", {"A": 10.0, "B": 4.0})
    body = assert_jsonrpc(result, "divide: success", resp)
    if body:
        text = get_tool_text(body)
        try:
            val = float(text.replace(",", "."))
            if abs(val - 2.5) < 0.001:
                result.ok(f"divide: 10 / 4 = {text}")
            else:
                result.fail("divide: result", f"Expected ~2.5, got '{text}'")
        except ValueError:
            result.fail("divide: result", f"Not a number: '{text}'")

    # divide - division by zero (TMCPToolResult.Error)
    resp = client.call_tool("divide", {"A": 10.0, "B": 0.0})
    body = assert_jsonrpc(result, "divide: by zero", resp)
    if body:
        r = body["result"]
        if r.get("isError") is True:
            result.ok("divide: division by zero returns isError=true")
        else:
            result.fail("divide: isError", f"Expected isError=true, got {r.get('isError')}")
        text = get_tool_text(body)
        if text and "zero" in text.lower():
            result.ok(f"divide: error message mentions zero: '{text}'")
        else:
            result.fail("divide: error message", f"Expected mention of zero, got '{text}'")

    # is_even (Boolean result via FromValue(Boolean))
    resp = client.call_tool("is_even", {"Value": 4})
    body = assert_jsonrpc(result, "is_even: 4", resp)
    if body:
        text = get_tool_text(body)
        if text and text.lower() == "true":
            result.ok("is_even: 4 is True")
        else:
            result.fail("is_even: 4", f"Expected 'True', got '{text}'")

    resp = client.call_tool("is_even", {"Value": 7})
    body = assert_jsonrpc(result, "is_even: 7", resp)
    if body:
        text = get_tool_text(body)
        if text and text.lower() == "false":
            result.ok("is_even: 7 is False")
        else:
            result.fail("is_even: 7", f"Expected 'False', got '{text}'")

    # negate_bool (Boolean param and result)
    resp = client.call_tool("negate_bool", {"Value": True})
    body = assert_jsonrpc(result, "negate_bool: true", resp)
    if body:
        text = get_tool_text(body)
        if text and text.lower() == "false":
            result.ok("negate_bool: not True = False")
        else:
            result.fail("negate_bool: true", f"Expected 'False', got '{text}'")

    # factorial (Int64 result via FromValue(Int64))
    resp = client.call_tool("factorial", {"N": 10})
    body = assert_jsonrpc(result, "factorial: 10", resp)
    if body:
        text = get_tool_text(body)
        if text == "3628800":
            result.ok("factorial: 10! = 3628800")
        else:
            result.fail("factorial: 10", f"Expected '3628800', got '{text}'")

    # factorial - error for out of range
    resp = client.call_tool("factorial", {"N": -1})
    body = assert_jsonrpc(result, "factorial: -1", resp)
    if body:
        r = body["result"]
        if r.get("isError") is True:
            result.ok("factorial: negative input returns isError=true")
        else:
            result.fail("factorial: negative", f"Expected isError=true")


# --- Serialization tools ---

def test_serialization_tools(client: MCPTestClient, result: TestResult):
    """Test TSerializationTools: get_json_object, get_person, get_person_list."""
    print("\n--- Serialization Tools ---")

    # get_json_object (TMCPToolResult.JSON)
    resp = client.call_tool("get_json_object")
    body = assert_jsonrpc(result, "get_json_object", resp)
    if body:
        text = get_tool_text(body)
        if text:
            try:
                obj = json.loads(text)
                if "server" in obj and "protocol" in obj:
                    result.ok(f"get_json_object: valid JSON with server info")
                else:
                    result.fail("get_json_object", f"Missing expected fields in JSON")
            except json.JSONDecodeError:
                result.fail("get_json_object", f"Not valid JSON: '{text[:100]}'")
        else:
            result.fail("get_json_object", "No text content")

    # get_person (TMCPToolResult.FromObject)
    resp = client.call_tool("get_person", {"Name": "Alice", "Age": 30})
    body = assert_jsonrpc(result, "get_person", resp)
    if body:
        text = get_tool_text(body)
        if text:
            try:
                obj = json.loads(text)
                # MVCNameCaseDefault=ncCamelCase, so keys may be camelCase
                name_val = obj.get("name") or obj.get("Name")
                age_val = obj.get("age") or obj.get("Age")
                if name_val == "Alice" and age_val == 30:
                    result.ok("get_person: correct name and age")
                else:
                    result.fail("get_person", f"Wrong values: {obj}")
                if "email" in obj or "Email" in obj:
                    result.ok(f"get_person: email field present ({obj.get('email') or obj.get('Email')})")
                else:
                    result.fail("get_person", "Missing email field")
            except json.JSONDecodeError:
                result.fail("get_person", f"Not valid JSON: '{text[:100]}'")
        else:
            result.fail("get_person", "No text content")

    # get_person_list (TMCPToolResult.FromCollection)
    resp = client.call_tool("get_person_list")
    body = assert_jsonrpc(result, "get_person_list", resp)
    if body:
        text = get_tool_text(body)
        if text:
            try:
                arr = json.loads(text)
                if isinstance(arr, list) and len(arr) == 2:
                    result.ok(f"get_person_list: returned list of {len(arr)} persons")
                    names = {p.get("name") or p.get("Name") for p in arr}
                    if "Alice" in names and "Bob" in names:
                        result.ok("get_person_list: contains Alice and Bob")
                    else:
                        result.fail("get_person_list", f"Expected Alice and Bob, got {names}")
                else:
                    result.fail("get_person_list", f"Expected array of 2, got {type(arr).__name__} len={len(arr) if isinstance(arr, list) else 'N/A'}")
            except json.JSONDecodeError:
                result.fail("get_person_list", f"Not valid JSON: '{text[:100]}'")
        else:
            result.fail("get_person_list", "No text content")

    # get_dataset_json / get_dataset_table (TMCPToolResult.FromDataSet, both formats)
    resp = client.call_tool("get_dataset_json")
    body = assert_jsonrpc(result, "get_dataset_json", resp)
    json_text = get_tool_text(body) if body else None
    if json_text:
        try:
            rows = json.loads(json_text)
            if isinstance(rows, list) and len(rows) == 3:
                result.ok("get_dataset_json: returned 3 rows")
            else:
                result.fail("get_dataset_json", f"Expected 3 rows, got {rows}")
        except json.JSONDecodeError:
            result.fail("get_dataset_json", f"Not valid JSON: '{json_text[:100]}'")
    else:
        result.fail("get_dataset_json", "No text content")

    resp = client.call_tool("get_dataset_table")
    body = assert_jsonrpc(result, "get_dataset_table", resp)
    table_text = get_tool_text(body) if body else None
    if table_text:
        lines = [ln for ln in table_text.splitlines() if ln.strip()]
        if lines and lines[0] == "id | code | price | active":
            result.ok("get_dataset_table: header row written once")
        else:
            result.fail("get_dataset_table", f"Unexpected header: '{lines[0] if lines else ''}'")

        if len(lines) == 4:
            result.ok("get_dataset_table: header + 3 data rows")
        else:
            result.fail("get_dataset_table", f"Expected 4 lines, got {len(lines)}")

        if len(lines) > 1 and lines[1] == "1 | EL-001 | 899.5 | true":
            result.ok("get_dataset_table: invariant float and boolean rendering")
        else:
            result.fail("get_dataset_table", f"Unexpected first row: '{lines[1] if len(lines) > 1 else ''}'")

        # NULL price must render as an empty cell, not as 'null' or '0'
        if len(lines) > 3 and lines[3] == "3 | EL-003 |  | true":
            result.ok("get_dataset_table: NULL renders as an empty cell")
        else:
            result.fail("get_dataset_table", f"Unexpected NULL row: '{lines[3] if len(lines) > 3 else ''}'")

        # The whole point of the Table format: fewer characters than JSON rows.
        if json_text and len(table_text) < len(json_text):
            result.ok(f"get_dataset_table: {len(table_text)} chars vs {len(json_text)} as JSON")
        elif json_text:
            result.fail("get_dataset_table", f"Table ({len(table_text)}) not smaller than JSON ({len(json_text)})")
    else:
        result.fail("get_dataset_table", "No text content")


# --- Content type tools ---

def test_content_type_tools(client: MCPTestClient, result: TestResult):
    """Test TContentTypeTools: get_image, get_embedded_resource, get_multi_content, get_stream_image."""
    print("\n--- Content Type Tools ---")

    # get_image (TMCPToolResult.Image)
    resp = client.call_tool("get_image")
    body = assert_jsonrpc(result, "get_image", resp)
    if body:
        content = body["result"].get("content", [])
        if len(content) > 0:
            item = content[0]
            if item.get("type") == "image":
                result.ok("get_image: content type is 'image'")
            else:
                result.fail("get_image: type", f"Expected 'image', got '{item.get('type')}'")
            if "data" in item:
                # Verify it's valid base64
                try:
                    decoded = base64.b64decode(item["data"])
                    result.ok(f"get_image: valid base64 data ({len(decoded)} bytes)")
                except Exception:
                    result.fail("get_image: data", "Invalid base64")
            else:
                result.fail("get_image", "Missing 'data' field")
            if item.get("mimeType") == "image/png":
                result.ok("get_image: mimeType is image/png")
            else:
                result.fail("get_image: mimeType", f"Expected 'image/png', got '{item.get('mimeType')}'")
        else:
            result.fail("get_image", "Empty content array")

    # get_embedded_resource (TMCPToolResult.Resource)
    resp = client.call_tool("get_embedded_resource", {
        "URI": "file:///test.txt",
        "Content": "Hello from resource"
    })
    body = assert_jsonrpc(result, "get_embedded_resource", resp)
    if body:
        content = body["result"].get("content", [])
        if len(content) > 0:
            item = content[0]
            if item.get("type") == "resource":
                result.ok("get_embedded_resource: content type is 'resource'")
            else:
                result.fail("get_embedded_resource: type", f"Expected 'resource', got '{item.get('type')}'")
            resource = item.get("resource", {})
            if resource.get("uri") == "file:///test.txt":
                result.ok("get_embedded_resource: URI matches")
            else:
                result.fail("get_embedded_resource: uri", f"Expected 'file:///test.txt', got '{resource.get('uri')}'")
            if resource.get("text") == "Hello from resource":
                result.ok("get_embedded_resource: text content matches")
            else:
                result.fail("get_embedded_resource: text", f"Expected 'Hello from resource', got '{resource.get('text')}'")
        else:
            result.fail("get_embedded_resource", "Empty content array")

    # get_multi_content (fluent API: Text + AddImage + AddResource)
    resp = client.call_tool("get_multi_content", {"Message": "Analysis complete"})
    body = assert_jsonrpc(result, "get_multi_content", resp)
    if body:
        content = body["result"].get("content", [])
        if len(content) == 3:
            result.ok(f"get_multi_content: returned {len(content)} content items")
        else:
            result.fail("get_multi_content: count", f"Expected 3 items, got {len(content)}")

        types = [c.get("type") for c in content]
        if types == ["text", "image", "resource"]:
            result.ok("get_multi_content: types are [text, image, resource]")
        else:
            result.fail("get_multi_content: types", f"Expected [text, image, resource], got {types}")

        # Verify text content
        if len(content) > 0 and content[0].get("text") == "Analysis complete":
            result.ok("get_multi_content: text matches")
        elif len(content) > 0:
            result.fail("get_multi_content: text", f"Got '{content[0].get('text')}'")

        # Verify image has data
        if len(content) > 1 and "data" in content[1]:
            result.ok("get_multi_content: image has data")

        # Verify resource
        if len(content) > 2:
            res = content[2].get("resource", {})
            if res.get("uri") == "file:///test.txt":
                result.ok("get_multi_content: resource URI correct")

    # get_stream_image (TMCPToolResult.FromStream)
    resp = client.call_tool("get_stream_image")
    body = assert_jsonrpc(result, "get_stream_image", resp)
    if body:
        content = body["result"].get("content", [])
        if len(content) > 0:
            item = content[0]
            if item.get("type") == "image":
                result.ok("get_stream_image: content type is 'image'")
                if "data" in item:
                    try:
                        decoded = base64.b64decode(item["data"])
                        result.ok(f"get_stream_image: valid base64 ({len(decoded)} bytes)")
                    except Exception:
                        result.fail("get_stream_image: data", "Invalid base64")
                if item.get("mimeType") == "image/png":
                    result.ok("get_stream_image: mimeType is image/png")
            else:
                result.fail("get_stream_image: type", f"Expected 'image', got '{item.get('type')}'")
        else:
            result.fail("get_stream_image", "Empty content array")


# --- Error tools ---

def test_error_tools(client: MCPTestClient, result: TestResult):
    """Test TErrorTools: always_fail."""
    print("\n--- Error Tools ---")

    resp = client.call_tool("always_fail", {"Message": "Something went wrong"})
    body = assert_jsonrpc(result, "always_fail", resp)
    if body:
        r = body["result"]
        if r.get("isError") is True:
            result.ok("always_fail: isError is true")
        else:
            result.fail("always_fail: isError", f"Expected true, got {r.get('isError')}")
        text = get_tool_text(body)
        if text == "Something went wrong":
            result.ok("always_fail: error message matches")
        else:
            result.fail("always_fail: message", f"Expected 'Something went wrong', got '{text}'")


# --- Tool call error handling ---

def test_error_codes(client, result) -> None:
    print("\n--- Error codes (2025-03-26) ---")
    # 2025-03-26: invalid params (unknown tool, prompt, missing argument) are
    # -32602, a missing resource -32002, an unknown method -32601. Never code 0.
    cases = [
        ("tools/call: missing name", "tools/call", {}, -32602),
        ("tools/call: unknown tool", "tools/call", {"name": "nonexistent_tool", "arguments": {}}, -32602),
        ("tools/call: missing required param", "tools/call", {"name": "reverse_string", "arguments": {"wrong_param": "x"}}, -32602),
        ("tools/call: no arguments object", "tools/call", {"name": "reverse_string"}, -32602),
        ("resources/read: missing uri", "resources/read", {}, -32602),
        ("resources/read: unknown resource", "resources/read", {"uri": "nonexistent://resource"}, -32002),
        ("prompts/get: missing name", "prompts/get", {}, -32602),
        ("prompts/get: unknown prompt", "prompts/get", {"name": "nonexistent_prompt"}, -32602),
        ("unknown method", "no/such/method", {}, -32601),
    ]
    for name, method, params, code in cases:
        body = client.rpc_request(method, params).json()
        got = (body or {}).get("error", {}).get("code")
        if got == code:
            result.ok(f"{name}: error code {code}")
        else:
            result.fail(f"{name}: error code {code}", f"got {body}")


def test_tools_call_errors(client: MCPTestClient, result: TestResult):
    """Test tools/call error handling."""
    print("\n--- Tools Call Errors ---")

    # Missing tool name
    resp = client.rpc_request("tools/call", {})
    body = assert_jsonrpc(result, "tools/call: missing name", resp, expect_error=True)
    if body:
        result.ok("tools/call: missing name returns error")

    # Non-existent tool
    resp = client.call_tool("nonexistent_tool")
    body = assert_jsonrpc(result, "tools/call: unknown tool", resp, expect_error=True)
    if body:
        result.ok("tools/call: unknown tool returns error")

    # Missing required parameter
    resp = client.call_tool("reverse_string", {"wrong_param": "x"})
    body = assert_jsonrpc(result, "tools/call: missing required param", resp, expect_error=True)
    if body:
        result.ok("tools/call: missing required param returns error")

    # No arguments object at all
    resp = client.rpc_request("tools/call", {"name": "reverse_string"})
    body = assert_jsonrpc(result, "tools/call: no arguments object", resp, expect_error=True)
    if body:
        result.ok("tools/call: no arguments returns error for required params")


# --- Resources ---

def test_resources(client: MCPTestClient, result: TestResult):
    """Test resources/list and resources/read with all 3 test resources."""
    print("\n--- Resources ---")

    resp = client.rpc_request("resources/list")
    body = assert_jsonrpc(result, "resources/list: success", resp)
    if not body:
        return

    resources = body["result"].get("resources", [])
    result.ok(f"resources/list: returned {len(resources)} resource(s)")

    if len(resources) >= 3:
        result.ok(f"resources/list: expected 3+ resources, got {len(resources)}")
    else:
        result.fail("resources/list: count", f"Expected 3+, got {len(resources)}")

    # MCP spec: templated resources go in resources/templates/list, NOT
    # resources/list. Verify no template URIs leak into the static listing.
    template_uris_leaked = [r.get("uri", "") for r in resources if "{" in r.get("uri", "")]
    if not template_uris_leaked:
        result.ok("resources/list: no templated URIs leaked from templates list")
    else:
        result.fail("resources/list: template leak",
                    f"Templated URIs found in resources/list: {template_uris_leaked}")

    # Validate structure
    for res in resources:
        name = res.get("name", "<unnamed>")
        required = ["uri", "name", "description", "mimeType"]
        missing = [f for f in required if f not in res]
        if missing:
            result.fail(f"resource structure: {name}", f"Missing fields: {missing}")
        else:
            result.ok(f"resource structure: {name} OK")

    # Read config://app/settings (JSON text resource)
    resp = client.rpc_request("resources/read", {"uri": "config://app/settings"})
    body = assert_jsonrpc(result, "resources/read: app/settings", resp)
    if body:
        contents = body["result"].get("contents", [])
        if len(contents) > 0:
            item = contents[0]
            if item.get("uri") == "config://app/settings":
                result.ok("resources/read: URI matches")
            if "text" in item:
                try:
                    obj = json.loads(item["text"])
                    result.ok(f"resources/read: app/settings is valid JSON ({list(obj.keys())})")
                except json.JSONDecodeError:
                    result.fail("resources/read: app/settings", "Text is not valid JSON")
            if item.get("mimeType") == "application/json":
                result.ok("resources/read: mimeType is application/json")
        else:
            result.fail("resources/read: app/settings", "Empty contents")

    # Read file:///docs/readme.txt (plain text resource)
    resp = client.rpc_request("resources/read", {"uri": "file:///docs/readme.txt"})
    body = assert_jsonrpc(result, "resources/read: readme.txt", resp)
    if body:
        contents = body["result"].get("contents", [])
        if len(contents) > 0 and "text" in contents[0]:
            result.ok(f"resources/read: readme.txt text = '{contents[0]['text'][:50]}'")
        else:
            result.fail("resources/read: readme.txt", "No text in contents")

    # Read file:///assets/logo.png (blob resource)
    resp = client.rpc_request("resources/read", {"uri": "file:///assets/logo.png"})
    body = assert_jsonrpc(result, "resources/read: logo.png", resp)
    if body:
        contents = body["result"].get("contents", [])
        if len(contents) > 0:
            item = contents[0]
            if "blob" in item:
                try:
                    decoded = base64.b64decode(item["blob"])
                    result.ok(f"resources/read: logo.png blob is valid base64 ({len(decoded)} bytes)")
                except Exception:
                    result.fail("resources/read: logo.png", "Invalid base64 blob")
            else:
                result.fail("resources/read: logo.png", "Missing 'blob' field (expected blob resource)")
        else:
            result.fail("resources/read: logo.png", "Empty contents")

    # Read non-existent resource
    resp = client.rpc_request("resources/read", {"uri": "nonexistent://resource"})
    body = assert_jsonrpc(result, "resources/read: unknown URI", resp, expect_error=True)
    if body:
        result.ok("resources/read: unknown URI returns error")


def test_resource_result_stable_on_repeated_reads(client: MCPTestClient, result: TestResult):
    """EH-1: resources/read must return consistent content on repeated calls (no record copy corruption)."""
    print("\n--- Resource Result Stability (EH-1) ---")

    resp1 = client.rpc_request("resources/read", {"uri": "file:///docs/readme.txt"})
    resp2 = client.rpc_request("resources/read", {"uri": "file:///docs/readme.txt"})
    if resp1.status_code != 200:
        result.fail("EH-1: first read", f"HTTP {resp1.status_code} {resp1.text}")
        return
    if resp2.status_code != 200:
        result.fail("EH-1: second read", f"HTTP {resp2.status_code} {resp2.text}")
        return
    body1 = resp1.json()
    body2 = resp2.json()
    if "result" not in body1:
        result.fail("EH-1: first read", f"Missing result: {body1}")
        return
    if "result" not in body2:
        result.fail("EH-1: second read", f"Missing result: {body2}")
        return
    contents1 = body1["result"].get("contents", [])
    contents2 = body2["result"].get("contents", [])
    if len(contents1) != 1:
        result.fail("EH-1: first read contents", f"Expected 1 content item, got {contents1}")
        return
    if len(contents2) != 1:
        result.fail("EH-1: second read contents", f"Expected 1 content item, got {contents2}")
        return
    if contents1[0].get("text") == contents2[0].get("text"):
        result.ok("EH-1: resource content consistent across repeated reads (no record copy corruption)")
    else:
        result.fail("EH-1: content mismatch",
                    "Resource content changed between calls - record copy corruption")


# --- Resource templates (RFC 6570 Level 1) ---

def test_resource_templates(client: MCPTestClient, result: TestResult):
    """Test resources/templates/list and resources/read with templated URIs.

    The test project registers two templates:
      - user://{id}                       (single variable)
      - weather://forecast/{city}/{date}  (two variables)

    Spec compliance checks:
      - resources/templates/list returns ResourceTemplate objects with
        uriTemplate, name (description, mimeType optional but present here)
      - resources/read with a concrete URI matching a template returns the
        same uri in contents[0].uri
      - reading a literal template URI (with {var} unexpanded) is rejected
    """
    print("\n--- Resource Templates ---")

    resp = client.rpc_request("resources/templates/list")
    body = assert_jsonrpc(result, "resources/templates/list: success", resp)
    if not body:
        return

    templates = body["result"].get("resourceTemplates", [])
    if not isinstance(templates, list):
        result.fail("resources/templates/list: shape", "Expected 'resourceTemplates' array")
        return

    result.ok(f"resources/templates/list: returned {len(templates)} template(s)")

    if len(templates) >= 2:
        result.ok(f"resources/templates/list: expected 2+, got {len(templates)}")
    else:
        result.fail("resources/templates/list: count",
                    f"Expected 2+ templates, got {len(templates)}")

    # Validate ResourceTemplate structure (uriTemplate, name required)
    for tpl in templates:
        name = tpl.get("name", "<unnamed>")
        if "uriTemplate" not in tpl:
            result.fail(f"template structure: {name}", "Missing 'uriTemplate'")
        elif "name" not in tpl:
            result.fail(f"template structure: {name}", "Missing 'name'")
        elif "{" not in tpl["uriTemplate"]:
            result.fail(f"template structure: {name}",
                        f"uriTemplate has no placeholder: {tpl['uriTemplate']}")
        else:
            result.ok(f"template structure: {name} OK ({tpl['uriTemplate']})")

    # Read user://42 — single-variable template, JSON content
    resp = client.rpc_request("resources/read", {"uri": "user://42"})
    body = assert_jsonrpc(result, "resources/read: user://42", resp)
    if body:
        contents = body["result"].get("contents", [])
        if len(contents) > 0:
            item = contents[0]
            if item.get("uri") == "user://42":
                result.ok("templated read: URI echoed back unchanged")
            else:
                result.fail("templated read: URI",
                            f"Expected 'user://42', got '{item.get('uri')}'")
            try:
                obj = json.loads(item.get("text", ""))
                if obj.get("id") == "42":
                    result.ok("templated read: variable bound (id=42)")
                else:
                    result.fail("templated read: variable",
                                f"Expected id='42' in body, got {obj}")
            except (json.JSONDecodeError, TypeError):
                result.fail("templated read: body",
                            f"Not valid JSON: '{item.get('text', '')[:80]}'")
        else:
            result.fail("resources/read: user://42", "Empty contents")

    # Read weather://forecast/Rome/2026-05-08 — multi-variable template
    resp = client.rpc_request("resources/read",
                              {"uri": "weather://forecast/Rome/2026-05-08"})
    body = assert_jsonrpc(result, "resources/read: weather forecast", resp)
    if body:
        contents = body["result"].get("contents", [])
        if len(contents) > 0:
            try:
                obj = json.loads(contents[0].get("text", ""))
                if obj.get("city") == "Rome" and obj.get("date") == "2026-05-08":
                    result.ok("multi-variable template: city and date bound correctly")
                else:
                    result.fail("multi-variable template",
                                f"Expected city=Rome, date=2026-05-08, got {obj}")
            except (json.JSONDecodeError, TypeError):
                result.fail("multi-variable template",
                            f"Not valid JSON: '{contents[0].get('text', '')[:80]}'")
        else:
            result.fail("resources/read: weather forecast", "Empty contents")

    # Reading a URI that does not match any template MUST error (not match
    # the template by accident). Different number of segments.
    resp = client.rpc_request("resources/read",
                              {"uri": "weather://forecast/Rome"})
    body = assert_jsonrpc(result, "resources/read: incomplete template",
                          resp, expect_error=True)
    if body:
        result.ok("incomplete template URI: returns error")

    # Reading the literal template URI (with unexpanded {var}) MUST be rejected
    resp = client.rpc_request("resources/read", {"uri": "user://{id}"})
    body = assert_jsonrpc(result, "resources/read: literal template URI",
                          resp, expect_error=True)
    if body:
        result.ok("literal template URI: returns error (must expand variables)")


# --- Prompts ---

def test_prompts(client: MCPTestClient, result: TestResult):
    """Test prompts/list and prompts/get with all 3 test prompts."""
    print("\n--- Prompts ---")

    resp = client.rpc_request("prompts/list")
    body = assert_jsonrpc(result, "prompts/list: success", resp)
    if not body:
        return

    prompts = body["result"].get("prompts", [])
    result.ok(f"prompts/list: returned {len(prompts)} prompt(s)")

    if len(prompts) >= 3:
        result.ok(f"prompts/list: expected 3+ prompts, got {len(prompts)}")
    else:
        result.fail("prompts/list: count", f"Expected 3+, got {len(prompts)}")

    # Validate structure and arguments
    for prompt in prompts:
        name = prompt.get("name", "<unnamed>")
        if "name" not in prompt or "description" not in prompt:
            result.fail(f"prompt structure: {name}", "Missing name or description")
        else:
            result.ok(f"prompt structure: {name} OK")
        # Check arguments if present
        args = prompt.get("arguments", [])
        if args:
            for arg in args:
                if "name" not in arg or "description" not in arg:
                    result.fail(f"prompt arg structure: {name}", f"Missing fields in arg: {arg}")
                else:
                    result.ok(f"prompt arg: {name}.{arg['name']} (required={arg.get('required', False)})")

    # Get code_review prompt with arguments
    resp = client.rpc_request("prompts/get", {
        "name": "code_review",
        "arguments": {
            "code": "function add(a, b) { return a + b; }",
            "language": "JavaScript"
        }
    })
    body = assert_jsonrpc(result, "prompts/get: code_review", resp)
    if body:
        r = body["result"]
        messages = r.get("messages", [])
        if len(messages) >= 2:
            result.ok(f"prompts/get: code_review returned {len(messages)} messages")
        else:
            result.fail("prompts/get: code_review messages", f"Expected 2+, got {len(messages)}")
        if r.get("description"):
            result.ok(f"prompts/get: code_review description = '{r['description']}'")
        # Check message structure
        for i, msg in enumerate(messages):
            if "role" in msg and "content" in msg:
                result.ok(f"prompts/get: message[{i}] has role='{msg['role']}' and content")
            else:
                result.fail(f"prompts/get: message[{i}]", f"Missing role or content: {list(msg.keys())}")

    # Get summarize prompt
    resp = client.rpc_request("prompts/get", {
        "name": "summarize",
        "arguments": {
            "text": "The quick brown fox jumps over the lazy dog.",
            "maxLength": "50"
        }
    })
    body = assert_jsonrpc(result, "prompts/get: summarize", resp)
    if body:
        messages = body["result"].get("messages", [])
        if len(messages) >= 1:
            result.ok(f"prompts/get: summarize returned {len(messages)} message(s)")
        else:
            result.fail("prompts/get: summarize", "No messages")

    # Get translate prompt
    resp = client.rpc_request("prompts/get", {
        "name": "translate",
        "arguments": {
            "text": "Hello world",
            "targetLang": "Italian"
        }
    })
    body = assert_jsonrpc(result, "prompts/get: translate", resp)
    if body:
        messages = body["result"].get("messages", [])
        if len(messages) >= 2:
            result.ok(f"prompts/get: translate returned {len(messages)} messages")
            # Check that auto-detect is used for sourceLang
            user_msg = messages[0].get("content", {}).get("text", "")
            if "auto-detect" in user_msg:
                result.ok("prompts/get: translate uses auto-detect for missing sourceLang")
        else:
            result.fail("prompts/get: translate", f"Expected 2+ messages, got {len(messages)}")

    # Get non-existent prompt
    resp = client.rpc_request("prompts/get", {"name": "nonexistent_prompt"})
    body = assert_jsonrpc(result, "prompts/get: unknown name", resp, expect_error=True)
    if body:
        result.ok("prompts/get: unknown name returns error")


# --- JSON-RPC 2.0 compliance ---

def test_jsonrpc_compliance(client: MCPTestClient, result: TestResult):
    """Test JSON-RPC 2.0 protocol compliance."""
    print("\n--- JSON-RPC 2.0 Compliance ---")

    # Invalid JSON
    resp = requests.post(client.base_url,
                         data="not json at all",
                         headers={
                             "Content-Type": "application/json",
                             SESSION_HEADER: client.session_id or ""
                         })
    if resp.status_code == 200:
        try:
            body = resp.json()
            if "error" in body and body["error"].get("code") == -32700:
                result.ok("invalid JSON: returns parse error -32700")
            elif "error" in body:
                result.ok(f"invalid JSON: returns error (code={body['error'].get('code')})")
            else:
                result.fail("invalid JSON", "Expected error response")
        except Exception:
            result.fail("invalid JSON", "Response is not valid JSON")
    else:
        result.fail("invalid JSON", f"HTTP {resp.status_code}, expected 200")

    # Missing jsonrpc version
    resp = client.post({
        "id": client.next_id(),
        "method": "ping"
    }, include_session=True)
    if resp.status_code == 200:
        try:
            body = resp.json()
            if "error" in body:
                result.ok("missing jsonrpc field: returns error")
            else:
                result.fail("missing jsonrpc field", "Expected error response")
        except Exception:
            result.fail("missing jsonrpc field", "Response not valid JSON")
    else:
        result.fail("missing jsonrpc field", f"HTTP {resp.status_code}, expected 200")

    # Unknown method (-32601)
    resp = client.rpc_request("unknown/method")
    body = assert_jsonrpc(result, "unknown method: error response", resp, expect_error=True)
    if body:
        error_code = body["error"].get("code")
        if error_code == -32601:
            result.ok("unknown method: correct error code -32601")
        else:
            result.fail("unknown method: error code",
                        f"Expected -32601, got {error_code}")

    # Notification for unknown method
    resp = client.rpc_notification("unknown/notification")
    if resp.status_code in (200, 202, 204, 404):
        result.ok(f"unknown notification: HTTP {resp.status_code} (accepted)")
    else:
        result.fail("unknown notification", f"HTTP {resp.status_code}")

    # String ID preserved
    resp = client.post({
        "jsonrpc": "2.0",
        "id": "string-id-test",
        "method": "ping"
    })
    try:
        body = resp.json()
        if body.get("id") == "string-id-test":
            result.ok("string request ID: preserved in response")
        else:
            result.fail("string request ID",
                        f"ID not preserved, got {body.get('id')}")
    except Exception:
        result.fail("string request ID", "No parseable response")

    # Empty body
    resp = requests.post(client.base_url,
                         data="",
                         headers={
                             "Content-Type": "application/json",
                             SESSION_HEADER: client.session_id or ""
                         })
    if resp.status_code == 200:
        try:
            body = resp.json()
            if "error" in body:
                result.ok("empty body: returns error")
            else:
                result.fail("empty body", "Expected error response")
        except Exception:
            result.fail("empty body", "Response not valid JSON")
    else:
        result.fail("empty body", f"HTTP {resp.status_code}, expected 200")


def test_content_types_header(client: MCPTestClient, result: TestResult):
    """Test that responses have correct content type."""
    print("\n--- Content Types Header ---")

    resp = client.rpc_request("ping")
    ct = resp.headers.get("Content-Type", "")
    if "application/json" in ct:
        result.ok(f"response Content-Type: {ct}")
    else:
        result.fail("response Content-Type", f"Expected application/json, got '{ct}'")


def test_session_header_on_all_responses(client: MCPTestClient, result: TestResult):
    """MCP spec: Mcp-Session-Id header must be present on every response after initialize."""
    print("\n--- Session Header on All Responses ---")

    for method in ["ping", "tools/list", "resources/list", "prompts/list"]:
        resp = client.rpc_request(method)
        sid = resp.headers.get(SESSION_HEADER)
        if sid and sid == client.session_id:
            result.ok(f"{method}: Mcp-Session-Id header present and matches")
        elif sid:
            result.fail(f"{method}: session header",
                        f"Header present but wrong: {sid} != {client.session_id}")
        else:
            result.fail(f"{method}: session header", "Missing Mcp-Session-Id header")


def test_response_id_matches_request(client: MCPTestClient, result: TestResult):
    """JSON-RPC 2.0 spec: response id MUST match the request id."""
    print("\n--- Response ID Matches Request ---")

    # Integer ID
    req_id = client.next_id()
    resp = client.post({
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "ping"
    })
    body = resp.json()
    if body.get("id") == req_id:
        result.ok(f"integer ID {req_id}: matches")
    else:
        result.fail(f"integer ID {req_id}", f"Got {body.get('id')}")

    # String ID
    resp = client.post({
        "jsonrpc": "2.0",
        "id": "my-custom-id-42",
        "method": "ping"
    })
    body = resp.json()
    if body.get("id") == "my-custom-id-42":
        result.ok("string ID 'my-custom-id-42': matches")
    else:
        result.fail("string ID", f"Got {body.get('id')}")

    # Error response must also preserve ID
    resp = client.call_tool("nonexistent")
    body = resp.json()
    if "id" in body and body["id"] is not None:
        result.ok("error response: ID preserved")
    else:
        result.fail("error response: ID", "Missing or null ID")


def test_protocol_version_mismatch(client: MCPTestClient, result: TestResult):
    """MCP spec: server should handle wrong protocol version gracefully."""
    print("\n--- Protocol Version ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": "9999-99-99",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1.0"}
    }, include_session=False)

    body = resp.json()
    if "result" in body:
        server_version = body["result"].get("protocolVersion", "")
        if server_version == MCP_PROTOCOL_VERSION:
            result.ok(f"wrong client version: server responds with its own ({server_version})")
        else:
            result.fail("wrong client version",
                        f"Server responded with {server_version}")
    elif "error" in body:
        result.ok("wrong client version: server rejects with error (acceptable)")
    else:
        result.fail("wrong client version", "Unexpected response")


def test_capabilities_reflect_providers(client: MCPTestClient, result: TestResult):
    """MCP spec: capabilities must reflect what the server actually supports."""
    print("\n--- Capabilities ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
    }, include_session=False)

    body = resp.json()
    if "result" not in body:
        result.fail("capabilities", "Initialize failed")
        return

    caps = body["result"].get("capabilities", {})

    # Tools
    resp_tools = client.rpc_request("tools/list")
    tools_count = len(resp_tools.json().get("result", {}).get("tools", []))
    if tools_count > 0:
        if "tools" in caps:
            result.ok("capabilities.tools: present (tools registered)")
        else:
            result.fail("capabilities.tools", "Missing but tools are registered")

    # Resources
    resp_res = client.rpc_request("resources/list")
    res_count = len(resp_res.json().get("result", {}).get("resources", []))
    if res_count > 0:
        if "resources" in caps:
            result.ok("capabilities.resources: present (resources registered)")
        else:
            result.fail("capabilities.resources", "Missing but resources are registered")

    # Prompts
    resp_pr = client.rpc_request("prompts/list")
    pr_count = len(resp_pr.json().get("result", {}).get("prompts", []))
    if pr_count > 0:
        if "prompts" in caps:
            result.ok("capabilities.prompts: present (prompts registered)")
        else:
            result.fail("capabilities.prompts", "Missing but prompts are registered")


def test_http_methods(client: MCPTestClient, result: TestResult):
    """MCP spec: only POST is valid for method calls."""
    print("\n--- HTTP Methods ---")

    headers = {
        "Content-Type": "application/json",
        SESSION_HEADER: client.session_id or ""
    }

    resp = requests.get(client.base_url, headers=headers)
    if resp.status_code == 405:
        result.ok("GET: rejected with HTTP 405")
    else:
        result.fail("GET", f"HTTP {resp.status_code}, expected 405")

    resp = requests.put(client.base_url, json={}, headers=headers)
    if resp.status_code == 405:
        result.ok("PUT: rejected with HTTP 405")
    else:
        result.fail("PUT", f"HTTP {resp.status_code}, expected 405")

    resp = requests.patch(client.base_url, json={}, headers=headers)
    if resp.status_code == 405:
        result.ok("PATCH: rejected with HTTP 405")
    else:
        result.fail("PATCH", f"HTTP {resp.status_code}, expected 405")


def test_concurrent_sessions(client: MCPTestClient, result: TestResult):
    """MCP spec: server must support multiple independent sessions."""
    print("\n--- Concurrent Sessions ---")

    resp_a = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "clientInfo": {"name": "ClientA", "version": "1.0"}
    }, include_session=False)
    session_a = resp_a.headers.get(SESSION_HEADER)

    resp_b = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "clientInfo": {"name": "ClientB", "version": "1.0"}
    }, include_session=False)
    session_b = resp_b.headers.get(SESSION_HEADER)

    if not session_a or not session_b:
        result.fail("concurrent sessions", "Failed to create two sessions")
        return

    if session_a == session_b:
        result.fail("concurrent sessions", "Both sessions got same ID!")
        return

    result.ok("concurrent sessions: two distinct IDs created")

    saved = client.session_id
    client.session_id = session_a
    resp = client.rpc_request("ping")
    if resp.status_code == 200 and "result" in resp.json():
        result.ok("session A: ping works")
    else:
        result.fail("session A: ping", f"HTTP {resp.status_code}")

    client.session_id = session_b
    resp = client.rpc_request("ping")
    if resp.status_code == 200 and "result" in resp.json():
        result.ok("session B: ping works")
    else:
        result.fail("session B: ping", f"HTTP {resp.status_code}")

    client.session_id = saved


def test_concurrent_initialize_does_not_corrupt_server_name(client: MCPTestClient, result: TestResult):
    """TS-2: concurrent initialize calls must not corrupt ServerName/ServerVersion."""
    print("\n--- Concurrent Initialize (TS-2) ---")
    import threading
    import requests as req_lib

    results_list = []
    errors_list = []
    base_url = client.base_url

    def do_init():
        try:
            resp = req_lib.post(
                base_url,
                json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "clientInfo": {"name": "ThreadTest", "version": "1.0"},
                    }
                },
                headers={"Content-Type": "application/json"},
                timeout=10,
            )
            body = resp.json()
            if "result" not in body:
                errors_list.append(f"Missing result: {body}")
                return
            name = body["result"]["serverInfo"]["name"]
            if not name or len(name) == 0:
                errors_list.append(f"Empty serverInfo.name")
                return
            results_list.append(name)
        except Exception as e:
            errors_list.append(str(e))

    threads = [threading.Thread(target=do_init) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    if errors_list:
        result.fail("TS-2: concurrent initialize", f"Errors in concurrent initialize: {errors_list}")
        return

    if len(results_list) != 10:
        result.fail("TS-2: concurrent initialize", f"Only {len(results_list)}/10 calls succeeded")
        return

    if not all(r == results_list[0] for r in results_list):
        result.fail("TS-2: concurrent initialize", f"Inconsistent serverInfo.name: {set(results_list)}")
        return

    result.ok(f"TS-2: 10 concurrent initialize calls all returned consistent serverInfo.name='{results_list[0]}'")


def test_delete_session(client: MCPTestClient, result: TestResult):
    """MCP spec: DELETE on the endpoint should destroy the session."""
    print("\n--- DELETE Session ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
    }, include_session=False)
    temp_session = resp.headers.get(SESSION_HEADER)

    if not temp_session:
        result.fail("DELETE session", "Failed to create test session")
        return

    headers = {SESSION_HEADER: temp_session}
    resp = requests.delete(client.base_url, headers=headers)
    if resp.status_code in (200, 204):
        result.ok(f"DELETE session: HTTP {resp.status_code}")
    else:
        result.fail("DELETE session", f"HTTP {resp.status_code}, expected 200 or 204")
        return

    saved = client.session_id
    client.session_id = temp_session
    resp = client.rpc_request("ping")
    body = resp.json()
    if resp.status_code == 404 and "error" in body:
        result.ok("DELETE session: session no longer valid after DELETE (HTTP 404)")
    else:
        result.fail("DELETE session: post-delete",
                    "Session still works after DELETE")
    client.session_id = saved


# --- PC-2: session error code -32001 ---

def test_pc2_session_error_code(client: MCPTestClient, result: TestResult):
    """PC-2: tools/list with no session header must return error code -32001."""
    print("\n--- PC-2: Session Error Code -32001 ---")

    saved = client.session_id
    client.session_id = None
    resp = client.rpc_request("tools/list", include_session=False)
    client.session_id = saved

    try:
        body = resp.json()
    except Exception:
        result.fail("PC-2: session error code", "Response is not valid JSON")
        return

    if "error" not in body:
        result.fail("PC-2: session error code", "Expected error response, got success")
        return

    code = body["error"].get("code")
    if code == -32001:
        result.ok("PC-2: tools/list with no session returns error code -32001")
    else:
        result.fail("PC-2: session error code",
                    f"Expected -32001, got {code}")

    # the probe a 2026-07-28 client sends before falling back to initialize
    probe = client.post({"jsonrpc": "2.0", "id": "server-discover-probe-1", "method": "server/discover"}, False).json()
    if probe.get("id") == "server-discover-probe-1" and probe.get("error", {}).get("code") == -32001:
        result.ok("PC-2: the session error carries the id of the request")
    else:
        result.fail("PC-2: session error id", f"Expected the request id and -32001, got {probe}")


# --- PC-1: Version negotiation ---

def test_pc1_version_negotiation(client: MCPTestClient, result: TestResult):
    """PC-1: server must respond with its own protocolVersion regardless of client version."""
    print("\n--- PC-1: Version Negotiation ---")

    resp = client.rpc_request("initialize", {
        "protocolVersion": "2099-01-01",
        "capabilities": {},
        "clientInfo": {"name": "FutureClient", "version": "99.0"}
    }, include_session=False)

    body = assert_jsonrpc(result, "PC-1: initialize with future version", resp)
    if body and "result" in body:
        server_version = body["result"].get("protocolVersion", "")
        if server_version == MCP_PROTOCOL_VERSION:
            result.ok(f"PC-1: server responded with its own version ({server_version})")
        else:
            result.fail("PC-1: protocolVersion",
                        f"Expected {MCP_PROTOCOL_VERSION}, got '{server_version}'")


# --- SEC-1: AutoRecover security ---

def test_sec1_fabricated_session_rejected(client: MCPTestClient, result: TestResult):
    """SEC-1: a fabricated session ID (no prior initialize) must be rejected with an error."""
    print("\n--- SEC-1: Fabricated Session ID ---")

    fabricated_id = str(uuid.uuid4())
    saved = client.session_id
    client.session_id = fabricated_id
    resp = client.rpc_request("tools/list")
    client.session_id = saved

    # an unknown session gets 404 Not Found (Streamable HTTP, 2025-03-26)
    body = assert_jsonrpc(result, "SEC-1: fabricated session ID rejected", resp,
                          expect_status=404, expect_error=True)
    if body and "error" in body:
        result.ok("SEC-1: tools/list with fabricated session returns error")


# --- AC-2 and AC-5 compliance tests ---

def test_bool_tool_result_is_lowercase(client: MCPTestClient, result: TestResult):
    """AC-2: TMCPToolResult.FromValue(Boolean) must return 'true'/'false' not 'True'/'False'."""
    resp = client.call_tool("is_even", {"Value": 4})
    assert resp.status_code == 200, f"Tool call failed: {resp.text}"
    body = resp.json()
    content = body["result"]["content"]
    assert len(content) > 0, "No content in result"
    text = content[0]["text"]
    assert text in ("true", "false"), \
        f"AC-2: Expected 'true' or 'false', got '{text}'"
    assert text == "true", f"AC-2: is_even(4) should be 'true', got '{text}'"
    result.ok("AC-2: is_even(4) returns lowercase 'true'")


def test_conformance_binary_resource_mime_type(client: MCPTestClient, result: TestResult):
    """AC-5: test://static-binary must be listed with mimeType 'image/png'."""
    resp = client.rpc_request("resources/list")
    assert resp.status_code == 200
    resources = resp.json()["result"]["resources"]
    binary = next((r for r in resources if r["uri"] == "test://static-binary"), None)
    assert binary is not None, "test://static-binary not found in resources/list"
    assert binary["mimeType"] == "image/png", \
        f"AC-5: Expected 'image/png', got '{binary['mimeType']}'"
    result.ok("AC-5: test://static-binary has correct mimeType='image/png'")


# --- Additional integration tests ---

def test_initialize_twice_creates_different_sessions(client: MCPTestClient, result: TestResult):
    """Two initialize calls must return different session IDs."""
    print("\n--- Initialize Twice: Different Sessions ---")

    resp_a = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "ClientX", "version": "1.0"},
    }, include_session=False)
    session_a = resp_a.headers.get(SESSION_HEADER)

    resp_b = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "ClientY", "version": "1.0"},
    }, include_session=False)
    session_b = resp_b.headers.get(SESSION_HEADER)

    if not session_a:
        result.fail("two-initialize: session A", "No session ID in first initialize response")
        return
    if not session_b:
        result.fail("two-initialize: session B", "No session ID in second initialize response")
        return
    if session_a == session_b:
        result.fail("two-initialize: unique IDs",
                    f"Both initialize calls returned the same session ID: {session_a}")
    else:
        result.ok(f"two-initialize: distinct IDs ({session_a[:8]}... vs {session_b[:8]}...)")


def test_delete_session_returns_204(client: MCPTestClient, result: TestResult):
    """DELETE /mcp with valid session must return 204."""
    print("\n--- DELETE Session Returns 204 ---")

    # Create a fresh session
    resp = client.rpc_request("initialize", {
        "protocolVersion": MCP_PROTOCOL_VERSION,
    }, include_session=False)
    temp_session = resp.headers.get(SESSION_HEADER)

    if not temp_session:
        result.fail("delete-204: create session", "Failed to create test session")
        return

    del_resp = requests.delete(client.base_url, headers={SESSION_HEADER: temp_session})
    if del_resp.status_code == 204:
        result.ok("delete-204: DELETE returns 204 No Content")
    elif del_resp.status_code == 200:
        result.ok("delete-204: DELETE returns 200 (accepted, 204 preferred)")
    else:
        result.fail("delete-204: status", f"Expected 204, got {del_resp.status_code}")


def test_delete_nonexistent_session_returns_404(client: MCPTestClient, result: TestResult):
    """DELETE /mcp with unknown session must return 404."""
    print("\n--- DELETE Nonexistent Session Returns 404 ---")

    fake_session = str(uuid.uuid4())
    resp = requests.delete(client.base_url, headers={SESSION_HEADER: fake_session})
    if resp.status_code == 404:
        result.ok("delete-404: unknown session returns 404")
    else:
        result.fail("delete-404: status",
                    f"Expected 404 for unknown session, got {resp.status_code}")


def test_delete_without_session_returns_400(client: MCPTestClient, result: TestResult):
    """DELETE /mcp without session header must return 400."""
    print("\n--- DELETE Without Session Returns 400 ---")

    resp = requests.delete(client.base_url)
    if resp.status_code == 400:
        result.ok("delete-400: missing session header returns 400")
    else:
        result.fail("delete-400: status",
                    f"Expected 400 for DELETE without session, got {resp.status_code}")


def test_ping_requires_session(client: MCPTestClient, result: TestResult):
    """ping without session must return error."""
    print("\n--- Ping Requires Session ---")

    saved = client.session_id
    client.session_id = None
    resp = client.rpc_request("ping", include_session=False)
    client.session_id = saved

    try:
        body = resp.json()
    except Exception:
        result.fail("ping-no-session", "Response is not valid JSON")
        return

    if "error" in body:
        result.ok("ping-no-session: ping without session returns error")
    else:
        result.fail("ping-no-session",
                    f"Expected error for ping without session, got: {body}")


def test_tools_list_required_fields(client: MCPTestClient, result: TestResult):
    """tools/list: each tool must have name, description, inputSchema with type=object."""
    print("\n--- Tools List Required Fields ---")

    resp = client.rpc_request("tools/list")
    body = assert_jsonrpc(result, "tools-required-fields: list", resp)
    if not body:
        return

    tools = body["result"].get("tools", [])
    if not tools:
        result.fail("tools-required-fields: count", "No tools returned")
        return

    all_ok = True
    for tool in tools:
        name = tool.get("name", "<unnamed>")
        if "name" not in tool:
            result.fail(f"tools-required-fields: {name}", "Missing 'name'")
            all_ok = False
        elif "description" not in tool:
            result.fail(f"tools-required-fields: {name}", "Missing 'description'")
            all_ok = False
        elif "inputSchema" not in tool:
            result.fail(f"tools-required-fields: {name}", "Missing 'inputSchema'")
            all_ok = False
        elif tool["inputSchema"].get("type") != "object":
            result.fail(f"tools-required-fields: {name}",
                        f"inputSchema.type must be 'object', got '{tool['inputSchema'].get('type')}'")
            all_ok = False

    if all_ok:
        result.ok(f"tools-required-fields: all {len(tools)} tools have required fields")


def test_tools_call_unknown_tool_returns_error(client: MCPTestClient, result: TestResult):
    """tools/call with unknown tool name must return error or isError."""
    print("\n--- Tools Call Unknown Tool Returns Error ---")

    resp = client.call_tool("__nonexistent_tool_xyz__")
    body = assert_jsonrpc(result, "unknown-tool: error response", resp, expect_error=True)
    if body:
        result.ok("unknown-tool: unknown tool name returns JSON-RPC error")


def test_resources_list_required_fields(client: MCPTestClient, result: TestResult):
    """resources/list: each resource must have uri, name, mimeType."""
    print("\n--- Resources List Required Fields ---")

    resp = client.rpc_request("resources/list")
    body = assert_jsonrpc(result, "resources-required-fields: list", resp)
    if not body:
        return

    resources = body["result"].get("resources", [])
    if not resources:
        result.fail("resources-required-fields: count", "No resources returned")
        return

    all_ok = True
    for res in resources:
        name = res.get("name", "<unnamed>")
        for field in ("uri", "name", "mimeType"):
            if field not in res:
                result.fail(f"resources-required-fields: {name}",
                            f"Missing required field '{field}'")
                all_ok = False

    if all_ok:
        result.ok(f"resources-required-fields: all {len(resources)} resources have required fields")


def test_resources_read_blob_has_blob_not_text(client: MCPTestClient, result: TestResult):
    """resources/read on test://static-binary: result must have 'blob' field, not 'text'."""
    print("\n--- Resources Read Blob Has blob Not text ---")

    resp = client.rpc_request("resources/read", {"uri": "test://static-binary"})
    body = assert_jsonrpc(result, "blob-resource: read", resp)
    if not body:
        return

    contents = body["result"].get("contents", [])
    if not contents:
        result.fail("blob-resource: contents", "Empty contents array")
        return

    item = contents[0]
    if "blob" in item and "text" not in item:
        result.ok("blob-resource: has 'blob' field and no 'text' field")
    elif "blob" in item:
        result.fail("blob-resource: fields",
                    "'blob' field present but 'text' field also present (should be exclusive)")
    else:
        result.fail("blob-resource: fields",
                    f"Expected 'blob' field for binary resource, got fields: {list(item.keys())}")


def test_resources_read_nonexistent_returns_error(client: MCPTestClient, result: TestResult):
    """resources/read on unknown URI must return error."""
    print("\n--- Resources Read Nonexistent Returns Error ---")

    resp = client.rpc_request("resources/read", {"uri": "nonexistent://totally-unknown-uri"})
    body = assert_jsonrpc(result, "nonexistent-resource: error", resp, expect_error=True)
    if body:
        result.ok("nonexistent-resource: unknown URI returns JSON-RPC error")


def test_resources_templates_list_returns_array(client: MCPTestClient, result: TestResult):
    """resources/templates/list must return resourceTemplates array."""
    print("\n--- Resources Templates List Returns Array ---")

    resp = client.rpc_request("resources/templates/list")
    body = assert_jsonrpc(result, "templates-list: success", resp)
    if not body:
        return

    templates = body["result"].get("resourceTemplates")
    if isinstance(templates, list):
        result.ok(f"templates-list: returned 'resourceTemplates' array ({len(templates)} items)")
    else:
        result.fail("templates-list: shape",
                    f"Expected 'resourceTemplates' to be a list, got {type(templates).__name__}")


def test_prompts_list_required_fields(client: MCPTestClient, result: TestResult):
    """prompts/list: each prompt must have name, description."""
    print("\n--- Prompts List Required Fields ---")

    resp = client.rpc_request("prompts/list")
    body = assert_jsonrpc(result, "prompts-required-fields: list", resp)
    if not body:
        return

    prompts = body["result"].get("prompts", [])
    if not prompts:
        result.fail("prompts-required-fields: count", "No prompts returned")
        return

    all_ok = True
    for prompt in prompts:
        name = prompt.get("name", "<unnamed>")
        for field in ("name", "description"):
            if field not in prompt:
                result.fail(f"prompts-required-fields: {name}",
                            f"Missing required field '{field}'")
                all_ok = False

    if all_ok:
        result.ok(f"prompts-required-fields: all {len(prompts)} prompts have required fields")


def test_prompts_get_nonexistent_returns_error(client: MCPTestClient, result: TestResult):
    """prompts/get on unknown name must return error."""
    print("\n--- Prompts Get Nonexistent Returns Error ---")

    resp = client.rpc_request("prompts/get", {"name": "__totally_unknown_prompt_xyz__"})
    body = assert_jsonrpc(result, "nonexistent-prompt: error", resp, expect_error=True)
    if body:
        result.ok("nonexistent-prompt: unknown name returns JSON-RPC error")


def test_tool_error_content_has_iserror(client: MCPTestClient, result: TestResult):
    """test_error_handling tool must return isError=true in result."""
    print("\n--- Tool Error Content Has isError ---")

    resp = client.call_tool("test_error_handling")
    body = assert_jsonrpc(result, "tool-iserror: call", resp)
    if not body:
        return

    r = body["result"]
    if r.get("isError") is True:
        result.ok("tool-iserror: test_error_handling returns isError=true")
    else:
        result.fail("tool-iserror: isError",
                    f"Expected isError=true, got {r.get('isError')}")


def test_tool_multiple_content_items(client: MCPTestClient, result: TestResult):
    """test_multiple_content_types must return more than one content item."""
    print("\n--- Tool Multiple Content Items ---")

    resp = client.call_tool("test_multiple_content_types")
    body = assert_jsonrpc(result, "multi-content: call", resp)
    if not body:
        return

    content = body["result"].get("content", [])
    if len(content) > 1:
        result.ok(f"multi-content: returned {len(content)} content items (> 1)")
    else:
        result.fail("multi-content: count",
                    f"Expected more than 1 content item, got {len(content)}")


def test_tool_image_content_fields(client: MCPTestClient, result: TestResult):
    """test_image_content must return content with type='image', 'data', 'mimeType'."""
    print("\n--- Tool Image Content Fields ---")

    resp = client.call_tool("test_image_content")
    body = assert_jsonrpc(result, "image-content: call", resp)
    if not body:
        return

    content = body["result"].get("content", [])
    if not content:
        result.fail("image-content: content", "Empty content array")
        return

    item = content[0]
    if item.get("type") != "image":
        result.fail("image-content: type",
                    f"Expected type='image', got '{item.get('type')}'")
        return

    result.ok("image-content: type is 'image'")

    if "data" not in item:
        result.fail("image-content: data", "Missing 'data' field")
    else:
        result.ok("image-content: 'data' field present")

    if "mimeType" not in item:
        result.fail("image-content: mimeType", "Missing 'mimeType' field")
    else:
        result.ok(f"image-content: mimeType='{item['mimeType']}'")


def test_invalid_jsonrpc_version(client: MCPTestClient, result: TestResult):
    """jsonrpc '1.0' instead of '2.0' must return error."""
    print("\n--- Invalid JSON-RPC Version ---")

    resp = client.post({
        "jsonrpc": "1.0",
        "id": client.next_id(),
        "method": "ping",
    }, include_session=True)

    try:
        body = resp.json()
    except Exception:
        result.fail("invalid-version: parse", "Response is not valid JSON")
        return

    if "error" in body:
        result.ok("invalid-version: jsonrpc '1.0' returns error")
    else:
        result.fail("invalid-version: expected error",
                    f"Expected error for jsonrpc='1.0', got: {body}")


# --- Main ---

def main():
    parser = argparse.ArgumentParser(description="MCP Server compliance test suite")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"MCP endpoint URL (default: {DEFAULT_URL})")
    parser.add_argument("--verbose", "-v", action="store_true", help="Print request/response details")
    args = parser.parse_args()

    print(f"MCP Server Compliance Tests")
    print(f"Target: {args.url}")
    print(f"Protocol: MCP {MCP_PROTOCOL_VERSION}")
    print(f"{'='*60}")

    # Check server is reachable
    try:
        requests.post(args.url, json={"jsonrpc": "2.0", "method": "ping", "id": 0}, timeout=5)
    except requests.exceptions.ConnectionError:
        print(f"\nERROR: Cannot connect to {args.url}")
        print("Make sure the MCP server is running.")
        sys.exit(1)

    client = MCPTestClient(args.url, verbose=args.verbose)
    result = TestResult()

    # Initialize (must be first)
    if not test_initialize(client, result):
        print("\nFATAL: Initialize failed, cannot continue.")
        result.summary()
        sys.exit(1)

    # Protocol & session tests
    test_initialize_minimal(client, result)
    test_protocol_version_mismatch(client, result)
    test_capabilities_reflect_providers(client, result)
    test_session_management(client, result)
    test_session_header_on_all_responses(client, result)
    test_concurrent_sessions(client, result)
    test_concurrent_initialize_does_not_corrupt_server_name(client, result)
    test_ping(client, result)
    test_meta_and_cursor_params(client, result)
    test_content_types_header(client, result)
    test_response_id_matches_request(client, result)

    # Tool listing
    test_tools_list(client, result)
    test_tool_names_provider_compatible(client, result)

    # Tool execution - all categories
    test_text_tools(client, result)
    test_numeric_tools(client, result)
    test_serialization_tools(client, result)
    test_content_type_tools(client, result)
    test_error_tools(client, result)
    test_tools_call_errors(client, result)
    test_error_codes(client, result)

    # Resources
    test_resources(client, result)
    test_resource_result_stable_on_repeated_reads(client, result)
    test_resource_templates(client, result)

    # Prompts
    test_prompts(client, result)

    # PC-2: session error code -32001
    test_pc2_session_error_code(client, result)

    # PC-1: version negotiation
    test_pc1_version_negotiation(client, result)

    # SEC-1: fabricated session ID
    test_sec1_fabricated_session_rejected(client, result)

    # AC-2 and AC-5 compliance tests
    print("\n--- AC-2 and AC-5 Compliance ---")
    test_bool_tool_result_is_lowercase(client, result)
    test_conformance_binary_resource_mime_type(client, result)

    # Protocol compliance
    test_http_methods(client, result)
    test_jsonrpc_compliance(client, result)
    test_delete_session(client, result)

    # Additional integration tests
    test_initialize_twice_creates_different_sessions(client, result)
    test_delete_session_returns_204(client, result)
    test_delete_nonexistent_session_returns_404(client, result)
    test_delete_without_session_returns_400(client, result)
    test_ping_requires_session(client, result)
    test_tools_list_required_fields(client, result)
    test_tools_call_unknown_tool_returns_error(client, result)
    test_resources_list_required_fields(client, result)
    test_resources_read_blob_has_blob_not_text(client, result)
    test_resources_read_nonexistent_returns_error(client, result)
    test_resources_templates_list_returns_array(client, result)
    test_prompts_list_required_fields(client, result)
    test_prompts_get_nonexistent_returns_error(client, result)
    test_tool_error_content_has_iserror(client, result)
    test_tool_multiple_content_items(client, result)
    test_tool_image_content_fields(client, result)
    test_invalid_jsonrpc_version(client, result)

    success = result.summary()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
