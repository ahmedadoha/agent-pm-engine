"""Project Partner and Portfolio Manager execution runner with hard accountability gates."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from engine.change_control import (
    add_pending,
    all_pending_ids,
    apply_operations,
    count_unanswered_reminders,
    describe_change,
    load_pending,
    operations_from_payload,
    pending_path,
)
from engine.critical_path import ScheduleAnalysis, analyze_schedule
from engine.llm_router import LLMRouter
from engine.sandbox import (
    check_target_exists,
    scan_project_readonly,
    verify_prepared_artifact,
    write_prepared_draft,
)
from engine.scheduler import apply_schedule_guards, parse_deadline
from engine.schemas import (
    PlanFrontmatter,
    ProjectScheduleState,
    StatusFrontmatter,
    TaskItem,
    TasksFrontmatter,
    atomic_write_text,
    dump_frontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import (
    ValidationRollbackError,
    git_commit_all,
    git_revert_paths,
    list_project_configs,
    load_config,
    load_project_config,
    load_state,
    save_state,
)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@dataclass
class PartnerRunResult:
    slug: str
    status: str  # "ok" | "missing_path" | "rolled_back"
    next_check: Optional[str] = None
    nudge_text: Optional[str] = None
    nudge_blocked_reason: Optional[str] = None
    artifact_path: Optional[str] = None
    escalated_tasks: list[str] = field(default_factory=list)
    applied_changes: list[str] = field(default_factory=list)
    queued_changes: list[str] = field(default_factory=list)
    schedule_warnings: list[str] = field(default_factory=list)


def project_daily_capacity_hours(cfg, state) -> float:
    """Owner hours per calendar day for one project: weekly hours split across active projects."""
    active = [st for st in state.projects.values() if st.priority_tier != "paused"]
    share = cfg.weekly_available_hours / max(1, len(active))
    return max(0.1, share / 7.0)


def hours_needed_this_week(tasks_fm: TasksFrontmatter, analysis: ScheduleAnalysis) -> float:
    """Owner hours for open human tasks that are critical or must finish within 7 days."""
    total = 0.0
    for task in tasks_fm.tasks:
        timing = analysis.timings.get(task.id)
        if timing is None or task.owner != "human":
            continue
        due_soon = timing.latest_finish_days is not None and timing.latest_finish_days <= 7
        if timing.critical or due_soon:
            total += task.effective_hours
    return round(total, 2)


def render_schedule_section(
    analysis: ScheduleAnalysis, pending_lines: list[str], applied: list[str], notes: list[str]
) -> str:
    lines = ["", "## Schedule (calculated by code)"]
    crit = analysis.critical_task_ids
    lines.append(f"- Critical tasks: {', '.join(crit) if crit else 'none'}")
    for mid, ms in analysis.milestones.items():
        buf = "no due date" if ms.buffer_days is None else f"{ms.buffer_days:.1f} days buffer"
        chain = " → ".join(ms.chain) if ms.chain else "no open tasks"
        lines.append(f"- Milestone {mid}: {buf} (chain: {chain})")
    for w in analysis.warnings:
        lines.append(f"- ⚠ {w}")
    if applied or notes:
        lines.extend(["", "## Changes applied automatically this run"])
        lines.extend(f"- {a}" for a in applied)
        lines.extend(f"- {n}" for n in notes)
    if pending_lines:
        lines.extend(["", "## Waiting for approval"])
        lines.extend(f"- {p}" for p in pending_lines)
    return "\n".join(lines) + "\n"


def _deferred_block_reason(
    tasks_fm: TasksFrontmatter, task_id: Optional[str], now: datetime, deadline_buffer_hours: int
) -> Optional[str]:
    """Block a reminder for a task the owner deferred, unless its hard deadline is close."""
    if not task_id:
        return None
    task = next((t for t in tasks_fm.tasks if t.id == task_id), None)
    if task is None or not task.deferred_until:
        return None
    try:
        until = parse_deadline(task.deferred_until, now.tzinfo)
    except ValueError:
        return None
    if until <= now:
        return None
    if task.hard_deadline and task.due_date:
        try:
            due = parse_deadline(task.due_date, now.tzinfo)
        except ValueError:
            due = None
        if due is not None and due - now <= timedelta(hours=deadline_buffer_hours):
            return None  # hard deadline is close: remind anyway
    return f"Owner deferred {task_id} until {task.deferred_until[:16]}; reminder held back."


def append_change_log(path: Path, now: datetime, lines: list[str]) -> None:
    if not lines:
        return
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Change Log\n\n"
    stamp = now.isoformat(timespec="minutes")
    entry = "".join(f"- {stamp} {line}\n" for line in lines)
    atomic_write_text(path, existing.rstrip("\n") + "\n" + entry)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output (with or without ```json fences)."""
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Model output JSON must be an object.")
    return parsed


