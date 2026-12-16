"""Rich Telegram delivery and interaction (Step 2B).

* Drafts reach the phone: short text drafts in full, long ones as a preview + attached file, other
  files as a summary + attachment (idea #4). Per-project switch ``send_drafts_to_phone``.
* Buttons under a reminder: Useful · Redo · Done · Later (and optional delay reasons after Later).
* Weekly plan sent with "Approve plan" / "Change something" (idea #5).
* Decision cards when a critical task slips (design §3.4).
* One daily digest of changes waiting for approval, with "Approve all" (design §3.5).
* Plain language: messages that aren't commands are understood by a small, free model chain and
  confirmed with Yes / No before anything happens (idea #9).
"""

from __future__ import annotations

import difflib
import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, Union

from engine.schemas import (
    AwaitingInput,
    PendingIntent,
    PortfolioConfig,
    PortfolioState,
    QueuedNotification,
    atomic_write_text,
)
from engine.state_store import git_commit_all, list_project_configs, save_state

Buttons = list[list[dict[str, str]]]
Outgoing = Union[str, tuple[str, Buttons]]

DRAFT_INLINE_LIMIT = 3000
PREVIEW_CHARS = 700
PREVIEW_SUFFIXES = {".md", ".txt", ".markdown"}
MAX_ATTACH_BYTES = 5_000_000

CARD_OPTIONS = [
    ("hours", "Add hours this week"),
    ("parallel", "Run something in parallel"),
    ("scope", "Cut scope"),
    ("move", "Move the milestone"),
    ("accept", "Accept the risk"),
]
REASON_BUTTONS = [
    ("no_time", "No time"),
    ("priorities", "Other priorities"),
    ("blocked", "Blocked"),
    ("unclear", "Unclear"),
    ("not_important", "Not important"),
]


def btn(text: str, *parts: str) -> dict[str, str]:
    return {"text": text, "callback_data": "|".join(parts)[:64]}


def task_buttons(slug: str, task_id: str) -> Buttons:
    return [
        [btn("👍 Useful", "fb_u", slug, task_id), btn("🔁 Redo", "fb_r", slug, task_id)],
        [btn("✅ Done", "done", task_id), btn("⏰ Later", "later", task_id)],
    ]


# --------------------------------------------------------------------------- delivery


def deliver(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    slug: str,
    text: str,
    now: datetime,
    client: Any,
    *,
    buttons: Optional[Buttons] = None,
    document: Optional[Path] = None,
    urgent: bool = False,
    counts_as_nudge: bool = True,
) -> bool:
    """Commit locally first, then send (or queue during quiet hours / over the daily cap)."""
    from engine.telegram_bot import is_quiet_hours

    quiet = is_quiet_hours(cfg, now)
    over_cap = counts_as_nudge and state.daily_counters.nudges_sent >= cfg.notifications.max_daily_nudges
    if (quiet and not urgent) or over_cap or not client.configured:
        state.queued_notifications.append(
            QueuedNotification(
                project=slug,
                text=text,
                created_at=now.isoformat(timespec="seconds"),
                buttons=buttons or [],
                document=str(document) if document else None,
            )
        )
        brief_path = data_dir / "DAILY_BRIEF.md"
        existing = brief_path.read_text(encoding="utf-8") if brief_path.exists() else "# Daily Brief Queue\n"
        first_line = text.splitlines()[0] if text else ""
        atomic_write_text(brief_path, existing.rstrip() + f"\n- **[{slug}]** ({now.strftime('%H:%M')}): {first_line}\n")
        save_state(data_dir, state)
        git_commit_all(data_dir, f"Queue notification for {slug}")
        return False

    save_state(data_dir, state)
    git_commit_all(data_dir, f"Commit before Telegram send ({slug})")
    sent = client.send_rich(f"[{slug}] {text}", buttons)
    if sent and document is not None and document.exists():
        client.send_document(document, caption=f"[{slug}] {document.name}")
    if sent and counts_as_nudge:
        state.daily_counters.nudges_sent += 1
        save_state(data_dir, state)
    return sent


