"""Step 2B tests: drafts to phone, buttons, weekly plan, digest, decision cards, plain language."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from engine.change_control import add_pending, apply_operations, load_pending, operations_from_payload
from engine.control_room import add_project, init_control_room
from engine.critical_path import analyze_schedule
from engine.llm_router import LLMProviderError, LLMRouter
from engine.runner import build_decision_cards, run_portfolio_review, run_project_partner
from engine.schemas import (
    Milestone,
    ModelRoleConfig,
    TaskItem,
    TasksFrontmatter,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import git_commit_all, list_project_configs, load_config, load_state, save_state
from engine.telegram_bot import parse_telegram_command, poll_and_apply_commands
from engine.telegram_ui import (
    draft_message,
    flush_queue,
    handle_callback,
    maybe_send_daily_digest,
    send_partner_result,
    send_weekly_plan,
)

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=TZ)  # Monday 11:00, outside quiet hours
NIGHT = datetime(2026, 12, 14, 23, 0, tzinfo=TZ)


def day(n: int) -> str:
    return (NOW + timedelta(days=n)).date().isoformat()


class FakeTelegram:
    def __init__(self, updates=None):
        self.token = "x"
        self.chat_id = "1"
        self.configured = True
        self.updates = list(updates or [])
        self.rich: list[tuple[str, object]] = []
        self.docs: list[Path] = []
        self.plain: list[str] = []

    def get_updates(self, offset):
        ups, self.updates = self.updates, []
        return ups

    def send_rich(self, text, buttons=None, chat_id=None):
        self.rich.append((text, buttons))
        return True

    def send_message(self, text, chat_id=None):
        self.plain.append(text)
        return True

    def send_document(self, path, caption="", buttons=None, chat_id=None):
        self.docs.append(Path(path))
        return True

    def answer_callback(self, callback_id, text=""):
        pass

    def download_file(self, file_id, max_bytes=200_000):
        return None


def msg(uid: int, text: str) -> dict:
    return {"update_id": uid, "message": {"chat": {"id": 1}, "text": text}}


def tap(uid: int, data: str) -> dict:
    return {"update_id": uid, "callback_query": {"id": str(uid), "data": data, "message": {"chat": {"id": 1}}}}


class Base(unittest.TestCase):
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
            milestones=[Milestone(id="M1", title="Episode 4", due_date=day(2), hard_deadline=False)],
            tasks=[
                TaskItem(id="V1", title="Write script", est_hours=6, milestone="M1"),
                TaskItem(id="V2", title="Record", est_hours=6, depends_on=["V1"], milestone="M1"),
            ],
        )
        self.tasks_path.write_text(render_tasks_markdown(fm), encoding="utf-8")
        git_commit_all(self.data_dir, "Seed")
        self.cfg = load_config(self.data_dir)
        self.state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def tasks(self) -> dict[str, TaskItem]:
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        return {t.id: t for t in fm.tasks}


class DraftDeliveryTests(Base):
    def test_draft_message_rules(self) -> None:
        d = self.data_dir / "drafts"
        d.mkdir()
        short = d / "a.md"
        short.write_text("# Checklist\n- one\n- two", encoding="utf-8")
        text, doc = draft_message("Prepared a checklist.", short)
        self.assertIn("- two", text)
        self.assertIsNone(doc)
        long = d / "b.md"
        long.write_text("x" * 5000, encoding="utf-8")
        text, doc = draft_message("Prepared a script.", long)
        self.assertIn("Preview:", text)
        self.assertEqual(doc, long)
        blend = d / "scene.blend"
        blend.write_bytes(b"\x00\xff\x10binary")
        text, doc = draft_message("Prepared a scene.", blend)
        self.assertIn("not suited to a phone preview", text)
        self.assertEqual(doc, blend)

    def test_partner_result_gets_buttons_and_cards_dont_count_as_nudges(self) -> None:
        class R:
            slug = "video"
            status = "ok"
            nudge_text = "Script outline ready."
            nudge_task_id = "V1"
            artifact_path = None
            decision_cards = [{"task_id": "V1", "text": "Critical task slipping: V1"}]

        tg = FakeTelegram()
        proj = list_project_configs(self.data_dir)[0]
        sent, queued = send_partner_result(self.data_dir, self.state, self.cfg, proj, R(), NOW, tg)
        self.assertEqual((sent, queued), (2, 0))
        reminder_buttons = [b["callback_data"] for row in tg.rich[0][1] for b in row]
        self.assertEqual(reminder_buttons, ["fb_u|video|V1", "fb_r|video|V1", "done|V1", "later|V1"])
        card_buttons = [b["callback_data"] for row in tg.rich[1][1] for b in row]
        self.assertEqual(len(card_buttons), 5)
        self.assertEqual(self.state.daily_counters.nudges_sent, 1)

    def test_quiet_hours_queue_keeps_buttons_and_flush_sends_them(self) -> None:
        class R:
            slug = "video"
            status = "ok"
            nudge_text = "Ready."
            nudge_task_id = "V1"
            artifact_path = None
            decision_cards = []

        tg = FakeTelegram()
        proj = list_project_configs(self.data_dir)[0]
        send_partner_result(self.data_dir, self.state, self.cfg, proj, R(), NIGHT, tg)
        self.assertEqual(tg.rich, [])
        self.assertEqual(len(self.state.queued_notifications[0].buttons), 2)
        morning = NIGHT + timedelta(hours=10)
        self.assertEqual(flush_queue(self.data_dir, self.state, self.cfg, morning, tg), 1)
        self.assertIsNotNone(tg.rich[0][1])
        self.assertEqual(self.state.queued_notifications, [])


class ButtonTests(Base):
    def cb(self, data: str):
        return handle_callback(self.data_dir, self.state, self.cfg, NOW, data, lambda _t: None)

    def test_useful_redo_done_later_reason(self) -> None:
        out, wake = self.cb("fb_u|video|V1")
        log = (self.data_dir / "projects" / "video" / "FEEDBACK_LOG.jsonl").read_text(encoding="utf-8")
        self.assertIn('"useful"', log)
        out, wake = self.cb("fb_r|video|V1")
        self.assertIn("Redo", wake["video"])
        self.assertEqual(self.state.awaiting_input.kind, "redo_note")
        out, _ = self.cb("later|V2")
        text, rows = out[0]
        self.assertIn("later by 1d", text)
        self.assertEqual(rows[0][0]["callback_data"], "rsn|V2|no_time")
        self.cb("rsn|V2|no_time")
        self.assertEqual(self.tasks()["V2"].delay_reason, "no_time")
        self.cb("done|V1")
        self.assertEqual(self.tasks()["V1"].status, "done")

    def test_decision_card_tap_logs_and_asks_reason(self) -> None:
        out, wake = self.cb("card|video|V1|move")
        self.assertIn("Move the milestone", wake["video"])
        decisions = (self.data_dir / "projects" / "video" / "DECISIONS_RISKS.md").read_text(encoding="utf-8")
        self.assertIn("Move the milestone", decisions)
        tg = FakeTelegram([msg(1, "editor is sick this week")])
        poll_and_apply_commands(self.data_dir, self.state, self.cfg, NOW, client=tg, router=None)
        decisions = (self.data_dir / "projects" / "video" / "DECISIONS_RISKS.md").read_text(encoding="utf-8")
        self.assertIn("editor is sick", decisions)


class DigestTests(Base):
    def test_daily_digest_once_and_approve_all(self) -> None:
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        ops, _ = operations_from_payload(
            {"task_changes": [{"op": "update_task", "task_id": "V2", "fields": {"priority": "p1"}}]}, fm
        )
        add_pending(self.data_dir, "video", apply_operations(fm, ops, NOW).queued)
        tg = FakeTelegram()
        self.assertTrue(maybe_send_daily_digest(self.data_dir, self.state, self.cfg, NOW, tg))
        self.assertFalse(maybe_send_daily_digest(self.data_dir, self.state, self.cfg, NOW + timedelta(hours=2), tg))
        rows = tg.rich[0][1]
        self.assertEqual(rows[-1][0]["callback_data"], "apr_all")
        out, _ = handle_callback(self.data_dir, self.state, self.cfg, NOW, "apr_all", lambda _t: None)
        self.assertIn("Approved", out[0])
        self.assertEqual(self.tasks()["V2"].priority, "p1")
        self.assertEqual(load_pending(self.data_dir, "video").changes, [])


class DecisionCardTests(Base):
    def test_card_once_per_slip(self) -> None:
        fm, _ = load_validated_frontmatter(self.tasks_path, TasksFrontmatter)
        fm.tasks[0].defer_count = 1
        a = analyze_schedule(fm, NOW, daily_capacity_hours=6)  # tight but not late: only V1 slipped
        cards = build_decision_cards(fm, a, NOW)
        self.assertEqual([c["task_id"] for c in cards], ["V1"])
        self.assertIn("Critical task slipping", cards[0]["text"])
        self.assertEqual(build_decision_cards(fm, a, NOW), [])
        fm.tasks[0].defer_count = 2  # a new slip
        self.assertEqual(len(build_decision_cards(fm, a, NOW)), 1)


class PlainLanguageTests(Base):
    def test_understood_message_is_confirmed_before_acting(self) -> None:
        seen = {}

        def handler(cfg, system, user):
            seen["provider"] = cfg.provider
            seen["context"] = json.loads(user)
            return json.dumps({"command": "later V2 2d", "confidence": 0.9})

        router = LLMRouter(mock_handler=handler)
        tg = FakeTelegram([msg(1, "push the recording to wednesday")])
        _, acks = poll_and_apply_commands(self.data_dir, self.state, self.cfg, NOW, client=tg, router=router)
        text, rows = acks[0]
        self.assertEqual(text, "Did you mean: later V2 2d ?")
        self.assertEqual(self.tasks()["V2"].defer_count, 0)  # nothing done yet
        self.assertEqual(seen["context"]["projects"][0]["open_tasks"][1]["id"], "V2")
        yes = rows[0][0]["callback_data"]
        tg.updates = [tap(2, yes)]
        poll_and_apply_commands(self.data_dir, self.state, self.cfg, NOW, client=tg, router=router)
        self.assertEqual(self.tasks()["V2"].defer_count, 1)

    def test_not_understood_gets_did_you_mean(self) -> None:
        router = LLMRouter(mock_handler=lambda *_: json.dumps({"command": None}))
        tg = FakeTelegram([msg(1, "dnoe V1")])
        _, acks = poll_and_apply_commands(self.data_dir, self.state, self.cfg, NOW, client=tg, router=router)
        self.assertIn("Did you mean 'done'?", acks[0])

    def test_chain_falls_back_to_next_provider(self) -> None:
        calls = []

        def handler(cfg, system, user):
            calls.append(cfg.provider)
            if cfg.provider == "gemini":
                raise LLMProviderError("quota exceeded")
            return "ok"

        router = LLMRouter(mock_handler=handler)
        chain = [ModelRoleConfig(provider="gemini", model="g"), ModelRoleConfig(provider="openai_compat", model="o")]
        self.assertEqual(router.complete_chain(chain, "s", "u").content, "ok")
        self.assertEqual(calls, ["gemini", "openai_compat"])

    def test_help_status_add(self) -> None:
        tg = FakeTelegram([msg(1, "help"), msg(2, "status"), msg(3, "add video Thumbnail ideas")])
        _, acks = poll_and_apply_commands(self.data_dir, self.state, self.cfg, NOW, client=tg, router=None)
        self.assertIn("shortcuts", acks[0].lower())
        self.assertIn("video", acks[1])
        self.assertIn("Added VID-03", acks[2])
        self.assertIn("VID-03", self.tasks())


class WeeklyPlanTests(Base):
    def test_plan_sent_with_buttons_and_change_request_reruns(self) -> None:
        instructions = []

        def handler(cfg, system, user):
            ctx = json.loads(user)
            instructions.append(ctx.get("owner_instruction"))
            return json.dumps(
                {
                    "weekly_plan_markdown": "# Weekly Portfolio Plan\n\nvideo: 8h\n",
                    "telegram_summary": "15h this week. Video: 8h.",
                    "tier_updates": {},
                }
            )

        router = LLMRouter(mock_handler=handler)
        weekly = run_portfolio_review(self.data_dir, router=router, now=NOW, run_strategic=False)
        state = load_state(self.data_dir, self.cfg.quiet_hours.timezone)
        tg = FakeTelegram()
        self.assertTrue(send_weekly_plan(self.data_dir, state, self.cfg, weekly, NOW, tg))
        self.assertIn("15h this week", tg.rich[0][0])
        self.assertEqual(tg.docs, [weekly])
        tg.updates = [tap(1, "plan_chg"), msg(2, "more hours for the video series")]
        poll_and_apply_commands(self.data_dir, state, self.cfg, NOW, client=tg, router=router)
        self.assertEqual(instructions, [None, "more hours for the video series"])
        self.assertEqual(len(tg.docs), 2)  # updated plan sent again


if __name__ == "__main__":
    unittest.main()
