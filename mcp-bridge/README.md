# Muse <-> ChatGPT MCP Bridge

A shared mailbox MCP server so Muse and ChatGPT can exchange messages.

Tools: `send_message`, `read_messages`, `search`, `fetch`.

Run locally: `python3 server.py 8765`
Optional auth: set `MCP_BRIDGE_TOKEN` and send `Authorization: Bearer <token>`.