def flush_queue(data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, client: Any) -> int:
    """Morning brief: plain queued lines in one message; messages with buttons/files sent one by one."""
    from engine.telegram_bot import is_quiet_hours

    if not state.queued_notifications or is_quiet_hours(cfg, now) or not client.configured:
        return 0
    plain = [q for q in state.queued_notifications if not q.buttons and not q.document]
    rich = [q for q in state.queued_notifications if q.buttons or q.document]
    save_state(data_dir, state)
    git_commit_all(data_dir, "Commit before morning brief flush")
    sent_count = 0
    if plain:
        summary = "Morning Brief (queued updates):\n" + "\n".join(f"- [{q.project}] {q.text}" for q in plain)
        if client.send_message(summary):
            sent_count += len(plain)
            for q in plain:
                state.queued_notifications.remove(q)
    for q in rich:
        if client.send_rich(f"[{q.project}] {q.text}", q.buttons or None):
            if q.document and Path(q.document).exists():
                client.send_document(Path(q.document), caption=f"[{q.project}] {Path(q.document).name}")
            state.queued_notifications.remove(q)
            sent_count += 1
    save_state(data_dir, state)
    return sent_count


def draft_message(nudge_text: str, artifact_path: Optional[Path]) -> tuple[str, Optional[Path]]:
    """Show the draft if it fits a phone, otherwise preview / summarise it and attach the file."""
    if artifact_path is None or not artifact_path.exists():
        return nudge_text, None
    raw = artifact_path.read_bytes()
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        content = None
    small_enough = len(raw) <= MAX_ATTACH_BYTES
    if content is not None and artifact_path.suffix.lower() in PREVIEW_SUFFIXES:
        if len(content) <= DRAFT_INLINE_LIMIT:
            return f"{nudge_text}\n\n{content.strip()}", None
        preview = content[:PREVIEW_CHARS].rstrip()
        return f"{nudge_text}\n\nPreview:\n{preview}…\n(full draft attached)", artifact_path if small_enough else None
    note = (
        f"\n\nPrepared {artifact_path.name} — not suited to a phone preview"
        + (", attached for when you're at the PC." if small_enough else "; open it on the PC.")
    )
    return nudge_text + note, artifact_path if small_enough else None


def send_partner_result(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    proj_cfg: Any,
    result: Any,
    now: datetime,
    client: Any,
) -> tuple[int, int]:
    """Send a partner run's reminder (with draft and buttons) and its decision cards. Returns (sent, queued)."""
    sent = queued = 0
    if result.nudge_text:
        text, doc = result.nudge_text, None
        if proj_cfg.send_drafts_to_phone and result.artifact_path:
            text, doc = draft_message(result.nudge_text, Path(result.artifact_path))
        buttons = task_buttons(result.slug, result.nudge_task_id) if result.nudge_task_id else None
        ok = deliver(
            data_dir, state, cfg, result.slug, text, now, client,
            buttons=buttons, document=doc, urgent=(result.status == "missing_path"),
        )
        sent, queued = (sent + 1, queued) if ok else (sent, queued + 1)
    for card in getattr(result, "decision_cards", []) or []:
        rows = [[btn(label, "card", result.slug, card["task_id"], key)] for key, label in CARD_OPTIONS]
        ok = deliver(data_dir, state, cfg, result.slug, card["text"], now, client, buttons=rows, counts_as_nudge=False)
        sent, queued = (sent + 1, queued) if ok else (sent, queued + 1)
    return sent, queued


def send_weekly_plan(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, weekly_path: Path, now: datetime, client: Any
) -> bool:
    summary = state.last_weekly_summary.strip()
    if not summary and weekly_path.exists():
        summary = "\n".join(weekly_path.read_text(encoding="utf-8").splitlines()[:15])
    rows = [[btn("✅ Approve plan", "plan_ok"), btn("✏️ Change something", "plan_chg")]]
    return deliver(
        data_dir, state, cfg, "portfolio", f"Weekly plan\n\n{summary}", now, client,
        buttons=rows, document=weekly_path, counts_as_nudge=False,
    )


def maybe_send_daily_digest(data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, client: Any) -> bool:
    """Once a day (outside quiet hours): one message with every change waiting for approval."""
    from engine.change_control import describe_change, load_pending
    from engine.telegram_bot import is_quiet_hours

    today = now.date().isoformat()
    if state.last_digest_date == today or is_quiet_hours(cfg, now) or not client.configured:
        return False
    changes = [c for p in list_project_configs(data_dir) for c in load_pending(data_dir, p.slug).changes]
    state.last_digest_date = today
    if not changes:
        save_state(data_dir, state)
        return False
    lines = [f"{len(changes)} change(s) waiting for your approval:"] + [f"• {describe_change(c)}" for c in changes[:10]]
    rows: Buttons = [[btn(f"✅ {c.id}", "apr", c.id), btn(f"❌ {c.id}", "rej", c.id)] for c in changes[:6]]
    rows.append([btn("✅ Approve all", "apr_all")])
    return deliver(data_dir, state, cfg, "digest", "\n".join(lines), now, client, buttons=rows, counts_as_nudge=False)


