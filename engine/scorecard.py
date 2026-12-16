"""Weekly scorecard (decision #12) — display only, never takes action on its own."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from engine.schemas import PortfolioConfig, StatusFrontmatter, TasksFrontmatter, load_validated_frontmatter
from engine.state_store import list_project_configs


def _parse(raw: Any, now: datetime) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=now.tzinfo)


def compute_scorecard(data_dir: Path, cfg: PortfolioConfig, now: datetime, days: int = 7) -> dict[str, Any]:
    since = now - timedelta(days=days)
    done = due = 0
    hours_needed = 0.0
    for proj in list_project_configs(data_dir):
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        if tasks_path.exists():
            fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
            for t in fm.tasks:
                completed = _parse(t.completed_at, now)
                if completed is not None and completed >= since:
                    done += 1
                due_dt = _parse(f"{t.due_date}T18:00:00" if t.due_date and len(t.due_date) == 10 else t.due_date, now)
                if due_dt is not None and since <= due_dt <= now:
                    due += 1
        status_path = data_dir / "projects" / proj.slug / "STATUS.md"
        if status_path.exists():
            try:
                hours_needed += load_validated_frontmatter(status_path, StatusFrontmatter)[0].hours_from_tasks_this_week
            except Exception:
                pass

    useful = redo = 0
    for proj in list_project_configs(data_dir):
        log = data_dir / "projects" / proj.slug / "FEEDBACK_LOG.jsonl"
        if not log.exists():
            continue
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            at = _parse(entry.get("at"), now)
            if at is None or at < since:
                continue
            useful += entry.get("verdict") == "useful"
            redo += entry.get("verdict") == "redo"

    month = now.strftime("%Y-%m")
    month_cost = 0.0
    week_free: dict[str, int] = {}
    week_subscription: dict[str, int] = {}
    today_free: dict[str, int] = {}
    usage = data_dir / "USAGE_LOG.jsonl"
    if usage.exists():
        for line in usage.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            at = _parse(entry.get("at"), now)
            if at is None:
                continue
            at_local = at.astimezone(now.tzinfo)
            if at_local.strftime("%Y-%m") == month:
                month_cost += float(entry.get("cost") or 0.0)
            provider = str(entry.get("provider"))
            if at_local >= since:
                if entry.get("subscription"):
                    week_subscription[provider] = week_subscription.get(provider, 0) + 1
                elif entry.get("free"):
                    week_free[provider] = week_free.get(provider, 0) + 1
            if entry.get("free") and at_local.date() == now.date():
                today_free[provider] = today_free.get(provider, 0) + 1

    return {
        "tasks_done": done,
        "tasks_due": due,
        "drafts_useful": useful,
        "drafts_redo": redo,
        "hours_available": cfg.weekly_available_hours,
        "hours_needed": round(hours_needed, 1),
        "ai_cost_month_usd": round(month_cost, 2),
        "budget_cap_usd": cfg.models.monthly_budget_usd_cap,
        "free_tier_calls_week": week_free,
        "free_tier_calls_today": today_free,
        "subscription_runs_week": week_subscription,
    }


def scorecard_lines(card: dict[str, Any]) -> list[str]:
    def fmt(counts: dict[str, int]) -> str:
        return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"

    over = " (more than you have)" if card["hours_needed"] > card["hours_available"] else ""
    return [
        f"Tasks done: {card['tasks_done']} (due this week: {card['tasks_due']})",
        f"Drafts: {card['drafts_useful']} useful, {card['drafts_redo']} redo",
        f"Hours: {card['hours_available']}h available, projects need {card['hours_needed']}h{over}",
        f"AI cost this month: ${card['ai_cost_month_usd']:.2f} of ${card['budget_cap_usd']:.0f} cap; "
        f"free-tier calls this week: {fmt(card['free_tier_calls_week'])}; "
        f"subscription runs: {fmt(card['subscription_runs_week'])}",
    ]
