"""Step 2A tests: labels (decision #15) and the PM playbook (decision #14)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.change_control import apply_operations, operations_from_payload
from engine.control_room import add_project, init_control_room
from engine.llm_router import LLMRouter
from engine.owner_actions import set_task_label
from engine.playbook import build_playbook, choose_mode, earliest_followup
from engine.runner import run_project_partner
from engine.schemas import (
    Blocker,
    TaskItem,
    TasksFrontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import git_commit_all, load_config, load_state, save_state
from engine.telegram_bot import parse_telegram_command

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)


def day(n: int) -> str:
    return (NOW + timedelta(days=n)).date().isoformat()


class ChooseModeTests(unittest.TestCase):
    def mode(self, tier: str = "medium", **fields) -> str:
        return choose_mode(TaskItem(id="T", title="t", **fields), tier, NOW)[0]

    def test_order_of_checks(self) -> None:
        # 1. blocked wins over everything
        self.assertEqual(self.mode(tier="low", status="blocked", defer_count=2), "unblocking")
        self.assertEqual(self.mode(blocker=Blocker(what="music", expected_date=day(-1))), "unblock_followup")
        # 2. priority conflict: label, or Portfolio Manager tier when there's no label
        self.assertEqual(self.mode(delay_reason="priorities"), "priority_decision")
        self.assertEqual(self.mode(tier="low", defer_count=1), "priority_decision")
        self.assertEqual(self.mode(tier="low", delay_reason="no_time"), "replan")
        # 3. other labels
        self.assertEqual(self.mode(delay_reason="unclear"), "draft_70")
        self.assertEqual(self.mode(delay_reason="not_important"), "offer_drop")
        # 4. neither block nor priorities: warm persistence by explicit skips
        self.assertEqual(self.mode(), "hook_ab")
        self.assertEqual(self.mode(defer_count=1), "near_win")
        self.assertEqual(self.mode(defer_count=2), "candor")
        self.assertEqual(self.mode(defer_count=3), "escalated")
        self.assertEqual(self.mode(delay_reason="putting_off", defer_count=2), "candor")

    def test_playbook_only_for_delayed_tasks_and_deep_work_gets_execution_pack(self) -> None:
        fm = TasksFrontmatter(
            project="p",
            tasks=[
                TaskItem(id="FRESH", title="on track"),
                TaskItem(id="LATE", title="overdue", due_date=day(-3)),
                TaskItem(id="EDIT", title="Edit episode", work_type="deep", defer_count=1),
                TaskItem(id="PARKED", title="parked", defer_count=1, deferred_until=(NOW + timedelta(days=2)).isoformat()),
                TaskItem(id="DONE", title="done", status="done", defer_count=3),
            ],
        )
        items = {i.task_id: i for i in build_playbook(fm, None, "medium", NOW)}
        self.assertEqual(sorted(items), ["EDIT", "LATE"])
        self.assertEqual(items["LATE"].mode, "hook_ab")
        self.assertTrue(items["EDIT"].deep_work)
        self.assertIn("Execution Pack", items["EDIT"].guidance)
        self.assertIn("never split", items["EDIT"].guidance)

    def test_earliest_followup(self) -> None:
        fm = TasksFrontmatter(
            project="p",
            tasks=[
                TaskItem(id="A", title="a", blocker=Blocker(what="x", expected_date=day(3))),
                TaskItem(id="B", title="b", deferred_until=(NOW + timedelta(days=1)).isoformat()),
            ],
        )
        self.assertEqual(earliest_followup(fm, NOW), NOW + timedelta(days=1))


class LabelChangeControlTests(unittest.TestCase):
    def test_ai_labels_apply_but_owner_labels_win(self) -> None:
        fm = TasksFrontmatter(
            project="p",
            tasks=[
                TaskItem(id="A", title="a"),
                TaskItem(id="B", title="b", delay_reason="no_time", reason_source="owner"),
            ],
        )
        payload = {
            "task_changes": [
                {"op": "update_task", "task_id": "A", "fields": {
                    "delay_reason": "blocked",
                    "blocker": {"what": "waiting for music", "who": "music guy", "expected_date": day(4)},
                    "work_type": "deep"}},
                {"op": "update_task", "task_id": "B", "fields": {"delay_reason": "putting_off"}},
            ]
        }
        ops, _ = operations_from_payload(payload, fm)
        result = apply_operations(fm, ops, NOW)
        a = next(t for t in result.tasks.tasks if t.id == "A")
        b = next(t for t in result.tasks.tasks if t.id == "B")
        self.assertEqual((a.delay_reason, a.reason_source, a.work_type, a.work_type_source), ("blocked", "ai", "deep", "ai"))
        self.assertEqual(a.blocker.who, "music guy")
        self.assertEqual(b.delay_reason, "no_time")  # owner's label kept
        self.assertEqual([(c.task_id, c.level) for c in result.queued], [("B", "high")])

    def test_ai_cannot_set_label_sources(self) -> None:
        fm = TasksFrontmatter(project="p", tasks=[TaskItem(id="A", title="a")])
        ops, _ = operations_from_payload(
            {"task_changes": [{"op": "update_task", "task_id": "A", "fields": {"reason_source": "owner"}}]}, fm
        )
        self.assertIsNone(apply_operations(fm, ops, NOW).tasks.tasks[0].reason_source)


class TelegramLabelCommandTests(unittest.TestCase):
    def test_parsing(self) -> None:
        c = parse_telegram_command("blocked T-01 waiting for music guy until 2026-12-20")
        self.assertEqual((c.kind, c.target, c.arg), ("blocked", "T-01", "waiting for music guy|2026-12-20"))
        self.assertEqual(parse_telegram_command("blocked T-01 waiting until 3d").arg, "waiting|3d")
        self.assertEqual(parse_telegram_command("unblocked T-01").kind, "unblocked")
        self.assertEqual(parse_telegram_command("reason T-01 no_time").arg, "no_time")
        c = parse_telegram_command("deep T-01")
        self.assertEqual((c.kind, c.arg), ("work_type", "deep"))


class PlaybookIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "PM_Data"
        ext = root / "Video"
        ext.mkdir()
        (ext / "README.md").write_text("# Video\n", encoding="utf-8")
        init_control_room(self.data_dir)
        add_project(self.data_dir, "video", str(ext), pace="1d")
        self.tasks_path = self.data_dir / "projects" / "video" / "TASKS.md"
        fm = TasksFrontmatter(
            project="video",
            tasks=[
                TaskItem(id="V1", title="Write script", defer_count=2),
                TaskItem(id="V2", title="Edit episode in Resolve", work_type="deep", defer_count=1),
                TaskItem(id="V3", title="Add music", depends_on=["V2"]),
            ],
        )
        self.tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_candor_question_goes_out_without_a_file_and_playbook_reaches_ai(self) -> None:
        seen: list[dict] = []

        def handler(_cfg, _sys, user_prompt) -> str:
            seen.append(json.loads(user_prompt))
            return json.dumps(
                {
                    "status_update": {"summary": "ok"},
                    "nudge_task_id": "V1",
                    "telegram_nudge": "The script seems heavy right now: shall I prepare more of it, or move it to Thursday?",
                }
            )

        res = run_project_partner(self.data_dir, "video", router=LLMRouter(mock_handler=handler), now=NOW)
        modes = {p["task_id"]: p["mode"] for p in seen[0]["pm_playbook"]}
        self.assertEqual(modes, {"V1": "candor", "V2": "near_win"})
        self.assertTrue(next(p for p in seen[0]["pm_playbook"] if p["task_id"] == "V2")["deep_work"])
        self.assertIsNotNone(res.nudge_text)  # question allowed without a prepared file
        status = (self.data_dir / "projects" / "video" / "STATUS.md").read_text(encoding="utf-8")
        self.assertIn("V2`: near_win + execution pack", status)

    def test_hook_nudge_still_needs_prepared_work(self) -> None:
        def handler(*_):
            return json.dumps({"status_update": {"summary": "ok"}, "nudge_task_id": "V2", "telegram_nudge": "Edit now?"})

        res = run_project_partner(self.data_dir, "video", router=LLMRouter(mock_handler=handler), now=NOW)
        self.assertIsNone(res.nudge_text)
        self.assertIn("Prepared-Work Gate", res.nudge_blocked_reason or "")

    def test_owner_blocked_command_sets_label_and_wakes_on_expected_date(self) -> None:
        cfg = load_config(self.data_dir)
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        far = (NOW + timedelta(days=10)).isoformat(timespec="seconds")
        state.projects["video"].next_check = far
        save_state(self.data_dir, state)
        msg = set_task_label(self.data_dir, "V3", NOW, blocker_text="waiting for music guy", until="2d")
        self.assertIn("blocked: waiting for music guy", msg)
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        v3 = next(t for t in fm.tasks if t.id == "V3")
        self.assertEqual((v3.status, v3.delay_reason, v3.reason_source), ("blocked", "blocked", "owner"))
        self.assertEqual(v3.blocker.expected_date, day(2))
        state = load_state(self.data_dir, cfg.quiet_hours.timezone)
        self.assertLess(datetime.fromisoformat(state.projects["video"].next_check), NOW + timedelta(days=3))
        # clearing it
        set_task_label(self.data_dir, "V3", NOW, clear_reason=True)
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        v3 = next(t for t in fm.tasks if t.id == "V3")
        self.assertEqual((v3.status, v3.delay_reason, v3.blocker), ("todo", None, None))

    def test_unknown_reason_is_rejected(self) -> None:
        self.assertIn("Unknown reason", set_task_label(self.data_dir, "V1", NOW, reason="tired"))


if __name__ == "__main__":
    unittest.main()
