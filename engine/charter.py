"""Portfolio Charter and governance (Step 4; design §3.6, decisions #14 and #15).

* The Charter (CHARTER.md) is a short set of rules agreed between the owner and the Portfolio
  Manager through an interview. It only changes with the owner's OK.
* Once a day, the Portfolio Manager decides high-risk task changes and Project Managers' priority
  requests that the Charter covers, naming the rule it used. Everything else is escalated to the
  owner, with a proposed Charter addition so it asks less over time.
* Every decision is logged in PORTFOLIO_DECISIONS.md and shown in the Sunday plan.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from engine.extract import extract_json_object
from engine.schemas import (
    AwaitingInput,
    PortfolioConfig,
    PortfolioState,
    TasksFrontmatter,
    atomic_write_json,
    atomic_write_text,
    dump_frontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
    role_for,
)
from engine.state_store import list_project_configs

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


class Charter(BaseModel):
    priorities: list[str] = Field(default_factory=list)
    hours_per_project: dict[str, float] = Field(default_factory=dict)
    never_slip: list[str] = Field(default_factory=list)
    may_slip: list[str] = Field(default_factory=list)
    conflict_rules: list[str] = Field(default_factory=list)
    project_goals: dict[str, list[str]] = Field(default_factory=dict)
    updated_at: Optional[str] = None


class PriorityRequest(BaseModel):
    project: str
    task_id: str
    hours_needed: Optional[float] = None
    impact: str = ""
    created_at: str
    status: str = "open"  # open | granted | deferred | escalated
    note: str = ""


def charter_path(data_dir: Path) -> Path:
    return data_dir / "CHARTER.md"


def load_charter(data_dir: Path) -> Optional[tuple[Charter, str]]:
    path = charter_path(data_dir)
    if not path.exists():
        return None
    return load_validated_frontmatter(path, Charter)


def save_charter(data_dir: Path, charter: Charter, body: str, now: datetime) -> None:
    charter.updated_at = now.isoformat(timespec="seconds")
    atomic_write_text(charter_path(data_dir), dump_frontmatter(charter.model_dump(mode="json"), body))


def log_portfolio_decision(data_dir: Path, now: datetime, line: str) -> None:
    path = data_dir / "PORTFOLIO_DECISIONS.md"
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Portfolio Decisions\n"
    atomic_write_text(path, existing.rstrip() + f"\n- {now.isoformat(timespec='minutes')} {line}\n")


def recent_decisions(data_dir: Path, now: datetime, days: int = 7) -> list[str]:
    path = data_dir / "PORTFOLIO_DECISIONS.md"
    if not path.exists():
        return []
    cutoff = now - timedelta(days=days)
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("- "):
            continue
        try:
            stamp = datetime.fromisoformat(line[2:18])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=now.tzinfo)
        except ValueError:
            continue
        if stamp >= cutoff:
            out.append(line[2:])
    return out


# --------------------------------------------------------------------------- priority requests


def requests_path(data_dir: Path, slug: str) -> Path:
    return data_dir / "projects" / slug / "PRIORITY_REQUESTS.json"


def load_requests(data_dir: Path, slug: str) -> list[PriorityRequest]:
    path = requests_path(data_dir, slug)
    if not path.exists():
        return []
    return [PriorityRequest.model_validate(r) for r in json.loads(path.read_text(encoding="utf-8"))]


def save_requests(data_dir: Path, slug: str, requests: list[PriorityRequest]) -> None:
    atomic_write_json(requests_path(data_dir, slug), [r.model_dump(mode="json") for r in requests])


def add_priority_request(data_dir: Path, slug: str, raw: Any, now: datetime) -> Optional[PriorityRequest]:
    if not isinstance(raw, dict) or not raw.get("task_id"):
        return None
    requests = load_requests(data_dir, slug)
    if any(r.task_id == str(raw["task_id"]) and r.status == "open" for r in requests):
        return None  # one open request per task
    try:
        hours = float(raw["hours_needed"]) if raw.get("hours_needed") is not None else None
    except (TypeError, ValueError):
        hours = None
    req = PriorityRequest(
        project=slug, task_id=str(raw["task_id"]), hours_needed=hours,
        impact=str(raw.get("impact") or "")[:500], created_at=now.isoformat(timespec="seconds"),
    )
    requests.append(req)
    save_requests(data_dir, slug, requests)
    return req


# --------------------------------------------------------------------------- governance


def run_governance(
    data_dir: Path, cfg: PortfolioConfig, state: PortfolioState, router: Any, now: datetime
) -> list[str]:
    """Portfolio Manager decides what the Charter covers. Returns short lines for the owner."""
    from engine.change_control import describe_change, load_pending, save_pending
    from engine.owner_actions import decide_change

    loaded = load_charter(data_dir)
    if loaded is None:
        return []
    charter, charter_body = loaded
    pending = {p.slug: load_pending(data_dir, p.slug) for p in list_project_configs(data_dir)}
    high_changes = [c for pf in pending.values() for c in pf.changes if c.level == "high" and "PM escalated" not in c.reason]
    open_requests = [r for p in list_project_configs(data_dir) for r in load_requests(data_dir, p.slug) if r.status == "open"]
    if not high_changes and not open_requests:
        return []

    projects = []
    for p in list_project_configs(data_dir):
        st = state.projects.get(p.slug)
        status_path = data_dir / "projects" / p.slug / "STATUS.md"
        status = {}
        if status_path.exists():
            from engine.schemas import StatusFrontmatter

            try:
                status = load_validated_frontmatter(status_path, StatusFrontmatter)[0].model_dump(mode="json")
            except Exception:
                status = {}
        projects.append({"slug": p.slug, "tier": st.priority_tier if st else None, "status": status})

    payload = {
        "now": now.isoformat(timespec="seconds"),
        "charter": {**charter.model_dump(mode="json"), "notes": charter_body[:3000]},
        "pending_changes": [{"id": c.id, "text": describe_change(c), "project": c.project} for c in high_changes],
        "priority_requests": [r.model_dump(mode="json") for r in open_requests],
        "projects": projects,
    }
    resp = router.complete(
        role_cfg=role_for(cfg, "governance"),
        system_prompt=(PROMPTS_DIR / "governance.md").read_text(encoding="utf-8"),
        user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
        state=state,
        monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
    )
    result = extract_json_object(resp.content)
    lines: list[str] = []
    known = {c.id: c for c in high_changes}

    for d in result.get("change_decisions") or []:
        change = known.get(str(d.get("id", "")).upper())
        if change is None:
            continue
        rule = str(d.get("rule") or "")[:200]
        note = str(d.get("note") or "")[:300]
        decision = str(d.get("decision"))
        if decision in ("approve", "reject") and rule:
            msg = decide_change(data_dir, change.id, approve=decision == "approve", now=now, cfg=cfg, state=state)
            log_portfolio_decision(data_dir, now, f"{decision.title()}d {describe_change(change)} — rule: {rule}. {msg}")
            lines.append(f"Portfolio Manager {decision}d {change.id} ({change.task_id}) — rule: {rule}")
        else:
            pf = load_pending(data_dir, change.project)  # fresh: earlier approvals already saved
            for c in pf.changes:
                if c.id == change.id:
                    c.reason = (c.reason + f" | PM escalated: {note or 'not covered by the Charter'}").strip(" |")
            save_pending(data_dir, pf)
            log_portfolio_decision(data_dir, now, f"Escalated {change.id} to the owner: {note}")

    by_key = {(r.project, r.task_id): r for r in open_requests}
    for d in result.get("request_decisions") or []:
        req = by_key.get((str(d.get("project")), str(d.get("task_id"))))
        if req is None:
            continue
        decision, rule, note = str(d.get("decision")), str(d.get("rule") or "")[:200], str(d.get("note") or "")[:300]
        if decision in ("grant", "defer") and rule:
            _apply_request_decision(data_dir, req, decision, d.get("resume_date"), rule, now)
            lines.append(f"Portfolio Manager {'granted' if decision == 'grant' else 'deferred'} {req.task_id} ({req.project}) — rule: {rule}")
        else:
            req.status, req.note = "escalated", note
            _update_request(data_dir, req)
            log_portfolio_decision(data_dir, now, f"Escalated priority request {req.project}/{req.task_id}: {note}")
            lines.append(f"Needs you: {req.project}/{req.task_id} wants hours this week — {note or req.impact}")

    additions = [a for a in result.get("charter_additions") or [] if isinstance(a, dict) and a.get("rule")]
    if additions:
        proposals = load_charter_proposals(data_dir)
        for a in additions[:3]:
            proposals[secrets.token_hex(3)] = {"rule": str(a["rule"])[:300], "why": str(a.get("why") or "")[:300]}
        atomic_write_json(data_dir / "CHARTER_PROPOSALS.json", proposals)
    return lines


def _update_request(data_dir: Path, req: PriorityRequest) -> None:
    requests = load_requests(data_dir, req.project)
    for i, r in enumerate(requests):
        if r.task_id == req.task_id and r.created_at == req.created_at:
            requests[i] = req
    save_requests(data_dir, req.project, requests)


def _apply_request_decision(
    data_dir: Path, req: PriorityRequest, decision: str, resume_date: Any, rule: str, now: datetime
) -> None:
    tasks_path = data_dir / "projects" / req.project / "TASKS.md"
    fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
    task = next((t for t in fm.tasks if t.id == req.task_id), None)
    if task is not None:
        if decision == "grant":
            task.priority = "p1"
            if task.reason_source != "owner":
                task.delay_reason, task.reason_source = None, None
            req.status = "granted"
        else:
            try:
                resume = datetime.fromisoformat(str(resume_date)).date().isoformat()
            except ValueError:
                resume = (now + timedelta(days=7)).date().isoformat()
            task.deferred_until = f"{resume}T09:00:00"
            if task.reason_source != "owner":
                task.delay_reason, task.reason_source = "priorities", "ai"
            req.status = "deferred"
        atomic_write_text(tasks_path, render_tasks_markdown(fm))
    req.note = rule
    _update_request(data_dir, req)
    what = "granted hours this week" if decision == "grant" else f"must wait until {task.deferred_until[:10] if task else resume_date}"
    log_portfolio_decision(data_dir, now, f"{req.project}/{req.task_id} {what} — rule: {rule}")
    log = data_dir / "projects" / req.project / "CHANGE_LOG.md"
    existing = log.read_text(encoding="utf-8") if log.exists() else "# Change Log\n\n"
    atomic_write_text(log, existing.rstrip("\n") + f"\n- {now.isoformat(timespec='minutes')} Portfolio Manager: {req.task_id} {what} (rule: {rule})\n")


def load_charter_proposals(data_dir: Path) -> dict[str, dict]:
    path = data_dir / "CHARTER_PROPOSALS.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def accept_charter_proposal(data_dir: Path, proposal_id: str, now: datetime) -> str:
    proposals = load_charter_proposals(data_dir)
    prop = proposals.pop(proposal_id, None)
    if prop is None:
        return "That proposal is no longer open."
    loaded = load_charter(data_dir)
    if loaded is None:
        return "There is no Charter yet."
    charter, body = loaded
    charter.conflict_rules.append(prop["rule"])
    save_charter(data_dir, charter, body.rstrip() + f"\n- Added {now.date().isoformat()}: {prop['rule']}\n", now)
    atomic_write_json(data_dir / "CHARTER_PROPOSALS.json", proposals)
    log_portfolio_decision(data_dir, now, f"Owner added a Charter rule: {prop['rule']}")
    return f"Added to the Charter: {prop['rule']}"


def charter_proposal_messages(data_dir: Path) -> list:
    from engine.telegram_ui import btn

    out = []
    for pid, prop in load_charter_proposals(data_dir).items():
        rows = [[btn("✅ Add rule", "chp_ok", pid), btn("❌ No", "chp_no", pid)]]
        out.append((f"Suggested Charter rule: {prop['rule']}\n(why: {prop['why']})", rows))
    return out


# --------------------------------------------------------------------------- interview


def _charter_call(cfg: PortfolioConfig, router: Any, state: Optional[PortfolioState], payload: dict) -> dict:
    resp = router.complete(
        role_cfg=role_for(cfg, "charter"),
        system_prompt=(PROMPTS_DIR / "charter.md").read_text(encoding="utf-8"),
        user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
        state=state,
        monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
    )
    return extract_json_object(resp.content)


def _projects_for_charter(data_dir: Path) -> list[dict]:
    out = []
    for p in list_project_configs(data_dir):
        desc_path = data_dir / "projects" / p.slug / "PROJECT.md"
        out.append(
            {"slug": p.slug, "name": p.display_name,
             "description": desc_path.read_text(encoding="utf-8")[:1500] if desc_path.exists() else None}
        )
    return out


def charter_start(data_dir: Path, cfg: PortfolioConfig, router: Any, state: Optional[PortfolioState]) -> list[str]:
    current = load_charter(data_dir)
    result = _charter_call(
        cfg, router, state,
        {"stage": "questions", "projects": _projects_for_charter(data_dir),
         "current_charter": current[0].model_dump(mode="json") if current else None},
    )
    return [str(q) for q in result.get("questions") or []][:5]


def charter_draft(
    data_dir: Path, cfg: PortfolioConfig, router: Any, state: Optional[PortfolioState],
    questions: list[str], answers: list[str], change_request: Optional[str] = None,
    previous: Optional[dict] = None,
) -> dict:
    current = load_charter(data_dir)
    draft = _charter_call(
        cfg, router, state,
        {"stage": "draft", "projects": _projects_for_charter(data_dir), "questions": questions,
         "answers": answers, "change_request": change_request, "previous_draft": previous,
         "current_charter": current[0].model_dump(mode="json") if current else None},
    )
    Charter.model_validate({k: v for k, v in draft.items() if k in Charter.model_fields})
    return draft


def charter_approve(data_dir: Path, draft: dict, now: datetime) -> None:
    from engine.state_store import git_commit_all

    charter = Charter.model_validate({k: v for k, v in draft.items() if k in Charter.model_fields})
    body = "# Portfolio Charter\n\n" + str(draft.get("summary_markdown") or "").strip() + "\n\n## Rules added from decisions\n"
    save_charter(data_dir, charter, body, now)
    log_portfolio_decision(data_dir, now, "Owner approved the Portfolio Charter")
    git_commit_all(data_dir, "Portfolio Charter approved")


def describe_charter_draft(draft: dict) -> str:
    lines = ["Portfolio Charter (draft)", ""]
    if draft.get("priorities"):
        lines.append("Priorities: " + " > ".join(draft["priorities"]))
    if draft.get("hours_per_project"):
        lines.append("Hours/week: " + ", ".join(f"{k} {v}h" for k, v in draft["hours_per_project"].items()))
    for label, key in (("Never slip", "never_slip"), ("May slip", "may_slip"), ("Conflicts", "conflict_rules")):
        for item in draft.get(key) or []:
            lines.append(f"{label}: {item}")
    return "\n".join(lines)


def telegram_charter_start(data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, router: Any) -> list:
    if router is None:
        return ["I need an AI model for the Charter interview, but none is configured."]
    questions = charter_start(data_dir, cfg, router, state)
    if not questions:
        draft = charter_draft(data_dir, cfg, router, state, [], [])
        return _charter_review(state, now, draft, [], [])
    state.awaiting_input = AwaitingInput(
        kind="charter_answer", data={"questions": questions},
        expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
    )
    return ["Let's agree your Portfolio Charter, so I can decide most things without asking you. "
            "Answer in one message:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))]


def _charter_review(state: PortfolioState, now: datetime, draft: dict, questions: list, answers: list) -> list:
    from engine.telegram_ui import btn

    token = secrets.token_hex(3)
    state.awaiting_input = AwaitingInput(
        kind="charter_review", data={"draft": draft, "questions": questions, "answers": answers, "token": token},
        expires_at=(now + timedelta(hours=48)).isoformat(timespec="seconds"),
    )
    rows = [[btn("✅ Use this Charter", "ch_ok", token), btn("✏️ Change something", "ch_chg", token)]]
    return [(describe_charter_draft(draft), rows)]


def handle_charter_text(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, pending: Any, text: str, router: Any
) -> tuple[list, dict]:
    if pending.kind == "charter_answer":
        questions = pending.data.get("questions", [])
        draft = charter_draft(data_dir, cfg, router, state, questions, [text])
        return _charter_review(state, now, draft, questions, [text]), {}
    # charter_change
    draft = charter_draft(
        data_dir, cfg, router, state, pending.data.get("questions", []), pending.data.get("answers", []),
        change_request=text, previous=pending.data.get("draft"),
    )
    return _charter_review(state, now, draft, pending.data.get("questions", []), pending.data.get("answers", [])), {}


def handle_charter_callback(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, parts: list[str]
) -> Optional[tuple[list, dict]]:
    action = parts[0]
    if action in ("ch_ok", "ch_chg") and len(parts) == 2:
        pending = state.awaiting_input
        if pending is None or pending.kind != "charter_review" or pending.data.get("token") != parts[1]:
            return ["That Charter draft is no longer open — send 'charter' to start again."], {}
        if action == "ch_ok":
            charter_approve(data_dir, pending.data["draft"], now)
            state.awaiting_input = None
            return ["Charter saved. From now on I decide what it covers and log every decision for your Sunday review."], {}
        state.awaiting_input = AwaitingInput(
            kind="charter_answer_change", data=pending.data,
            expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
        )
        return ["What should change in the Charter? Reply in your own words."], {}
    if action == "chp_ok" and len(parts) == 2:
        return [accept_charter_proposal(data_dir, parts[1], now)], {}
    if action == "chp_no" and len(parts) == 2:
        proposals = load_charter_proposals(data_dir)
        proposals.pop(parts[1], None)
        atomic_write_json(data_dir / "CHARTER_PROPOSALS.json", proposals)
        return ["OK, not added."], {}
    return None
