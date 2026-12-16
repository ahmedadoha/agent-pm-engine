"""Owner actions shared by Telegram and the CLI: done, later, approve/reject pending changes."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from engine.change_control import (
    apply_pending_change,
    describe_change,
    load_pending,
    record_deferral,
    save_pending,
)
from engine.critical_path import analyze_schedule, describe_delay_impact
from engine.scheduler import clamp_to_hard_deadlines
from engine.schemas import (
    PortfolioConfig,
    PortfolioState,
    TasksFrontmatter,
    atomic_write_text,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import list_project_configs, load_config, load_state, save_state


def refresh_deadline_guard(
    data_dir: Path,
    slug: str,
    now: datetime,
    cfg: Optional[PortfolioConfig] = None,
    state: Optional[PortfolioState] = None,
) -> None:
    """After TASKS.md changed outside an agent run, make sure the project wakes before hard deadlines.

    Pass the caller's in-memory state when it will be saved later (Telegram polling); otherwise the
    state is loaded and saved here.
    """
    own_state = state is None
    cfg = cfg or load_config(data_dir)
    state = state or load_state(data_dir, cfg.quiet_hours.timezone)
    proj_state = state.projects.get(slug)
    if proj_state is None:
        return
    tasks_path = data_dir / "projects" / slug / "TASKS.md"
    fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
    if clamp_to_hard_deadlines(now, proj_state, fm, cfg.schedule_bounds) and own_state:
        save_state(data_dir, state)


def _find_task(data_dir: Path, task_id: str) -> Optional[tuple[str, Path, TasksFrontmatter]]:
    for proj in list_project_configs(data_dir):
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        if not tasks_path.exists():
            continue
        fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        if any(t.id.lower() == task_id.lower() for t in fm.tasks):
            return proj.slug, tasks_path, fm
    return None


def _log(data_dir: Path, slug: str, now: datetime, line: str) -> None:
    path = data_dir / "projects" / slug / "CHANGE_LOG.md"
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Change Log\n\n"
    atomic_write_text(path, existing.rstrip("\n") + f"\n- {now.isoformat(timespec='minutes')} {line}\n")


def mark_task_done(
    data_dir: Path,
    task_id: str,
    now: datetime,
    actual_hours: Optional[float] = None,
    cfg: Optional[PortfolioConfig] = None,
    state: Optional[PortfolioState] = None,
) -> tuple[Optional[str], str]:
    found = _find_task(data_dir, task_id)
    if not found:
        return None, f"Task {task_id} not found."
    slug, tasks_path, fm = found
    for task in fm.tasks:
        if task.id.lower() == task_id.lower():
            task.status = "done"
            task.completed_at = now.isoformat(timespec="seconds")
            if actual_hours is not None:
                task.actual_hours = actual_hours
            atomic_write_text(tasks_path, render_tasks_markdown(fm))
            refresh_deadline_guard(data_dir, slug, now, cfg, state)
            hours = f" ({actual_hours:g}h actual)" if actual_hours is not None else ""
            _log(data_dir, slug, now, f"Owner marked {task.id} done{hours}")
            return slug, f"Marked {task.id} done in {slug}{hours}."
    return None, f"Task {task_id} not found."


def defer_task(
    data_dir: Path,
    cfg: PortfolioConfig,
    state: PortfolioState,
    task_id: str,
    now: datetime,
    days: float = 1.0,
    reason: Optional[str] = None,
) -> str:
    """Record a deferral and tell the owner what the delay affects."""
    from engine.runner import project_daily_capacity_hours

    found = _find_task(data_dir, task_id)
    if not found:
        return f"Task {task_id} not found."
    slug, tasks_path, fm = found
    task = next(t for t in fm.tasks if t.id.lower() == task_id.lower())
    analysis = analyze_schedule(
        fm,
        now,
        project_daily_capacity_hours(cfg, state),
        milestone_warning_buffer_days=cfg.schedule_bounds.milestone_warning_buffer_days,
    )
    impact = describe_delay_impact(fm, analysis, task.id, days)
    record_deferral(task, reason, until=now + timedelta(days=days))
    atomic_write_text(tasks_path, render_tasks_markdown(fm))
    why = f" Reason: {reason}." if reason else ""
    _log(data_dir, slug, now, f"Owner deferred {task.id} by {days:g}d (defer #{task.defer_count}).{why}")
    hard = ""
    timing = analysis.timings.get(task.id)
    if timing and timing.slack_days is not None and days > timing.slack_days and task.hard_deadline:
        hard = " ⚠ This is a hard deadline."
    until = (now + timedelta(days=days)).strftime("%a %d %b %H:%M")
    return (
        f"Noted: {task.id} later by {days:g}d (deferral #{task.defer_count}); "
        f"no reminders for it before {until}. {impact}{hard}"
    )


def list_pending_changes(data_dir: Path) -> list[str]:
    lines: list[str] = []
    for proj in list_project_configs(data_dir):
        for change in load_pending(data_dir, proj.slug).changes:
            lines.append(describe_change(change))
    return lines


def decide_change(
    data_dir: Path,
    change_id: str,
    approve: bool,
    now: datetime,
    cfg: Optional[PortfolioConfig] = None,
    state: Optional[PortfolioState] = None,
) -> str:
    cid = change_id.strip().upper()
    for proj in list_project_configs(data_dir):
        pending = load_pending(data_dir, proj.slug)
        change = next((c for c in pending.changes if c.id.upper() == cid), None)
        if change is None:
            continue
        pending.changes.remove(change)
        if not approve:
            save_pending(data_dir, pending)
            _log(data_dir, proj.slug, now, f"Owner rejected {describe_change(change)}")
            return f"Rejected {change.id}."
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        ok, msg = apply_pending_change(fm, change)
        if ok:
            atomic_write_text(tasks_path, render_tasks_markdown(fm))
            save_pending(data_dir, pending)
            refresh_deadline_guard(data_dir, proj.slug, now, cfg, state)
            _log(data_dir, proj.slug, now, f"Owner approved {describe_change(change)}")
            return f"Approved. {msg}"
        # Stale or impossible: drop it so it doesn't linger, and say why.
        save_pending(data_dir, pending)
        _log(data_dir, proj.slug, now, f"Could not apply {change.id}: {msg}")
        return f"Could not apply {change.id}: {msg}"
    return f"Change {change_id} not found."
