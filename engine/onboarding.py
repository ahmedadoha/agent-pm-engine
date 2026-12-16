"""Onboarding (decision #8): freestyle brief → gap questions → standard project description.

Flow (Telegram, CLI, or a coding agent driving the CLI):
1. ``start_session``   — the owner's freestyle brief; the PM asks only about real gaps.
2. ``answer_session``  — the owner's answers; the PM drafts the standard description and first plan.
3. ``revise_session``  — optional: the owner asks for changes to the draft.
4. ``approve_session`` — the project is created: BRIEF.md (original), PROJECT.md (standard
   description, read by every other part of the system), PLAN.md and TASKS.md.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from engine.extract import extract_json_object
from engine.schemas import (
    KeyAssumption,
    Milestone,
    PlanFrontmatter,
    PortfolioConfig,
    PortfolioState,
    TaskItem,
    TasksFrontmatter,
    atomic_write_json,
    atomic_write_text,
    dump_frontmatter,
    render_tasks_markdown,
    role_for,
)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
MAX_QUESTION_ROUNDS = 2


class OnboardingSession(BaseModel):
    id: str
    created_at: str
    brief: str
    target_dir: Optional[str] = None
    slug: Optional[str] = None
    display_name: Optional[str] = None
    questions: list[str] = Field(default_factory=list)
    answers: list[str] = Field(default_factory=list)
    rounds: int = 0
    draft: Optional[dict[str, Any]] = None
    status: str = "questions"  # questions | review | done


class ProjectDescription(BaseModel):
    """Standard project description (PROJECT.md frontmatter) — same structure for every project."""

    project: str
    goal: str = ""
    why_it_matters: str = ""
    owner_wants: list[str] = Field(default_factory=list)
    success_looks_like: list[str] = Field(default_factory=list)
    deadlines: list[dict[str, Any]] = Field(default_factory=list)
    hours_per_week: Optional[float] = None
    constraints: list[str] = Field(default_factory=list)


def sessions_dir(data_dir: Path) -> Path:
    path = data_dir / "onboarding"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_session(data_dir: Path, session: OnboardingSession) -> None:
    atomic_write_json(sessions_dir(data_dir) / f"{session.id}.json", session.model_dump(mode="json"))


def load_session(data_dir: Path, session_id: str) -> OnboardingSession:
    path = sessions_dir(data_dir) / f"{session_id}.json"
    if not path.exists():
        raise FileNotFoundError(f"Onboarding session '{session_id}' not found.")
    return OnboardingSession.model_validate_json(path.read_text(encoding="utf-8"))


def brief_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", text.strip().lower()).strip("_-")
    return (slug or "project")[:30]


def _call(cfg: PortfolioConfig, router: Any, state: Optional[PortfolioState], payload: dict) -> dict:
    system_prompt = (PROMPTS_DIR / "onboarding.md").read_text(encoding="utf-8")
    resp = router.complete(
        role_cfg=role_for(cfg, "onboarding"),  # strongest model by default (decision #13)
        system_prompt=system_prompt,
        user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
        state=state,
        monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
    )
    return extract_json_object(resp.content)


def _existing_files(target_dir: Optional[str]) -> list[dict]:
    if not target_dir or not Path(target_dir).exists():
        return []
    from engine.sandbox import scan_project_readonly

    scan = scan_project_readonly(target_dir)
    return [{"files": [f.__dict__ for f in scan.files[:30]], "excerpts": scan.excerpts}]


def start_session(
    data_dir: Path,
    cfg: PortfolioConfig,
    router: Any,
    brief: str,
    now: datetime,
    target_dir: Optional[str] = None,
    slug: Optional[str] = None,
    state: Optional[PortfolioState] = None,
) -> OnboardingSession:
    session = OnboardingSession(
        id="NP" + secrets.token_hex(3).upper(),
        created_at=now.isoformat(timespec="seconds"),
        brief=brief.strip(),
        target_dir=target_dir,
        slug=_slugify(slug) if slug else None,
    )
    result = _call(
        cfg, router, state,
        {"stage": "questions", "brief": session.brief, "existing_files": _existing_files(target_dir)},
    )
    session.questions = [str(q) for q in (result.get("questions") or [])][:5]
    session.slug = session.slug or _slugify(str(result.get("suggested_slug") or "project"))
    session.display_name = str(result.get("display_name") or session.slug.replace("_", " ").title())
    session.rounds = 1
    if not session.questions:
        _draft(data_dir, cfg, router, session, state)
    save_session(data_dir, session)
    return session


def _draft(
    data_dir: Path,
    cfg: PortfolioConfig,
    router: Any,
    session: OnboardingSession,
    state: Optional[PortfolioState],
    change_request: Optional[str] = None,
) -> None:
    payload = {
        "stage": "draft",
        "brief": session.brief,
        "questions_and_answers": [
            {"questions": session.questions, "answers": session.answers}
        ],
        "previous_draft": session.draft if change_request else None,
        "change_request": change_request,
        "existing_files": _existing_files(session.target_dir),
    }
    draft = _call(cfg, router, state, payload)
    # Validate now so approval can't fail later
    TasksFrontmatter.model_validate(
        {"project": session.slug, "milestones": draft.get("milestones") or [], "tasks": draft.get("tasks") or []}
    )
    session.draft = draft
    session.status = "review"


def answer_session(
    data_dir: Path,
    cfg: PortfolioConfig,
    router: Any,
    session_id: str,
    answers: str,
    state: Optional[PortfolioState] = None,
) -> OnboardingSession:
    session = load_session(data_dir, session_id)
    session.answers.append(answers.strip())
    _draft(data_dir, cfg, router, session, state)
    open_q = [str(q) for q in (session.draft or {}).get("open_questions") or []]
    if open_q and session.rounds < MAX_QUESTION_ROUNDS:
        # One more short round only if the PM still misses something important
        session.questions = open_q[:3]
        session.rounds += 1
        session.status = "questions"
    save_session(data_dir, session)
    return session


def revise_session(
    data_dir: Path,
    cfg: PortfolioConfig,
    router: Any,
    session_id: str,
    change_request: str,
    state: Optional[PortfolioState] = None,
) -> OnboardingSession:
    session = load_session(data_dir, session_id)
    _draft(data_dir, cfg, router, session, state, change_request=change_request)
    save_session(data_dir, session)
    return session


def describe_draft(session: OnboardingSession) -> str:
    draft = session.draft or {}
    proj = draft.get("project") or {}
    lines = [f"Draft for '{session.display_name}' ({session.slug})", ""]
    if proj.get("goal"):
        lines.append(f"Goal: {proj['goal']}")
    if proj.get("why_it_matters"):
        lines.append(f"Why: {proj['why_it_matters']}")
    if proj.get("owner_wants"):
        lines.append("You want: " + ", ".join(proj["owner_wants"]))
    for d in proj.get("deadlines") or []:
        lines.append(f"Deadline: {d.get('what')} {d.get('date')}" + (" (hard)" if d.get("hard") else ""))
    milestones = draft.get("milestones") or []
    tasks = draft.get("tasks") or []
    if milestones:
        lines.append("")
        lines.append("Milestones: " + "; ".join(f"{m.get('id')} {m.get('title')} {m.get('due_date') or ''}".strip() for m in milestones))
    lines.append("")
    lines.append(f"First {len(tasks)} tasks:")
    for t in tasks[:12]:
        lines.append(f"• {t.get('id')} {t.get('title')} ({t.get('est_hours', '?')}h{', deep' if t.get('work_type') == 'deep' else ''})")
    folder = session.target_dir or "none yet — a workspace folder will be created (change later with `pm.py set-path`)"
    lines.append("")
    lines.append(f"Folder: {folder}")
    return "\n".join(lines)


def approve_session(data_dir: Path, session_id: str, now: datetime) -> str:
    """Create the project from the approved draft. Returns the new project's slug."""
    from engine.control_room import add_project
    from engine.state_store import git_commit_all, load_project_config

    session = load_session(data_dir, session_id)
    if session.status != "review" or not session.draft:
        raise ValueError("The draft isn't ready to approve yet.")
    slug = session.slug or "project"
    base = slug
    n = 2
    while (data_dir / "projects" / slug / "config.json").exists():
        slug = f"{base}_{n}"
        n += 1
    target = session.target_dir
    if not target:
        workspace = data_dir / "workspaces" / slug
        workspace.mkdir(parents=True, exist_ok=True)
        target = str(workspace)
    add_project(data_dir, slug, target, display_name=session.display_name, pace="2d")
    proj_dir = data_dir / "projects" / slug
    draft = session.draft

    atomic_write_text(proj_dir / "BRIEF.md", session.brief.rstrip() + "\n")
    proj = draft.get("project") or {}
    desc = ProjectDescription(
        project=slug,
        **{k: v for k, v in proj.items() if k in ProjectDescription.model_fields and k != "project"},
    )
    body = f"# {session.display_name}\n\n{proj.get('summary_markdown', '').strip()}\n"
    if session.questions or session.answers:
        body += "\n## Introduction interview\n"
        for q in session.questions:
            body += f"- Q: {q}\n"
        for a in session.answers:
            body += f"- A: {a}\n"
    atomic_write_text(proj_dir / "PROJECT.md", dump_frontmatter(desc.model_dump(mode="json"), body))

    assumptions = []
    for a in draft.get("key_assumptions") or []:
        try:
            assumptions.append(KeyAssumption.model_validate({"source": "onboarding", **a}))
        except Exception:
            continue
    plan = PlanFrontmatter(project=slug, key_assumptions=assumptions)
    plan_body = (
        f"# Project Plan — {session.display_name}\n\n## Vision\n{proj.get('goal', '')}\n\n"
        f"## Why it matters\n{proj.get('why_it_matters', '')}\n\n## Success looks like\n"
        + "".join(f"- {s}\n" for s in proj.get("success_looks_like") or [])
    )
    atomic_write_text(proj_dir / "PLAN.md", dump_frontmatter(plan.model_dump(mode="json"), plan_body))

    tasks = TasksFrontmatter.model_validate(
        {"project": slug, "milestones": draft.get("milestones") or [], "tasks": draft.get("tasks") or []}
    )
    for t in tasks.tasks:
        if t.work_type:
            t.work_type_source = "owner"  # approved together with the plan
    atomic_write_text(proj_dir / "TASKS.md", render_tasks_markdown(tasks))

    proj_cfg = load_project_config(data_dir, slug)
    proj_cfg.brief_sha256 = brief_hash(session.brief)
    atomic_write_json(proj_dir / "config.json", proj_cfg.model_dump(mode="json"))

    session.status = "done"
    session.slug = slug
    save_session(data_dir, session)
    git_commit_all(data_dir, f"Onboard project {slug}")
    return slug


