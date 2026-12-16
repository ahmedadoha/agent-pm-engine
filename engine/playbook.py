"""PM playbook (decisions #14 and #15): pick how the PM handles each delayed task.

The code never reads free text and never guesses a label. It only looks at facts and labels that
are already on the task (set by the AI or, with priority, by the owner) and applies a small fixed
table. The AI then writes the content for the chosen mode.

Order of checks for a delayed task:
1. Blocked (label, status or recorded blocker) → Unblocking Mode, or a follow-up when the expected
   unblock date has passed.
2. Priority conflict (label, or the Portfolio Manager has the project on low / paused) → decision
   card to the owner (until Step 4, when the PM will negotiate with the Portfolio Manager).
3. Not important / unclear labels → offer to drop or park / 70% draft.
4. No time → agree a resume date and re-baseline instead of reminding.
5. Otherwise (putting off, or no label) → warm persistence: A/B hook → near win (+ optional
   10-minute deal) → co-founder candor after 2 explicit skips → after 3, stop reminding and raise it
   in the weekly plan.
Deep work never gets split into fake small steps: it gets an Execution Pack and a focus-block
suggestion, whatever the mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from engine.critical_path import ScheduleAnalysis
from engine.scheduler import parse_deadline
from engine.schemas import TaskItem, TasksFrontmatter

# Modes whose reminder is a question or decision and may go out without a prepared file.
TEXT_ONLY_MODES = frozenset({"unblock_followup", "priority_decision", "replan", "candor", "offer_drop"})

GUIDANCE = {
    "unblocking": (
        "Task is BLOCKED. Don't go silent. Record the exact blocker, who owns it and the expected "
        "unblock date (set the `blocker` label if missing). Propose a workaround or alternative path, "
        "draft a concrete follow-up message the owner can send to clear the block (in prepared_draft), "
        "and suggest independent tasks to pull forward."
    ),
    "unblock_followup": (
        "The expected unblock date has passed. Ask the owner briefly: resolved, escalate, or switch to "
        "the workaround? Offer a ready follow-up message."
    ),
    "priority_decision": (
        "Delayed because other priorities come first. Explain the concrete impact (slack, milestone) "
        "and give the owner a short decision: schedule hours this week, or wait until a date. "
        "(Until the Charter exists the owner decides, not the Portfolio Manager.)"
    ),
    "offer_drop": "Labelled not important anymore. Offer to drop or park it until a chosen date; never remove it yourself.",
    "draft_70": (
        "Unclear / hard to start. Draft about 70% of the structure or 2-3 concrete options in "
        "prepared_draft so the owner edits or chooses instead of starting from zero."
    ),
    "replan": (
        "Owner has no time. Don't remind repeatedly. Ask until when it should wait (a resume date) and "
        "say what that does to the milestone; the code re-baselines the plan."
    ),
    "hook_ab": (
        "Probably putting it off. React, don't create: do the tedious prep and offer a tiny A/B choice "
        "the owner can answer in 30 seconds. Warm, no guilt."
    ),
    "near_win": (
        "Second nudge. Pull by a near-term win (the closest finish line or milestone this unlocks). "
        "You may offer an optional 10-minute low-energy deal in the message (not as a new task)."
    ),
    "candor": (
        "Skipped twice. Drop the usual reminder style and ask warmly, like a co-founder: is part of it "
        "tedious that you can prepare further, or should it officially move to a chosen day so you stop "
        "reminding until then?"
    ),
    "escalated": "Skipped 3+ times. Don't remind the owner; flag it for the weekly plan review.",
}

NEGOTIATE_GUIDANCE = (
    "Delayed because other priorities come first. Advocate for your project: return a "
    "`priority_request` {task_id, hours_needed, impact} with the concrete delay impact (slack, milestone). "
    "The Portfolio Manager decides under the Charter; don't ask the owner unless it escalates."
)

DEEP_WORK_GUIDANCE = (
    "This is DEEP WORK: never split it into fake 15-minute steps. Prepare a complete Execution Pack in "
    "prepared_draft (simple step-by-step guide, checklist, references, scripts, asset pointers) so no "
    "setup time is wasted, and suggest an uninterrupted focus block (e.g. 2 hours)."
)


@dataclass
class PlaybookItem:
    task_id: str
    mode: str
    basis: str  # the fact or label the mode was chosen from
    deep_work: bool
    guidance: str

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "mode": self.mode,
            "basis": self.basis,
            "deep_work": self.deep_work,
            "guidance": self.guidance,
        }


def _parse(raw: Optional[str], now: datetime) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return parse_deadline(raw, now.tzinfo)
    except ValueError:
        return None


def _is_delayed(task: TaskItem, now: datetime) -> bool:
    if task.status == "blocked" or task.blocker is not None or task.delay_reason is not None:
        return True
    if task.defer_count >= 1:
        return True
    due = _parse(task.due_date, now)
    return due is not None and now - due > timedelta(hours=48)


def choose_mode(task: TaskItem, project_tier: str, now: datetime) -> tuple[str, str]:
    """Return (mode, basis) for one delayed task, following decision #15's order."""
    # 1. Blocked
    if task.delay_reason == "blocked" or task.status == "blocked" or task.blocker is not None:
        expected = _parse(task.blocker.expected_date, now) if task.blocker else None
        if expected is not None and expected <= now:
            return "unblock_followup", f"expected unblock date {task.blocker.expected_date} has passed"
        return "unblocking", "blocked" + (f" ({task.blocker.what})" if task.blocker else "")
    # 2. Priority conflict
    if task.delay_reason == "priorities":
        return "priority_decision", "labelled: higher priorities"
    if task.delay_reason is None and project_tier in ("low", "paused"):
        return "priority_decision", f"Portfolio Manager has this project on '{project_tier}'"
    # 3. Explicit labels
    if task.delay_reason == "not_important":
        return "offer_drop", "labelled: not important anymore"
    if task.delay_reason == "unclear":
        return "draft_70", "labelled: unclear"
    if task.delay_reason == "no_time":
        return "replan", "labelled: no time"
    # 4. Neither block nor priority: assume putting off (warm persistence by explicit skips)
    basis = "labelled: putting off" if task.delay_reason == "putting_off" else "no block or priority conflict found"
    skips = task.defer_count
    if skips >= 3:
        return "escalated", f"{basis}; skipped {skips} times"
    if skips == 2:
        return "candor", f"{basis}; skipped twice"
    if skips == 1:
        return "near_win", f"{basis}; skipped once"
    return "hook_ab", basis


