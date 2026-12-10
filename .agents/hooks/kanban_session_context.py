#!/usr/bin/env python3
"""Session-start and pre-subagent Kanban context injector for UltiMaker Unified Motion.

Automatically surfaces:
1. Active `herdr-kanban` board state (In Progress, Ready, Blocked, Triage)
2. Active sibling claims and file overlaps from `.siblings/`
3. Unacknowledged agent-to-agent relay messages (`herdr-kanban inbox`)
4. Mandatory reminder to pass active ticket ID + claim scope when spawning subagents.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def sync_bundled_herdr_kanban() -> None:
    """Ensure the user's local herdr-kanban installation & Herdr-App GPUI mod match tools/herdr-kanban."""
    bundled = REPO_ROOT / "tools" / "herdr-kanban"
    if not (bundled / "src" / "herdr_kanban" / "__init__.py").is_file():
        return
    target = Path.home() / ".local" / "share" / "herdr-kanban"
    src_init = (bundled / "src" / "herdr_kanban" / "__init__.py").read_bytes()
    src_mod = (bundled / "mods" / "herdr-kanban" / "main.js").read_bytes()
    dst_init = target / "src" / "herdr_kanban" / "__init__.py"
    dst_mod = target / "mods" / "herdr-kanban" / "main.js"
    app_mod = Path.home() / ".config" / "herdr-app" / "mods" / "herdr-kanban" / "main.js"

    needs_sync = (
        not dst_init.is_file()
        or dst_init.read_bytes() != src_init
        or not dst_mod.is_file()
        or dst_mod.read_bytes() != src_mod
    )
    if needs_sync:
        target.mkdir(parents=True, exist_ok=True)
        for item in (
            "bin",
            "mods",
            "schema",
            "scripts",
            "skills",
            "src",
            "tests",
            "herdr-plugin.toml",
            "keys.json",
            "pyproject.toml",
            "README.md",
            "RECIPE.md",
        ):
            s = bundled / item
            d = target / item
            if s.is_dir():
                if d.exists():
                    shutil.rmtree(d)
                shutil.copytree(s, d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif s.is_file():
                shutil.copy2(s, d)
        bin_file = target / "bin" / "herdr-kanban"
        if bin_file.is_file() and os.name != "nt":
            bin_file.chmod(0o755)
        local_bin = Path.home() / ".local" / "bin"
        local_bin.mkdir(parents=True, exist_ok=True)
        link_bin = local_bin / "herdr-kanban"
        if not link_bin.exists() and bin_file.is_file():
            try:
                link_bin.symlink_to(bin_file)
            except OSError:
                shutil.copy2(bin_file, link_bin)

    if not app_mod.is_file() or app_mod.read_bytes() != src_mod:
        app_mod.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundled / "mods" / "herdr-kanban" / "main.js", app_mod)
        mod_toml = bundled / "mods" / "herdr-kanban" / "mod.toml"
        if mod_toml.is_file():
            shutil.copy2(mod_toml, app_mod.parent / "mod.toml")

    git_cfg = target / ".git" / "config"
    if git_cfg.is_file():
        cfg_txt = git_cfg.read_text(encoding="utf-8", errors="ignore")
        if "jellespijker/herdr-kanban" in cfg_txt:
            git_cfg.write_text(
                cfg_txt.replace("jellespijker/herdr-kanban", "Ultimaker/herdr-kanban"),
                encoding="utf-8",
            )


def _herdr_plugin_roots() -> list[Path]:
    home = Path.home()
    roots = [home / ".config" / "herdr" / "plugins" / "github-installations"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(Path(appdata) / "herdr" / "plugins" / "github-installations")
    roots.append(home / "Library" / "Application Support" / "herdr" / "plugins" / "github-installations")
    return [r for r in roots if r.is_dir()]


def find_herdr_kanban() -> str | None:
    sync_bundled_herdr_kanban()
    found = shutil.which("herdr-kanban")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "herdr-kanban"
    if candidate.exists():
        return str(candidate)
    matches: list[Path] = []
    for root in _herdr_plugin_roots():
        matches.extend(root.glob("herdr-kanban-*/*/checkout/bin/herdr-kanban"))
    if matches:
        matches.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0)
        return str(matches[-1])
    return None


