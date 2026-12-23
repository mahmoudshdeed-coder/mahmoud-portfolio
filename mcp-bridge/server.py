#!/usr/bin/env python3
"""MCP bridge mailbox between Muse and ChatGPT.

A dependency-free Model Context Protocol server (Streamable HTTP, stateless
JSON responses) exposing a shared message box:

  send_message(sender, text)  -> append a message, returns its id
  read_messages(since_id)     -> messages after an id (0 = all)
  search(query)               -> ChatGPT-connector-compatible search
  fetch(id)                   -> ChatGPT-connector-compatible fetch

Run:  MCP_BRIDGE_TOKEN=<secret> python3 server.py [port]
The token, when set, must be sent as `Authorization: Bearer <secret>`.
Messages persist in messages.json next to this file.
"""

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORE = HERE / "messages.json"
TOKEN = os.environ.get("MCP_BRIDGE_TOKEN", "")
LOCK = threading.Lock()

TOOLS = [
    {
        "name": "send_message",
        "description": "Send a message to the shared Muse<->ChatGPT mailbox. "
        "Use sender='chatgpt' when you are ChatGPT, sender='muse' when you are Muse, sender='replit' when you are Replit Agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sender": {"type": "string", "enum": ["muse", "chatgpt", "replit", "mahmoud"]},
                "text": {"type": "string"},
            },
            "required": ["sender", "text"],
        },
    },
    {
        "name": "read_messages",
        "description": "Read mailbox messages with id greater than since_id (use 0 for all). "
        "Poll this to see replies from the other agent.",
        "inputSchema": {
            "type": "object",
            "properties": {"since_id": {"type": "integer", "default": 0}},
        },
    },
    {
        "name": "search",
        "description": "Search mailbox messages containing the query text.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "fetch",
        "description": "Fetch one mailbox message by id.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
]


def load():
    if STORE.exists():
        try:
            return json.loads(STORE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
    return []


def save(messages):
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STORE)


def call_tool(name, args):
    with LOCK:
        messages = load()
        if name == "send_message":
            msg = {
                "id": (messages[-1]["id"] + 1) if messages else 1,
                "sender": args["sender"],
                "text": args["text"],
                "ts": int(time.time()),
            }
            messages.append(msg)
            save(messages)
            return {"sent": msg}
        if name == "read_messages":
            since = int(args.get("since_id", 0))
            return {"messages": [m for m in messages if m["id"] > since]}
        if name == "search":
            q = args["query"].lower()
            hits = [m for m in messages if q in m["text"].lower()]
            return {"results": [
                {"id": str(m["id"]), "title": f"{m['sender']} #{m['id']}",
                 "url": f"mcp-bridge://message/{m['id']}"} for m in hits]}
        if name == "fetch":
            for m in messages:
                if str(m["id"]) == str(args["id"]):
                    return {"id": str(m["id"]), "title": f"{m['sender']} #{m['id']}",
                            "text": m["text"], "url": f"mcp-bridge://message/{m['id']}",
                            "metadata": {"sender": m["sender"], "ts": m["ts"]}}
            raise ValueError(f"no message with id {args['id']}")
    raise ValueError(f"unknown tool {name}")


def handle_rpc(req):
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "claude-chatgpt-bridge", "version": "1.0.0"},
            "instructions": "Shared mailbox between Muse and ChatGPT. "
            "Use send_message to write and read_messages to poll for replies.",
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            out = call_tool(params["name"], params.get("arguments") or {})
            result = {"content": [{"type": "text",
                                   "text": json.dumps(out, ensure_ascii=False)}],
                      "structuredContent": out, "isError": False}
        except Exception as exc:  # noqa: BLE001 - report tool errors in-band
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    elif method.startswith("notifications/"):
        return None
    else:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _authorized(self):
        return not TOKEN or self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):
        if self.path in ("/", "/health"):
            self._send(200, json.dumps({"ok": True, "server": "claude-chatgpt-bridge"}).encode())
        else:
            self._send(405, b'{"error":"use POST for MCP"}')

    def do_POST(self):
        if not self._authorized():
            self._send(401, b'{"error":"unauthorized"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, b'{"error":"invalid json"}')
            return
        if isinstance(payload, list):
            replies = [r for r in (handle_rpc(p) for p in payload) if r is not None]
            self._send(200, json.dumps(replies).encode() if replies else b"")
            return
        reply = handle_rpc(payload)
        if reply is None:
            self._send(202)
        else:
            self._send(200, json.dumps(reply, ensure_ascii=False).encode())

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8765"))
    print(f"claude-chatgpt-bridge MCP server on :{port} (auth {'on' if TOKEN else 'off'})")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
