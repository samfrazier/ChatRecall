# SPDX-License-Identifier: AGPL-3.0-only
"""The MCP protocol over stdio: newline-delimited JSON-RPC 2.0, tools only.

Supports both eras of MCP ("dual-era"):

* **Legacy** (2025-11-25 and earlier): the client opens with an ``initialize`` handshake, and later
  requests carry no version. Most chat apps today, including Jan, speak this.
* **Modern** (2026-07-28): no handshake. Every request names its protocol version in
  ``params._meta["io.modelcontextprotocol/protocolVersion"]``, and every result carries
  ``resultType``; list results also carry caching hints (``ttlMs``, ``cacheScope``), and ``ping`` is
  gone. ``server/discover`` tells clients which versions we support.

A request is served as modern when it carries a protocol version in ``_meta``, otherwise as legacy.

stdout carries protocol messages only. While :meth:`Server.serve` runs, ``sys.stdout`` points at
stderr, so a stray ``print`` anywhere can't corrupt the conversation with the client.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import IO, Any

log = logging.getLogger("chatrecall.mcp")

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # newest first
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

# Modern list results must say how long clients may cache them. The archive is private and
# changes all the time, so: don't cache, and never in a shared cache.
NO_CACHE = {"ttlMs": 0, "cacheScope": "private"}

# JSON-RPC 2.0 and MCP error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNSUPPORTED_PROTOCOL_VERSION = -32022


class ToolError(Exception):
    """A problem the model can fix (bad arguments, nothing found): returned as an ``isError`` result."""


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]  # returns the text shown to the model
    title: str | None = None
    annotations: dict[str, Any] = field(default_factory=dict)

    def definition(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name}
        if self.title:
            d["title"] = self.title
        d["description"] = self.description
        d["inputSchema"] = self.input_schema
        if self.annotations:
            d["annotations"] = self.annotations
        return d


class Server:
    """Answers MCP requests. :meth:`handle` is pure (one message in, one reply or None out)."""

    def __init__(
        self,
        name: str,
        version: str,
        tools: list[Tool],
        *,
        instructions: str | None = None,
        on_message: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.info = {"name": name, "version": version}
        self.tools = {t.name: t for t in tools}
        self.instructions = instructions
        self.legacy_version: str | None = None  # set by `initialize`
        self.on_message = on_message  # sees each method name and its params (for diagnostics)

    # ------------------------------------------------------------------------------------- messages
    def handle(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC message. Returns the reply, or None for notifications."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "Invalid JSON-RPC message")
        if "method" not in message:
            return None  # a response to something we never send: ignore
        method = message["method"]
        if self.on_message is not None and isinstance(method, str):
            params_ = message.get("params")
            try:
                self.on_message(method, params_ if isinstance(params_, dict) else {})
            except Exception:  # diagnostics must never break the protocol
                log.exception("on_message failed")
        if "id" not in message:
            return None  # notification (initialized, cancelled, ...): nothing to reply
        req_id = message["id"]
        if req_id is None or isinstance(req_id, bool) or not isinstance(req_id, (str, int)):
            return _error(None, INVALID_REQUEST, "Request id must be a string or integer")
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(method, str) or not isinstance(params, dict):
            return _error(req_id, INVALID_REQUEST, "Invalid request")
        try:
            result, modern = self._dispatch(method, params)
        except RpcError as e:
            return _error(req_id, e.code, e.message, e.data)
        except Exception:
            log.exception("internal error in %s", method)
            return _error(req_id, INTERNAL_ERROR, "Internal error")
        if modern:
            result = {"resultType": "complete", **result}
            result.setdefault("_meta", {})[META_SERVER_INFO] = self.info
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def _dispatch(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if method == "initialize":
            return self._initialize(params), False

        meta = params.get("_meta")
        version = meta.get(META_VERSION) if isinstance(meta, dict) else None
        modern = version is not None
        if modern:
            if version not in MODERN_VERSIONS:
                raise RpcError(
                    UNSUPPORTED_PROTOCOL_VERSION,
                    "Unsupported protocol version",
                    {"supported": list(SUPPORTED_VERSIONS), "requested": version},
                )
            if not isinstance(meta.get(META_CLIENT_CAPS), dict):
                raise RpcError(INVALID_PARAMS, f"Missing _meta[{META_CLIENT_CAPS!r}]")

        if method == "server/discover":
            if not modern:
                raise RpcError(INVALID_PARAMS, f"server/discover needs _meta[{META_VERSION!r}]")
            result = {"supportedVersions": list(SUPPORTED_VERSIONS), "capabilities": self._capabilities()}
            if self.instructions:
                result["instructions"] = self.instructions
            return {**result, **NO_CACHE}, True
        if method == "ping" and not modern:  # removed in 2026-07-28
            return {}, False
        if method == "tools/list":
            result = {"tools": [t.definition() for t in self.tools.values()]}
            return ({**result, **NO_CACHE} if modern else result), modern
        if method == "tools/call":
            return self._call_tool(params), modern
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _capabilities(self) -> dict[str, Any]:
        return {"tools": {"listChanged": False}}

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        # Echo the client's version if we support it, else offer our newest legacy version.
        version = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
        self.legacy_version = version
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": self._capabilities(),
            "serverInfo": self.info,
        }
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        tool = self.tools.get(name) if isinstance(name, str) else None
        if tool is None:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "Tool arguments must be an object")
        try:
            text, is_error = tool.handler(arguments), False
        except ToolError as e:
            text, is_error = str(e), True
        except Exception:
            log.exception("tool %s failed", name)
            text, is_error = f"{name} failed because of an internal error in ChatRecall.", True
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    # ---------------------------------------------------------------------------------------- stdio
    def serve(self, stdin: IO[bytes] | None = None, stdout: IO[bytes] | None = None) -> None:
        """Read requests from stdin until it closes, writing one reply line per request."""
        stdin = stdin if stdin is not None else sys.stdin.buffer
        out = stdout if stdout is not None else sys.stdout.buffer
        real_stdout, sys.stdout = sys.stdout, sys.stderr  # protect the protocol channel
        try:
            for raw in stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    reply = _error(None, PARSE_ERROR, "Parse error")
                else:
                    reply = self.handle(message)
                if reply is not None:
                    out.write(encode(reply))
                    out.flush()
        finally:
            sys.stdout = real_stdout


def encode(message: dict[str, Any]) -> bytes:
    """One message as a single UTF-8 line (json.dumps escapes any newlines inside strings)."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}
