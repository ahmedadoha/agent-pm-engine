"""Zero-token hourly tick orchestrator."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from engine.llm_router import LLMRouter
from engine.runner import run_project_partner
from engine.scheduler import is_project_due
from engine.state_store import RunLock, list_project_configs, load_config, load_state, save_state
from engine.telegram_bot import TelegramClient, poll_and_apply_commands
from engine.telegram_ui import flush_queue, maybe_send_daily_digest, send_alerts, send_partner_result


@dataclass
class TickResult:
    due_projects: list[str] = field(default_factory=list)
    llm_calls_made: int = 0
    nudges_sent: int = 0
    nudges_queued: int = 0


CATCH_UP_AFTER_HOURS = 3.0


def _offline_hours(last_tick: Optional[str], now: datetime) -> float:
    if not last_tick:
        return 0.0
    try:
        last = datetime.fromisoformat(last_tick)
    except ValueError:
        return 0.0
    if last.tzinfo is None:
        last = last.replace(tzinfo=now.tzinfo)
    return max(0.0, (now - last).total_seconds() / 3600.0)


def _send_catch_up(data_dir, cfg, now, offline_hours: float, caught_up: list[str], client) -> None:
    """After the PC was asleep or off, say so once, instead of things silently running late (decision #10)."""
    if offline_hours < CATCH_UP_AFTER_HOURS:
        return
    from engine.telegram_ui import deliver

    state = load_state(data_dir, cfg.quiet_hours.timezone)
    did = f"caught up on: {', '.join(caught_up)}" if caught_up else "nothing was due in the meantime"
    deliver(
        data_dir, state, cfg, "engine",
        f"I was offline for about {offline_hours:.0f} hours (PC asleep or off); {did}.",
        now, client, counts_as_nudge=False,
    )


def _daily_governance(data_dir, state, cfg, now, router, client) -> None:
    """Once a day: the Portfolio Manager decides what the Charter covers (before the owner's digest)."""
    from engine.charter import charter_proposal_messages, load_charter, run_governance
    from engine.telegram_bot import is_quiet_hours

    today = now.date().isoformat()
    if state.last_governance_date == today or is_quiet_hours(cfg, now) or load_charter(data_dir) is None:
        return
    state.last_governance_date = today
    try:
        lines = run_governance(data_dir, cfg, state, router, now)
    except Exception as exc:  # never block the tick
        lines = [f"Portfolio Manager couldn't review pending items today: {exc}"]
    save_state(data_dir, state)
    from engine.telegram_ui import deliver

    if lines:
        deliver(data_dir, state, cfg, "portfolio", "Decided under your Charter today:\n" + "\n".join(f"• {l}" for l in lines),
                now, client, counts_as_nudge=False)
    for text, rows in charter_proposal_messages(data_dir):
        deliver(data_dir, state, cfg, "portfolio", text, now, client, buttons=rows, counts_as_nudge=False)


def run_hourly_tick(
    data_dir: Path,
    router: Optional[LLMRouter] = None,
    telegram_client: Optional[TelegramClient] = None,
    now: Optional[datetime] = None,
) -> TickResult:
    """
    Deterministic hourly check:
    1. Acquire run.lock
    2. Poll Telegram commands (persisting update_id immediately)
    3. Exit immediately with 0 LLM calls if no project is due
    4. Wake only due / messaged projects
    """
    with RunLock(data_dir):
        cfg = load_config(data_dir)
        tz = ZoneInfo(cfg.quiet_hours.timezone)
        current_now = now or datetime.now(tz)
        state = load_state(data_dir, cfg.quiet_hours.timezone)
        offline_hours = _offline_hours(state.last_hourly_tick, current_now)
        tg = telegram_client or TelegramClient()
        from engine.runner import with_usage_log

        active_router = with_usage_log(router or LLMRouter(), data_dir)

        wake_messages, _ = poll_and_apply_commands(
            data_dir=data_dir,
            state=state,
            cfg=cfg,
            now=current_now,
            client=tg,
            router=active_router,
        )
        flush_queue(data_dir, state, cfg, current_now, tg)
        _daily_governance(data_dir, state, cfg, current_now, active_router, tg)
        maybe_send_daily_digest(data_dir, state, cfg, current_now, tg)
        if state.outbox_alerts:
            send_alerts(data_dir, state, cfg, current_now, tg)

        due_slugs: list[str] = []
        for proj in list_project_configs(data_dir):
            if not proj.enabled:
                continue
            st = state.projects.get(proj.slug)
            if not st:
                continue
            if proj.slug in wake_messages or is_project_due(st, current_now):
                due_slugs.append(proj.slug)

        state.last_hourly_tick = current_now.isoformat(timespec="seconds")
        save_state(data_dir, state)

        if not due_slugs:
            _send_catch_up(data_dir, cfg, current_now, offline_hours, [], tg)
            return TickResult(due_projects=[], llm_calls_made=0)

        result = TickResult(due_projects=due_slugs)
        proj_cfgs = {p.slug: p for p in list_project_configs(data_dir)}
        for slug in due_slugs:
            partner_res = run_project_partner(
                data_dir=data_dir,
                slug=slug,
                router=active_router,
                now=current_now,
                user_message=wake_messages.get(slug),
            )
            if partner_res.status == "ok":
                result.llm_calls_made += 1
            if partner_res.strategic_alert:
                alert_state = load_state(data_dir, cfg.quiet_hours.timezone)
                alert_state.outbox_alerts.append({"project": slug, **partner_res.strategic_alert})
                send_alerts(data_dir, alert_state, cfg, current_now, tg)
            if partner_res.nudge_text or partner_res.decision_cards:
                fresh_state = load_state(data_dir, cfg.quiet_hours.timezone)
                sent, queued = send_partner_result(
                    data_dir, fresh_state, cfg, proj_cfgs[slug], partner_res, current_now, tg
                )
                result.nudges_sent += sent
                result.nudges_queued += queued
        _send_catch_up(data_dir, cfg, current_now, offline_hours, due_slugs, tg)
        return result