# --------------------------------------------------------------------------- Telegram glue


def _np_buttons(session_id: str) -> list:
    from engine.telegram_ui import btn

    return [[btn("✅ Create project", "np_ok", session_id), btn("✏️ Change something", "np_chg", session_id)]]


def _questions_text(session: OnboardingSession) -> str:
    return (
        f"New project '{session.display_name}'. A few questions to fill the gaps "
        "(answer in one message, in your own words):\n"
        + "\n".join(f"{i}. {q}" for i, q in enumerate(session.questions, 1))
    )


def telegram_start(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, brief: str, router: Any
) -> list:
    from datetime import timedelta

    from engine.schemas import AwaitingInput

    if not brief.strip():
        state.awaiting_input = AwaitingInput(
            kind="onboard_brief", expires_at=(now + timedelta(hours=12)).isoformat(timespec="seconds")
        )
        return ["Great — describe the project in your own words (what it is, why it matters, what you want to reach). You can also send a text file."]
    if router is None:
        return ["I need an AI model to read the brief, but none is configured."]
    session = start_session(data_dir, cfg, router, brief, now, state=state)
    return _after_step(state, now, session)


def _after_step(state: PortfolioState, now: datetime, session: OnboardingSession) -> list:
    from datetime import timedelta

    from engine.schemas import AwaitingInput

    if session.status == "questions":
        state.awaiting_input = AwaitingInput(
            kind="onboard_answer", data={"session": session.id},
            expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
        )
        return [_questions_text(session)]
    return [(describe_draft(session), _np_buttons(session.id))]


