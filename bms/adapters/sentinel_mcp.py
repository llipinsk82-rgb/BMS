"""Read only the Sentinel hosts_list tool over Streamable HTTP.

The operator must provision a dedicated sentinel:read credential and trusted HTTPS
origin. No other tool names, URLs, redirects or session headers are accepted.
"""
import json
import re

import httpx

MAX_RESPONSE = 2 * 1024 * 1024
VERSIONS = {"2025-03-26", "2025-06-18", "2025-11-25"}


async def _message(response, request_id):
    if response.status_code != 200:
        raise ValueError("mcp_http_error")
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ("application/json", "text/event-stream"):
        raise ValueError("mcp_content_type")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data.extend(chunk)
        if len(data) > MAX_RESPONSE:
            raise ValueError("mcp_response_too_large")
        if content_type == "text/event-stream":
            # Streamable HTTP can keep the connection open after the response.
            normalized = bytes(data).replace(b"\r\n", b"\n")
            while b"\n\n" in normalized:
                event, normalized = normalized.split(b"\n\n", 1)
                lines = [line[5:].lstrip(b" ") for line in event.split(b"\n") if line.startswith(b"data:")]
                if lines:
                    item = json.loads(b"\n".join(lines))
                    if isinstance(item, dict) and item.get("id") == request_id:
                        return _result(item)
            data = bytearray(normalized)
    if content_type == "application/json":
        item = json.loads(data)
        if isinstance(item, dict) and item.get("id") == request_id:
            return _result(item)
    raise ValueError("mcp_response_missing")


def _result(item):
    if item.get("jsonrpc") != "2.0" or "error" in item or not isinstance(item.get("result"), dict):
        raise ValueError("mcp_rpc_error")
    return item["result"]


async def list_hosts(client):
    """Use a fresh bounded session; request exactly the read-only hosts_list tool."""
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    session = None

    async def call(payload):
        async with client.stream("POST", "/mcp", json=payload, headers=headers) as response:
            if "id" not in payload:
                if response.status_code not in (200, 202, 204):
                    raise ValueError("mcp_notification_error")
                return None, None
            sid = response.headers.get("mcp-session-id")
            return await _message(response, payload["id"]), sid

    try:
        initialized, session = await call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "blackserv-bms", "version": "0.7"}}})
        version = initialized.get("protocolVersion")
        if version not in VERSIONS:
            raise ValueError("mcp_protocol_version")
        headers["MCP-Protocol-Version"] = version
        if session is not None:
            if not re.fullmatch(r"[A-Za-z0-9._~-]{1,256}", session):
                session = None
                raise ValueError("mcp_session_id")
            headers["Mcp-Session-Id"] = session
        await call({"jsonrpc": "2.0", "method": "notifications/initialized"})
        result, _ = await call({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                "params": {"name": "hosts_list", "arguments": {"verbose": False}}})
        if result.get("isError"):
            raise ValueError("mcp_tool_error")
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and isinstance(structured.get("result"), list):
            return structured["result"]
        # Older FastMCP profiles return one JSON text block per host.
        content = result.get("content")
        if not isinstance(content, list) or len(content) > 1000:
            raise ValueError("mcp_hosts_contract")
        rows = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "text":
                raise ValueError("mcp_hosts_contract")
            value = json.loads(block.get("text", ""))
            rows.extend(value if isinstance(value, list) else [value])
        return rows
    finally:
        if session is not None:
            try:
                # End only the session created by this client.
                async with client.stream("DELETE", "/mcp", headers=headers):
                    pass
            except httpx.HTTPError:
                pass
