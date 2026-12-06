"""Phase 3 unit tests: Telegram commands, 2-step confirmation, zero-token tick, and quiet hours."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.control_room import add_project, init_control_room
from engine.llm_router import LLMRouter
from engine.schemas import TaskItem, TasksFrontmatter, load_validated_frontmatter, render_tasks_markdown
from engine.state_store import git_commit_all, load_config, load_state, save_state
from engine.telegram_bot import deliver_or_queue_nudge, parse_telegram_command, poll_and_apply_commands
from engine.tick import run_hourly_tick
from engine.win_scheduler import build_schedule_ps_script


class FakeTelegramClient:
    def __init__(self, updates: list[dict] | None = None) -> None:
        self.token = "fake-token"
        self.chat_id = "12345"
        self._updates = updates or []
        self.sent: list[str] = []

    @property
    def configured(self) -> bool:
        return True

    def get_updates(self, offset: int) -> list[dict]:
        return [u for u in self._updates if u["update_id"] >= offset]

    def send_message(self, text: str, chat_id: str | None = None) -> bool:
        self.sent.append(text)
        return True


class Phase3Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "PM_Data"
        self.ext_dir = self.root / "VisualNovel"
        self.ext_dir.mkdir(parents=True)
        (self.ext_dir / "README.md").write_text("# Visual Novel\nChapter 1.\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "visual-novel", str(self.ext_dir), pace="3d")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_tick_zero_tokens_when_nothing_due(self) -> None:
        tz = ZoneInfo("Europe/Berlin")
        now = datetime.now(tz)
        calls = 0

        def fail_if_called(*_args) -> str:
            nonlocal calls
            calls += 1
            return "{}"

        res = run_hourly_tick(
            data_dir=self.data_dir,
            router=LLMRouter(mock_handler=fail_if_called),
            now=now,
        )
        self.assertEqual(res.due_projects, [])
        self.assertEqual(res.llm_calls_made, 0)
        self.assertEqual(calls, 0)

    def test_telegram_done_and_two_step_pause_confirmation(self) -> None:
        tasks_path = self.data_dir / "projects" / "visual-novel" / "TASKS.md"
        fm = TasksFrontmatter(
            project="visual-novel",
            tasks=[TaskItem(id="VN-01", title="Outline Ch2", status="todo")],
        )
        tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed VN-01")

        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir)
        tz = ZoneInfo(cfg.quiet_hours.timezone)
        now = datetime(2026, 12, 6, 14, 0, tzinfo=tz)

        fake_tg = FakeTelegramClient(
            updates=[
                {"update_id": 101, "message": {"chat": {"id": "12345"}, "text": "done VN-01"}},
                {"update_id": 102, "message": {"chat": {"id": "12345"}, "text": "pause visual-novel"}},
            ]
        )
        _, acks = poll_and_apply_commands(self.data_dir, state, cfg, now, client=fake_tg)
        self.assertEqual(state.telegram_last_update_id, 102)

        updated_fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        self.assertEqual(updated_fm.tasks[0].status, "done")
        # Pause must require confirm token
        self.assertNotEqual(state.projects["visual-novel"].priority_tier, "paused")
        self.assertEqual(len(state.pending_confirmations), 1)
        token = next(iter(state.pending_confirmations.keys()))

        fake_tg2 = FakeTelegramClient(
            updates=[{"update_id": 103, "message": {"chat": {"id": "12345"}, "text": f"confirm {token}"}}]
        )
        poll_and_apply_commands(self.data_dir, state, cfg, now, client=fake_tg2)
        self.assertEqual(state.projects["visual-novel"].priority_tier, "paused")

    def test_quiet_hours_queues_notification(self) -> None:
        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir)
        tz = ZoneInfo(cfg.quiet_hours.timezone)
        night_now = datetime(2026, 12, 6, 22, 30, tzinfo=tz)
        fake_tg = FakeTelegramClient()

        sent = deliver_or_queue_nudge(
            data_dir=self.data_dir,
            state=state,
            cfg=cfg,
            slug="visual-novel",
            text="Draft ready",
            now=night_now,
            client=fake_tg,
        )
        self.assertFalse(sent)
        self.assertEqual(len(fake_tg.sent), 0)
        self.assertEqual(len(state.queued_notifications), 1)
        self.assertIn("Draft ready", (self.data_dir / "DAILY_BRIEF.md").read_text(encoding="utf-8"))

    def test_parse_wake_and_schedule_script(self) -> None:
        cmd = parse_telegram_command("@visual-novel Focus Ch2 on rival")
        self.assertEqual(cmd.kind, "wake")
        self.assertEqual(cmd.target, "visual-novel")
        ps = build_schedule_ps_script("enable", self.data_dir)
        self.assertIn("AgentPM_HourlyTick", ps)
        self.assertIn("AgentPM_WeeklyPortfolio", ps)


if __name__ == "__main__":
    unittest.main()