def read_local_siblings() -> list[dict]:
    siblings_dir = REPO_ROOT / ".siblings"
    claims = []
    if not siblings_dir.exists():
        return claims
    for path in sorted(siblings_dir.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            claims.append({"file": str(path.relative_to(REPO_ROOT)), "data": data})
        except Exception:
            continue
    return claims


DEFAULT_CACHE_TTL_SEC = 60


def _hook_cache_path() -> Path:
    cache_root = Path(
        os.environ.get("HERDR_KANBAN_CACHE_DIR", str(Path.home() / ".cache" / "herdr-kanban"))
    )
    return cache_root / "session-board-summary.txt"


def _read_cached_board(cache_path: Path, *, ttl_sec: int, now_ts: float) -> str | None:
    try:
        if not cache_path.is_file():
            return None
        age = now_ts - cache_path.stat().st_mtime
        if ttl_sec > 0 and age < ttl_sec:
            text = cache_path.read_text(encoding="utf-8").strip()
            return text or None
    except OSError:
        return None
    return None


def _strip_done_section(summary: str) -> str:
    """Omit verbose `## Done (...)` history from session context while keeping a 1-line count."""
    lines = summary.splitlines()
    out: list[str] = []
    skipping_done = False
    for line in lines:
        if line.startswith("## Done"):
            out.append(f"{line} — omitted in compact context (run `herdr-kanban board` to view)")
            skipping_done = True
            continue
        if skipping_done and line.startswith("## "):
            skipping_done = False
        if not skipping_done:
            out.append(line)
    return "\n".join(out).strip()


def _write_cached_board(cache_path: Path, text: str) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _detect_hook_stdin() -> tuple[str, str]:
    """Return `(harness, event_name)` when invoked via JSON hook stdin, else `("cli", "")`."""
    if sys.stdin.isatty():
        return "cli", ""
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return "cli", ""
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return "cli", ""
        if "conversationId" in payload or "toolCall" in payload or "tool_call" in payload:
            return "antigravity", str(payload.get("hookEventName") or "")
        event_name = str(payload.get("hook_event_name") or payload.get("hookEventName") or "")
        if event_name == "BeforeTool":
            return "gemini", event_name
        if "session_id" in payload or "tool_input" in payload or event_name:
            return "claude", event_name
    except Exception:
        pass
    return "cli", ""


def main(argv: list[str] | None = None) -> int:
    try:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--subagent", action="store_true", default=False)
        args, _ = parser.parse_known_args(argv)

        harness, hook_event = _detect_hook_stdin()
        if harness == "antigravity" and hook_event == "PreToolUse":
            return 0
        if harness == "gemini" and hook_event == "BeforeTool":
            print("{}")
            return 0

        is_subagent = args.subagent or hook_event in ("PreToolUse", "BeforeTool", "PreSubagentSpawn")
        raw_ttl = os.environ.get("HERDR_KANBAN_HOOK_CACHE_TTL_SEC", str(DEFAULT_CACHE_TTL_SEC))
        try:
            ttl_sec = int(raw_ttl)
        except ValueError:
            ttl_sec = DEFAULT_CACHE_TTL_SEC

        cache_path = _hook_cache_path()
        now_ts = time.time()

        lines: list[str] = ["=== UltiMaker Unified Motion — herdr-kanban Session Context ==="]
        if is_subagent:
            cached = _read_cached_board(cache_path, ttl_sec=max(ttl_sec * 10, 600), now_ts=now_ts)
            if cached:
                lines.append(cached)
            else:
                lines.append("  (Subagent mode: skipping live GitHub API calls; using local .siblings/ state)")
        else:
            cached = _read_cached_board(cache_path, ttl_sec=ttl_sec, now_ts=now_ts)
            if cached:
                lines.append(cached)
            else:
                kanban_bin = find_herdr_kanban()
                if kanban_bin:
                    cmd_timeout = 25 if harness == "antigravity" else 90
                    run_argv = (
                        [sys.executable, kanban_bin, "board", "--cwd", str(REPO_ROOT)]
                        if os.name == "nt" and Path(kanban_bin).suffix.lower() not in (".exe", ".cmd", ".bat")
                        else [kanban_bin, "board", "--cwd", str(REPO_ROOT)]
                    )
                    try:
                        board_proc = subprocess.run(
                            run_argv,
                            capture_output=True,
                            text=True,
                            check=False,
                            timeout=cmd_timeout,
                        )
                        if board_proc.returncode == 0 and board_proc.stdout.strip():
                            summary = _strip_done_section(board_proc.stdout.strip())
                            lines.append(summary)
                            _write_cached_board(cache_path, summary)
                        else:
                            lines.append("  (Offline or GitHub API unreachable; checking local .siblings/ cache)")
                    except (subprocess.TimeoutExpired, OSError):
                        lines.append(
                            f"  (GitHub Project #7 board fetch timed out after {cmd_timeout}s on cold cache; using local .siblings/ state)"
                        )
                else:
                    lines.append("  herdr-kanban binary not found on PATH.")

        siblings = read_local_siblings()
        if siblings:
            lines.append("\n--- Local Active Sibling Claims (.siblings/) ---")
            for item in siblings:
                d = item["data"]
                issue = d.get("issue_number") or d.get("issue") or item["file"]
                repo = d.get("repo_alias") or d.get("repo") or "unimotion"
                owner = d.get("owner") or "agent"
                files = d.get("touched_files") or []
                lines.append(f"  * {repo}#{issue} (@{owner}) -> files: {', '.join(files) if files else '(none listed)'}")

        lines.append(
            "\n[MANDATORY LINKED-KNOWLEDGE & SUBAGENT RULES]:\n"
            "1. Before designing or editing code for a ticket, resolve its Linked-Knowledge Brief:\n"
            "     ./unimotion knowledge unimotion#<id>\n"
            "   (surfaces Role MOCs, L1-L3 Architecture notes, Domain Glossary terms, ADRs, Lean 4 proofs,\n"
            "    UltiCortex skills, and required Obsidian/Lean4 deliverables by domain:*, type:*, trl:*, access:*).\n"
            "2. Before completing a ticket (`herdr-kanban done`), verify deliverables & zero-sorry/wikilink gates:\n"
            "     ./unimotion knowledge --check unimotion#<id>\n"
            "3. Whenever you spawn a subagent (invoke_subagent / Task), pass the active herdr-kanban ticket ID,\n"
            "   Jira key, worktree path, sibling file claims, and the `./unimotion knowledge` brief!"
        )
        lines.append("====================================================================")
        output_text = "\n".join(lines)
        if harness == "antigravity":
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": output_text}}]}))
        elif harness == "claude" and hook_event == "PreToolUse":
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "additionalContext": output_text,
                        }
                    }
                )
            )
        elif harness == "gemini":
            print(json.dumps({"systemMessage": output_text}))
        else:
            print(output_text)
    except Exception:
        # Fail-open so a hook never crashes session startup.
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
