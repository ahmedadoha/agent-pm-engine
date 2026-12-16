"""Phase 2 unit tests: LLM router, prepared-work gate, stuck-task unstick/escalation, and portfolio review."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from engine.control_room import add_project, init_control_room
from engine.llm_router import BudgetExceededError, LLMRouter
from engine.runner import run_portfolio_review, run_project_partner
from engine.schemas import ModelRoleConfig, PortfolioState, DailyCounters, TaskItem, TasksFrontmatter, render_tasks_markdown
from engine.state_store import git_commit_all


class Phase2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "PM_Data"
        self.ext_dir = self.root / "Spielnova"
        self.ext_dir.mkdir(parents=True)
        (self.ext_dir / "README.md").write_text("# Spielnova\nLaunch checklist.\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "spielnova", str(self.ext_dir), pace="1d")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_prepared_work_gate_blocks_empty_nagging(self) -> None:
        def mock_no_draft(_cfg, _sys, _usr) -> str:
            return json.dumps(
                {
                    "tasks": [
                        {"id": "SP-01", "title": "Write pitch", "status": "todo", "priority": "p1"}
                    ],
                    "status_update": {"summary": "Needs pitch.", "hours_requested_this_week": 2.0, "urgency": "high"},
                    "proposed_next_check_days": 1,
                    "nudge_task_id": "SP-01",
                    "telegram_nudge": "Hey, remember to write the pitch!",
                }
            )

        res = run_project_partner(self.data_dir, "spielnova", router=LLMRouter(mock_handler=mock_no_draft))
        self.assertEqual(res.status, "ok")
        self.assertIsNone(res.nudge_text)
        self.assertIn("Prepared-Work Gate", res.nudge_blocked_reason or "")

    def test_prepared_work_gate_allows_valid_draft_and_playbook_modes(self) -> None:
        tasks_path = self.data_dir / "projects" / "spielnova" / "TASKS.md"
        stuck_fm = TasksFrontmatter(
            project="spielnova",
            tasks=[
                TaskItem(id="SP-01", title="Big task", status="todo", defer_count=2),
                TaskItem(id="SP-02", title="Chronic task", status="todo", defer_count=3),
            ],
        )
        tasks_path.write_text(render_tasks_markdown(stuck_fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed stuck tasks")

        seen_prompts: list[str] = []

        def mock_with_draft(_cfg, _sys, usr) -> str:
            seen_prompts.append(usr)
            return json.dumps(
                {
                    "prepared_draft": {
                        "filename": "SP-01_15min_starter.md",
                        "content": "# 15-Min Starter\n1. Open pitch deck\n2. Fill 3 bullets.\n",
                    },
                    "tasks": [
                        {
                            "id": "SP-01",
                            "title": "Fill 3 pitch bullets (15m)",
                            "status": "todo",
                            "priority": "p1",
                            "est_minutes": 15,
                            "defer_count": 2,
                            "artifact_file": "SP-01_15min_starter.md",
                        },
                        {
                            "id": "SP-02",
                            "title": "Chronic task",
                            "status": "todo",
                            "priority": "p2",
                            "defer_count": 3,
                        },
                    ],
                    "status_update": {"summary": "Prepared 15m starter.", "hours_requested_this_week": 1.5, "urgency": "high"},
                    "proposed_next_check_days": 1,
                    "nudge_task_id": "SP-01",
                    "telegram_nudge": "Prepared 15-min starter for SP-01.",
                }
            )

        res = run_project_partner(self.data_dir, "spielnova", router=LLMRouter(mock_handler=mock_with_draft))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.nudge_text, "Prepared 15-min starter for SP-01.")
        self.assertTrue(Path(res.artifact_path).exists())
        playbook = {p["task_id"]: p["mode"] for p in json.loads(seen_prompts[0])["pm_playbook"]}
        self.assertEqual(playbook, {"SP-01": "candor", "SP-02": "escalated"})
        self.assertNotIn("15-minute", seen_prompts[0])
        self.assertEqual(res.escalated_tasks, ["SP-02"])

    def test_portfolio_review_writes_weekly_plan_and_updates_tiers(self) -> None:
        def mock_pm(_cfg, _sys, _usr) -> str:
            return json.dumps(
                {
                    "weekly_plan_markdown": "# Weekly Portfolio Plan\n\n- **spielnova**: High priority (5h)\n",
                    "tier_updates": {
                        "spielnova": {"priority_tier": "high", "allowed_interval_days": [1, 2]}
                    },
                }
            )

        weekly = run_portfolio_review(self.data_dir, router=LLMRouter(mock_handler=mock_pm))
        self.assertTrue(weekly.exists())
        self.assertIn("spielnova", weekly.read_text(encoding="utf-8"))

    def test_budget_cap_blocks_over_limit(self) -> None:
        state = PortfolioState(daily_counters=DailyCounters(date="2026-12-06"), monthly_spend_usd=15.0)
        router = LLMRouter(mock_handler=lambda *_args: "{}")
        with self.assertRaises(BudgetExceededError):
            router.complete(
                ModelRoleConfig(provider="mock", model="test"),
                "sys",
                "usr",
                state=state,
                monthly_budget_cap=15.0,
            )


if __name__ == "__main__":
    unittest.main()
