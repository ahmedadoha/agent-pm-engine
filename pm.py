"""Main CLI entry point for Agent PM Engine (`pm.py`)."""

from __future__ import annotations

import argparse
import sys

from engine.control_room import add_project, format_status_table, init_control_room, load_dotenv_into_env
from engine.doctor import run_doctor
from engine.runner import run_portfolio_review, run_project_partner
from engine.state_store import RunLock, resolve_data_dir
from engine.tick import run_hourly_tick
from engine.win_scheduler import manage_windows_schedule


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pm.py", description="Agent PM Engine CLI")
    parser.add_argument("--data-dir", help="Path to PM_Data Control Room (default: C:\\AI-Studio\\PM_Data)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize local PM_Data Control Room")
    p_init.add_argument("--data-dir", dest="init_data_dir", help="Target PM_Data directory")

    p_add = sub.add_parser("add", help="Register an external project (strictly Read-Only)")
    p_add.add_argument("slug", help="Short lowercase project ID (e.g. spielnova)")
    p_add.add_argument("--path", required=True, help="External project folder path")
    p_add.add_argument("--name", help="Display name")
    p_add.add_argument("--pace", default="3d", help="Check-in pace (e.g. 1d, 3d, 7d)")
    p_add.add_argument("--snooze-until", help="Optional initial snooze date (YYYY-MM-DD)")
    p_add.add_argument("--dropbox", help="Optional explicit _agent_drafts drop-box path")

    sub.add_parser("status", help="Show all registered projects and next check-ins")

    p_run = sub.add_parser("run", help="Manually run one Project Partner check-in")
    p_run.add_argument("--project", required=True, help="Project slug")
    p_run.add_argument("--strategic", action="store_true", help="Use weekly strategic challenger prompt/model")

    sub.add_parser("portfolio-review", help="Run Portfolio Manager across all projects")
    sub.add_parser("changes", help="List task changes waiting for your approval")
    p_approve = sub.add_parser("approve", help="Approve a waiting task change")
    p_approve.add_argument("change_id", help="Change ID, e.g. C3F2A1")
    p_reject = sub.add_parser("reject", help="Reject a waiting task change")
    p_reject.add_argument("change_id", help="Change ID, e.g. C3F2A1")
    sub.add_parser("tick", help="Run hourly zero-token check (wakes only due projects)")
    sub.add_parser("doctor", help="Verify dependencies, Git health, LLM adapters, paths, and Telegram")

    p_sched = sub.add_parser("schedule", help="Manage Windows Task Scheduler tasks")
    group = p_sched.add_mutually_exclusive_group(required=True)
    group.add_argument("--enable", action="store_true", help="Register hourly, logon, and weekly tasks")
    group.add_argument("--disable", action="store_true", help="Remove registered Agent PM tasks")
    group.add_argument("--status", action="store_true", help="Show status of Agent PM tasks")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    explicit_dir = getattr(args, "init_data_dir", None) or args.data_dir
    data_dir = resolve_data_dir(explicit_dir)

    if args.command == "init":
        created = init_control_room(data_dir)
        print(f"Control Room initialized at {created}")
        return 0

    load_dotenv_into_env(data_dir)

    if args.command == "add":
        proj = add_project(
            data_dir=data_dir,
            slug=args.slug,
            target_dir=args.path,
            display_name=args.name,
            pace=args.pace,
            snooze_until=args.snooze_until,
            dropbox=args.dropbox,
        )
        print(f"Registered '{proj.slug}' -> {proj.target_dir} (write_scope={proj.write_scope or 'ready_for_review/'})")
        return 0

    if args.command == "status":
        print(format_status_table(data_dir))
        return 0

    if args.command == "run":
        with RunLock(data_dir):
            res = run_project_partner(data_dir, args.project, strategic=args.strategic)
        print(f"[{res.slug}] status={res.status} next_check={res.next_check}")
        if res.artifact_path:
            print(f"Prepared draft: {res.artifact_path}")
        for line in res.applied_changes:
            print(f"Applied: {line}")
        for line in res.queued_changes:
            print(f"Waiting for approval: {line}")
        for line in res.schedule_warnings:
            print(f"Schedule warning: {line}")
        if res.nudge_blocked_reason:
            print(f"Gate notice: {res.nudge_blocked_reason}")
        elif res.nudge_text:
            print(f"Prepared nudge: {res.nudge_text}")
        return 0

    if args.command == "portfolio-review":
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from engine.state_store import load_config, load_state
        from engine.telegram_bot import TelegramClient
        from engine.telegram_ui import send_weekly_plan

        with RunLock(data_dir):
            weekly_path = run_portfolio_review(data_dir)
            cfg = load_config(data_dir)
            state = load_state(data_dir, cfg.quiet_hours.timezone)
            sent = send_weekly_plan(
                data_dir, state, cfg, weekly_path, datetime.now(ZoneInfo(cfg.quiet_hours.timezone)), TelegramClient()
            )
        print(f"Updated {weekly_path}" + (" and sent it to Telegram" if sent else " (queued for Telegram)"))
        return 0

    if args.command in ("changes", "approve", "reject"):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from engine.owner_actions import decide_change, list_pending_changes
        from engine.state_store import git_commit_all, load_config

        if args.command == "changes":
            lines = list_pending_changes(data_dir)
            print("\n".join(lines) if lines else "No changes waiting for approval.")
            return 0
        now = datetime.now(ZoneInfo(load_config(data_dir).quiet_hours.timezone))
        with RunLock(data_dir):
            msg = decide_change(data_dir, args.change_id, approve=args.command == "approve", now=now)
            git_commit_all(data_dir, f"Owner {args.command}: {args.change_id}")
        print(msg)
        return 0

    if args.command == "tick":
        res = run_hourly_tick(data_dir)
        if not res.due_projects:
            print("Tick: 0 projects due (0 LLM tokens used).")
        else:
            print(
                f"Tick: woke {res.due_projects} | llm_calls={res.llm_calls_made} "
                f"| sent={res.nudges_sent} | queued={res.nudges_queued}"
            )
        return 0

    if args.command == "doctor":
        ok, report_lines = run_doctor(data_dir)
        for line in report_lines:
            print(line)
        return 0 if ok else 1

    if args.command == "schedule":
        action = "enable" if args.enable else ("disable" if args.disable else "status")
        print(manage_windows_schedule(action, data_dir))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
