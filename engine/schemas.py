"""Pydantic schemas and YAML-frontmatter Markdown helpers for Agent PM Engine."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, Field, field_validator


class QuietHoursConfig(BaseModel):
    start: str = "20:00"
    end: str = "09:00"
    timezone: str = "Europe/Berlin"


class NotificationsConfig(BaseModel):
    channel: str = "telegram"
    max_daily_nudges: int = 2
    max_wake_runs_per_day: int = 3


class ScheduleBoundsConfig(BaseModel):
    min_interval_hours: int = 20
    auto_approve_max_days: int = 14
    max_snooze_ceiling_days: int = 30
    deadline_buffer_hours: int = 48
    # Owner decision (2026-12-16): unanswered reminders stay neutral; deferrals are counted only
    # when the owner says "later". Set true to also count reminded tasks still open at the next check-in.
    count_unanswered_reminders_as_deferrals: bool = False
    # Warn when a milestone's remaining buffer drops below this many days.
    milestone_warning_buffer_days: float = 3.0


class ModelRoleConfig(BaseModel):
    provider: Literal["gemini", "openai_compat", "claude_cli", "codex_cli", "anthropic", "mock"]
    model: str
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    free_tier: bool = False  # true = counts usage against free limits, costs nothing
    price_in_per_million: Optional[float] = None  # USD per million input tokens (paid APIs)
    price_out_per_million: Optional[float] = None  # USD per million output tokens


class ModelsConfig(BaseModel):
    routine_partner: ModelRoleConfig = Field(
        default_factory=lambda: ModelRoleConfig(provider="gemini", model="gemini-2.5-flash")
    )
    weekly_strategic: ModelRoleConfig = Field(
        default_factory=lambda: ModelRoleConfig(provider="claude_cli", model="sonnet")
    )
    # Small, fast calls (understanding plain-language Telegram messages). Tried in order; the next
    # one is used if a provider fails or hits its limit. Defaults are free tiers / subscriptions.
    quick_chain: list[ModelRoleConfig] = Field(
        default_factory=lambda: [
            ModelRoleConfig(
                provider="gemini", model="gemini-2.5-flash", api_key_env="GEMINI_API_KEY", free_tier=True
            ),
            ModelRoleConfig(
                provider="openai_compat",
                model="openai/gpt-oss-120b",
                base_url="https://api.groq.com/openai/v1",
                api_key_env="GROQ_API_KEY",
                free_tier=True,
            ),
            ModelRoleConfig(provider="codex_cli", model=""),
        ]
    )
    # Optional model per job type (routine, strategic, portfolio, onboarding, charter, governance).
    # Unset jobs fall back to routine_partner (routine, governance) or weekly_strategic (the rest).
    jobs: dict[str, ModelRoleConfig] = Field(default_factory=dict)
    monthly_budget_usd_cap: float = 15.0


STRONG_JOBS = frozenset({"strategic", "portfolio", "onboarding", "charter"})


def role_for(cfg: "PortfolioConfig", job: str, proj_cfg: Optional["ProjectConfig"] = None) -> ModelRoleConfig:
    """Which model runs a job: project override → job setting → default by job type (decision #13)."""
    if proj_cfg is not None:
        if job in proj_cfg.model_overrides:
            return proj_cfg.model_overrides[job]
        if job == "routine" and proj_cfg.model_override is not None:
            return proj_cfg.model_override
    if job in cfg.models.jobs:
        return cfg.models.jobs[job]
    return cfg.models.weekly_strategic if job in STRONG_JOBS else cfg.models.routine_partner


class CalendarConfig(BaseModel):
    enabled: bool = False
    ics_url_or_path: Optional[str] = None
    work_hours_per_day: float = 8.0


class PortfolioConfig(BaseModel):
    owner_name: str = "Ahmed"
    weekly_available_hours: int = 15
    quiet_hours: QuietHoursConfig = Field(default_factory=QuietHoursConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    schedule_bounds: ScheduleBoundsConfig = Field(default_factory=ScheduleBoundsConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    calendar: CalendarConfig = Field(default_factory=CalendarConfig)


class DailyCounters(BaseModel):
    date: str
    nudges_sent: int = 0
    wake_runs: int = 0


class PendingConfirmation(BaseModel):
    action: Literal["pause", "kill"]
    project: str
    requested_at: str
    expires_at: str


class QueuedNotification(BaseModel):
    project: str
    text: str
    created_at: str
    buttons: list[list[dict[str, str]]] = Field(default_factory=list)  # Telegram inline keyboard rows
    document: Optional[str] = None  # file to attach when sent


class PendingIntent(BaseModel):
    """A plain-language message the bot understood, waiting for the owner's 'Yes'."""

    command: str
    original: str
    created_at: str
    expires_at: str


class AwaitingInput(BaseModel):
    """The next free-text message from the owner answers this (plan change, decision reason, …)."""

    kind: str
    slug: Optional[str] = None
    task_id: Optional[str] = None
    data: dict[str, Any] = Field(default_factory=dict)
    expires_at: str


class ProjectScheduleState(BaseModel):
    priority_tier: Literal["high", "medium", "low", "paused"] = "medium"
    allowed_interval_days: tuple[int, int] = (1, 3)
    next_check: str
    snooze_until: Optional[str] = None
    earliest_hard_deadline: Optional[str] = None
    wake_reason: str = "scheduled_partner_check"
    set_by: str = "init"
    pending_pm_review: bool = False
    escalation_note: Optional[str] = None


class PortfolioState(BaseModel):
    last_hourly_tick: Optional[str] = None
    last_weekly_portfolio_run: Optional[str] = None
    telegram_last_update_id: int = 0
    daily_counters: DailyCounters
    monthly_spend_usd: float = 0.0
    spend_month: str = ""
    pending_confirmations: dict[str, PendingConfirmation] = Field(default_factory=dict)
    queued_notifications: list[QueuedNotification] = Field(default_factory=list)
    projects: dict[str, ProjectScheduleState] = Field(default_factory=dict)
    pending_intents: dict[str, PendingIntent] = Field(default_factory=dict)
    awaiting_input: Optional[AwaitingInput] = None
    last_digest_date: Optional[str] = None
    last_weekly_summary: str = ""
    last_governance_date: Optional[str] = None
    outbox_alerts: list[dict[str, Any]] = Field(default_factory=list)  # strategic alerts to send


class ProjectConfig(BaseModel):
    slug: str
    display_name: str
    target_dir: str
    write_scope: Optional[str] = None
    model_override: Optional[ModelRoleConfig] = None  # routine check-ins (kept for compatibility)
    model_overrides: dict[str, ModelRoleConfig] = Field(default_factory=dict)  # per job type
    enabled: bool = True
    send_drafts_to_phone: bool = True  # false = keep prepared drafts on the PC only
    brief_sha256: Optional[str] = None  # fingerprint of BRIEF.md the PM last saw

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not cleaned or not all(ch.isalnum() or ch in ("-", "_") for ch in cleaned):
            raise ValueError("Project slug must contain only lowercase letters, numbers, '-' or '_'.")
        return cleaned


class KeyAssumption(BaseModel):
    statement: str
    confidence: Literal["verified", "assumed"]
    source: str
    verified_at: Optional[str] = None


class PlanFrontmatter(BaseModel):
    project: str
    last_strategic_review: Optional[str] = None
    key_assumptions: list[KeyAssumption] = Field(default_factory=list)


ACTIVE_TASK_STATUSES = ("todo", "in_progress", "blocked", "snoozed")

# Fields only engine code may write. Values the AI sends for these are ignored.
ENGINE_OWNED_TASK_FIELDS = frozenset(
    {
        "defer_count",
        "defer_reasons",
        "defer_counted_for",
        "last_nudged",
        "artifact_file",
        "actual_hours",
        "completed_at",
        "deferred_until",
        "reason_source",
        "work_type_source",
        "card_sent_for",
    }
)

# Labels the AI may set; an owner-set label always wins (see decision #15).
LABEL_FIELDS = frozenset({"delay_reason", "blocker", "work_type"})

DelayReason = Literal["blocked", "priorities", "no_time", "putting_off", "unclear", "not_important"]


class Blocker(BaseModel):
    what: str
    who: Optional[str] = None
    expected_date: Optional[str] = None  # when it should be unblocked (YYYY-MM-DD or ISO)


class TaskItem(BaseModel):
    id: str
    title: str
    status: Literal["todo", "in_progress", "blocked", "done", "snoozed", "kill_requested"] = "todo"
    priority: Literal["p1", "p2", "p3"] = "p2"
    owner: Literal["human", "agent"] = "human"
    due_date: Optional[str] = None
    hard_deadline: bool = False
    est_minutes: int = 30
    # Planning fields (scheduling & governance design)
    est_hours: Optional[float] = None
    depends_on: list[str] = Field(default_factory=list)
    milestone: Optional[str] = None
    notes: str = ""
    completion_criteria: str = ""
    # Labels (decision #15): set by the AI or the owner; the owner's label wins
    delay_reason: Optional[DelayReason] = None
    blocker: Optional[Blocker] = None
    work_type: Optional[Literal["deep", "normal"]] = None
    # Engine-owned fields (see ENGINE_OWNED_TASK_FIELDS)
    defer_count: int = 0
    defer_reasons: list[str] = Field(default_factory=list)
    defer_counted_for: Optional[str] = None
    last_nudged: Optional[str] = None
    artifact_file: Optional[str] = None
    actual_hours: Optional[float] = None
    completed_at: Optional[str] = None
    deferred_until: Optional[str] = None  # set by "later <task> <N>d"; no reminders before this
    reason_source: Optional[Literal["ai", "owner"]] = None  # who set delay_reason / blocker
    work_type_source: Optional[Literal["ai", "owner"]] = None
    card_sent_for: Optional[str] = None  # which slip a decision card was already sent for

    @property
    def effective_hours(self) -> float:
        """Estimate in hours: est_hours if set, otherwise est_minutes."""
        if self.est_hours is not None:
            return max(0.0, float(self.est_hours))
        return max(0.0, self.est_minutes / 60.0)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_TASK_STATUSES


class Milestone(BaseModel):
    id: str
    title: str
    due_date: Optional[str] = None
    hard_deadline: bool = False


class TasksFrontmatter(BaseModel):
    project: str
    milestones: list[Milestone] = Field(default_factory=list)
    tasks: list[TaskItem] = Field(default_factory=list)


class PendingChange(BaseModel):
    """A task-list change the AI proposed that needs approval before it is applied."""

    id: str
    project: str
    op: Literal["add_task", "update_task", "remove_task", "mark_done"]
    task_id: str
    changes: dict[str, Any] = Field(default_factory=dict)  # field -> proposed value
    previous: dict[str, Any] = Field(default_factory=dict)  # field -> value before
    level: Literal["high", "owner"]
    reason: str = ""
    created_at: str
    proposed_by: str = "project_partner"


class PendingChangesFile(BaseModel):
    project: str
    next_number: int = 1
    changes: list[PendingChange] = Field(default_factory=list)


class StatusFrontmatter(BaseModel):
    project: str
    updated_at: str
    summary: str
    hours_requested_this_week: float = 0.0
    urgency: Literal["high", "medium", "low"] = "medium"
    proposed_next_check_days: Optional[int] = None
    proposed_snooze_until: Optional[str] = None
    recommend_pause_or_kill: Optional[Literal["pause", "kill"]] = None
    top_blocker: Optional[str] = None
    # Calculated by engine code from TASKS.md (not by the AI)
    hours_from_tasks_this_week: float = 0.0
    critical_task_ids: list[str] = Field(default_factory=list)
    milestone_buffers_days: dict[str, Optional[float]] = Field(default_factory=dict)
    schedule_warnings: list[str] = Field(default_factory=list)
    pending_change_count: int = 0
    strategic_alert: Optional[dict[str, Any]] = None


def atomic_write_text(path: Path, content: str) -> None:
    """Write text atomically using a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Split a Markdown file with YAML frontmatter into (metadata_dict, body)."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise ValueError("Markdown file must start with YAML frontmatter ('---').")
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            end_idx = len(normalized) - 4
            body = ""
        else:
            raise ValueError("YAML frontmatter closing delimiter ('---') not found.")
    else:
        body = normalized[end_idx + 5 :]
    raw_yaml = normalized[4:end_idx]
    data = yaml.safe_load(raw_yaml)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("YAML frontmatter must parse to a mapping/dictionary.")
    return data, body.lstrip("\n")


def dump_frontmatter(frontmatter: dict[str, Any], body: str) -> str:
    yaml_text = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    body_clean = body.lstrip("\n").rstrip() + "\n" if body.strip() else ""
    if body_clean:
        return f"---\n{yaml_text}\n---\n\n{body_clean}"
    return f"---\n{yaml_text}\n---\n"


def render_tasks_markdown(fm: TasksFrontmatter, notes_section: str = "") -> str:
    """Render TASKS.md deterministically from validated TasksFrontmatter."""
    lines = [f"# Tasks — {fm.project}", ""]
    if fm.milestones:
        lines.extend(
            [
                "## Milestones",
                "",
                "| ID | Due | Hard? | Title |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for m in fm.milestones:
            lines.append(
                f"| {m.id} | {m.due_date or '-'} | {'YES' if m.hard_deadline else 'no'} | {m.title.replace('|', chr(92) + '|')} |"
            )
        lines.extend(["", "## Tasks", ""])
    lines.extend(
        [
            "| ID | Status | Priority | Owner | Due | Hard? | Est | Depends on | Milestone | Defers | Title | Artifact |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    if not fm.tasks:
        lines.append("| _none_ | - | - | - | - | - | - | - | - | - | No tasks yet | - |")
    else:
        for t in fm.tasks:
            due = t.due_date or "-"
            hard = "YES" if t.hard_deadline else "no"
            art = t.artifact_file or "-"
            title = t.title.replace("|", "\\|")
            est = f"{t.est_hours:g}h" if t.est_hours is not None else f"{t.est_minutes}m"
            deps = ", ".join(t.depends_on) if t.depends_on else "-"
            lines.append(
                f"| {t.id} | {t.status} | {t.priority} | {t.owner} | {due} | {hard} | {est} | {deps} | {t.milestone or '-'} | {t.defer_count} | {title} | {art} |"
            )
    if notes_section.strip():
        lines.extend(["", notes_section.strip()])
    return dump_frontmatter(fm.model_dump(mode="json"), "\n".join(lines))


def load_validated_frontmatter(path: Path, model_cls: type[BaseModel]) -> tuple[Any, str]:
    text = path.read_text(encoding="utf-8")
    raw_meta, body = parse_frontmatter(text)
    return model_cls.model_validate(raw_meta), body


def parse_iso_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)
