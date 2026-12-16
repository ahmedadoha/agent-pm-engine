"""Adaptive wake-up scheduler with deterministic deadline and snooze guards."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from engine.schemas import (
    ProjectScheduleState,
    ScheduleBoundsConfig,
    TasksFrontmatter,
    parse_iso_datetime,
)


@dataclass
class ScheduleDecision:
    next_check: datetime
    snooze_until: Optional[datetime]
    earliest_hard_deadline: Optional[datetime]
    pending_pm_review: bool
    escalation_note: Optional[str]
    applied_guards: list[str]


def parse_pace_days(pace: str) -> int:
    cleaned = pace.strip().lower()
    if cleaned.endswith("d"):
        cleaned = cleaned[:-1]
    days = int(cleaned)
    if days < 1:
        raise ValueError("Pace must be at least 1 day (e.g., 1d, 3d, 7d).")
    return days


def parse_deadline(raw: str, tzinfo) -> datetime:
    """Parse a due date; date-only values default to 18:00 local time."""
    raw = raw.strip()
    if len(raw) == 10:
        return datetime.fromisoformat(f"{raw}T18:00:00").replace(tzinfo=tzinfo)
    dt = parse_iso_datetime(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tzinfo)
    return dt


def compute_earliest_hard_deadline(tasks_fm: TasksFrontmatter, tzinfo) -> Optional[datetime]:
    """Earliest hard deadline among open tasks, including hard milestones that still have open tasks."""
    deadlines: list[datetime] = []
    open_milestones: set[str] = set()
    for task in tasks_fm.tasks:
        if task.status in ("done", "kill_requested"):
            continue
        if task.milestone:
            open_milestones.add(task.milestone)
        if not task.hard_deadline or not task.due_date:
            continue
        try:
            deadlines.append(parse_deadline(task.due_date, tzinfo))
        except ValueError:
            continue  # malformed date: reported by the schedule analysis, never crash here
    for ms in tasks_fm.milestones:
        if ms.hard_deadline and ms.due_date and ms.id in open_milestones:
            try:
                deadlines.append(parse_deadline(ms.due_date, tzinfo))
            except ValueError:
                continue
    return min(deadlines) if deadlines else None


def clamp_to_hard_deadlines(
    now: datetime,
    project_state: ProjectScheduleState,
    tasks_fm: TasksFrontmatter,
    bounds: ScheduleBoundsConfig,
) -> bool:
    """Pull next_check / snooze_until forward if a hard deadline now needs an earlier wake-up.

    Used after owner actions (approve, done) that change TASKS.md outside an agent run, so the
    zero-token hourly tick never sleeps past a newly added hard deadline. Returns True if changed.
    """
    earliest = compute_earliest_hard_deadline(tasks_fm, now.tzinfo)
    new_iso = earliest.isoformat(timespec="seconds") if earliest else None
    changed = project_state.earliest_hard_deadline != new_iso
    project_state.earliest_hard_deadline = new_iso
    if earliest is None:
        return changed
    cap = max(now + timedelta(hours=1), earliest - timedelta(hours=bounds.deadline_buffer_hours))
    cap_iso = cap.isoformat(timespec="seconds")
    for attr in ("next_check", "snooze_until"):
        raw = getattr(project_state, attr)
        if not raw:
            continue
        current = parse_iso_datetime(raw)
        if current.tzinfo is None:
            current = current.replace(tzinfo=now.tzinfo)
        if current > cap:
            setattr(project_state, attr, cap_iso)
            changed = True
    return changed


def apply_schedule_guards(
    now: datetime,
    project_state: ProjectScheduleState,
    tasks_fm: TasksFrontmatter,
    bounds: ScheduleBoundsConfig,
    proposed_days: Optional[int] = None,
    proposed_snooze_until: Optional[datetime] = None,
) -> ScheduleDecision:
    """Compute next_check / snooze_until while enforcing all deterministic safety caps."""
    guards: list[str] = []
    tzinfo = now.tzinfo

    min_allowed = now + timedelta(hours=bounds.min_interval_hours)
    max_ceiling = now + timedelta(days=bounds.max_snooze_ceiling_days)
    earliest_deadline = compute_earliest_hard_deadline(tasks_fm, tzinfo)

    snooze_dt: Optional[datetime] = None
    if proposed_snooze_until is not None:
        snooze_dt = proposed_snooze_until
        if snooze_dt.tzinfo is None:
            snooze_dt = snooze_dt.replace(tzinfo=tzinfo)
        target_dt = snooze_dt
    elif proposed_days is not None:
        target_dt = now + timedelta(days=max(1, proposed_days))
    else:
        default_days = project_state.allowed_interval_days[0]
        target_dt = now + timedelta(days=max(1, default_days))

    if target_dt < min_allowed:
        target_dt = min_allowed
        guards.append(f"min_interval_{bounds.min_interval_hours}h")

    if target_dt > max_ceiling:
        target_dt = max_ceiling
        if snooze_dt is not None:
            snooze_dt = max_ceiling
        guards.append(f"max_snooze_ceiling_{bounds.max_snooze_ceiling_days}d")

    if earliest_deadline is not None:
        deadline_cap = earliest_deadline - timedelta(hours=bounds.deadline_buffer_hours)
        if deadline_cap < min_allowed:
            # Hard deadline is already within 48h: wake at min_interval (or deadline if sooner)
            safe_cap = max(now + timedelta(hours=1), min(min_allowed, earliest_deadline))
            if target_dt > safe_cap:
                target_dt = safe_cap
                if snooze_dt is not None and snooze_dt > safe_cap:
                    snooze_dt = safe_cap
                guards.append("hard_deadline_imminent_cap")
        elif target_dt > deadline_cap:
            target_dt = deadline_cap
            if snooze_dt is not None and snooze_dt > deadline_cap:
                snooze_dt = deadline_cap
            guards.append(f"hard_deadline_minus_{bounds.deadline_buffer_hours}h")

    requested_days = max(0.0, (target_dt - now).total_seconds() / 86400.0)
    min_tier, max_tier = project_state.allowed_interval_days
    pending_pm_review = False
    escalation_note: Optional[str] = None

    if requested_days > bounds.auto_approve_max_days:
        pending_pm_review = True
        escalation_note = (
            f"Requested {requested_days:.1f}d exceeds auto_approve_max_days ({bounds.auto_approve_max_days}d)."
        )
        guards.append("pm_escalation_long_snooze")
    elif proposed_days is not None and (proposed_days < min_tier or proposed_days > max_tier):
        pending_pm_review = True
        escalation_note = (
            f"Proposed {proposed_days}d is outside allowed tier [{min_tier}d, {max_tier}d]."
        )
        guards.append("pm_escalation_out_of_tier")

    return ScheduleDecision(
        next_check=target_dt,
        snooze_until=snooze_dt,
        earliest_hard_deadline=earliest_deadline,
        pending_pm_review=pending_pm_review,
        escalation_note=escalation_note,
        applied_guards=guards,
    )


def is_project_due(project_state: ProjectScheduleState, now: datetime) -> bool:
    if project_state.priority_tier == "paused" and project_state.wake_reason != "user_message":
        return False
    next_check = parse_iso_datetime(project_state.next_check)
    if next_check.tzinfo is None:
        next_check = next_check.replace(tzinfo=now.tzinfo)
    if now < next_check:
        return False
    if project_state.snooze_until:
        snooze_dt = parse_iso_datetime(project_state.snooze_until)
        if snooze_dt.tzinfo is None:
            snooze_dt = snooze_dt.replace(tzinfo=now.tzinfo)
        if now < snooze_dt:
            return False
    return True
