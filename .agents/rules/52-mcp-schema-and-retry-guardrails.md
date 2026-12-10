---
name: mcp-schema-and-retry-guardrails
description: Read lazy MCP tool schemas before invoking call_mcp_tool and cap retries on unavailable MCP servers.
trigger: always_on
---
# Rule 52: MCP Tool Schema Inspection & Retry Cap

**Applies to**: All main agents and spawned subagents calling lazy-loaded MCP tools (`call_mcp_tool`) across `unimotion` and its child repositories (`unimotion#1129`).

> **Telemetry rationale**: Collective retro telemetry recorded **1.17M tokens burned** in `call_mcp_tool` retry loops (~146k tokens per retry), driven by guessing argument shapes on lazy MCP tools or retrying unavailable MCP servers in a tight loop.

## 1. Read the Schema Once Before Calling an Unfamiliar Lazy MCP Tool
- Before invoking a lazy MCP tool whose exact argument names/types you have not yet seen in this session, read its schema file at `<appDataDir>/mcp/<serverName>/<toolName>.json` (and `<appDataDir>/mcp/<serverName>/instructions.md` if present).
- Never guess parameter names (`camelCase` vs `snake_case`, required vs optional) by trial-and-error calls.

## 2. Cap Retries at 2 Identical Failures
- If an MCP tool fails twice with the same connection, auth, or validation error, **stop retrying** immediately: fall back to a local CLI/file path if available, or report the exact error to the user.
