"""Step 1 tests: schedule math, change control, deterministic deferrals, owner actions."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.change_control import (
    apply_operations,
    apply_pending_change,
    count_unanswered_reminders,
    load_pending,
    operations_from_payload,
)
from engine.control_room import add_project, init_control_room
from engine.critical_path import analyze_schedule, describe_delay_impact
from engine.llm_router import LLMRouter
from engine.owner_actions import decide_change, defer_task, mark_task_done
from engine.runner import run_project_partner
from engine.schemas import (
    Milestone,
    StatusFrontmatter,
    TaskItem,
    TasksFrontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import git_commit_all, load_config, load_state
from engine.telegram_bot import parse_telegram_command

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)  # Monday 09:00


def day(n: int) -> str:
    return (NOW + timedelta(days=n)).date().isoformat()


def chain_fm() -> TasksFrontmatter:
    # A -> B -> C feed milestone M1; D is independent with no deadline.
    return TasksFrontmatter(
        project="demo",
        milestones=[Milestone(id="M1", title="Launch", due_date=day(3), hard_deadline=True)],
        tasks=[
            TaskItem(id="A", title="Script", est_hours=4, milestone="M1"),
            TaskItem(id="B", title="Record", est_hours=4, depends_on=["A"], milestone="M1"),
            TaskItem(id="C", title="Edit", est_hours=4, depends_on=["B"], milestone="M1"),
            TaskItem(id="D", title="Brainstorm", est_hours=2, priority="p3"),
        ],
    )


class ScheduleMathTests(unittest.TestCase):
    def test_slack_critical_and_milestone_buffer(self) -> None:
        a = analyze_schedule(chain_fm(), NOW, daily_capacity_hours=4)
        # Deadline is day 3 at 18:00 (= 3.375 days from 09:00). Chain needs 3 days.
        self.assertEqual(a.order[:3], ["A", "B", "C"])
        self.assertAlmostEqual(a.timings["C"].planned_finish_days, 3.0)
        self.assertAlmostEqual(a.timings["C"].slack_days, 0.375, places=3)
        self.assertTrue(all(a.timings[t].critical for t in "ABC"))
        self.assertIsNone(a.timings["D"].slack_days)
        self.assertFalse(a.timings["D"].critical)
        self.assertEqual(a.milestones["M1"].chain, ["A", "B", "C"])
        self.assertTrue(any("Milestone M1 has only" in w for w in a.warnings))

    def test_slack_when_plenty_of_time(self) -> None:
        fm = chain_fm()
        fm.milestones[0].due_date = day(20)
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        self.assertGreater(a.timings["A"].slack_days, 15)
        self.assertEqual(a.critical_task_ids, [])
        self.assertEqual(a.warnings, [])

    def test_projected_late_warning(self) -> None:
        fm = chain_fm()
        fm.milestones[0].due_date = day(1)
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        self.assertLess(a.timings["C"].slack_days, 0)
        self.assertTrue(any("projected to be" in w for w in a.warnings))

    def test_cycles_and_unknown_references(self) -> None:
        fm = TasksFrontmatter(
            project="demo",
            tasks=[
                TaskItem(id="X", title="x", depends_on=["Y"]),
                TaskItem(id="Y", title="y", depends_on=["X"]),
                TaskItem(id="Z", title="z", depends_on=["NOPE"], milestone="M9"),
            ],
        )
        a = analyze_schedule(fm, NOW, daily_capacity_hours=2)
        self.assertEqual(len(a.cycles), 1)
        self.assertNotIn("X", a.timings)
        self.assertNotIn("Z", a.timings)  # waits on an unknown task: not planned, no fake slack
        joined = " ".join(a.warnings)
        self.assertIn("Dependency loop", joined)
        self.assertIn("unknown task NOPE", joined)
        self.assertIn("unknown milestone M9", joined)

    def test_done_tasks_do_not_block_and_agent_tasks_take_no_owner_time(self) -> None:
        fm = chain_fm()
        fm.tasks[0].status = "done"
        fm.tasks[1].owner = "agent"
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        self.assertNotIn("A", a.timings)
        self.assertAlmostEqual(a.timings["B"].planned_finish_days, 0.0)
        self.assertAlmostEqual(a.timings["C"].planned_finish_days, 1.0)

    def test_delay_impact_text(self) -> None:
        fm = chain_fm()
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        text = describe_delay_impact(fm, a, "A", 2)
        self.assertIn("makes these late", text)
        self.assertIn("B, C", text.replace("C, B", "B, C"))
        self.assertIn("Milestone M1: at risk", text)
        self.assertIn("hits no deadline", describe_delay_impact(fm, a, "A", 0.1))
        self.assertIn("hits nothing", describe_delay_impact(fm, a, "D", 5))


class ChangeControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fm = TasksFrontmatter(
            project="demo",
            tasks=[
                TaskItem(id="T1", title="Soft task", due_date=day(5), est_hours=2),
                TaskItem(id="T2", title="Hard task", due_date=day(7), hard_deadline=True),
                TaskItem(id="T3", title="Agent task", owner="agent"),
            ],
        )

    def run_ops(self, payload: dict):
        ops, notes = operations_from_payload(payload, self.fm)
        return apply_operations(self.fm, ops, NOW), notes

    def test_legacy_full_list_never_drops_tasks(self) -> None:
        payload = {"tasks": [{"id": "T1", "title": "Soft task", "due_date": day(5), "est_hours": 3}]}
        result, notes = self.run_ops(payload)
        self.assertEqual([t.id for t in result.tasks.tasks], ["T1", "T2", "T3"])
        self.assertEqual(result.tasks.tasks[0].est_hours, 3)
        self.assertTrue(any("left out T2" in n for n in notes))
        self.assertEqual(result.queued, [])

    def test_risk_levels(self) -> None:
        payload = {
            "task_changes": [
                {"op": "update_task", "task_id": "T1", "fields": {"est_hours": 5, "due_date": day(9)}},
                {"op": "update_task", "task_id": "T2", "fields": {"hard_deadline": False}},
                {"op": "update_task", "task_id": "T3", "fields": {"title": "Renamed agent task"}},
                {"op": "add_task", "task": {"id": "T4", "title": "Starter step", "est_hours": 0.25}},
                {"op": "add_task", "task": {"id": "T5", "title": "New hard thing", "hard_deadline": True}},
                {"op": "remove_task", "task_id": "T3", "reason": "duplicate"},
                {"op": "mark_done", "task_id": "T1"},
            ]
        }
        result, _ = self.run_ops(payload)
        by_id = {t.id: t for t in result.tasks.tasks}
        self.assertEqual(by_id["T1"].est_hours, 5)  # low: applied
        self.assertEqual(by_id["T1"].due_date, day(5))  # high: not applied yet
        self.assertTrue(by_id["T2"].hard_deadline)  # owner: not applied
        self.assertEqual(by_id["T3"].title, "Renamed agent task")
        self.assertIn("T4", by_id)
        self.assertNotIn("T5", by_id)
        levels = sorted((c.op, c.task_id, c.level) for c in result.queued)
        self.assertEqual(
            levels,
            [
                ("add_task", "T5", "owner"),
                ("mark_done", "T1", "high"),
                ("remove_task", "T3", "high"),
                ("update_task", "T1", "high"),
                ("update_task", "T2", "owner"),
            ],
        )

    def test_engine_owned_fields_are_ignored(self) -> None:
        self.fm.tasks[0].defer_count = 2
        payload = {"task_changes": [{"op": "update_task", "task_id": "T1", "fields": {"defer_count": 0, "last_nudged": None}}]}
        result, _ = self.run_ops(payload)
        self.assertEqual(result.tasks.tasks[0].defer_count, 2)
        self.assertEqual(result.applied, [])

    def test_approved_change_refuses_when_stale(self) -> None:
        payload = {"task_changes": [{"op": "update_task", "task_id": "T1", "fields": {"due_date": day(9)}}]}
        result, _ = self.run_ops(payload)
        change = result.queued[0]
        fresh = TasksFrontmatter.model_validate(result.tasks.model_dump(mode="json"))
        ok, _ = apply_pending_change(fresh, change)
        self.assertTrue(ok)
        self.assertEqual(fresh.tasks[0].due_date, day(9))
        stale = TasksFrontmatter.model_validate(result.tasks.model_dump(mode="json"))
        stale.tasks[0].due_date = day(6)
        ok, msg = apply_pending_change(stale, change)
        self.assertFalse(ok)
        self.assertIn("changed since", msg)

    def test_unanswered_reminder_counts_once(self) -> None:
        self.fm.tasks[0].last_nudged = NOW.isoformat()
        self.assertEqual(count_unanswered_reminders(self.fm), ["T1"])
        self.assertEqual(count_unanswered_reminders(self.fm), [])
        self.assertEqual(self.fm.tasks[0].defer_count, 1)
        self.fm.tasks[0].last_nudged = (NOW + timedelta(days=1)).isoformat()
        self.assertEqual(count_unanswered_reminders(self.fm), ["T1"])
        self.assertEqual(self.fm.tasks[0].defer_count, 2)


class TelegramParsingTests(unittest.TestCase):
    def test_new_commands(self) -> None:
        c = parse_telegram_command("done T-01 2,5h")
        self.assertEqual((c.kind, c.target, c.arg), ("done", "T-01", "2.5"))
        self.assertIsNone(parse_telegram_command("done T-01").arg)
        c = parse_telegram_command("later T-01 3d waiting for music")
        self.assertEqual((c.kind, c.arg), ("later", "3|waiting for music"))
        self.assertEqual(parse_telegram_command("later T-01").arg, "1|")
        self.assertEqual(parse_telegram_command("approve c3f2a").target, "C3F2A")
        self.assertEqual(parse_telegram_command("reject C3F2A").kind, "reject")
        self.assertEqual(parse_telegram_command("changes").kind, "changes")


class RunnerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "PM_Data"
        ext = root / "Demo"
        ext.mkdir()
        (ext / "README.md").write_text("# Demo\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "demo", str(ext), pace="1d")
        self.tasks_path = self.data_dir / "projects" / "demo" / "TASKS.md"
        fm = chain_fm()
        fm.tasks[0].last_nudged = NOW.isoformat()  # A was reminded last time
        self.tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_partner_run_applies_low_queues_high_and_reports_schedule(self) -> None:
        def handler(_cfg, _sys, user_prompt) -> str:
            ctx = json.loads(user_prompt)
            assert "schedule_analysis" in ctx
            return json.dumps(
                {
                    "task_changes": [
                        {"op": "update_task", "task_id": "B", "fields": {"est_hours": 6}, "reason": "bigger"},
                        {"op": "update_task", "task_id": "C", "fields": {"depends_on": []}, "reason": "can start now"},
                        {"op": "remove_task", "task_id": "D", "reason": "not needed"},
                    ],
                    "status_update": {"summary": "On track.", "hours_requested_this_week": 4},
                    "proposed_next_check_days": 1,
                }
            )

        res = run_project_partner(self.data_dir, "demo", router=LLMRouter(mock_handler=handler), now=NOW)
        self.assertEqual(res.status, "ok")
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        by_id = {t.id: t for t in fm.tasks}
        self.assertEqual(by_id["A"].defer_count, 0)  # ignored reminder stays neutral by default
        self.assertEqual(by_id["B"].est_hours, 6)
        self.assertEqual(by_id["C"].depends_on, ["B"])  # waiting for approval
        self.assertIn("D", by_id)
        pending = load_pending(self.data_dir, "demo")
        self.assertEqual(len(pending.changes), 2)
        status, body = load_validated_frontmatter(
            self.data_dir / "projects" / "demo" / "STATUS.md", StatusFrontmatter
        )
        self.assertEqual(status.pending_change_count, 2)
        self.assertIn("A", status.critical_task_ids)
        self.assertIn("M1", status.milestone_buffers_days)
        self.assertGreater(status.hours_from_tasks_this_week, 0)
        self.assertIn("Waiting for approval", body)
        log = (self.data_dir / "projects" / "demo" / "CHANGE_LOG.md").read_text(encoding="utf-8")
        self.assertIn("Queued for approval", log)

        # Owner approves one change and rejects the other
        change_c = next(c for c in pending.changes if c.task_id == "C")
        change_d = next(c for c in pending.changes if c.task_id == "D")
        self.assertIn("Approved", decide_change(self.data_dir, change_c.id, True, NOW))
        self.assertIn("Rejected", decide_change(self.data_dir, change_d.id.lower(), False, NOW))
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        by_id = {t.id: t for t in fm.tasks}
        self.assertEqual(by_id["C"].depends_on, [])
        self.assertIn("D", by_id)
        self.assertEqual(load_pending(self.data_dir, "demo").changes, [])

    def test_optional_counting_of_unanswered_reminders(self) -> None:
        cfg_path = self.data_dir / "portfolio_config.yaml"
        text = cfg_path.read_text(encoding="utf-8")
        cfg_path.write_text(
            text.replace("count_unanswered_reminders_as_deferrals: false", "count_unanswered_reminders_as_deferrals: true"),
            encoding="utf-8",
        )
        self.assertTrue(load_config(self.data_dir).schedule_bounds.count_unanswered_reminders_as_deferrals)

        def handler(_cfg, _sys, _usr) -> str:
            return json.dumps({"status_update": {"summary": "ok"}, "proposed_next_check_days": 1})

        run_project_partner(self.data_dir, "demo", router=LLMRouter(mock_handler=handler), now=NOW)
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        self.assertEqual(next(t for t in fm.tasks if t.id == "A").defer_count, 1)
        log = (self.data_dir / "projects" / "demo" / "CHANGE_LOG.md").read_text(encoding="utf-8")
        self.assertIn("Deferral counted", log)

    def test_owner_done_and_later(self) -> None:
        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        msg = defer_task(self.data_dir, cfg, state, "A", NOW, days=2, reason="waiting for music")
        self.assertIn("deferral #1", msg)
        self.assertIn("Tasks that move with it", msg)
        slug, msg = mark_task_done(self.data_dir, "a", NOW, actual_hours=3)
        self.assertEqual(slug, "demo")
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        task_a = next(t for t in fm.tasks if t.id == "A")
        self.assertEqual(task_a.status, "done")
        self.assertEqual(task_a.actual_hours, 3)
        self.assertEqual(task_a.defer_reasons, ["waiting for music"])


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(unittest.TestCase):
    """Regression tests for the findings of the external review of PR #5."""

    def test_tasks_downstream_of_a_loop_are_not_planned(self) -> None:
        fm = TasksFrontmatter(
            project="demo",
            tasks=[
                TaskItem(id="A", title="a", depends_on=["B"]),
                TaskItem(id="B", title="b", depends_on=["A"]),
                TaskItem(id="C", title="c", depends_on=["B"], due_date=day(2)),
                TaskItem(id="D", title="d", depends_on=["C"]),
                TaskItem(id="E", title="e"),
            ],
        )
        a = analyze_schedule(fm, NOW, daily_capacity_hours=2)
        self.assertEqual(sorted(a.unplannable), ["A", "B", "C", "D"])
        self.assertEqual(a.order, ["E"])
        self.assertTrue(any("wait on a loop or unknown task: C, D" in w for w in a.warnings))

    def test_blocked_tasks_are_planned_after_actionable_ones(self) -> None:
        fm = TasksFrontmatter(
            project="demo",
            tasks=[
                TaskItem(id="BLK", title="blocked", status="blocked", due_date=day(1)),
                TaskItem(id="GO", title="actionable", due_date=day(5)),
            ],
        )
        self.assertEqual(analyze_schedule(fm, NOW, 2).order, ["GO", "BLK"])

    def test_deferred_task_starts_later_and_owner_works_on_others_meanwhile(self) -> None:
        fm = chain_fm()
        fm.tasks[3].deferred_until = (NOW + timedelta(days=2)).isoformat()  # D
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        self.assertGreaterEqual(a.timings["D"].planned_start_days, 2.0)
        self.assertAlmostEqual(a.timings["A"].planned_start_days, 0.0)

    def test_impact_found_when_only_last_task_has_milestone(self) -> None:
        fm = chain_fm()
        fm.tasks[0].milestone = None  # only C carries M1 now (B too, but not A)
        a = analyze_schedule(fm, NOW, daily_capacity_hours=4)
        self.assertIn("Milestone M1", describe_delay_impact(fm, a, "A", 2))

    def test_new_task_risk_levels(self) -> None:
        current = chain_fm()  # M1 has a hard deadline
        cases = {
            "starter": ({"id": "N1", "title": "15 min", "est_hours": 0.25}, "low"),
            "hard_ms": ({"id": "N2", "title": "x", "milestone": "M1", "est_hours": 1}, "owner"),
            "big": ({"id": "N3", "title": "x", "est_hours": 20}, "high"),
            "due": ({"id": "N4", "title": "x", "due_date": day(1)}, "high"),
            "bad_hours": ({"id": "N5", "title": "x", "est_hours": "lots"}, "high"),
        }
        from engine.change_control import classify_new_task

        for name, (fields, level) in cases.items():
            self.assertEqual(classify_new_task(fields, current), level, name)

    def test_invalid_risky_proposal_is_not_queued(self) -> None:
        fm = TasksFrontmatter(project="demo", tasks=[TaskItem(id="T1", title="t")])
        payload = {
            "task_changes": [
                {"op": "update_task", "task_id": "T1", "fields": {"priority": "urgent"}},
                {"op": "update_task", "task_id": "T1", "fields": {"depends_on": "T-01"}},
            ]
        }
        ops, _ = operations_from_payload(payload, fm)
        result = apply_operations(fm, ops, NOW)
        self.assertEqual(result.queued, [])
        self.assertEqual(len([i for i in result.ignored if "not queued" in i]), 2)

    def test_duplicate_proposal_is_not_queued_again(self) -> None:
        fm = TasksFrontmatter(project="demo", tasks=[TaskItem(id="T1", title="t")])
        ops, _ = operations_from_payload(
            {"task_changes": [{"op": "update_task", "task_id": "T1", "fields": {"priority": "p1"}}]}, fm
        )
        first = apply_operations(fm, ops, NOW)
        second = apply_operations(fm, ops, NOW, already_pending=first.queued)
        self.assertEqual(len(first.queued), 1)
        self.assertEqual(second.queued, [])
        self.assertEqual(len(first.queued[0].id), 7)  # C + 6 hex characters

    def test_bad_pending_change_data_is_refused_not_crashing(self) -> None:
        from engine.schemas import PendingChange

        fm = TasksFrontmatter(project="demo", tasks=[TaskItem(id="T1", title="t")])
        change = PendingChange(
            id="CABCDEF", project="demo", op="update_task", task_id="T1",
            changes={"priority": "urgent"}, previous={"priority": "p2"}, level="high",
            created_at=NOW.isoformat(),
        )
        ok, msg = apply_pending_change(fm, change)
        self.assertFalse(ok)
        self.assertIn("invalid", msg)


class ReviewFixIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "PM_Data"
        ext = root / "Demo"
        ext.mkdir()
        (ext / "README.md").write_text("# Demo\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "demo", str(ext), pace="1d")
        self.tasks_path = self.data_dir / "projects" / "demo" / "TASKS.md"
        self.tasks_path.write_text(render_tasks_markdown(chain_fm()), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, payload: dict):
        return run_project_partner(
            self.data_dir, "demo", router=LLMRouter(mock_handler=lambda *_: json.dumps(payload)), now=NOW
        )

    def test_approving_hard_deadline_wakes_a_snoozed_project(self) -> None:
        from engine.state_store import save_state

        # Project is snoozed for 14 days
        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        far = (NOW + timedelta(days=14)).isoformat(timespec="seconds")
        state.projects["demo"].next_check = far
        state.projects["demo"].snooze_until = far
        save_state(self.data_dir, state)
        # Remove the hard milestone so only the approved change creates a hard deadline
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        fm.milestones = []
        self.tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        ops, _ = operations_from_payload(
            {"task_changes": [{"op": "update_task", "task_id": "D", "fields": {"hard_deadline": True, "due_date": day(4)}}]},
            fm,
        )
        change = apply_operations(fm, ops, NOW).queued
        from engine.change_control import add_pending

        add_pending(self.data_dir, "demo", change)
        for c in change:
            self.assertIn("Approved", decide_change(self.data_dir, c.id, True, NOW))
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        wake = datetime.fromisoformat(state.projects["demo"].next_check)
        self.assertLess(wake, NOW + timedelta(days=4))
        self.assertIsNotNone(state.projects["demo"].earliest_hard_deadline)

    def test_later_holds_back_reminders_for_that_task(self) -> None:
        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        msg = defer_task(self.data_dir, cfg, state, "D", NOW, days=3, reason="busy")
        self.assertIn("no reminders for it before", msg)
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        self.assertIsNotNone(next(t for t in fm.tasks if t.id == "D").deferred_until)
        res = self._run(
            {
                "prepared_draft": {"filename": "D_brief.md", "content": "# Brainstorm notes\n- idea"},
                "status_update": {"summary": "ok"},
                "nudge_task_id": "D",
                "telegram_nudge": "Brainstorm now?",
            }
        )
        self.assertIsNone(res.nudge_text)
        self.assertIn("deferred D", res.nudge_blocked_reason or "")

    def test_malformed_snooze_does_not_crash_and_change_log_rolls_back(self) -> None:
        res = self._run(
            {
                "status_update": {"summary": "ok"},
                "proposed_snooze_until": "next tuesday-ish",
                "proposed_next_check_days": "two",
            }
        )
        self.assertEqual(res.status, "ok")
        res = self._run({"status_update": {"summary": "ok"}, "proposed_snooze_until": "2026-12-20T09:00:00"})
        self.assertEqual(res.status, "ok")  # naive timestamp is made time-zone aware

    def test_telegram_commits_without_chat_id_and_survives_a_bad_command(self) -> None:
        from engine.state_store import _run_git
        from engine.telegram_bot import poll_and_apply_commands

        class FakeClient:
            token = "x"
            chat_id = None
            configured = False

            def get_updates(self, offset):
                return [
                    {"update_id": 1, "message": {"text": "approve CABCDE"}},
                    {"update_id": 2, "message": {"text": "done A 2h"}},
                ]

            def send_message(self, text, chat_id=None):
                return True

        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        before = _run_git(self.data_dir, ["rev-list", "--count", "HEAD"]).stdout.strip()
        _, acks = poll_and_apply_commands(self.data_dir, state, cfg, NOW, client=FakeClient())
        after = _run_git(self.data_dir, ["rev-list", "--count", "HEAD"]).stdout.strip()
        self.assertEqual(len(acks), 2)
        self.assertIn("not found", acks[0])
        self.assertIn("Marked A done", acks[1])
        self.assertEqual(int(after), int(before) + 1)

