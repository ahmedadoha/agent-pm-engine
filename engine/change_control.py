"""Change control for TASKS.md: the AI proposes changes, engine code decides what is applied.

Rules (from future-improvements/DESIGN_scheduling_and_governance.md, section 3.5):

* The AI never replaces the task list. Its output is turned into **operations**
  (``add_task``, ``update_task``, ``remove_task``, ``mark_done``).
* Fields in ``ENGINE_OWNED_TASK_FIELDS`` (defer counts, nudge times, actual hours, …) are
  written only by code; AI values for them are dropped.
* Every operation gets a risk level:
    - ``low``   → applied automatically and logged (undo via local Git)
    - ``high``  → queued for approval (later: the Portfolio Manager within the Charter)
    - ``owner`` → queued for the owner (hard deadlines and similar)
* A task that existed before a run still exists after it, unless the owner approved its removal
  or it was marked done.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import ValidationError

from engine.schemas import (
    ENGINE_OWNED_TASK_FIELDS,
    LABEL_FIELDS,
    PendingChange,
    PendingChangesFile,
    TaskItem,
    TasksFrontmatter,
    atomic_write_json,
)

Level = Literal["low", "high", "owner"]

LOW_RISK_FIELDS = frozenset({"est_hours", "est_minutes", "notes", "completion_criteria"})
LOW_RISK_STATUSES = frozenset({"todo", "in_progress", "blocked", "snoozed"})
EDITABLE_FIELDS = frozenset(TaskItem.model_fields) - ENGINE_OWNED_TASK_FIELDS - {"id"}


@dataclass
class TaskOperation:
    op: Literal["add_task", "update_task", "remove_task", "mark_done"]
    task_id: str
    fields: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


@dataclass
class ChangeResult:
    tasks: TasksFrontmatter
    applied: list[str] = field(default_factory=list)  # human-readable log lines
    queued: list[PendingChange] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- parsing


def _clean_fields(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in EDITABLE_FIELDS}


def operations_from_payload(payload: dict[str, Any], current: TasksFrontmatter) -> tuple[list[TaskOperation], list[str]]:
    """Turn model output into operations.

    Preferred format: ``task_changes`` = list of ``{op, task_id, fields, reason}``.
    Legacy format: ``tasks`` = full task list, which is diffed against the current list.
    """
    notes: list[str] = []
    ops: list[TaskOperation] = []
    raw_changes = payload.get("task_changes")
    if isinstance(raw_changes, list):
        for item in raw_changes:
            if not isinstance(item, dict):
                notes.append("Ignored a task change that was not an object.")
                continue
            op = str(item.get("op", "")).strip()
            reason = str(item.get("reason", "") or "")
            if op == "add_task":
                task = item.get("task") if isinstance(item.get("task"), dict) else item.get("fields")
                if not isinstance(task, dict) or not task.get("id"):
                    notes.append("Ignored add_task without a task id.")
                    continue
                ops.append(TaskOperation("add_task", str(task["id"]), _clean_fields(task) | {"title": task.get("title", "")}, reason))
            elif op in ("update_task", "remove_task", "mark_done"):
                tid = item.get("task_id") or item.get("id")
                if not tid:
                    notes.append(f"Ignored {op} without task_id.")
                    continue
                ops.append(TaskOperation(op, str(tid), _clean_fields(item.get("fields")), reason))  # type: ignore[arg-type]
            else:
                notes.append(f"Ignored unknown operation '{op}'.")
        return ops, notes

    raw_tasks = payload.get("tasks")
    if isinstance(raw_tasks, list):
        current_by_id = {t.id: t for t in current.tasks}
        seen: set[str] = set()
        for raw in raw_tasks:
            if not isinstance(raw, dict) or not raw.get("id"):
                notes.append("Ignored a proposed task without an id.")
                continue
            tid = str(raw["id"])
            seen.add(tid)
            fields = _clean_fields(raw)
            if tid not in current_by_id:
                ops.append(TaskOperation("add_task", tid, fields))
                continue
            before = current_by_id[tid].model_dump(mode="json")
            diff = {k: v for k, v in fields.items() if before.get(k) != v}
            if diff.get("status") == "done":
                diff.pop("status")
                ops.append(TaskOperation("mark_done", tid))
            if diff:
                ops.append(TaskOperation("update_task", tid, diff))
        for tid in current_by_id:
            if tid not in seen:
                notes.append(f"AI left out {tid}; kept it unchanged (tasks are never dropped silently).")
    return ops, notes


# --------------------------------------------------------------------------- risk rules


def _label_source(task: TaskItem, field_name: str) -> Optional[str]:
    return task.work_type_source if field_name == "work_type" else task.reason_source


def classify_field_change(task: TaskItem, field_name: str, new_value: Any) -> Level:
    if field_name in LOW_RISK_FIELDS:
        return "low"
    if field_name in LABEL_FIELDS:
        # The AI may set or update its own labels; changing a label the owner set needs approval.
        return "high" if _label_source(task, field_name) == "owner" else "low"
    if field_name == "status":
        if new_value in LOW_RISK_STATUSES:
            return "low"
        return "high"  # kill_requested (done goes through mark_done)
    if field_name == "title":
        return "low" if task.owner == "agent" else "high"
    if field_name == "hard_deadline":
        return "owner"
    if field_name == "due_date":
        return "owner" if task.hard_deadline else "high"
    # priority, owner, depends_on, milestone
    return "high"


SMALL_NEW_TASK_MAX_HOURS = 2.0


def classify_new_task(fields: dict[str, Any], current: Optional[TasksFrontmatter] = None) -> Level:
    """New tasks are auto-applied only when small and harmless (e.g. a starter step).

    * owner: sets a hard deadline, or attaches to a milestone with a hard deadline
    * high:  sets its own due date (it could jump the queue), or is bigger than 2 hours
    * low:   everything else
    """
    if fields.get("hard_deadline"):
        return "owner"
    if current is not None and fields.get("milestone"):
        ms = next((m for m in current.milestones if m.id == fields.get("milestone")), None)
        if ms is not None and ms.hard_deadline:
            return "owner"
    if fields.get("due_date"):
        return "high"
    hours = fields.get("est_hours")
    if hours is None and fields.get("est_minutes") is not None:
        try:
            hours = float(fields["est_minutes"]) / 60.0
        except (TypeError, ValueError):
            hours = None
    try:
        if hours is not None and float(hours) > SMALL_NEW_TASK_MAX_HOURS:
            return "high"
    except (TypeError, ValueError):
        return "high"
    return "low"


# --------------------------------------------------------------------------- applying


def _new_change_id(existing: set[str]) -> str:
    while True:
        cid = "C" + secrets.token_hex(3).upper()
        if cid not in existing:
            return cid


def apply_operations(
    current: TasksFrontmatter,
    ops: list[TaskOperation],
    now: datetime,
    existing_change_ids: Optional[set[str]] = None,
    proposed_by: str = "project_partner",
    already_pending: Optional[list[PendingChange]] = None,
) -> ChangeResult:
    """Apply low-risk operations; return the rest as pending changes. Never drops tasks.

    Queued changes are validated now, so approving them later can't fail on bad data, and a
    change identical to one already waiting is not queued again.
    """
    tasks = TasksFrontmatter.model_validate(current.model_dump(mode="json"))
    by_id = {t.id: t for t in tasks.tasks}
    result = ChangeResult(tasks=tasks)
    used_ids = set(existing_change_ids or set())
    stamp = now.isoformat(timespec="seconds")
    waiting = {(c.op, c.task_id, repr(sorted(c.changes.items()))) for c in (already_pending or [])}

    def queue(op: str, tid: str, changes: dict[str, Any], previous: dict[str, Any], level: Level, reason: str) -> None:
        key = (op, tid, repr(sorted(changes.items())))
        if key in waiting:
            result.ignored.append(f"Same change for {tid} is already waiting for approval; not queued again.")
            return
        waiting.add(key)
        cid = _new_change_id(used_ids)
        used_ids.add(cid)
        result.queued.append(
            PendingChange(
                id=cid,
                project=tasks.project,
                op=op,  # type: ignore[arg-type]
                task_id=tid,
                changes=changes,
                previous=previous,
                level=level,  # type: ignore[arg-type]
                reason=reason,
                created_at=stamp,
                proposed_by=proposed_by,
            )
        )

    for op in ops:
        if op.op == "add_task":
            if op.task_id in by_id:
                # Treat as an update of the existing task
                op = TaskOperation("update_task", op.task_id, op.fields, op.reason)
            else:
                try:
                    new_task = TaskItem.model_validate({**op.fields, "id": op.task_id})
                except ValidationError as exc:
                    result.ignored.append(f"Invalid new task {op.task_id}: {exc.errors()[0]['msg']}")
                    continue
                level = classify_new_task(op.fields, tasks)
                if level == "low":
                    tasks.tasks.append(new_task)
                    by_id[new_task.id] = new_task
                    result.applied.append(f"Added {new_task.id}: {new_task.title}")
                else:
                    queue("add_task", new_task.id, new_task.model_dump(mode="json"), {}, level, op.reason)
                continue

        task = by_id.get(op.task_id)
        if task is None:
            result.ignored.append(f"{op.op} for unknown task {op.task_id}.")
            continue

        if op.op == "remove_task":
            queue("remove_task", task.id, {}, {"title": task.title}, "high", op.reason)
            continue
        if op.op == "mark_done":
            if task.status != "done":
                queue("mark_done", task.id, {"status": "done"}, {"status": task.status}, "high", op.reason)
            continue

        # update_task: split fields by risk level
        before = task.model_dump(mode="json")
        groups: dict[Level, dict[str, Any]] = {"low": {}, "high": {}, "owner": {}}
        for name, value in op.fields.items():
            if before.get(name) == value:
                continue
            groups[classify_field_change(task, name, value)][name] = value
        if groups["low"]:
            low_values = dict(groups["low"])
            if "work_type" in low_values:
                low_values["work_type_source"] = "ai"
            if "delay_reason" in low_values or "blocker" in low_values:
                low_values["reason_source"] = "ai"
            try:
                updated = TaskItem.model_validate({**before, **low_values})
            except ValidationError as exc:
                result.ignored.append(f"Invalid update for {task.id}: {exc.errors()[0]['msg']}")
            else:
                idx = tasks.tasks.index(task)
                tasks.tasks[idx] = updated
                by_id[task.id] = updated
                result.applied.append(
                    f"Updated {task.id}: " + ", ".join(f"{k}={v!r}" for k, v in groups["low"].items())
                )
        for level in ("high", "owner"):
            if groups[level]:
                try:
                    TaskItem.model_validate({**before, **groups["low"], **groups[level]})
                except ValidationError as exc:
                    result.ignored.append(
                        f"Invalid proposal for {task.id} not queued: {exc.errors()[0]['msg']}"
                    )
                    continue
                queue(
                    "update_task",
                    task.id,
                    groups[level],
                    {k: before.get(k) for k in groups[level]},
                    level,  # type: ignore[arg-type]
                    op.reason,
                )
    return result


# --------------------------------------------------------------------------- pending file


def pending_path(data_dir: Path, slug: str) -> Path:
    return data_dir / "projects" / slug / "PENDING_CHANGES.json"


def load_pending(data_dir: Path, slug: str) -> PendingChangesFile:
    path = pending_path(data_dir, slug)
    if not path.exists():
        return PendingChangesFile(project=slug)
    return PendingChangesFile.model_validate_json(path.read_text(encoding="utf-8"))


def save_pending(data_dir: Path, pending: PendingChangesFile) -> None:
    atomic_write_json(pending_path(data_dir, pending.project), pending.model_dump(mode="json"))


def add_pending(data_dir: Path, slug: str, changes: list[PendingChange]) -> PendingChangesFile:
    pending = load_pending(data_dir, slug)
    if changes:
        pending.changes.extend(changes)
        save_pending(data_dir, pending)
    return pending


def apply_pending_change(tasks: TasksFrontmatter, change: PendingChange) -> tuple[bool, str]:
    """Apply an approved change to the task list. Refuses if the task changed since the proposal."""
    by_id = {t.id: t for t in tasks.tasks}
    if change.op == "add_task":
        if change.task_id in by_id:
            return False, f"{change.task_id} already exists; change not applied."
        try:
            tasks.tasks.append(TaskItem.model_validate(change.changes))
        except ValidationError as exc:
            return False, f"invalid task data ({exc.errors()[0]['msg']})."
        return True, f"Added {change.task_id}."
    task = by_id.get(change.task_id)
    if task is None:
        return False, f"{change.task_id} no longer exists; change not applied."
    current = task.model_dump(mode="json")
    stale = [k for k, v in change.previous.items() if k in current and current[k] != v]
    if stale:
        return False, f"{change.task_id} changed since this was proposed ({', '.join(stale)}); please review again."
    if change.op == "remove_task":
        tasks.tasks.remove(task)
        return True, f"Removed {change.task_id}."
    values = dict(change.changes)
    if "work_type" in values:
        values["work_type_source"] = "owner"  # approved by the owner
    if "delay_reason" in values or "blocker" in values:
        values["reason_source"] = "owner"
    try:
        updated = TaskItem.model_validate({**current, **values})
    except ValidationError as exc:
        return False, f"invalid change data ({exc.errors()[0]['msg']})."
    tasks.tasks[tasks.tasks.index(task)] = updated
    return True, f"Applied {change.id} to {change.task_id}."


def describe_change(change: PendingChange) -> str:
    who = "owner decision" if change.level == "owner" else "needs approval"
    if change.op == "add_task":
        what = f"add task {change.task_id} ({change.changes.get('title', '')})"
    elif change.op == "remove_task":
        what = f"remove task {change.task_id} ({change.previous.get('title', '')})"
    elif change.op == "mark_done":
        what = f"mark {change.task_id} as done"
    else:
        what = f"change {change.task_id}: " + ", ".join(
            f"{k} {change.previous.get(k)!r} → {v!r}" for k, v in change.changes.items()
        )
    reason = f" — {change.reason}" if change.reason else ""
    return f"[{change.id}] {change.project}: {what} ({who}){reason}"


# --------------------------------------------------------------------------- deferrals


def count_unanswered_reminders(tasks: TasksFrontmatter) -> list[str]:
    """+1 defer for each open task that was reminded and is still not done. Each reminder counts once."""
    counted: list[str] = []
    for task in tasks.tasks:
        if not task.is_active or not task.last_nudged:
            continue
        if task.defer_counted_for == task.last_nudged:
            continue
        task.defer_count += 1
        task.defer_counted_for = task.last_nudged
        counted.append(task.id)
    return counted


def all_pending_ids(data_dir: Path) -> set[str]:
    """Change IDs waiting in every project, so new IDs are unique across the whole portfolio."""
    ids: set[str] = set()
    projects = data_dir / "projects"
    if projects.exists():
        for proj_dir in projects.iterdir():
            if (proj_dir / "PENDING_CHANGES.json").exists():
                ids |= {c.id for c in load_pending(data_dir, proj_dir.name).changes}
    return ids


def record_deferral(
    task: TaskItem, reason: Optional[str], until: Optional[datetime] = None
) -> None:
    """Owner said 'later': count it now, remember until when, and don't count the same reminder again."""
    task.defer_count += 1
    if until is not None:
        task.deferred_until = until.isoformat(timespec="seconds")
    if reason:
        task.defer_reasons.append(reason.strip()[:200])
    if task.last_nudged:
        task.defer_counted_for = task.last_nudged
