"""Step 3 tests: onboarding from a freestyle brief, project management commands, brief changes."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from engine.control_room import add_project, init_control_room, remove_project, rename_project, set_project_path
from engine.llm_router import LLMResponse, LLMRouter
from engine.onboarding import (
    ProjectDescription,
    answer_session,
    approve_session,
    load_session,
    revise_session,
    start_session,
)
from engine.runner import run_project_partner
from engine.schemas import TasksFrontmatter, load_validated_frontmatter
from engine.state_store import load_config, load_project_config, load_state
from engine.telegram_bot import parse_telegram_command, poll_and_apply_commands

from tests.test_step2b_telegram import FakeTelegram, msg, tap

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=TZ)

DRAFT = {
    "project": {
        "goal": "Publish a weekly horror story video series",
        "why_it_matters": "Side income and building the Midnight Story brand",
        "owner_wants": ["income", "fun"],
        "success_looks_like": ["1,000 subscribers by March"],
        "deadlines": [{"what": "First episode", "date": "2027-01-10", "hard": False}],
        "hours_per_week": 5,
        "constraints": ["No paid ads"],
        "summary_markdown": "Weekly short horror stories, narrated, posted on YouTube and Instagram.",
    },
    "key_assumptions": [{"statement": "Short horror stories grow fast", "confidence": "assumed"}],
    "milestones": [{"id": "M1", "title": "Episode 1 live", "due_date": "2027-01-10"}],
    "tasks": [
        {"id": "S-01", "title": "Write episode 1 script", "est_hours": 2, "milestone": "M1", "work_type": "normal"},
        {"id": "S-02", "title": "Edit episode 1", "est_hours": 4, "depends_on": ["S-01"], "milestone": "M1", "work_type": "deep"},
    ],
    "open_questions": [],
}


def onboarding_handler(questions: list[str]):
    seen: list[dict] = []

    def handler(_cfg, _system, user):
        payload = json.loads(user)
        seen.append(payload)
        if payload["stage"] == "questions":
            return json.dumps({"questions": questions, "suggested_slug": "Story Series", "display_name": "Story Series"})
        draft = json.loads(json.dumps(DRAFT))
        if payload.get("change_request"):
            draft["tasks"].append({"id": "S-03", "title": "Thumbnail", "est_hours": 1})
        return json.dumps(draft)

    return handler, seen


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "PM_Data"
        init_control_room(self.data_dir)
        self.cfg = load_config(self.data_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()


class SessionTests(Base):
    def test_questions_answers_draft_approve(self) -> None:
        handler, seen = onboarding_handler(["What's the deadline for episode 1?"])
        router = LLMRouter(mock_handler=handler)
        s = start_session(self.data_dir, self.cfg, router, "A weekly horror story channel.", NOW)
        self.assertEqual((s.status, s.slug), ("questions", "story_series"))
        s = answer_session(self.data_dir, self.cfg, router, s.id, "January 10, not fixed.")
        self.assertEqual(s.status, "review")
        self.assertEqual(seen[1]["questions_and_answers"][0]["answers"], ["January 10, not fixed."])
        s = revise_session(self.data_dir, self.cfg, router, s.id, "add a thumbnail task")
        self.assertEqual(len(s.draft["tasks"]), 3)
        slug = approve_session(self.data_dir, s.id, NOW)
        proj_dir = self.data_dir / "projects" / slug
        self.assertEqual((proj_dir / "BRIEF.md").read_text(encoding="utf-8").strip(), "A weekly horror story channel.")
        desc, body = load_validated_frontmatter(proj_dir / "PROJECT.md", ProjectDescription)
        self.assertEqual(desc.owner_wants, ["income", "fun"])
        self.assertIn("Introduction interview", body)
        tasks, _ = load_validated_frontmatter(proj_dir / "TASKS.md", TasksFrontmatter)
        by_id = {t.id: t for t in tasks.tasks}
        self.assertEqual(by_id["S-02"].depends_on, ["S-01"])
        self.assertEqual((by_id["S-02"].work_type, by_id["S-02"].work_type_source), ("deep", "owner"))
        self.assertIsNotNone(load_project_config(self.data_dir, slug).brief_sha256)
        self.assertTrue((self.data_dir / "workspaces" / slug).exists())
        self.assertEqual(load_session(self.data_dir, s.id).status, "done")

    def test_complete_brief_goes_straight_to_draft(self) -> None:
        handler, _ = onboarding_handler([])
        s = start_session(self.data_dir, self.cfg, LLMRouter(mock_handler=handler), "Everything said.", NOW)
        self.assertEqual(s.status, "review")


class TelegramOnboardingTests(Base):
    def test_full_flow_over_telegram(self) -> None:
        self.assertEqual(parse_telegram_command("new project").kind, "new_project")
        self.assertEqual(parse_telegram_command("Start new project: a game").arg, "a game")
        handler, _ = onboarding_handler(["Hours per week?"])
        router = LLMRouter(mock_handler=handler)
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        tg = FakeTelegram([msg(1, "new project")])
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("in your own words", acks[0])
        tg.updates = [msg(2, "A weekly horror story channel on YouTube.")]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("Hours per week?", acks[0])
        tg.updates = [msg(3, "About 5 hours")]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        text, rows = acks[0]
        self.assertIn("First 2 tasks", text)
        tg.updates = [tap(4, rows[0][0]["callback_data"])]
        _, acks = poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("created", acks[0])
        self.assertTrue((self.data_dir / "projects" / "story_series" / "PROJECT.md").exists())


class ProjectCommandTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.ext = self.root / "Ext"
        self.ext.mkdir()
        add_project(self.data_dir, "game", str(self.ext))

    def test_rename_set_path_remove(self) -> None:
        proj = rename_project(self.data_dir, "game", "roblox_game", "Roblox Game")
        self.assertEqual((proj.slug, proj.display_name), ("roblox_game", "Roblox Game"))
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        self.assertIn("roblox_game", state.projects)
        other = self.root / "Other"
        other.mkdir()
        self.assertEqual(set_project_path(self.data_dir, "roblox_game", str(other)).target_dir, str(other.resolve()))
        archive = remove_project(self.data_dir, "roblox_game")
        self.assertTrue((archive / "config.json").exists())
        self.assertTrue(self.ext.exists())  # real folder untouched
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        self.assertNotIn("roblox_game", state.projects)

    def test_brief_change_is_noticed_once(self) -> None:
        proj_dir = self.data_dir / "projects" / "game"
        (proj_dir / "BRIEF.md").write_text("Version 1", encoding="utf-8")
        seen: list[dict] = []

        def handler(_c, _s, user):
            seen.append(json.loads(user))
            return json.dumps({"status_update": {"summary": "ok"}})

        router = LLMRouter(mock_handler=handler)
        run_project_partner(self.data_dir, "game", router=router, now=NOW)  # first sight: stores the hash
        (proj_dir / "BRIEF.md").write_text("Version 2 with a new goal", encoding="utf-8")
        run_project_partner(self.data_dir, "game", router=router, now=NOW)
        run_project_partner(self.data_dir, "game", router=router, now=NOW)
        self.assertIsNone(seen[0]["brief_changed"])
        self.assertIsNotNone(seen[1]["brief_changed"])
        self.assertIn("new goal", seen[1]["owner_brief"])
        self.assertIsNone(seen[2]["brief_changed"])


class CliTests(Base):
    def test_non_interactive_flow_for_coding_agents(self) -> None:
        import io
        from contextlib import redirect_stdout

        import pm

        handler, _ = onboarding_handler(["Hours per week?"])

        def fake_complete(self_router, role_cfg, system_prompt, user_prompt, **_kw):
            return LLMResponse(content=handler(role_cfg, system_prompt, user_prompt), provider="mock", model="m", estimated_cost_usd=0.0)

        brief = self.root / "brief.md"
        brief.write_text("A horror story channel.", encoding="utf-8")
        answers = self.root / "answers.md"
        answers.write_text("5 hours", encoding="utf-8")
        with mock.patch.object(LLMRouter, "complete", fake_complete):
            out = io.StringIO()
            with redirect_stdout(out):
                pm.main(["--data-dir", str(self.data_dir), "new-project", "--non-interactive", "--brief", str(brief)])
            session_id = out.getvalue().split("SESSION ")[1].split()[0]
            self.assertIn("Hours per week?", out.getvalue())
            out = io.StringIO()
            with redirect_stdout(out):
                pm.main(["--data-dir", str(self.data_dir), "new-project", "--session", session_id, "--answers", str(answers)])
            self.assertIn("approve with", out.getvalue())
            out = io.StringIO()
            with redirect_stdout(out):
                pm.main(["--data-dir", str(self.data_dir), "new-project", "--session", session_id, "--approve"])
            self.assertIn("created", out.getvalue())


if __name__ == "__main__":
    unittest.main()
