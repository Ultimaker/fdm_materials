---
name: targeted-file-navigation-and-umbrella-harness
description: Consult REPO-MAP.md, run from the unimotion umbrella root, and use targeted line-bounded reads to prevent context churn.
trigger: always_on
---
# Rule 50: Targeted File Navigation & Umbrella Harness Discipline

**Applies to**: All main agents and spawned subagents operating across `unimotion` and its child repositories (`unimotion#1106`).

> **Telemetry rationale**: Collective retro telemetry (`2026-11-12`–`2026-11-28`) recorded **1.45M tokens burned** in `read_file` retry loops, **5,569 `search` `context_churn` events** across 126 sessions, and **864k tokens** in `edit_file` retry loops. Standalone child-repo sessions (`CuraEngine-unimotion`: 49.8% first-pass tool success; `ultimoco`: 35.9%) performed far worse than umbrella sessions (`unimotion`: 86.2%–98.3%).

## 1. Locate First, Then Read Narrow Ranges
- **Never guess file paths in a `read_file` loop**: verify existence with a single `rg --files` / `find` / `ls` call before reading.
- **Never re-read full large files across turns**: locate target symbols with `rg -n` first, then read only the relevant `StartLine`..`EndLine` window (`<= 250` lines).
- **Avoid `edit_file` target-mismatch retries**: read the exact surrounding lines immediately before editing if the file may have changed, and batch multiple non-overlapping edits in one `Edits` call.

## 2. Prefer the `unimotion` Umbrella Harness
- Launch agents from the `unimotion` umbrella root (so `AGENTS.md`, `.agents/rules/`, and UltiCortex skills are loaded) rather than standalone inside child repositories whenever cross-repo context or build scripts are involved.
- Keep child-repo `AGENTS.md` pointers synchronized via `./unimotion release graph --sync-agents`.