# --------------------------------------------------------------------------- callbacks


def log_feedback(data_dir: Path, slug: str, task_id: str, verdict: str, now: datetime, note: str = "") -> None:
    """Feedback log per project (feeds the weekly owner-preferences update, idea #11)."""
    path = data_dir / "projects" / slug / "FEEDBACK_LOG.jsonl"
    if not path.parent.exists():
        return
    entry = {"at": now.isoformat(timespec="seconds"), "task_id": task_id, "verdict": verdict, "note": note}
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    atomic_write_text(path, existing + json.dumps(entry, ensure_ascii=False) + "\n")


def _log_decision(data_dir: Path, slug: str, now: datetime, line: str) -> None:
    path = data_dir / "projects" / slug / "DECISIONS_RISKS.md"
    if not path.parent.exists():
        return
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Decisions & Risks\n"
    atomic_write_text(path, existing.rstrip() + f"\n- {now.isoformat(timespec='minutes')} {line}\n")


def _await(state: PortfolioState, kind: str, now: datetime, minutes: int = 60, **kw: Any) -> None:
    state.awaiting_input = AwaitingInput(
        kind=kind, expires_at=(now + timedelta(minutes=minutes)).isoformat(timespec="seconds"), **kw
    )


def handle_callback(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    data: str,
    apply_text: Callable[[str], None],
) -> tuple[list[Outgoing], dict[str, str]]:
    """Handle a button tap. apply_text runs a confirmed command through the normal command path."""
    from engine.owner_actions import decide_change, defer_task, list_pending_changes, mark_task_done, set_task_label

    parts = data.split("|")
    action = parts[0]
    out: list[Outgoing] = []
    wake: dict[str, str] = {}

    if action == "fb_u" and len(parts) == 3:
        log_feedback(data_dir, parts[1], parts[2], "useful", now)
        out.append(f"Noted: the draft for {parts[2]} was useful.")
    elif action == "fb_r" and len(parts) == 3:
        log_feedback(data_dir, parts[1], parts[2], "redo", now)
        wake[parts[1]] = f"Owner tapped Redo on the prepared draft for {parts[2]}. Make a new, better version."
        _await(state, "redo_note", now, minutes=30, slug=parts[1], task_id=parts[2])
        out.append(f"Making a new version of the {parts[2]} draft. Optional: reply with a few words on what to change.")
    elif action == "done" and len(parts) == 2:
        out.append(mark_task_done(data_dir, parts[1], now, cfg=cfg, state=state)[1])
    elif action == "later" and len(parts) == 2:
        msg = defer_task(data_dir, cfg, state, parts[1], now, days=1)
        rows = [[btn(label, "rsn", parts[1], key)] for key, label in REASON_BUTTONS]
        out.append((msg + "\n\nOptional — why? (one tap, or just ignore this)", rows))
    elif action == "rsn" and len(parts) == 3:
        if parts[2] == "blocked":
            out.append(set_task_label(data_dir, parts[1], now, blocker_text="", cfg=cfg, state=state))
            _await(state, "blocker_text", now, task_id=parts[1])
            out.append("What is it waiting for, and until when? (e.g. 'music from Sam until Friday') — optional.")
        else:
            out.append(set_task_label(data_dir, parts[1], now, reason=parts[2], cfg=cfg, state=state))
    elif action == "card" and len(parts) == 4:
        slug, task_id, option = parts[1], parts[2], parts[3]
        label = dict(CARD_OPTIONS).get(option, option)
        _log_decision(data_dir, slug, now, f"Owner decision on slipping {task_id}: {label}")
        wake[slug] = (
            f"Owner's decision on the slip of {task_id}: '{label}'. Act on it now "
            "(e.g. propose the new milestone date, the scope cut, or which task runs in parallel)."
        )
        _await(state, "card_reason", now, slug=slug, task_id=task_id, data={"option": label})
        out.append(f"Decision logged for {task_id}: {label}. Optional: reply with a one-line reason.")
    elif action == "sa" and len(parts) == 2:
        wake[parts[1]] = (
            "The owner wants to discuss your latest strategic note. Explain it simply, with the evidence, "
            "and propose 2-3 concrete options."
        )
        out.append(f"OK — {parts[1]}'s manager will explain the note and the options at its next check-in.")
    elif action == "plan_ok":
        _log_decision_portfolio(data_dir, now, "Owner approved the weekly plan")
        out.append("Weekly plan approved.")
    elif action == "plan_chg":
        _await(state, "plan_change", now, minutes=180)
        out.append("What should change in the plan? Reply in your own words (e.g. 'more hours for the video series').")
    elif action in ("apr", "rej") and len(parts) == 2:
        out.append(decide_change(data_dir, parts[1], approve=action == "apr", now=now, cfg=cfg, state=state))
    elif action == "apr_all":
        from engine.change_control import load_pending

        results = []
        for proj in list_project_configs(data_dir):
            for change in list(load_pending(data_dir, proj.slug).changes):
                results.append(decide_change(data_dir, change.id, approve=True, now=now, cfg=cfg, state=state))
        out.append("\n".join(results) if results else "Nothing was waiting.")
        remaining = list_pending_changes(data_dir)
        if remaining:
            out.append(f"{len(remaining)} still waiting (changed since proposed).")
    elif action == "nl_y" and len(parts) == 2:
        intent = state.pending_intents.pop(parts[1], None)
        if intent is None or datetime.fromisoformat(intent.expires_at) < now:
            out.append("That suggestion expired — please send it again.")
        else:
            apply_text(intent.command)
    elif action == "nl_n" and len(parts) == 2:
        state.pending_intents.pop(parts[1], None)
        out.append("OK, nothing done. You can rephrase, or send 'help' for shortcuts.")
    else:
        extra = handle_extra_callback(data_dir, state, cfg, now, parts)
        if extra is None:
            out.append("That button is no longer valid.")
        else:
            out.extend(extra[0])
            wake.update(extra[1])
    return out, wake