def build_playbook(
    tasks_fm: TasksFrontmatter,
    analysis: Optional[ScheduleAnalysis],
    project_tier: str,
    now: datetime,
    has_charter: bool = False,
) -> list[PlaybookItem]:
    """Playbook entries for every open, delayed task the owner hasn't parked with `later`.

    With a Portfolio Charter, priority conflicts are negotiated with the Portfolio Manager
    (a `priority_request`) instead of going to the owner.
    """
    items: list[PlaybookItem] = []
    for task in tasks_fm.tasks:
        if not task.is_active or not _is_delayed(task, now):
            continue
        parked = _parse(task.deferred_until, now)
        if parked is not None and parked > now and task.delay_reason != "blocked":
            continue  # owner said "later" with a date: leave it alone until then
        mode, basis = choose_mode(task, project_tier, now)
        deep = task.work_type == "deep"
        guidance = GUIDANCE[mode]
        if mode == "priority_decision" and has_charter:
            guidance = NEGOTIATE_GUIDANCE
        if deep and mode not in ("escalated", "offer_drop"):
            guidance = guidance + " " + DEEP_WORK_GUIDANCE
        if analysis is not None and task.id in analysis.timings:
            slack = analysis.timings[task.id].slack_days
            if slack is not None:
                guidance += f" (Slack: {slack:.1f} days.)"
        items.append(PlaybookItem(task.id, mode, basis, deep, guidance))
    return items


def earliest_followup(tasks_fm: TasksFrontmatter, now: datetime) -> Optional[datetime]:
    """Earliest future date the PM promised to check back on (blocker dates, parked tasks)."""
    dates: list[datetime] = []
    for task in tasks_fm.tasks:
        if not task.is_active:
            continue
        for raw in (task.blocker.expected_date if task.blocker else None, task.deferred_until):
            dt = _parse(raw, now)
            if dt is not None and dt > now:
                dates.append(dt)
    return min(dates) if dates else None
