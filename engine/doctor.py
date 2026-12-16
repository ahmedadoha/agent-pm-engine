"""System health check (`pm.py doctor`)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from engine.llm_router import locate_claude_binary
from engine.sandbox import check_target_exists
from engine.state_store import git_has_remote, list_project_configs, load_config
from engine.telegram_bot import TelegramClient


def run_doctor(data_dir: Path) -> tuple[bool, list[str]]:
    lines: list[str] = []
    all_ok = True

    # 1. Python dependencies
    for mod in ("pydantic", "yaml", "zoneinfo"):
        ok = importlib.util.find_spec(mod) is not None
        lines.append(f"[{'OK' if ok else 'FAIL'}] Python module: {mod}")
        if not ok:
            all_ok = False

    # 2. PM_Data Control Room & local-only Git
    if data_dir.exists() and (data_dir / ".git").exists():
        has_remote = git_has_remote(data_dir)
        if has_remote:
            lines.append(f"[WARN] {data_dir} has a Git remote configured (should be local-only).")
        else:
            lines.append(f"[OK] Control Room local Git repo: {data_dir}")
    else:
        lines.append(f"[FAIL] Control Room missing or not initialized: {data_dir}")
        all_ok = False
        return all_ok, lines

    cfg = load_config(data_dir)

    # 3. Configured LLM providers
    roles = [("routine_partner", cfg.models.routine_partner), ("weekly_strategic", cfg.models.weekly_strategic)]
    roles += [(f"quick_chain[{i}]", r) for i, r in enumerate(cfg.models.quick_chain)]
    roles += [(f"jobs.{name}", r) for name, r in cfg.models.jobs.items()]
    for role_name, role_cfg in roles:
        prov = role_cfg.provider
        if prov == "codex_cli":
            from engine.llm_router import locate_codex_binary

            cli = locate_codex_binary()
            lines.append(f"[{'OK' if cli else 'WARN'}] {role_name} (codex_cli): {cli or 'not found (optional fallback)'}")
        elif prov == "claude_cli":
            cli = locate_claude_binary()
            ok = cli is not None
            lines.append(f"[{'OK' if ok else 'FAIL'}] {role_name} (claude_cli): {cli or 'not found'}")
            if not ok:
                all_ok = False
        elif prov == "gemini":
            env_k = role_cfg.api_key_env or "GEMINI_API_KEY"
            ok = bool(os.environ.get(env_k, "").strip())
            lines.append(f"[{'OK' if ok else 'WARN'}] {role_name} (gemini): {env_k} {'set' if ok else 'missing'}")
        elif prov == "openai_compat":
            env_k = role_cfg.api_key_env or "OPENAI_API_KEY"
            ok = bool(os.environ.get(env_k, "").strip())
            lines.append(f"[{'OK' if ok else 'WARN'}] {role_name} (openai_compat): {env_k} {'set' if ok else 'missing'}")
        elif prov == "anthropic":
            env_k = role_cfg.api_key_env or "ANTHROPIC_API_KEY"
            ok = bool(os.environ.get(env_k, "").strip())
            lines.append(f"[{'OK' if ok else 'WARN'}] {role_name} (anthropic): {env_k} {'set' if ok else 'missing'}")

    # 4. External Zone 3 paths
    projects = list_project_configs(data_dir)
    if not projects:
        lines.append("[INFO] No projects registered yet.")
    for proj in projects:
        ok, msg = check_target_exists(proj.target_dir)
        lines.append(f"[{'OK' if ok else 'FAIL'}] Project '{proj.slug}': {proj.target_dir if ok else msg}")
        if not ok:
            all_ok = False

    # 5. Telegram
    tg = TelegramClient()
    if tg.configured:
        try:
            me = tg.get_me()
            bot_user = ((me.get("result") or {}).get("username")) or "unknown"
            lines.append(f"[OK] Telegram bot connected: @{bot_user}")
        except Exception as exc:
            lines.append(f"[FAIL] Telegram getMe failed: {exc}")
            all_ok = False
    else:
        lines.append("[INFO] Telegram not configured yet (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env).")

    return all_ok, lines