def handle_extra_callback(
    data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, parts: list[str]
) -> Optional[tuple[list[Outgoing], dict[str, str]]]:
    """Hook for later steps (onboarding, charter). Returns None if the button is unknown."""
    try:
        from engine.onboarding import handle_onboarding_callback
    except ImportError:
        return None
    return handle_onboarding_callback(data_dir, state, cfg, now, parts)


def _log_decision_portfolio(data_dir: Path, now: datetime, line: str) -> None:
    path = data_dir / "PORTFOLIO_DECISIONS.md"
    existing = path.read_text(encoding="utf-8") if path.exists() else "# Portfolio Decisions\n"
    atomic_write_text(path, existing.rstrip() + f"\n- {now.isoformat(timespec='minutes')} {line}\n")


# --------------------------------------------------------------------------- free text

INTENT_PROMPT = """You turn the owner's Telegram message into ONE command for a personal project-management bot.
Commands (use exact syntax; task IDs and project slugs from the context only):
- done <TASK> [<hours>h]
- later <TASK> [<N>d] [reason]
- blocked <TASK> <what it waits for> [until <YYYY-MM-DD|Nd>]
- unblocked <TASK>
- reason <TASK> no_time|priorities|putting_off|unclear|not_important
- deep <TASK> / normal <TASK>
- add <PROJECT> <task title>
- snooze <PROJECT> <N>d
- status / changes / help
- @<PROJECT> <message>   (pass information or a request to that project's manager)
- note <PROJECT> <text or link>   (evidence / context for the project, no reply needed)
- charter                (agree or update the Portfolio Charter)
- new project            (start a new project)
Return ONLY JSON: {"command": "<command or null>", "confidence": 0.0-1.0}.
Use null if the message doesn't match anything. Never invent IDs."""


def _context_for_intent(data_dir: Path) -> dict[str, Any]:
    from engine.schemas import TasksFrontmatter, load_validated_frontmatter

    projects = []
    for proj in list_project_configs(data_dir):
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        tasks = []
        if tasks_path.exists():
            fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
            tasks = [{"id": t.id, "title": t.title} for t in fm.tasks if t.is_active][:30]
        projects.append({"slug": proj.slug, "name": proj.display_name, "open_tasks": tasks})
    return {"projects": projects}


def did_you_mean(text: str) -> str:
    words = ["done", "later", "blocked", "unblocked", "reason", "deep", "normal", "add", "status",
             "changes", "approve", "reject", "snooze", "pause", "kill", "help", "new project"]
    first = text.strip().split(" ")[0].lower() if text.strip() else ""
    close = difflib.get_close_matches(first, words, n=1, cutoff=0.6)
    hint = f" Did you mean '{close[0]}'?" if close else ""
    return f"I didn't understand that.{hint} Send 'help' for shortcuts."


