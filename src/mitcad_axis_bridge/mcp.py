# SPDX-License-Identifier: GPL-3.0-only
"""Minimal MCP client over a child process's stdio (``mitcad-cli mcp --connect``).

Newline-delimited JSON-RPC 2.0, as MitCad's bridge speaks it. Requests may
overlap; MitCad answers them in order. Notifications go to a callback.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import sys
from collections.abc import Callable, Sequence

log = logging.getLogger("mitcad_axis_bridge.mcp")

PROTOCOL_VERSION = "2025-11-25"
# No console window for mitcad-cli on Windows (CREATE_NO_WINDOW).
_SUBPROCESS_FLAGS = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
_LINE_LIMIT = 16 * 1024 * 1024  # MitCad's frames are at most 8 MiB


class McpClosed(ConnectionError):
    """The MitCad connection ended."""


class McpError(RuntimeError):
    """A JSON-RPC error, or a tool result with ``isError``."""

    def __init__(self, message: str, data: object = None):
        super().__init__(message)
        self.data = data


class McpConnection:
    def __init__(self, process: asyncio.subprocess.Process,
                 on_notification: Callable[[str, dict], None] | None = None):
        self._process = process
        self._on_notification = on_notification or (lambda method, params: None)
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()
        self._closed = asyncio.Event()
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr = asyncio.create_task(self._stderr_loop())
        self.server_info: dict = {}

    @classmethod
    async def start(cls, command: Sequence[str], *, client_name: str, client_version: str,
                    on_notification: Callable[[str, dict], None] | None = None,
                    timeout: float = 15.0) -> "McpConnection":
        process = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=_LINE_LIMIT, **_SUBPROCESS_FLAGS)
        connection = cls(process, on_notification)
        try:
            result = await connection.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": client_name, "version": client_version},
            }, timeout=timeout)
            connection.server_info = result.get("serverInfo", {})
            await connection.notify("notifications/initialized", {})
        except BaseException:
            await connection.close()
            raise
        return connection

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def _send(self, message: dict) -> None:
        if self.closed:
            raise McpClosed("MitCad connection closed")
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            # One synchronous write per message keeps messages whole and in
            # the order they were sent, even with several requests in flight.
            self._process.stdin.write(data)
            async with self._write_lock:
                await self._process.stdin.drain()
        except (ConnectionError, BrokenPipeError) as error:
            self._finish()
            raise McpClosed("MitCad connection closed") from error

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    async def request(self, method: str, params: dict | None = None, *, timeout: float = 5.0):
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": request_id, "method": method,
                              "params": params or {}})
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(request_id, None)

    async def call_tool(self, name: str, arguments: dict | None = None, *, timeout: float = 5.0) -> dict:
        """Call a tool; return its structured result or raise McpError."""
        result = await self.request("tools/call", {"name": name, "arguments": arguments or {}},
                                    timeout=timeout)
        content = result.get("structuredContent")
        if content is None:
            content = _json_from_blocks(result.get("content", []))
        if result.get("isError"):
            message = content.get("error") if isinstance(content, dict) else None
            raise McpError(f"{name}: {message or 'error'}", content)
        return content if isinstance(content, dict) else {}

    async def read_resource(self, uri: str, *, timeout: float = 5.0) -> dict:
        result = await self.request("resources/read", {"uri": uri}, timeout=timeout)
        for item in result.get("contents", []):
            if item.get("text"):
                return json.loads(item["text"])
        return {}

    async def subscribe(self, uri: str) -> None:
        await self.request("resources/subscribe", {"uri": uri})

    async def _read_loop(self) -> None:
        try:
            while True:
                line = await self._process.stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    log.warning("Ignoring a line that is not JSON from MitCad")
                    continue
                self._dispatch(message)
        except (asyncio.CancelledError, ConnectionError, ValueError):
            pass
        finally:
            self._finish()

    def _dispatch(self, message: dict) -> None:
        if "id" in message and ("result" in message or "error" in message):
            future = self._pending.get(message["id"])
            if future is None or future.done():
                return
            if "error" in message:
                error = message["error"] or {}
                future.set_exception(McpError(str(error.get("message", "JSON-RPC error")),
                                              error.get("data")))
            else:
                future.set_result(message.get("result") or {})
        elif "method" in message and "id" not in message:
            try:
                self._on_notification(message["method"], message.get("params") or {})
            except Exception:
                log.exception("MCP notification handler failed")
        elif "method" in message:
            # A request from MitCad (none is expected): refuse it politely.
            asyncio.ensure_future(self._send({"jsonrpc": "2.0", "id": message["id"], "error": {
                "code": -32601, "message": "Method not found"}}))

    async def _stderr_loop(self) -> None:
        try:
            while True:
                line = await self._process.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    log.info("mitcad-cli: %s", text)
        except (asyncio.CancelledError, ConnectionError, ValueError):
            pass

    def _finish(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(McpClosed("MitCad connection closed"))

    async def close(self) -> None:
        self._finish()
        if self._process.returncode is None:
            try:
                self._process.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._process.wait(), 2.0)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
        for task in (self._reader, self._stderr):
            task.cancel()
        await asyncio.gather(self._reader, self._stderr, return_exceptions=True)


def _json_from_blocks(blocks) -> dict:
    for block in blocks:
        if block.get("type") == "text":
            try:
                value = json.loads(block.get("text", ""))
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    return {}
