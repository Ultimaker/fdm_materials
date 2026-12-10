---
name: non-blocking-shell-commands-and-timeouts
description: Pass non-interactive flags, cap command wait times, and background long-running processes without polling loops.
trigger: always_on
---
# Rule 51: Non-Blocking Shell Commands, Timeouts & Backgrounding

**Applies to**: All main agents and spawned subagents executing `run_command` across `unimotion` and its child repositories (`unimotion#1107`).

> **Telemetry rationale**: Collective retro telemetry recorded **1,751 `user_abort` events on `run_command`** burning **654k tokens** and **70.6 minutes** of blocked wait time across 6 `unimotion` sessions (and thousands more in `CuraEngine-unimotion` and `ultimoco`), overwhelmingly caused by interactive prompts, unpaged output, or blocking build/watch commands.

## 1. Never Run Interactive or Unbounded Blocking Commands
- **Always pass non-interactive flags**: `--no-pager`, `--quiet`, `--yes`, `--batch`, `GIT_PAGER=cat`, `CI=1`, or `</dev/null` so commands never hang waiting for stdin or a pager.
- **Never run `gh run watch`, `tail -f`, or dev servers synchronously**: use `gh run view` / bounded polling, or mark long-running servers with `IsDaemon=true` / `herdr` (`hc`).
- **Bound slow builds, tests, and network calls**: set `NotificationTimeoutSeconds` on backgrounded commands (or wrap uncertain CLI calls in `timeout <seconds> ...`) instead of letting a command hang indefinitely.
- **Never poll background tasks in a tight loop**: let the reactive wakeup system notify you when a background task or subagent finishes.
