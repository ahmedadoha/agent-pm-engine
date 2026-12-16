"""Daemonless Telegram polling (getUpdates), command parser, quiet hours, and commit-before-send."""

from __future__ import annotations

import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from engine.owner_actions import (
    decide_change,
    defer_task,
    list_pending_changes,
    mark_task_done,
    set_task_label,
)
from engine.scheduler import apply_schedule_guards, parse_pace_days
from engine.schemas import (
    PendingConfirmation,
    PortfolioConfig,
    PortfolioState,
    QueuedNotification,
    TasksFrontmatter,
    atomic_write_text,
    load_validated_frontmatter,
    render_tasks_markdown,
)
from engine.state_store import git_commit_all, list_project_configs, save_state


@dataclass
class ParsedCommand:
    kind: str  # "done" | "snooze" | "pause" | "kill" | "confirm" | "wake" | "unknown"
    target: Optional[str] = None
    arg: Optional[str] = None
    raw: str = ""


class TelegramClient:
    """Minimal stdlib Telegram Bot API client (getUpdates + sendMessage + getMe)."""

    def __init__(self, token: Optional[str] = None, chat_id: Optional[str] = None) -> None:
        self.token = (token or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe")

    def get_updates(self, offset: int) -> list[dict[str, Any]]:
        res = self._call("getUpdates", {"offset": offset, "timeout": 0, "limit": 50})
        return res.get("result") or []

    def send_rich(
        self,
        text: str,
        buttons: Optional[list[list[dict[str, str]]]] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """sendMessage with an optional inline keyboard (rows of {text, callback_data})."""
        target_chat = (chat_id or self.chat_id).strip()
        if not target_chat:
            return False
        payload: dict[str, Any] = {"chat_id": target_chat, "text": text[:4096]}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        try:
            return bool(self._call("sendMessage", payload).get("ok"))
        except (urllib.error.URLError, RuntimeError, ValueError):
            return False

    def send_document(
        self,
        path: Path,
        caption: str = "",
        buttons: Optional[list[list[dict[str, str]]]] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """sendDocument (multipart upload, stdlib only)."""
        target_chat = (chat_id or self.chat_id).strip()
        if not (self.token and target_chat and path.exists()):
            return False
        boundary = "----agentpm" + secrets.token_hex(8)
        fields: dict[str, str] = {"chat_id": target_chat, "caption": caption[:1024]}
        if buttons:
            fields["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        body = b""
        for name, value in fields.items():
            body += (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n"
            ).encode("utf-8")
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{path.name}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/sendDocument",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
        except (urllib.error.URLError, ValueError):
            return False

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})
        except (urllib.error.URLError, RuntimeError, ValueError):
            pass

    def download_file(self, file_id: str, max_bytes: int = 200_000) -> Optional[bytes]:
        """Download a file the owner sent (e.g. a project brief). Returns None on failure."""
        try:
            info = self._call("getFile", {"file_id": file_id}).get("result") or {}
            file_path = info.get("file_path")
            if not file_path or int(info.get("file_size") or 0) > max_bytes:
                return None
            url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
            with urllib.request.urlopen(url, timeout=30) as resp:
                return resp.read(max_bytes + 1)[:max_bytes]
        except (urllib.error.URLError, RuntimeError, ValueError):
            return None

    def send_message(self, text: str, chat_id: Optional[str] = None) -> bool:
        target_chat = (chat_id or self.chat_id).strip()
        if not target_chat:
            return False
        res = self._call("sendMessage", {"chat_id": target_chat, "text": text})
        return bool(res.get("ok"))


def is_quiet_hours(cfg: PortfolioConfig, now: datetime) -> bool:
    tz = ZoneInfo(cfg.quiet_hours.timezone)
    local_now = now.astimezone(tz).time()
    start_h, start_m = (int(x) for x in cfg.quiet_hours.start.split(":"))
    end_h, end_m = (int(x) for x in cfg.quiet_hours.end.split(":"))
    start_t = time(start_h, start_m)
    end_t = time(end_h, end_m)
    if start_t <= end_t:
        return start_t <= local_now < end_t
    return local_now >= start_t or local_now < end_t


def parse_telegram_command(text: str) -> ParsedCommand:
    cleaned = text.strip()
    if not cleaned:
        return ParsedCommand(kind="unknown", raw=text)

    if cleaned.startswith("@"):
        parts = cleaned[1:].split(None, 1)
        slug = parts[0].strip().lower()
        msg = parts[1].strip() if len(parts) > 1 else "User requested check-in."
        return ParsedCommand(kind="wake", target=slug, arg=msg, raw=text)

    m_done = re.match(r"^done\s+([A-Za-z0-9_-]+)(?:\s+(\d+(?:[.,]\d+)?)\s*h?)?$", cleaned, flags=re.IGNORECASE)
    if m_done:
        hours = m_done.group(2).replace(",", ".") if m_done.group(2) else None
        return ParsedCommand(kind="done", target=m_done.group(1), arg=hours, raw=text)

    m_later = re.match(r"^later\s+([A-Za-z0-9_-]+)(?:\s+(\d+(?:[.,]\d+)?)d)?(?:\s+(.+))?$", cleaned, flags=re.IGNORECASE)
    if m_later:
        days = m_later.group(2).replace(",", ".") if m_later.group(2) else "1"
        reason = (m_later.group(3) or "").strip()
        return ParsedCommand(kind="later", target=m_later.group(1), arg=f"{days}|{reason}", raw=text)

    m_decide = re.match(r"^(approve|reject)\s+(C[0-9A-Fa-f]{4,6})$", cleaned, flags=re.IGNORECASE)
    if m_decide:
        return ParsedCommand(kind=m_decide.group(1).lower(), target=m_decide.group(2).upper(), raw=text)

    if re.match(r"^(changes|pending)$", cleaned, flags=re.IGNORECASE):
        return ParsedCommand(kind="changes", raw=text)

    m_blocked = re.match(
        r"^blocked\s+([A-Za-z0-9_-]+)(?:\s+(.*?))?(?:\s+until\s+(\S+))?$", cleaned, flags=re.IGNORECASE
    )
    if m_blocked:
        what = (m_blocked.group(2) or "").strip()
        until = (m_blocked.group(3) or "").strip()
        return ParsedCommand(kind="blocked", target=m_blocked.group(1), arg=f"{what}|{until}", raw=text)

    m_unblocked = re.match(r"^(unblocked|clear)\s+([A-Za-z0-9_-]+)$", cleaned, flags=re.IGNORECASE)
    if m_unblocked:
        return ParsedCommand(kind="unblocked", target=m_unblocked.group(2), raw=text)

    m_reason = re.match(r"^reason\s+([A-Za-z0-9_-]+)\s+(\S+)$", cleaned, flags=re.IGNORECASE)
    if m_reason:
        return ParsedCommand(kind="reason", target=m_reason.group(1), arg=m_reason.group(2), raw=text)

    m_new = re.match(r"^(?:start\s+)?new\s+project\b[:\s]*(.*)$", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if m_new:
        return ParsedCommand(kind="new_project", arg=m_new.group(1).strip(), raw=text)

    if re.match(r"^(help|\?|commands)$", cleaned, flags=re.IGNORECASE):
        return ParsedCommand(kind="help", raw=text)
    m_note = re.match(r"^note\s+([A-Za-z0-9_-]+)\s+(.+)$", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if m_note:
        return ParsedCommand(kind="note", target=m_note.group(1).lower(), arg=m_note.group(2).strip(), raw=text)
    if re.match(r"^charter$", cleaned, flags=re.IGNORECASE):
        return ParsedCommand(kind="charter", raw=text)
    if re.match(r"^status$", cleaned, flags=re.IGNORECASE):
        return ParsedCommand(kind="status", raw=text)
    m_add = re.match(r"^add\s+([A-Za-z0-9_-]+)\s+(.+)$", cleaned, flags=re.IGNORECASE)
    if m_add:
        return ParsedCommand(kind="add", target=m_add.group(1).lower(), arg=m_add.group(2).strip(), raw=text)

    m_work = re.match(r"^(deep|normal)\s+([A-Za-z0-9_-]+)$", cleaned, flags=re.IGNORECASE)
    if m_work:
        return ParsedCommand(kind="work_type", target=m_work.group(2), arg=m_work.group(1).lower(), raw=text)

    m_snooze = re.match(r"^snooze\s+([A-Za-z0-9_-]+)\s+(\S+)$", cleaned, flags=re.IGNORECASE)
    if m_snooze:
        return ParsedCommand(
            kind="snooze",
            target=m_snooze.group(1).lower(),
            arg=m_snooze.group(2),
            raw=text,
        )

    m_pause = re.match(r"^pause\s+([A-Za-z0-9_-]+)$", cleaned, flags=re.IGNORECASE)
    if m_pause:
        return ParsedCommand(kind="pause", target=m_pause.group(1).lower(), raw=text)

    m_kill = re.match(r"^kill\s+([A-Za-z0-9_-]+)$", cleaned, flags=re.IGNORECASE)
    if m_kill:
        return ParsedCommand(kind="kill", target=m_kill.group(1).lower(), raw=text)

    m_confirm = re.match(r"^confirm\s+([A-Za-z0-9_-]+)$", cleaned, flags=re.IGNORECASE)
    if m_confirm:
        return ParsedCommand(kind="confirm", target=m_confirm.group(1).upper(), raw=text)

    return ParsedCommand(kind="unknown", raw=text)


HELP_TEXT = (
    "You can write normally — I'll work out what you mean and ask before acting. Shortcuts:\n"
    "done T-01 [2h] · later T-01 [3d] [reason] · blocked T-01 <what> [until <date|3d>] · unblocked T-01\n"
    "reason T-01 no_time|priorities|putting_off|unclear|not_important · deep|normal T-01\n"
    "add <project> <task title> · status · changes · approve <ID> · reject <ID>\n"
    "note <project> <text/link> · charter · new project\n"
    "snooze <project> 3d · @<project> <message> · pause|kill <project> → confirm <token>"
)


def apply_command(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    cmd: "ParsedCommand",
    acks: list,
    wake_messages: dict[str, str],
    router: Any = None,
) -> None:
    """Apply one parsed owner command (typed, tapped or confirmed from plain language)."""
    tz = ZoneInfo(cfg.quiet_hours.timezone)
    if cmd.kind == "new_project":
        from engine.onboarding import telegram_start

        acks.extend(telegram_start(data_dir, state, cfg, now, cmd.arg or "", router))
    elif cmd.kind == "charter":
        from engine.charter import telegram_charter_start

        acks.extend(telegram_charter_start(data_dir, state, cfg, now, router))
    elif cmd.kind == "note" and cmd.target and cmd.arg:
        from engine.owner_actions import add_owner_note

        acks.append(add_owner_note(data_dir, cmd.target, cmd.arg, now))
    elif cmd.kind == "help":
        acks.append(HELP_TEXT)
    elif cmd.kind == "status":
        from engine.owner_actions import status_summary

        acks.append(status_summary(data_dir, cfg, state))
    elif cmd.kind == "add" and cmd.target and cmd.arg:
        from engine.owner_actions import add_owner_task

        acks.append(add_owner_task(data_dir, cmd.target, cmd.arg, now, cfg=cfg, state=state))
    elif cmd.kind == "done" and cmd.target:
        _slug, msg_text = mark_task_done(
            data_dir, cmd.target, now, actual_hours=float(cmd.arg) if cmd.arg else None,
            cfg=cfg, state=state,
        )
        acks.append(msg_text)

    elif cmd.kind == "later" and cmd.target and cmd.arg:
        days_raw, reason = cmd.arg.split("|", 1)
        acks.append(
            defer_task(data_dir, cfg, state, cmd.target, now, days=float(days_raw), reason=reason or None)
        )

    elif cmd.kind in ("approve", "reject") and cmd.target:
        acks.append(
            decide_change(
                data_dir, cmd.target, approve=cmd.kind == "approve", now=now, cfg=cfg, state=state
            )
        )

    elif cmd.kind == "blocked" and cmd.target and cmd.arg is not None:
        what, until = cmd.arg.split("|", 1)
        acks.append(
            set_task_label(
                data_dir, cmd.target, now, blocker_text=what, until=until or None, cfg=cfg, state=state
            )
        )

    elif cmd.kind == "unblocked" and cmd.target:
        acks.append(set_task_label(data_dir, cmd.target, now, clear_reason=True, cfg=cfg, state=state))

    elif cmd.kind == "reason" and cmd.target and cmd.arg:
        acks.append(set_task_label(data_dir, cmd.target, now, reason=cmd.arg, cfg=cfg, state=state))

    elif cmd.kind == "work_type" and cmd.target and cmd.arg:
        acks.append(set_task_label(data_dir, cmd.target, now, work_type=cmd.arg, cfg=cfg, state=state))

    elif cmd.kind == "changes":
        pending_lines = list_pending_changes(data_dir)
        acks.append(
            "Waiting for approval:\n" + "\n".join(pending_lines)
            + "\nReply `approve <ID>` or `reject <ID>`."
            if pending_lines
            else "No changes waiting for approval."
        )

    elif cmd.kind == "snooze" and cmd.target and cmd.arg:
        if cmd.target not in state.projects:
            acks.append(f"Project '{cmd.target}' not found.")
            return
        tasks_path = data_dir / "projects" / cmd.target / "TASKS.md"
        tasks_fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        proposed_days = None
        proposed_snooze = None
        if re.match(r"^\d+d?$", cmd.arg, flags=re.IGNORECASE):
            proposed_days = parse_pace_days(cmd.arg)
        else:
            raw_d = cmd.arg.strip()
            proposed_snooze = (
                datetime.fromisoformat(f"{raw_d}T09:00:00").replace(tzinfo=tz)
                if len(raw_d) == 10
                else datetime.fromisoformat(raw_d)
            )
        decision = apply_schedule_guards(
            now=now,
            project_state=state.projects[cmd.target],
            tasks_fm=tasks_fm,
            bounds=cfg.schedule_bounds,
            proposed_days=proposed_days,
            proposed_snooze_until=proposed_snooze,
        )
        st = state.projects[cmd.target]
        st.next_check = decision.next_check.isoformat(timespec="seconds")
        st.snooze_until = decision.snooze_until.isoformat(timespec="seconds") if decision.snooze_until else None
        st.pending_pm_review = decision.pending_pm_review
        st.escalation_note = decision.escalation_note
        st.set_by = "telegram_snooze"
        acks.append(f"Snoozed {cmd.target} until {st.next_check[:16]}.")

    elif cmd.kind in ("pause", "kill") and cmd.target:
        if cmd.target not in state.projects:
            acks.append(f"Project '{cmd.target}' not found.")
            return
        token = secrets.token_hex(3).upper()
        state.pending_confirmations[token] = PendingConfirmation(
            action=cmd.kind,  # type: ignore[arg-type]
            project=cmd.target,
            requested_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
        )
        acks.append(f"Reply `confirm {token}` within 24h to {cmd.kind} '{cmd.target}'.")

    elif cmd.kind == "confirm" and cmd.target:
        conf = state.pending_confirmations.pop(cmd.target, None)
        if not conf:
            acks.append(f"Confirmation token {cmd.target} not found or expired.")
            return
        if conf.action == "pause" and conf.project in state.projects:
            state.projects[conf.project].priority_tier = "paused"
            state.projects[conf.project].set_by = "telegram_confirm"
            acks.append(f"Project '{conf.project}' paused.")
        elif conf.action == "kill":
            tasks_path = data_dir / "projects" / conf.project / "TASKS.md"
            if tasks_path.exists():
                fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
                for t in fm.tasks:
                    if t.status != "done":
                        t.status = "kill_requested"
                atomic_write_text(tasks_path, render_tasks_markdown(fm))
            if conf.project in state.projects:
                state.projects[conf.project].priority_tier = "paused"
            acks.append(f"Kill confirmed for '{conf.project}' (control room tasks marked kill_requested; external folder untouched).")

    elif cmd.kind == "wake" and cmd.target:
        if cmd.target not in state.projects:
            acks.append(f"Project '{cmd.target}' not found.")
            return
        if state.daily_counters.wake_runs >= cfg.notifications.max_wake_runs_per_day:
            acks.append(f"Daily wake limit ({cfg.notifications.max_wake_runs_per_day}) reached for today.")
            return
        state.daily_counters.wake_runs += 1
        st = state.projects[cmd.target]
        st.next_check = now.isoformat(timespec="seconds")
        st.snooze_until = None
        st.wake_reason = "user_message"
        wake_messages[cmd.target] = cmd.arg or "User requested check-in."


def poll_and_apply_commands(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    client: Optional[TelegramClient] = None,
    router: Any = None,
) -> tuple[dict[str, str], list[Any]]:
    """
    Poll Telegram updates, persist update_id immediately, and apply quick commands.
    Returns (wake_messages_by_slug, ack_messages).
    """
    tg = client or TelegramClient()
    if not tg.token:
        return {}, []

    updates = tg.get_updates(offset=state.telegram_last_update_id + 1)
    if not updates:
        return {}, []

    max_uid = max(int(u.get("update_id", 0)) for u in updates)
    if max_uid > state.telegram_last_update_id:
        state.telegram_last_update_id = max_uid
        save_state(data_dir, state)

    wake_messages: dict[str, str] = {}
    acks: list[str] = []
    tz = ZoneInfo(cfg.quiet_hours.timezone)

    from engine.telegram_ui import handle_callback, handle_free_text

    def apply_text(command_text: str) -> None:
        apply_command(data_dir, state, cfg, now, parse_telegram_command(command_text), acks, wake_messages, router)

    for upd in updates:
        cq = upd.get("callback_query")
        if cq:
            cq_chat = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
            if tg.chat_id and cq_chat != tg.chat_id:
                continue
            if hasattr(tg, "answer_callback") and cq.get("id"):
                tg.answer_callback(str(cq["id"]))
            try:
                out, wake = handle_callback(data_dir, state, cfg, now, str(cq.get("data") or ""), apply_text)
                acks.extend(out)
                wake_messages.update(wake)
            except Exception as exc:  # a bad tap must not drop the rest of the batch
                acks.append(f"Could not process that button: {exc}")
            continue

        msg = upd.get("message") or {}
        if tg.chat_id and str((msg.get("chat") or {}).get("id", "")) != tg.chat_id:
            continue
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        document = msg.get("document")
        wants_doc = state.awaiting_input is not None or re.match(r"^(start\s+)?new\s+project", text, re.IGNORECASE)
        if document and wants_doc and hasattr(tg, "download_file"):
            raw = tg.download_file(str(document.get("file_id", "")))
            if raw:
                text = (text + "\n\n" + raw.decode("utf-8", errors="replace")).strip()
        if not text:
            continue
        cmd = parse_telegram_command(text)
        if cmd.kind == "unknown":
            try:
                out, wake = handle_free_text(data_dir, state, cfg, now, text, router, tg)
                acks.extend(out)
                wake_messages.update(wake)
            except Exception as exc:
                acks.append(f"Could not process '{text[:40]}': {exc}")
            continue

        try:
            apply_command(data_dir, state, cfg, now, cmd, acks, wake_messages, router)
        except Exception as exc:  # one bad command must not drop the rest of the batch
            acks.append(f"Could not process '{text[:40]}': {exc}")

    save_state(data_dir, state)
    if acks or wake_messages:
        # Always keep a local Git undo point, even if replies can't be sent.
        git_commit_all(data_dir, "Telegram command updates")
    if acks and tg.configured:
        for ack in acks:
            if isinstance(ack, tuple):
                tg.send_rich(ack[0], ack[1])
            else:
                tg.send_message(ack)
    return wake_messages, acks


def deliver_or_queue_nudge(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    slug: str,
    text: str,
    now: datetime,
    urgent: bool = False,
    client: Optional[TelegramClient] = None,
) -> bool:
    """Commit state locally first, then send on Telegram or queue during quiet hours."""
    tg = client or TelegramClient()
    quiet = is_quiet_hours(cfg, now)
    over_cap = state.daily_counters.nudges_sent >= cfg.notifications.max_daily_nudges

    if (quiet and not urgent) or over_cap or not tg.configured:
        state.queued_notifications.append(
            QueuedNotification(project=slug, text=text, created_at=now.isoformat(timespec="seconds"))
        )
        brief_path = data_dir / "DAILY_BRIEF.md"
        existing = brief_path.read_text(encoding="utf-8") if brief_path.exists() else "# Daily Brief Queue\n"
        atomic_write_text(brief_path, existing.rstrip() + f"\n- **[{slug}]** ({now.strftime('%H:%M')}): {text}\n")
        save_state(data_dir, state)
        git_commit_all(data_dir, f"Queue notification for {slug}")
        return False

    save_state(data_dir, state)
    git_commit_all(data_dir, f"Commit before Telegram send ({slug})")
    sent = tg.send_message(f"[{slug}] {text}")
    if sent:
        state.daily_counters.nudges_sent += 1
        save_state(data_dir, state)
    return sent


def flush_queued_notifications(
    data_dir: Path,
    state: PortfolioState,
    cfg: PortfolioConfig,
    now: datetime,
    client: Optional[TelegramClient] = None,
) -> int:
    if not state.queued_notifications or is_quiet_hours(cfg, now):
        return 0
    tg = client or TelegramClient()
    if not tg.configured:
        return 0

    lines = [f"- [{q.project}] {q.text}" for q in state.queued_notifications]
    summary = "Morning Brief (queued updates):\n" + "\n".join(lines)
    save_state(data_dir, state)
    git_commit_all(data_dir, "Commit before morning brief flush")
    if tg.send_message(summary):
        count = len(state.queued_notifications)
        state.queued_notifications.clear()
        save_state(data_dir, state)
        return count
    return 0
