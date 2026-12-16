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
    changed = clamp_to_hard_deadlines(now, proj_state, fm, cfg.schedule_bounds)
    # Also wake on the dates the PM promised to check back (blocker expected date, resume date)
    from engine.playbook import earliest_followup
    from engine.scheduler import parse_deadline

    followup = earliest_followup(fm, now)
    if followup is not None and parse_deadline(proj_state.next_check, now.tzinfo) > followup:
        proj_state.next_check = max(now + timedelta(hours=1), followup).isoformat(timespec="seconds")
        if proj_state.snooze_until and parse_deadline(proj_state.snooze_until, now.tzinfo) > followup:
            proj_state.snooze_until = proj_state.next_check
        changed = True
    if changed and own_state:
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


OWNER_REASONS = {
    "blocked": "blocked",
    "priorities": "priorities",
    "priority": "priorities",
    "no_time": "no_time",
    "notime": "no_time",
    "time": "no_time",
    "putting_off": "putting_off",
    "lazy": "putting_off",
    "unclear": "unclear",
    "not_important": "not_important",
    "drop": "not_important",
}


def _parse_until(raw: Optional[str], now: datetime) -> Optional[str]:
    """'2026-12-20' or '3d' -> ISO date string; None if missing or unreadable."""
    if not raw:
        return None
    raw = raw.strip().lower()
    if raw.endswith("d") and raw[:-1].replace(".", "", 1).isdigit():
        return (now + timedelta(days=float(raw[:-1]))).date().isoformat()
    try:
        return datetime.fromisoformat(raw).date().isoformat()
    except ValueError:
        return None


def set_task_label(
    data_dir: Path,
    task_id: str,
    now: datetime,
    *,
    reason: Optional[str] = None,
    blocker_text: Optional[str] = None,
    until: Optional[str] = None,
    work_type: Optional[str] = None,
    clear_reason: bool = False,
    cfg: Optional[PortfolioConfig] = None,
    state: Optional[PortfolioState] = None,
) -> str:
    """Owner sets a label with one command. Owner labels win over AI labels (decision #15)."""
    from engine.schemas import Blocker

    found = _find_task(data_dir, task_id)
    if not found:
        return f"Task {task_id} not found."
    slug, tasks_path, fm = found
    task = next(t for t in fm.tasks if t.id.lower() == task_id.lower())
    done: list[str] = []
    if clear_reason:
        task.delay_reason = None
        task.blocker = None
        task.reason_source = "owner"
        if task.status == "blocked":
            task.status = "todo"
        done.append("cleared the delay reason")
    if reason:
        key = OWNER_REASONS.get(reason.strip().lower())
        if key is None:
            return f"Unknown reason '{reason}'. Use: blocked, priorities, no_time, putting_off, unclear, not_important."
        task.delay_reason = key  # type: ignore[assignment]
        task.reason_source = "owner"
        done.append(f"reason = {key}")
    if blocker_text is not None:
        expected = _parse_until(until, now)
        task.blocker = Blocker(what=blocker_text.strip() or "unspecified", expected_date=expected)
        task.delay_reason = "blocked"
        task.reason_source = "owner"
        task.status = "blocked"
        done.append(f"blocked: {task.blocker.what}" + (f" (expected {expected})" if expected else ""))
    if work_type:
        task.work_type = work_type  # type: ignore[assignment]
        task.work_type_source = "owner"
        done.append(f"work type = {work_type}")
    atomic_write_text(tasks_path, render_tasks_markdown(fm))
    refresh_deadline_guard(data_dir, slug, now, cfg, state)
    _log(data_dir, slug, now, f"Owner set labels on {task.id}: {', '.join(done)}")
    return f"{task.id}: " + ", ".join(done) + "."


def status_summary(data_dir: Path, cfg: PortfolioConfig, state: PortfolioState) -> str:
    """Short status of all projects for Telegram."""
    from engine.change_control import load_pending

    lines = ["Status:"]
    for proj in list_project_configs(data_dir):
        st = state.projects.get(proj.slug)
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        open_count = 0
        if tasks_path.exists():
            fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
            open_count = sum(1 for t in fm.tasks if t.is_active)
        status_path = data_dir / "projects" / proj.slug / "STATUS.md"
        critical = ""
        if status_path.exists():
            from engine.schemas import StatusFrontmatter

            try:
                sfm, _ = load_validated_frontmatter(status_path, StatusFrontmatter)
                if sfm.critical_task_ids:
                    critical = f", critical: {', '.join(sfm.critical_task_ids[:3])}"
            except Exception:
                pass
        pending = len(load_pending(data_dir, proj.slug).changes)
        tier = st.priority_tier if st else "-"
        nxt = st.next_check[5:16].replace("T", " ") if st and st.next_check else "-"
        lines.append(
            f"• {proj.slug} [{tier}] {open_count} open{critical}; next check {nxt}"
            + (f"; {pending} waiting for approval" if pending else "")
        )
    if len(lines) == 1:
        lines.append("No projects yet. Send 'new project' to start one.")
    return "\n".join(lines)


def add_owner_task(
    data_dir: Path,
    slug: str,
    title: str,
    now: datetime,
    cfg: Optional[PortfolioConfig] = None,
    state: Optional[PortfolioState] = None,
) -> str:
    """Owner adds a task from the phone (the owner's own change, so it's applied directly)."""
    from engine.schemas import TaskItem

    tasks_path = data_dir / "projects" / slug / "TASKS.md"
    if not tasks_path.exists():
        return f"Project '{slug}' not found."
    fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
    prefix = slug[:3].upper()
    existing = {t.id for t in fm.tasks}
    n = len(fm.tasks) + 1
    while f"{prefix}-{n:02d}" in existing:
        n += 1
    task_id = f"{prefix}-{n:02d}"
    fm.tasks.append(TaskItem(id=task_id, title=title.strip()[:200], owner="human"))
    atomic_write_text(tasks_path, render_tasks_markdown(fm))
    _log(data_dir, slug, now, f"Owner added {task_id}: {title.strip()[:200]}")
    return f"Added {task_id} to {slug}: {title.strip()[:200]}"


def add_owner_note(data_dir: Path, slug: str, text: str, now: datetime) -> str:
    """Quick context or evidence from the phone; the PM reads it first at its next check-in."""
    path = data_dir / "projects" / slug / "NOTES_FROM_OWNER.md"
    if not path.parent.exists():
        return f"Project '{slug}' not found."
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Notes from the owner\n"
    atomic_write_text(path, existing.rstrip() + f"\n- {now.isoformat(timespec='minutes')} {text.strip()[:2000]}\n")
    return f"Noted for {slug}."