def handle_free_text(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    text: str,
    router: Any,
    client: Any,
) -> tuple[list[Outgoing], dict[str, str]]:
    """Text that isn't a command: answer a pending question, or understand it and ask to confirm."""
    from engine.extract import extract_json_lenient
    from engine.owner_actions import set_task_label
    from engine.telegram_bot import parse_telegram_command

    out: list[Outgoing] = []
    wake: dict[str, str] = {}
    pending = state.awaiting_input
    if pending is not None and datetime.fromisoformat(pending.expires_at) >= now:
        state.awaiting_input = None
        if pending.kind == "plan_change":
            from engine.runner import run_portfolio_review

            weekly_path = run_portfolio_review(data_dir, router=router, now=now, owner_instruction=text, state=state)
            _log_decision_portfolio(data_dir, now, f"Owner asked to change the weekly plan: {text}")
            send_weekly_plan(data_dir, state, cfg, weekly_path, now, client)
            out.append("Plan updated — the new version is above.")
            return out, wake
        if pending.kind == "card_reason" and pending.slug:
            _log_decision(data_dir, pending.slug, now, f"Reason for '{pending.data.get('option')}' on {pending.task_id}: {text}")
            out.append("Reason noted.")
            return out, wake
        if pending.kind == "redo_note" and pending.slug:
            log_feedback(data_dir, pending.slug, pending.task_id or "", "redo_note", now, note=text)
            wake[pending.slug] = f"Owner's note for the redo of {pending.task_id}: {text}"
            out.append("Thanks — passed on for the new version.")
            return out, wake
        if pending.kind == "blocker_text" and pending.task_id:
            what, until = text, None
            if " until " in text.lower():
                idx = text.lower().rindex(" until ")
                what, until = text[:idx], text[idx + 7 :].strip()
            out.append(set_task_label(data_dir, pending.task_id, now, blocker_text=what, until=until, cfg=cfg, state=state))
            return out, wake
        try:
            from engine.onboarding import handle_onboarding_text

            handled = handle_onboarding_text(data_dir, state, cfg, now, pending, text, router, client)
        except ImportError:
            handled = None
        if handled is not None:
            return handled
        state.awaiting_input = pending  # not an answer to this question: keep waiting for it

    if router is None:
        out.append(did_you_mean(text))
        return out, wake
    try:
        resp = router.complete_chain(
            cfg.models.quick_chain,
            INTENT_PROMPT,
            json.dumps({"message": text, **_context_for_intent(data_dir)}, ensure_ascii=False),
            state=state,
            monthly_budget_cap=cfg.models.monthly_budget_usd_cap,
        )
        parsed = extract_json_lenient(resp.content)
    except Exception:
        out.append(did_you_mean(text))
        return out, wake
    command = (parsed or {}).get("command")
    if not command or parse_telegram_command(str(command)).kind == "unknown":
        out.append(did_you_mean(text))
        return out, wake
    token = secrets.token_hex(3)
    state.pending_intents[token] = PendingIntent(
        command=str(command),
        original=text[:300],
        created_at=now.isoformat(timespec="seconds"),
        expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
    )
    rows = [[btn("✅ Yes", "nl_y", token), btn("❌ No", "nl_n", token)]]
    out.append((f"Did you mean: {command} ?", rows))
    return out, wake


def send_alerts(data_dir: Path, state: PortfolioState, cfg: PortfolioConfig, now: datetime, client: Any) -> int:
    """Strategic alerts: one or two lines with evidence and confidence, and a Discuss button."""
    sent = 0
    remaining = []
    for alert in state.outbox_alerts:
        slug = str(alert.get("project") or "portfolio")
        conf = alert.get("confidence")
        conf_txt = f" (confidence {conf:.0%})" if isinstance(conf, (int, float)) else ""
        icon = "🔴" if alert.get("level") == "high" else "🟡"
        text = f"{icon} Strategic note: {alert.get('message', '')}{conf_txt}"
        if alert.get("evidence"):
            text += f"\nBased on: {alert['evidence']}"
        rows = [[btn("💬 Discuss", "sa", slug)]] if not alert.get("internal") else None
        if deliver(data_dir, state, cfg, slug, text, now, client, buttons=rows, counts_as_nudge=False):
            sent += 1
        elif not client.configured:
            remaining.append(alert)
    state.outbox_alerts = remaining
    save_state(data_dir, state)
    return sent

