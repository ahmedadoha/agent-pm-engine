"""Project Partner and Portfolio Manager execution runner with hard accountability gates."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from engine.llm_router import LLMRouter
from engine.sandbox import (
    check_target_exists,
    scan_project_readonly,
    verify_prepared_artifact,
    write_prepared_draft,
)
from engine.scheduler import apply_schedule_guards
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
    unstick_tasks, escalate_tasks = _find_stuck_tasks(tasks_fm, current_now)

    prompt_file = "weekly_challenger.md" if strategic else "project_partner.md"
    system_prompt = (PROMPTS_DIR / prompt_file).read_text(encoding="utf-8")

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
    written_artifact_name: Optional[str] = None
    written_artifact_path: Optional[Path] = None

    draft_spec = payload.get("prepared_draft")
    if isinstance(draft_spec, dict) and draft_spec.get("filename") and draft_spec.get("content"):
        written_artifact_name = str(draft_spec["filename"]).strip()
        written_artifact_path = write_prepared_draft(
            data_dir, proj_cfg, written_artifact_name, str(draft_spec["content"])
        )

    modified_md_paths: list[Path] = []
    try:
        if isinstance(payload.get("tasks"), list):
            new_tasks = TasksFrontmatter.model_validate({"project": slug, "tasks": payload["tasks"]})
            if written_artifact_name:
                target_tid = payload.get("nudge_task_id")
                for t in new_tasks.tasks:
                    if (target_tid and t.id == target_tid) or (not target_tid and t.status in ("todo", "in_progress")):
                        if not t.artifact_file:
                            t.artifact_file = written_artifact_name
                        break
            atomic_write_text(tasks_path, render_tasks_markdown(new_tasks))
            modified_md_paths.append(tasks_path)
            tasks_fm = new_tasks

        status_spec = payload.get("status_update") or {}
        status_fm = StatusFrontmatter.model_validate(
            {
                "project": slug,
                "updated_at": current_now.isoformat(timespec="seconds"),
                "summary": status_spec.get("summary", "Partner check-in completed."),
                "hours_requested_this_week": status_spec.get("hours_requested_this_week", 1.0),
                "urgency": status_spec.get("urgency", "medium"),
                "proposed_next_check_days": payload.get("proposed_next_check_days"),
                "proposed_snooze_until": payload.get("proposed_snooze_until"),
                "recommend_pause_or_kill": status_spec.get("recommend_pause_or_kill"),
                "top_blocker": status_spec.get("top_blocker"),
            }
        )
        status_body = f"# Status — {proj_cfg.display_name}\n\n{status_fm.summary}\n"
        if escalate_tasks:
            status_body += "\n## Escalated to Weekly Plan (3+ Deferrals)\n" + "\n".join(
                f"- `{t.id}`: {t.title}" for t in escalate_tasks
            ) + "\n"
        atomic_write_text(status_path, dump_frontmatter(status_fm.model_dump(mode="json"), status_body))
        modified_md_paths.append(status_path)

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
        proposed_snooze = (
            datetime.fromisoformat(f"{raw_sn}T09:00:00").replace(tzinfo=tz)
            if len(raw_sn) == 10
            else datetime.fromisoformat(raw_sn)
        )

    decision = apply_schedule_guards(
        now=current_now,
        project_state=proj_state,
        tasks_fm=tasks_fm,
        bounds=cfg.schedule_bounds,
        proposed_days=payload.get("proposed_next_check_days"),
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
        if nudge_tid and any(t.id == nudge_tid for t in escalate_tasks):
            nudge_blocked_reason = f"Task {nudge_tid} reached 3+ deferrals; escalated to WEEKLY_PLAN.md instead of nagging."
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