def handle_onboarding_text(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    pending: Any,
    text: str,
    router: Any,
    client: Any,
) -> Optional[tuple[list, dict]]:
    """Free text that answers an onboarding question. Returns None if not an onboarding step."""
    if pending.kind == "onboard_brief":
        return telegram_start(data_dir, state, cfg, now, text, router), {}
    if pending.kind == "onboard_answer":
        session = answer_session(data_dir, cfg, router, pending.data["session"], text, state=state)
        return _after_step(state, now, session), {}
    if pending.kind == "onboard_change":
        session = revise_session(data_dir, cfg, router, pending.data["session"], text, state=state)
        return _after_step(state, now, session), {}
    if pending.kind in ("charter_answer", "charter_answer_change"):
        try:
            from engine.charter import handle_charter_text
        except ImportError:
            return None
        return handle_charter_text(data_dir, state, cfg, now, pending, text, router)
    return None


def handle_onboarding_callback(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, parts: list[str]
) -> Optional[tuple[list, dict]]:
    from datetime import timedelta

    from engine.schemas import AwaitingInput

    if parts[0] == "np_ok" and len(parts) == 2:
        slug = approve_session(data_dir, parts[1], now)
        return [f"Project '{slug}' created. Its PM will check in soon. (Folder can be changed with `pm.py set-path {slug} <path>`.)"], {}
    if parts[0] == "np_chg" and len(parts) == 2:
        state.awaiting_input = AwaitingInput(
            kind="onboard_change", data={"session": parts[1]},
            expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
        )
        return ["What should change? Reply in your own words."], {}
    try:
        from engine.charter import handle_charter_callback
    except ImportError:
        return None
    return handle_charter_callback(data_dir, state, cfg, now, parts)
