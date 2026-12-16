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

    p_new = sub.add_parser(
        "new-project",
        help="Start a project from a freestyle brief (interview, then approve). Also usable step by step by coding agents.",
    )
    p_new.add_argument("--brief", help="Text file with your freestyle project description")
    p_new.add_argument("--path", help="Optional: the project's real folder (read-only for agents)")
    p_new.add_argument("--slug", help="Optional short project ID")
    p_new.add_argument("--session", help="Continue an onboarding session (non-interactive mode)")
    p_new.add_argument("--answers", help="File with your answers to the questions (non-interactive mode)")
    p_new.add_argument("--change", help="File describing what to change in the draft (non-interactive mode)")
    p_new.add_argument("--approve", action="store_true", help="Create the project from the reviewed draft")
    p_new.add_argument("--non-interactive", action="store_true", help="Print the next step and exit (for coding agents)")

    p_rm = sub.add_parser("remove", help="Stop managing a project (archived; your real folder is never touched)")
    p_rm.add_argument("slug")
    p_ren = sub.add_parser("rename", help="Rename a project's ID and/or display name")
    p_ren.add_argument("slug")
    p_ren.add_argument("new_slug")
    p_ren.add_argument("--name", help="New display name")
    p_path = sub.add_parser("set-path", help="Point a project at its real folder")
    p_path.add_argument("slug")
    p_path.add_argument("path")
    p_edit = sub.add_parser("edit", help="Open a project's Control Room folder (brief, plan, tasks)")
    p_edit.add_argument("slug")

    p_run = sub.add_parser("run", help="Manually run one Project Partner check-in")
    p_run.add_argument("--project", required=True, help="Project slug")
    p_run.add_argument("--strategic", action="store_true", help="Use weekly strategic challenger prompt/model")

    sub.add_parser("portfolio-review", help="Run Portfolio Manager across all projects")
    sub.add_parser("changes", help="List task changes waiting for your approval")
    sub.add_parser("charter", help="Agree or update the Portfolio Charter with the Portfolio Manager (interview)")
    p_approve = sub.add_parser("approve", help="Approve a waiting task change")
    p_approve.add_argument("change_id", help="Change ID, e.g. C3F2A1")
    p_reject = sub.add_parser("reject", help="Reject a waiting task change")
    p_reject.add_argument("change_id", help="Change ID, e.g. C3F2A1")
    sub.add_parser("tick", help="Run hourly zero-token check (wakes only due projects)")
    sub.add_parser("doctor", help="Verify dependencies, Git health, LLM adapters, paths, and Telegram")

    p_sched = sub.add_parser("schedule", help="Manage automatic runs (Windows Task Scheduler, or crontab on macOS/Linux)")
    group = p_sched.add_mutually_exclusive_group(required=True)
    group.add_argument("--enable", action="store_true", help="Register hourly, logon, and weekly tasks")
    group.add_argument("--disable", action="store_true", help="Remove registered Agent PM tasks")
    group.add_argument("--status", action="store_true", help="Show status of Agent PM tasks")
    return parser