def _find_stuck_tasks(tasks_fm: TasksFrontmatter, now: datetime) -> tuple[list[TaskItem], list[TaskItem]]:
    """Return (unstick_candidates, escalate_to_weekly_candidates)."""
    unstick: list[TaskItem] = []
    escalate: list[TaskItem] = []
    for task in tasks_fm.tasks:
        if task.status not in ("todo", "in_progress", "blocked"):
            continue
        if task.defer_count >= 3:
            escalate.append(task)
            continue
        overdue_48h = False
        if task.due_date:
            try:
                due_dt = (
                    datetime.fromisoformat(f"{task.due_date}T18:00:00").replace(tzinfo=now.tzinfo)
                    if len(task.due_date.strip()) == 10
                    else datetime.fromisoformat(task.due_date)
                )
                if due_dt.tzinfo is None:
                    due_dt = due_dt.replace(tzinfo=now.tzinfo)
                overdue_48h = (now - due_dt) > timedelta(hours=48)
            except ValueError:
                overdue_48h = False
        if task.defer_count >= 2 or overdue_48h:
            unstick.append(task)
    return unstick, escalate


def run_project_partner(
    data_dir: Path,
    slug: str,
    strategic: bool = False,
    router: Optional[LLMRouter] = None,
    now: Optional[datetime] = None,
    user_message: Optional[str] = None,
) -> PartnerRunResult:
    """Run one Project Partner check-in with read-only scan, prepared-work gate, and Git Undo."""
    cfg = load_config(data_dir)
    tz = ZoneInfo(cfg.quiet_hours.timezone)
    current_now = now or datetime.now(tz)
    state = load_state(data_dir, cfg.quiet_hours.timezone)
    proj_cfg = load_project_config(data_dir, slug)
    proj_dir = data_dir / "projects" / slug

    # Stale path guard: never call LLM if external project folder is missing
    ok_path, path_msg = check_target_exists(proj_cfg.target_dir)
    if not ok_path:
        return PartnerRunResult(
            slug=slug,
            status="missing_path",
            nudge_text=f"[{slug}] External folder missing: {path_msg}",
        )

    scan = scan_project_readonly(proj_cfg.target_dir)
    plan_path = proj_dir / "PLAN.md"
    tasks_path = proj_dir / "TASKS.md"
    status_path = proj_dir / "STATUS.md"
    decisions_path = proj_dir / "DECISIONS_RISKS.md"

    plan_fm, plan_body = load_validated_frontmatter(plan_path, PlanFrontmatter)
    tasks_fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
    change_log_path = proj_dir / "CHANGE_LOG.md"

    # Deterministic deferral counting (engine code, never the AI)
    if cfg.schedule_bounds.count_unanswered_reminders_as_deferrals:
        counted = count_unanswered_reminders(tasks_fm)
        if counted:
            atomic_write_text(tasks_path, render_tasks_markdown(tasks_fm))
            append_change_log(
                change_log_path,
                current_now,
                [f"Deferral counted (reminded, still open): {tid}" for tid in counted],
            )

    daily_capacity = project_daily_capacity_hours(cfg, state)
    analysis = analyze_schedule(
        tasks_fm,
        current_now,
        daily_capacity,
        milestone_warning_buffer_days=cfg.schedule_bounds.milestone_warning_buffer_days,
    )
    pending_before = load_pending(data_dir, slug)
    unstick_tasks, escalate_tasks = _find_stuck_tasks(tasks_fm, current_now)

    system_prompt = (PROMPTS_DIR / "project_partner.md").read_text(encoding="utf-8")
    if strategic:
        # The challenger prompt refers to the partner schema, so send both.
        system_prompt = (
            (PROMPTS_DIR / "weekly_challenger.md").read_text(encoding="utf-8")
            + "\n\n---\n\nOutput format and change rules (shared with the Project Partner):\n\n"
            + system_prompt
        )

    unstick_block = ""
    if unstick_tasks:
        names = ", ".join(f"{t.id} ({t.title})" for t in unstick_tasks)
        unstick_block = (
            f"\nUNSTICK DIRECTIVE ACTIVE for: {names}.\n"
            "Explain concrete impact of the delay, split the stuck task into a <=15-minute starter step, "
            "and write a concrete starter file in prepared_draft.\n"
        )
    if escalate_tasks:
        names = ", ".join(f"{t.id} ({t.title})" for t in escalate_tasks)
        unstick_block += (
            f"\nESCALATED TASKS (3+ deferrals — DO NOT nag user on these): {names}. "
            "Flag for WEEKLY_PLAN.md pause/re-scope review.\n"
        )

    user_context = {
        "now": current_now.isoformat(timespec="seconds"),
        "project": proj_cfg.model_dump(mode="json"),
        "user_message": user_message,
        "plan_frontmatter": plan_fm.model_dump(mode="json"),
        "plan_body": plan_body[:3000],
        "tasks": tasks_fm.model_dump(mode="json"),
        "decisions_risks": decisions_path.read_text(encoding="utf-8")[:2000] if decisions_path.exists() else "",
        "external_files_sample": [f.__dict__ for f in scan.files[:40]],
        "external_excerpts": scan.excerpts,
        "unstick_directive": unstick_block,
        "schedule_analysis": analysis.to_summary(),
        "pending_changes_awaiting_approval": [describe_change(c) for c in pending_before.changes],
    }

    role_cfg = (
        cfg.models.weekly_strategic
        if strategic
        else (proj_cfg.model_override or cfg.models.routine_partner)
    )
    active_router = router or LLMRouter()
    llm_resp = active_router.complete(
        role_cfg=role_cfg,
        system_prompt=system_prompt,
        user_prompt=json.dumps(user_context, indent=2, ensure_ascii=False),
        cwd=proj_cfg.target_dir if role_cfg.provider == "claude_cli" else None,
        state=state,
        monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
    )

    payload = extract_json_object(llm_resp.content)
    proposed_days = payload.get("proposed_next_check_days")
    if not isinstance(proposed_days, int) or isinstance(proposed_days, bool):
        try:
            proposed_days = int(proposed_days) if proposed_days is not None else None
        except (TypeError, ValueError):
            proposed_days = None
    written_artifact_name: Optional[str] = None
    written_artifact_path: Optional[Path] = None

    draft_spec = payload.get("prepared_draft")
    if isinstance(draft_spec, dict) and draft_spec.get("filename") and draft_spec.get("content"):
        written_artifact_name = str(draft_spec["filename"]).strip()
        written_artifact_path = write_prepared_draft(
            data_dir, proj_cfg, written_artifact_name, str(draft_spec["content"])
        )

    modified_md_paths: list[Path] = []
    change_notes: list[str] = []
    applied_lines: list[str] = []
    queued = []
    try:
        ops, change_notes = operations_from_payload(payload, tasks_fm)
        change_result = apply_operations(
            tasks_fm,
            ops,
            current_now,
            existing_change_ids=all_pending_ids(data_dir),
            already_pending=pending_before.changes,
        )
        new_tasks = change_result.tasks
        applied_lines = change_result.applied
        change_notes = change_notes + change_result.ignored
        queued = change_result.queued
        if written_artifact_name:
            target_tid = payload.get("nudge_task_id")
            for t in new_tasks.tasks:
                if (target_tid and t.id == target_tid) or (not target_tid and t.status in ("todo", "in_progress")):
                    if not t.artifact_file:
                        t.artifact_file = written_artifact_name
                    break
        if ops or written_artifact_name:
            atomic_write_text(tasks_path, render_tasks_markdown(new_tasks))
            modified_md_paths.append(tasks_path)
        tasks_fm = new_tasks
        pending_after = add_pending(data_dir, slug, queued)
        if queued:
            modified_md_paths.append(pending_path(data_dir, slug))
        analysis = analyze_schedule(
            tasks_fm,
            current_now,
            daily_capacity,
            milestone_warning_buffer_days=cfg.schedule_bounds.milestone_warning_buffer_days,
        )
        pending_lines = [describe_change(c) for c in pending_after.changes]

        status_spec = payload.get("status_update") or {}
        status_fm = StatusFrontmatter.model_validate(
            {
                "project": slug,
                "updated_at": current_now.isoformat(timespec="seconds"),
                "summary": status_spec.get("summary", "Partner check-in completed."),
                "hours_requested_this_week": status_spec.get("hours_requested_this_week", 1.0),
                "urgency": status_spec.get("urgency", "medium"),
                "proposed_next_check_days": proposed_days,
                "proposed_snooze_until": (
                    str(payload["proposed_snooze_until"]) if payload.get("proposed_snooze_until") else None
                ),
                "recommend_pause_or_kill": status_spec.get("recommend_pause_or_kill"),
                "top_blocker": status_spec.get("top_blocker"),
                "hours_from_tasks_this_week": hours_needed_this_week(tasks_fm, analysis),
                "critical_task_ids": analysis.critical_task_ids,
                "milestone_buffers_days": {
                    mid: None if ms.buffer_days is None else round(ms.buffer_days, 1)
                    for mid, ms in analysis.milestones.items()
                },
                "schedule_warnings": analysis.warnings,
                "pending_change_count": len(pending_after.changes),
            }
        )
        status_body = f"# Status — {proj_cfg.display_name}\n\n{status_fm.summary}\n"
        status_body += render_schedule_section(analysis, pending_lines, applied_lines, change_notes)
        if escalate_tasks:
            status_body += "\n## Escalated to Weekly Plan (3+ Deferrals)\n" + "\n".join(
                f"- `{t.id}`: {t.title}" for t in escalate_tasks
            ) + "\n"
        atomic_write_text(status_path, dump_frontmatter(status_fm.model_dump(mode="json"), status_body))
        modified_md_paths.append(status_path)
        modified_md_paths.append(change_log_path)
        append_change_log(
            change_log_path,
            current_now,
            [f"Applied: {a}" for a in applied_lines]
            + [f"Queued for approval: {describe_change(c)}" for c in queued]
            + [f"Note: {n}" for n in change_notes],
        )

        # Re-validate from disk
        load_validated_frontmatter(tasks_path, TasksFrontmatter)
        load_validated_frontmatter(status_path, StatusFrontmatter)
    except Exception as exc:
        git_revert_paths(data_dir, modified_md_paths)
        raise ValidationRollbackError(f"Validation failed for {slug}; reverted via local Git: {exc}") from exc

    proj_state = state.projects.get(
        slug,
        ProjectScheduleState(next_check=current_now.isoformat(timespec="seconds")),
    )
    proposed_snooze = None
    if payload.get("proposed_snooze_until"):
        raw_sn = str(payload["proposed_snooze_until"]).strip()
        try:
            proposed_snooze = (
                datetime.fromisoformat(f"{raw_sn}T09:00:00").replace(tzinfo=tz)
                if len(raw_sn) == 10
                else parse_deadline(raw_sn, tz)  # also makes naive timestamps time-zone aware
            )
        except ValueError:
            proposed_snooze = None  # malformed AI value: fall back to the normal interval

    decision = apply_schedule_guards(
        now=current_now,
        project_state=proj_state,
        tasks_fm=tasks_fm,
        bounds=cfg.schedule_bounds,
        proposed_days=proposed_days,
        proposed_snooze_until=proposed_snooze,
    )
    proj_state.next_check = decision.next_check.isoformat(timespec="seconds")
    proj_state.snooze_until = decision.snooze_until.isoformat(timespec="seconds") if decision.snooze_until else None
    proj_state.earliest_hard_deadline = (
        decision.earliest_hard_deadline.isoformat(timespec="seconds")
        if decision.earliest_hard_deadline
        else None
    )
    proj_state.pending_pm_review = decision.pending_pm_review
    proj_state.escalation_note = decision.escalation_note
    proj_state.wake_reason = "scheduled_partner_check"
    proj_state.set_by = "project_partner"
    state.projects[slug] = proj_state

    # Prepared-Work Gate: block outgoing task nudge unless a real non-empty artifact exists
    nudge_text: Optional[str] = None
    nudge_blocked_reason: Optional[str] = None
    raw_nudge = (payload.get("telegram_nudge") or "").strip()
    if raw_nudge:
        nudge_tid = payload.get("nudge_task_id")
        deferred_reason = _deferred_block_reason(tasks_fm, nudge_tid, current_now, cfg.schedule_bounds.deadline_buffer_hours)
        if nudge_tid and any(t.id == nudge_tid for t in escalate_tasks):
            nudge_blocked_reason = f"Task {nudge_tid} reached 3+ deferrals; escalated to WEEKLY_PLAN.md instead of nagging."
        elif deferred_reason:
            nudge_blocked_reason = deferred_reason
        else:
            artifact_to_check = written_artifact_name
            if not artifact_to_check and nudge_tid:
                matched = next((t for t in tasks_fm.tasks if t.id == nudge_tid), None)
                artifact_to_check = matched.artifact_file if matched else None
            ok_art, art_path, art_msg = verify_prepared_artifact(data_dir, proj_cfg, artifact_to_check)
            if ok_art:
                nudge_text = raw_nudge
                written_artifact_path = art_path
                if nudge_tid:
                    for t in tasks_fm.tasks:
                        if t.id == nudge_tid:
                            t.last_nudged = current_now.isoformat(timespec="seconds")
                    atomic_write_text(tasks_path, render_tasks_markdown(tasks_fm))
            else:
                nudge_blocked_reason = f"Prepared-Work Gate blocked nudge: {art_msg}"

    save_state(data_dir, state)
    git_commit_all(data_dir, f"Partner run: {slug}")

    return PartnerRunResult(
        slug=slug,
        status="ok",
        next_check=proj_state.next_check,
        nudge_text=nudge_text,
        nudge_blocked_reason=nudge_blocked_reason,
        artifact_path=str(written_artifact_path) if written_artifact_path else None,
        escalated_tasks=[t.id for t in escalate_tasks],
        applied_changes=applied_lines,
        queued_changes=[describe_change(c) for c in queued],
        schedule_warnings=analysis.warnings,
    )


