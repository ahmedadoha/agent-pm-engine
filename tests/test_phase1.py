"""Phase 1 unit tests: schemas, sandbox, scheduler guards, and local Git Undo."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.control_room import add_project, format_status_table, init_control_room
from engine.sandbox import (
    SandboxViolationError,
    scan_project_readonly,
    verify_prepared_artifact,
    write_prepared_draft,
)
from engine.scheduler import apply_schedule_guards
from engine.schemas import (
    ProjectConfig,
    ProjectScheduleState,
    ScheduleBoundsConfig,
    TaskItem,
    TasksFrontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import RunLock, git_commit_all, git_has_remote, git_revert_paths


class Phase1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "PM_Data"
        self.ext_dir = self.root / "ExternalProject"
        self.ext_dir.mkdir(parents=True)
        (self.ext_dir / "README.md").write_text("# Demo Project\nHello world.\n", encoding="utf-8")
        (self.ext_dir / ".env").write_text("SECRET_KEY=supersecret\n", encoding="utf-8")
        (self.ext_dir / "binary.bin").write_bytes(b"\x00\x01\x02\x03")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_and_add_project_no_sidecar_pollution(self) -> None:
        init_control_room(self.data_dir)
        self.assertFalse(git_has_remote(self.data_dir))
        proj = add_project(self.data_dir, "demo", str(self.ext_dir), pace="3d")
        self.assertEqual(proj.slug, "demo")
        # External directory must have zero added files
        ext_files = {p.name for p in self.ext_dir.iterdir()}
        self.assertEqual(ext_files, {"README.md", ".env", "binary.bin"})
        table = format_status_table(self.data_dir)
        self.assertIn("demo", table)

    def test_readonly_scan_skips_secrets_and_binaries(self) -> None:
        scan = scan_project_readonly(str(self.ext_dir))
        self.assertTrue(scan.exists)
        rel_paths = [f.rel_path for f in scan.files]
        self.assertIn("README.md", rel_paths)
        self.assertNotIn(".env", rel_paths)
        self.assertIn("README.md", scan.excerpts)
        self.assertNotIn("binary.bin", scan.excerpts)

    def test_write_scope_confinement_blocks_traversal(self) -> None:
        init_control_room(self.data_dir)
        add_project(self.data_dir, "demo", str(self.ext_dir))
        cfg = ProjectConfig(
            slug="demo",
            display_name="Demo",
            target_dir=str(self.ext_dir),
            write_scope=str(self.ext_dir / "_agent_drafts"),
        )
        with self.assertRaises(SandboxViolationError):
            write_prepared_draft(self.data_dir, cfg, "../escape.md", "bad")

        written = write_prepared_draft(self.data_dir, cfg, "T1_draft.md", "# Draft\nReady.")
        self.assertTrue(written.exists())
        ok, _, _ = verify_prepared_artifact(self.data_dir, cfg, "T1_draft.md")
        self.assertTrue(ok)

    def test_scheduler_deadline_cap_and_30_day_ceiling(self) -> None:
        tz = ZoneInfo("Europe/Berlin")
        now = datetime(2026, 12, 6, 10, 0, tzinfo=tz)
        bounds = ScheduleBoundsConfig()
        state = ProjectScheduleState(
            priority_tier="medium",
            allowed_interval_days=(2, 5),
            next_check=now.isoformat(),
        )
        tasks = TasksFrontmatter(
            project="demo",
            tasks=[
                TaskItem(
                    id="D-1",
                    title="Submit pitch",
                    status="todo",
                    due_date="2026-12-16",
                    hard_deadline=True,
                )
            ],
        )
        # Request 25d snooze -> must be capped to 2026-12-14T18:00 (48h before 2026-12-16T18:00)
        decision = apply_schedule_guards(
            now=now,
            project_state=state,
            tasks_fm=tasks,
            bounds=bounds,
            proposed_snooze_until=now + timedelta(days=25),
        )
        self.assertEqual(decision.next_check, datetime(2026, 12, 14, 18, 0, tzinfo=tz))
        self.assertIn("hard_deadline_minus_48h", decision.applied_guards)

        # Without hard deadline, 45d snooze -> capped at 30d + escalated to PM
        no_deadline = TasksFrontmatter(project="demo", tasks=[])
        decision_30 = apply_schedule_guards(
            now=now,
            project_state=state,
            tasks_fm=no_deadline,
            bounds=bounds,
            proposed_snooze_until=now + timedelta(days=45),
        )
        self.assertEqual(decision_30.next_check, now + timedelta(days=30))
        self.assertTrue(decision_30.pending_pm_review)
        self.assertIn("max_snooze_ceiling_30d", decision_30.applied_guards)

    def test_git_revert_on_invalid_yaml_frontmatter(self) -> None:
        init_control_room(self.data_dir)
        add_project(self.data_dir, "demo", str(self.ext_dir))
        tasks_path = self.data_dir / "projects" / "demo" / "TASKS.md"

        valid_fm = TasksFrontmatter(
            project="demo",
            tasks=[TaskItem(id="T-01", title="First step", status="todo")],
        )
        tasks_path.write_text(render_tasks_markdown(valid_fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Add T-01")

        # Corrupt TASKS.md with invalid status
        tasks_path.write_text("---\nproject: demo\ntasks:\n  - id: T-01\n    title: Bad\n    status: invalid_status\n---\n", encoding="utf-8")
        with self.assertRaises(Exception):
            load_validated_frontmatter(tasks_path, TasksFrontmatter)
        git_revert_paths(self.data_dir, [tasks_path])

        reverted_fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        self.assertEqual(reverted_fm.tasks[0].status, "todo")

    def test_run_lock_acquire_and_release(self) -> None:
        init_control_room(self.data_dir)
        with RunLock(self.data_dir):
            self.assertTrue((self.data_dir / "run.lock").exists())
        self.assertFalse((self.data_dir / "run.lock").exists())


if __name__ == "__main__":
    unittest.main()