def _cmd_new_project(args, data_dir) -> int:
    """Interactive in a terminal; step by step (--non-interactive / --session) for coding agents."""
    from datetime import datetime
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from engine.llm_router import LLMRouter
    from engine.onboarding import (
        answer_session,
        approve_session,
        describe_draft,
        load_session,
        revise_session,
        start_session,
    )
    from engine.state_store import load_config

    cfg = load_config(data_dir)
    now = datetime.now(ZoneInfo(cfg.quiet_hours.timezone))
    router = LLMRouter(usage_log=data_dir / "USAGE_LOG.jsonl")

    def show(session) -> None:
        if session.status == "questions":
            print(f"SESSION {session.id} — questions (answer them, then run with --session {session.id} --answers <file>):")
            for i, q in enumerate(session.questions, 1):
                print(f"  {i}. {q}")
        elif session.status == "review":
            print(describe_draft(session))
            print(f"\nSESSION {session.id} — approve with --session {session.id} --approve, or change with --change <file>.")
        else:
            print(f"SESSION {session.id} is done (project '{session.slug}').")

    with RunLock(data_dir):
        if args.session:
            if args.approve:
                slug = approve_session(data_dir, args.session, now)
                print(f"Project '{slug}' created.")
                return 0
            if args.answers:
                show(answer_session(data_dir, cfg, router, args.session, Path(args.answers).read_text(encoding="utf-8")))
                return 0
            if args.change:
                show(revise_session(data_dir, cfg, router, args.session, Path(args.change).read_text(encoding="utf-8")))
                return 0
            show(load_session(data_dir, args.session))
            return 0

        if args.brief:
            brief = Path(args.brief).read_text(encoding="utf-8")
        elif args.non_interactive:
            print("Provide --brief <file> with the freestyle project description.")
            return 1
        else:
            print("Describe the project in your own words. Finish with an empty line:")
            lines = []
            while True:
                line = input()
                if not line.strip():
                    break
                lines.append(line)
            brief = "\n".join(lines)
        session = start_session(data_dir, cfg, router, brief, now, target_dir=args.path, slug=args.slug)
        if args.non_interactive:
            show(session)
            return 0
        while session.status == "questions":
            show(session)
            session = answer_session(data_dir, cfg, router, session.id, input("Your answers: "))
        while True:
            show(session)
            choice = input("Create this project? [y = yes / or type what to change]: ").strip()
            if choice.lower() in ("y", "yes"):
                print(f"Project '{approve_session(data_dir, session.id, now)}' created.")
                return 0
            session = revise_session(data_dir, cfg, router, session.id, choice)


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

    if args.command == "new-project":
        return _cmd_new_project(args, data_dir)

    if args.command in ("remove", "rename", "set-path", "edit"):
        from engine.control_room import remove_project, rename_project, set_project_path

        with RunLock(data_dir):
            if args.command == "remove":
                print(f"Stopped managing '{args.slug}'. Archived to {remove_project(data_dir, args.slug)}")
            elif args.command == "rename":
                proj = rename_project(data_dir, args.slug, args.new_slug, args.name)
                print(f"Renamed to '{proj.slug}' ({proj.display_name}).")
            elif args.command == "set-path":
                proj = set_project_path(data_dir, args.slug, args.path)
                print(f"'{proj.slug}' now reads {proj.target_dir}")
            else:
                folder = data_dir / "projects" / args.slug
                if not folder.exists():
                    print(f"Project '{args.slug}' not found.")
                    return 1
                import os

                if hasattr(os, "startfile"):
                    os.startfile(str(folder))  # type: ignore[attr-defined]
                print(f"Project files: {folder} (BRIEF.md, PROJECT.md, PLAN.md, TASKS.md)")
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
            from engine.telegram_ui import send_alerts

            tg = TelegramClient()
            now = datetime.now(ZoneInfo(cfg.quiet_hours.timezone))
            sent = send_weekly_plan(data_dir, state, cfg, weekly_path, now, tg)
            if state.outbox_alerts:
                send_alerts(data_dir, state, cfg, now, tg)
        print(f"Updated {weekly_path}" + (" and sent it to Telegram" if sent else " (queued for Telegram)"))
        return 0

    if args.command == "charter":
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from engine.charter import charter_approve, charter_draft, charter_start, describe_charter_draft
        from engine.llm_router import LLMRouter
        from engine.state_store import load_config

        cfg = load_config(data_dir)
        router = LLMRouter(usage_log=data_dir / "USAGE_LOG.jsonl")
        with RunLock(data_dir):
            questions = charter_start(data_dir, cfg, router, None)
            answers = []
            if questions:
                print("Portfolio Manager questions:")
                for i, q in enumerate(questions, 1):
                    print(f"  {i}. {q}")
                answers = [input("Your answers: ")]
            draft = charter_draft(data_dir, cfg, router, None, questions, answers)
            while True:
                print(describe_charter_draft(draft))
                choice = input("Use this Charter? [y = yes / or type what to change]: ").strip()
                if choice.lower() in ("y", "yes"):
                    charter_approve(data_dir, draft, datetime.now(ZoneInfo(cfg.quiet_hours.timezone)))
                    print(f"Saved {data_dir / 'CHARTER.md'}")
                    return 0
                draft = charter_draft(data_dir, cfg, router, None, questions, answers, change_request=choice, previous=draft)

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
        import os

        if os.name == "nt":
            print(manage_windows_schedule(action, data_dir))
        else:
            from engine.cron_scheduler import manage_cron_schedule

            print(manage_cron_schedule(action, data_dir))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