def run_portfolio_review(
    data_dir: Path,
    router: Optional[LLMRouter] = None,
    now: Optional[datetime] = None,
    free_hours_override: Optional[float] = None,
) -> Path:
    """Run Portfolio Manager across all STATUS.md files to produce WEEKLY_PLAN.md and update tiers."""
    from engine.calendar_read import get_weekly_free_hours

    cfg = load_config(data_dir)
    tz = ZoneInfo(cfg.quiet_hours.timezone)
    current_now = now or datetime.now(tz)
    state = load_state(data_dir, cfg.quiet_hours.timezone)

    available_hours = (
        free_hours_override
        if free_hours_override is not None
        else get_weekly_free_hours(cfg, current_now)
    )

    project_summaries: list[dict[str, Any]] = []
    for proj_cfg in list_project_configs(data_dir):
        status_path = data_dir / "projects" / proj_cfg.slug / "STATUS.md"
        status_meta: dict[str, Any] = {}
        if status_path.exists():
            fm, _ = load_validated_frontmatter(status_path, StatusFrontmatter)
            status_meta = fm.model_dump(mode="json")
        project_summaries.append(
            {
                "slug": proj_cfg.slug,
                "display_name": proj_cfg.display_name,
                "schedule_state": state.projects.get(proj_cfg.slug).model_dump(mode="json")
                if proj_cfg.slug in state.projects
                else None,
                "status": status_meta,
            }
        )

    system_prompt = (PROMPTS_DIR / "portfolio_manager.md").read_text(encoding="utf-8")
    user_prompt = json.dumps(
        {
            "now": current_now.isoformat(timespec="seconds"),
            "owner": cfg.owner_name,
            "weekly_available_hours": available_hours,
            "projects": project_summaries,
        },
        indent=2,
        ensure_ascii=False,
    )

    active_router = router or LLMRouter()
    resp = active_router.complete(
        role_cfg=cfg.models.weekly_strategic,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        state=state,
        monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
    )

    payload = extract_json_object(resp.content)
    weekly_md = payload.get("weekly_plan_markdown") or "# Weekly Portfolio Plan\n\nNo plan generated.\n"
    weekly_path = data_dir / "WEEKLY_PLAN.md"
    atomic_write_text(weekly_path, str(weekly_md).rstrip() + "\n")

    tier_updates = payload.get("tier_updates") or {}
    for slug, upd in tier_updates.items():
        if slug not in state.projects or not isinstance(upd, dict):
            continue
        st = state.projects[slug]
        if upd.get("priority_tier") in ("high", "medium", "low", "paused"):
            st.priority_tier = upd["priority_tier"]
        if isinstance(upd.get("allowed_interval_days"), list) and len(upd["allowed_interval_days"]) == 2:
            st.allowed_interval_days = (int(upd["allowed_interval_days"][0]), int(upd["allowed_interval_days"][1]))
        st.pending_pm_review = False
        st.escalation_note = None
        st.set_by = "portfolio_manager"

    state.last_weekly_portfolio_run = current_now.isoformat(timespec="seconds")
    save_state(data_dir, state)
    git_commit_all(data_dir, "Weekly portfolio review")
    return weekly_path
