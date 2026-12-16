"""Step 4 tests: change-aware scan, owner notes, Charter, governance, strategic reviews, preferences."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.change_control import add_pending, apply_operations, load_pending, operations_from_payload
from engine.charter import (
    Charter,
    add_priority_request,
    load_charter,
    load_charter_proposals,
    load_requests,
    run_governance,
    save_charter,
)
from engine.control_room import add_project, init_control_room
from engine.llm_router import LLMRouter
from engine.playbook import build_playbook
from engine.runner import run_portfolio_review, run_project_partner
from engine.sandbox import compare_snapshots, snapshot_project
from engine.schemas import (
    PlanFrontmatter,
    TaskItem,
    TasksFrontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import git_commit_all, load_config, load_state, save_state
from engine.telegram_bot import poll_and_apply_commands
from engine.telegram_ui import handle_callback, send_alerts

from tests.test_step2b_telegram import FakeTelegram, msg, tap

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=TZ)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "PM_Data"
        self.ext = root / "Video"
        self.ext.mkdir()
        (self.ext / "README.md").write_text("# Video\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "video", str(self.ext), pace="1d")  # tier high
        self.tasks_path = self.data_dir / "projects" / "video" / "TASKS.md"
        fm = TasksFrontmatter(
            project="video",
            tasks=[
                TaskItem(id="V1", title="Write script", delay_reason="priorities", reason_source="ai"),
                TaskItem(id="V2", title="Edit episode", work_type="deep"),
            ],
        )
        self.tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed")
        self.cfg = load_config(self.data_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def tasks(self) -> dict[str, TaskItem]:
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        return {t.id: t for t in fm.tasks}

    def add_charter(self) -> None:
        save_charter(
            self.data_dir,
            Charter(priorities=["video"], never_slip=["Client deadlines"], conflict_rules=["Income before fun"]),
            "# Portfolio Charter\n",
            NOW,
        )


class ScanTests(Base):
    def test_snapshot_sees_media_and_changes(self) -> None:
        old = snapshot_project(str(self.ext))
        (self.ext / "scene.blend").write_bytes(b"\x00" * 100)
        (self.ext / "README.md").write_text("# Video\nupdated\n", encoding="utf-8")
        diff = compare_snapshots(old, snapshot_project(str(self.ext)))
        self.assertEqual(diff["added"], ["scene.blend (100 bytes)"])
        self.assertEqual(len(diff["modified"]), 1)

    def test_runner_passes_changes_and_owner_notes(self) -> None:
        seen = []

        def handler(_c, _s, user):
            seen.append(json.loads(user))
            return json.dumps({"status_update": {"summary": "ok"}})

        router = LLMRouter(mock_handler=handler)
        run_project_partner(self.data_dir, "video", router=router, now=NOW)
        (self.ext / "episode4.mp4").write_bytes(b"\x00" * 10)
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        tg = FakeTelegram([msg(1, "note video views dropped to 200 per video https://example.com/stats")])
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=None)
        self.assertEqual(acks, ["Noted for video."])
        run_project_partner(self.data_dir, "video", router=router, now=NOW + timedelta(days=1))
        self.assertIsNone(seen[0]["changes_since_last_check"])
        self.assertIn("episode4.mp4 (10 bytes)", seen[1]["changes_since_last_check"]["added"])
        self.assertIn("views dropped", seen[1]["owner_notes"])


class CharterInterviewTests(Base):
    def test_charter_over_telegram(self) -> None:
        def handler(_c, _s, user):
            payload = json.loads(user)
            if payload["stage"] == "questions":
                return json.dumps({"questions": ["Which project matters most this quarter?"]})
            draft = {"priorities": ["video"], "hours_per_project": {"video": 8}, "never_slip": ["Client deadlines"],
                     "may_slip": [], "conflict_rules": [], "project_goals": {}, "summary_markdown": "Video first."}
            if payload.get("change_request"):
                draft["may_slip"] = ["Learning projects by 2 weeks"]
            return json.dumps(draft)

        router = LLMRouter(mock_handler=handler)
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        tg = FakeTelegram([msg(1, "charter")])
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("Which project matters most", acks[0])
        tg.updates = [msg(2, "The video series, 8 hours a week")]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        text, rows = acks[0]
        self.assertIn("Priorities: video", text)
        tg.updates = [tap(3, rows[0][1]["callback_data"]), msg(4, "learning projects may slip 2 weeks")]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        text, rows = acks[-1]
        self.assertIn("May slip: Learning projects", text)
        tg.updates = [tap(5, rows[0][0]["callback_data"])]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("Charter saved", acks[0])
        charter, _ = load_charter(self.data_dir)
        self.assertEqual(charter.hours_per_project, {"video": 8})


class GovernanceTests(Base):
    def test_pm_decides_what_charter_covers_and_escalates_the_rest(self) -> None:
        self.add_charter()
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        ops, _ = operations_from_payload(
            {"task_changes": [
                {"op": "update_task", "task_id": "V2", "fields": {"priority": "p1"}},
                {"op": "remove_task", "task_id": "V1"},
            ]},
            fm,
        )
        queued = apply_operations(fm, ops, NOW).queued
        add_pending(self.data_dir, "video", queued)
        prio = next(c for c in queued if c.task_id == "V2")
        removal = next(c for c in queued if c.task_id == "V1")
        add_priority_request(self.data_dir, "video", {"task_id": "V1", "hours_needed": 2, "impact": "milestone at risk"}, NOW)

        def handler(_c, _s, user):
            payload = json.loads(user)
            assert {c["id"] for c in payload["pending_changes"]} == {prio.id, removal.id}
            return json.dumps({
                "change_decisions": [
                    {"id": prio.id, "decision": "approve", "rule": "Video is top priority"},
                    {"id": removal.id, "decision": "escalate", "note": "Removing scope isn't covered"},
                ],
                "request_decisions": [
                    {"project": "video", "task_id": "V1", "decision": "defer", "resume_date": "2026-12-21", "rule": "Income before fun"},
                ],
                "charter_additions": [{"rule": "Removing a task needs the owner", "why": "V1 removal"}],
            })

        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        lines = run_governance(self.data_dir, self.cfg, state, LLMRouter(mock_handler=handler), NOW)
        self.assertEqual(self.tasks()["V2"].priority, "p1")
        self.assertIn("V1", self.tasks())  # escalated, not removed
        remaining = load_pending(self.data_dir, "video").changes
        self.assertEqual([c.id for c in remaining], [removal.id])
        self.assertIn("PM escalated", remaining[0].reason)
        self.assertTrue(self.tasks()["V1"].deferred_until.startswith("2026-12-21"))
        self.assertEqual(load_requests(self.data_dir, "video")[0].status, "deferred")
        decisions = (self.data_dir / "PORTFOLIO_DECISIONS.md").read_text(encoding="utf-8")
        self.assertIn("rule: Video is top priority", decisions)
        self.assertTrue(any("approved" in l for l in lines))
        # escalated changes aren't sent again the next day
        self.assertEqual(run_governance(self.data_dir, self.cfg, state, LLMRouter(mock_handler=lambda *_: "{}"), NOW), [])
        # charter addition proposal → owner accepts
        pid = next(iter(load_charter_proposals(self.data_dir)))
        out, _ = handle_callback(self.data_dir, state, self.cfg, NOW, f"chp_ok|{pid}", lambda _t: None)
        self.assertIn("Added to the Charter", out[0])
        charter, _ = load_charter(self.data_dir)
        self.assertIn("Removing a task needs the owner", charter.conflict_rules)

    def test_no_charter_means_no_governance(self) -> None:
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        self.assertEqual(run_governance(self.data_dir, self.cfg, state, LLMRouter(mock_handler=lambda *_: "{}"), NOW), [])

    def test_with_charter_pm_negotiates_instead_of_asking_owner(self) -> None:
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        fm.tasks[0].defer_count = 1
        without = build_playbook(fm, None, "medium", NOW)[0]
        with_charter = build_playbook(fm, None, "medium", NOW, has_charter=True)[0]
        self.assertEqual(without.mode, "priority_decision")
        self.assertIn("owner decides", without.guidance)
        self.assertIn("priority_request", with_charter.guidance)
        self.add_charter()
        res = run_project_partner(
            self.data_dir, "video",
            router=LLMRouter(mock_handler=lambda *_: json.dumps({
                "status_update": {"summary": "ok"},
                "priority_request": {"task_id": "V1", "hours_needed": 2, "impact": "Episode slips a week"}})),
            now=NOW,
        )
        self.assertEqual(res.priority_request, "V1")
        self.assertEqual(load_requests(self.data_dir, "video")[0].impact, "Episode slips a week")


class StrategicReviewTests(Base):
    def test_weekly_review_runs_when_due_and_stays_quiet_otherwise(self) -> None:
        calls = []
        (self.data_dir / "projects" / "video" / "FEEDBACK_LOG.jsonl").write_text(
            json.dumps({"task_id": "V1", "verdict": "redo", "note": "too long"}) + "\n", encoding="utf-8"
        )

        def handler(_c, system, user):
            payload = json.loads(user)
            if "Strategic Reviewer" in system:
                calls.append(payload)
                return json.dumps({
                    "status_update": {"summary": "reviewed"},
                    "strategic_alert": {"level": "high", "message": "Views fell 60% in 3 weeks; test 60-second shorts.",
                                        "evidence": "owner notes, 6 uploads", "confidence": 0.7},
                    "owner_preferences_update": "- keep drafts short",
                })
            return json.dumps({"weekly_plan_markdown": "# Plan", "telegram_summary": "ok", "tier_updates": {}})

        router = LLMRouter(mock_handler=handler)
        run_portfolio_review(self.data_dir, router=router, now=NOW)
        self.assertEqual(len(calls), 1)
        self.assertIn("too long", calls[0]["recent_feedback"][0])
        plan, _ = load_validated_frontmatter(self.data_dir / "projects" / "video" / "PLAN.md", PlanFrontmatter)
        self.assertIsNotNone(plan.last_strategic_review)
        prefs = (self.data_dir / "projects" / "video" / "OWNER_PREFERENCES.md").read_text(encoding="utf-8")
        self.assertIn("keep drafts short", prefs)
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        self.assertEqual(state.outbox_alerts[0]["level"], "high")
        tg = FakeTelegram()
        self.assertEqual(send_alerts(self.data_dir, state, self.cfg, NOW, tg), 1)
        self.assertIn("confidence 70%", tg.rich[0][0])
        self.assertEqual(tg.rich[0][1][0][0]["callback_data"], "sa|video")
        _, wake = handle_callback(self.data_dir, state, self.cfg, NOW, "sa|video", lambda _t: None)
        self.assertIn("strategic note", wake["video"])
        # not due again three days later
        run_portfolio_review(self.data_dir, router=router, now=NOW + timedelta(days=3))
        self.assertEqual(len(calls), 1)

    def test_quiet_review_produces_no_alert(self) -> None:
        def handler(_c, system, _u):
            if "Strategic Reviewer" in system:
                return json.dumps({"status_update": {"summary": "fine"}, "strategic_alert": {"level": "none", "message": ""}})
            return json.dumps({"weekly_plan_markdown": "# Plan", "tier_updates": {}})

        run_portfolio_review(self.data_dir, router=LLMRouter(mock_handler=handler), now=NOW)
        self.assertEqual(load_state(self.data_dir, self.cfg.quiet_hours.timezone).outbox_alerts, [])


if __name__ == "__main__":
    unittest.main()
