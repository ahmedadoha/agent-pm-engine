"""Step 5 tests: cost tracking, model routing, scorecard, catch-up message, crontab scheduling."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.control_room import add_project, init_control_room
from engine.cron_scheduler import TAG, build_cron_lines, merge_crontab
from engine.llm_router import LLMResponse, LLMRouter, price_response
from engine.runner import run_portfolio_review
from engine.schemas import ModelRoleConfig, PortfolioConfig, ProjectConfig, TaskItem, TasksFrontmatter, render_tasks_markdown, role_for
from engine.scorecard import compute_scorecard, scorecard_lines
from engine.state_store import git_commit_all, load_config, load_state, save_state
from engine.tick import run_hourly_tick

from tests.test_step2b_telegram import FakeTelegram

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=TZ)


class CostAndRoutingTests(unittest.TestCase):
    def test_pricing(self) -> None:
        resp = LLMResponse(content="x", provider="gemini", model="m", estimated_cost_usd=0.5, input_tokens=1_000_000, output_tokens=500_000)
        self.assertEqual(price_response(ModelRoleConfig(provider="gemini", model="m", free_tier=True), resp), 0.0)
        priced = ModelRoleConfig(provider="gemini", model="m", price_in_per_million=0.3, price_out_per_million=2.0)
        self.assertAlmostEqual(price_response(priced, resp), 1.3)
        self.assertEqual(price_response(ModelRoleConfig(provider="gemini", model="m"), resp), 0.5)  # built-in estimate
        cli = LLMResponse(content="x", provider="codex_cli", model="", estimated_cost_usd=0.0)
        self.assertEqual(price_response(ModelRoleConfig(provider="codex_cli", model=""), cli), 0.0)

    def test_usage_log_and_job_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "USAGE_LOG.jsonl"
            router = LLMRouter(mock_handler=lambda *_: "ok", usage_log=log)
            router.complete(ModelRoleConfig(provider="gemini", model="m", free_tier=True), "s", "u", job="routine:video")
            router.complete_chain([ModelRoleConfig(provider="openai_compat", model="o", free_tier=True)], "s", "u")
            entries = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([e["job"] for e in entries], ["routine:video", "telegram"])
            self.assertTrue(all(e["free"] for e in entries))

    def test_role_for_precedence(self) -> None:
        cfg = PortfolioConfig()
        self.assertEqual(role_for(cfg, "routine").provider, "gemini")
        self.assertEqual(role_for(cfg, "strategic").provider, "claude_cli")
        self.assertEqual(role_for(cfg, "governance").provider, "gemini")
        cfg.models.jobs["governance"] = ModelRoleConfig(provider="codex_cli", model="")
        self.assertEqual(role_for(cfg, "governance").provider, "codex_cli")
        proj = ProjectConfig(slug="video", display_name="Video", target_dir="/tmp",
                             model_overrides={"strategic": ModelRoleConfig(provider="anthropic", model="x")})
        self.assertEqual(role_for(cfg, "strategic", proj).provider, "anthropic")
        proj.model_override = ModelRoleConfig(provider="openai_compat", model="y")
        self.assertEqual(role_for(cfg, "routine", proj).provider, "openai_compat")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "PM_Data"
        ext = root / "Video"
        ext.mkdir()
        init_control_room(self.data_dir)
        add_project(self.data_dir, "video", str(ext), pace="7d")
        self.cfg = load_config(self.data_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()


class ScorecardTests(Base):
    def test_scorecard_counts(self) -> None:
        proj = self.data_dir / "projects" / "video"
        fm = TasksFrontmatter(
            project="video",
            tasks=[
                TaskItem(id="V1", title="a", status="done", completed_at=(NOW - timedelta(days=2)).isoformat()),
                TaskItem(id="V2", title="b", status="done", completed_at=(NOW - timedelta(days=20)).isoformat()),
                TaskItem(id="V3", title="c", due_date=(NOW - timedelta(days=1)).date().isoformat()),
            ],
        )
        (proj / "TASKS.md").write_text(render_tasks_markdown(fm), encoding="utf-8")
        (proj / "FEEDBACK_LOG.jsonl").write_text(
            "\n".join(json.dumps({"at": (NOW - timedelta(days=d)).isoformat(), "verdict": v}) for d, v in [(1, "useful"), (2, "useful"), (3, "redo"), (30, "redo")]) + "\n",
            encoding="utf-8",
        )
        utc_now = NOW.astimezone(timezone.utc)
        (self.data_dir / "USAGE_LOG.jsonl").write_text(
            "\n".join(json.dumps(e) for e in [
                {"at": utc_now.isoformat(), "provider": "gemini", "free": True, "subscription": False, "cost": 0},
                {"at": utc_now.isoformat(), "provider": "claude_cli", "free": False, "subscription": True, "cost": 0},
                {"at": utc_now.isoformat(), "provider": "anthropic", "free": False, "subscription": False, "cost": 0.42},
            ]) + "\n",
            encoding="utf-8",
        )
        card = compute_scorecard(self.data_dir, self.cfg, NOW)
        self.assertEqual((card["tasks_done"], card["tasks_due"]), (1, 1))
        self.assertEqual((card["drafts_useful"], card["drafts_redo"]), (2, 1))
        self.assertEqual(card["ai_cost_month_usd"], 0.42)
        self.assertEqual(card["free_tier_calls_today"], {"gemini": 1})
        self.assertEqual(card["subscription_runs_week"], {"claude_cli": 1})
        lines = scorecard_lines(card)
        self.assertIn("Drafts: 2 useful, 1 redo", lines[1])

    def test_weekly_plan_includes_scorecard(self) -> None:
        handler = lambda *_: json.dumps({"weekly_plan_markdown": "# Plan", "telegram_summary": "Short.", "tier_updates": {}})
        weekly = run_portfolio_review(self.data_dir, router=LLMRouter(mock_handler=handler), now=NOW, run_strategic=False)
        self.assertIn("## Scorecard (calculated by code)", weekly.read_text(encoding="utf-8"))
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        self.assertIn("Scorecard:", state.last_weekly_summary)
        self.assertTrue((self.data_dir / "USAGE_LOG.jsonl").exists())


class CatchUpTests(Base):
    def test_offline_gap_is_reported_once(self) -> None:
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        state.last_hourly_tick = (NOW - timedelta(hours=14)).isoformat()
        save_state(self.data_dir, state)
        tg = FakeTelegram()
        run_hourly_tick(self.data_dir, router=LLMRouter(mock_handler=lambda *_: "{}"), telegram_client=tg, now=NOW)
        self.assertTrue(any("offline for about 14 hours" in t for t, _ in tg.rich))
        tg.rich.clear()
        run_hourly_tick(self.data_dir, router=LLMRouter(mock_handler=lambda *_: "{}"), telegram_client=tg, now=NOW + timedelta(hours=1))
        self.assertFalse(any("offline" in t for t, _ in tg.rich))


class CronTests(unittest.TestCase):
    def test_cron_lines_and_merge(self) -> None:
        lines = build_cron_lines(Path("/home/me/PM Data"), python_exe="/usr/bin/python3", pm_script=Path("/opt/pm.py"))
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("0 * * * * /usr/bin/python3 /opt/pm.py --data-dir '/home/me/PM Data' tick"))
        self.assertTrue(lines[2].startswith("0 9 * * 0 "))
        merged = merge_crontab("MAILTO=me\n5 4 * * * backup.sh\nold " + TAG + "\n", lines)
        self.assertIn("backup.sh", merged)
        self.assertNotIn("old " + TAG, merged)
        self.assertEqual(merged.count(TAG), 3)
        self.assertEqual(merge_crontab(merged, []).count(TAG), 0)


if __name__ == "__main__":
    unittest.main()
