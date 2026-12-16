"""Deterministic schedule analysis: dependencies, slack, critical tasks and milestone buffers.

No LLM calls. Everything here is plain arithmetic on TASKS.md, so the result is the same
every time for the same input.

Model (kept deliberately simple and explainable):

* One owner does the human tasks **one after another**, at ``daily_capacity_hours`` per
  calendar day. Ready tasks are planned in order of their latest allowed finish, then priority,
  then file order. Agent-owned tasks take no owner time.
* A task's **latest finish** comes from its own due date, its milestone's due date, and the
  latest finish of every task that depends on it (minus that task's duration).
* **Slack** = latest finish − planned finish, in days. It answers: "how many days can this task
  finish later than planned before it (or something depending on it) misses a deadline?"
  Tasks with no deadline anywhere downstream have unlimited slack (``None``).
* A task is **critical** when its slack is below ``critical_slack_days`` (default 1 day).
  Negative slack means it is already projected to be late.
* Tasks deferred with ``later <task> <N>d`` (``deferred_until``) don't start before that time.
  ``blocked`` / ``snoozed`` tasks are planned after actionable ones.
* Tasks in a dependency loop, depending on an unknown task, or depending (directly or not) on
  such a task are **not planned** and reported, instead of being given fake slack.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from engine.scheduler import parse_deadline
from engine.schemas import TaskItem, TasksFrontmatter

PRIORITY_ORDER = {"p1": 0, "p2": 1, "p3": 2}


@dataclass
class TaskTiming:
    task_id: str
    duration_days: float
    planned_start_days: float
    planned_finish_days: float
    latest_finish_days: Optional[float]
    slack_days: Optional[float]
    critical: bool


@dataclass
class MilestoneStatus:
    milestone_id: str
    due_in_days: Optional[float]
    projected_finish_days: Optional[float]
    buffer_days: Optional[float]
    chain: list[str] = field(default_factory=list)  # longest dependency chain ending at the milestone
    hard_deadline: bool = False


@dataclass
class ScheduleAnalysis:
    now: datetime
    daily_capacity_hours: float
    critical_slack_days: float = 1.0
    milestone_warning_buffer_days: float = 3.0
    timings: dict[str, TaskTiming] = field(default_factory=dict)
    milestones: dict[str, MilestoneStatus] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)  # planned order of open tasks
    cycles: list[list[str]] = field(default_factory=list)
    unplannable: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def critical_task_ids(self) -> list[str]:
        return [tid for tid in self.order if self.timings[tid].critical]

    def dependents_of(self, tasks_fm: TasksFrontmatter, task_id: str) -> list[str]:
        """All open tasks that directly or indirectly depend on task_id."""
        children: dict[str, list[str]] = {}
        for t in tasks_fm.tasks:
            for dep in t.depends_on:
                children.setdefault(dep, []).append(t.id)
        seen: list[str] = []
        stack = list(children.get(task_id, []))
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in self.timings:
                continue
            seen.append(cur)
            stack.extend(children.get(cur, []))
        return seen

    def to_summary(self) -> dict:
        """Compact JSON-friendly summary for prompts and STATUS.md."""
        return {
            "daily_capacity_hours": round(self.daily_capacity_hours, 2),
            "planned_order": self.order,
            "tasks": {
                tid: {
                    "slack_days": None if t.slack_days is None else round(t.slack_days, 1),
                    "critical": t.critical,
                    "planned_finish_in_days": round(t.planned_finish_days, 1),
                }
                for tid, t in self.timings.items()
            },
            "milestones": {
                mid: {
                    "due_in_days": None if m.due_in_days is None else round(m.due_in_days, 1),
                    "buffer_days": None if m.buffer_days is None else round(m.buffer_days, 1),
                    "chain": m.chain,
                }
                for mid, m in self.milestones.items()
            },
            "warnings": self.warnings,
        }


def _days_until(raw: Optional[str], now: datetime) -> Optional[float]:
    if not raw:
        return None
    try:
        dt = parse_deadline(raw, now.tzinfo)
    except ValueError:
        return None
    return (dt - now).total_seconds() / 86400.0


def find_cycles(tasks: list[TaskItem]) -> list[list[str]]:
    """Return dependency loops among the given tasks (each loop listed once)."""
    ids = {t.id for t in tasks}
    graph = {t.id: [d for d in t.depends_on if d in ids] for t in tasks}
    color: dict[str, int] = {tid: 0 for tid in graph}  # 0 new, 1 on stack, 2 done
    stack: list[str] = []
    cycles: list[list[str]] = []
    seen_keys: set[frozenset[str]] = set()

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in graph[node]:
            if color[nxt] == 0:
                visit(nxt)
            elif color[nxt] == 1:
                loop = stack[stack.index(nxt) :]
                key = frozenset(loop)
                if key not in seen_keys:
                    seen_keys.add(key)
                    cycles.append(loop + [nxt])
        stack.pop()
        color[node] = 2

    for tid in graph:
        if color[tid] == 0:
            visit(tid)
    return cycles


def analyze_schedule(
    tasks_fm: TasksFrontmatter,
    now: datetime,
    daily_capacity_hours: float,
    critical_slack_days: float = 1.0,
    milestone_warning_buffer_days: float = 3.0,
    not_before_days: Optional[dict[str, float]] = None,
) -> ScheduleAnalysis:
    capacity = daily_capacity_hours if daily_capacity_hours > 0 else 1.0
    result = ScheduleAnalysis(
        now=now,
        daily_capacity_hours=capacity,
        critical_slack_days=critical_slack_days,
        milestone_warning_buffer_days=milestone_warning_buffer_days,
    )

    all_ids = {t.id for t in tasks_fm.tasks}
    milestone_by_id = {m.id: m for m in tasks_fm.milestones}
    open_tasks = [t for t in tasks_fm.tasks if t.is_active]
    open_ids = {t.id for t in open_tasks}

    # --- Data problems -------------------------------------------------------
    broken: set[str] = set()  # tasks that can't be planned
    for t in open_tasks:
        for dep in t.depends_on:
            if dep not in all_ids:
                result.warnings.append(f"{t.id} depends on unknown task {dep}.")
                broken.add(t.id)
            elif dep == t.id:
                result.warnings.append(f"{t.id} depends on itself.")
        if t.milestone and t.milestone not in milestone_by_id:
            result.warnings.append(f"{t.id} refers to unknown milestone {t.milestone}.")

    cycles = find_cycles(open_tasks)
    result.cycles = cycles
    in_cycle: set[str] = set()
    for loop in cycles:
        in_cycle.update(loop)
        result.warnings.append("Dependency loop: " + " → ".join(loop) + ".")
    broken |= in_cycle

    # Anything that depends (directly or not) on a broken task can't be planned either.
    changed = True
    while changed:
        changed = False
        for t in open_tasks:
            if t.id not in broken and any(d in broken for d in t.depends_on if d != t.id):
                broken.add(t.id)
                changed = True
    downstream = sorted(broken - in_cycle - {t.id for t in open_tasks if any(d not in all_ids for d in t.depends_on)})
    if downstream:
        result.warnings.append(
            "Not planned because they wait on a loop or unknown task: " + ", ".join(downstream) + "."
        )
    result.unplannable = sorted(broken)
    in_cycle = broken  # excluded from planning below

    plannable = [t for t in open_tasks if t.id not in in_cycle]
    by_id = {t.id: t for t in plannable}
    # Only dependencies on other open, plannable tasks constrain the plan.
    deps = {t.id: [d for d in t.depends_on if d in by_id and d != t.id] for t in plannable}
    children: dict[str, list[str]] = {tid: [] for tid in by_id}
    for tid, ds in deps.items():
        for d in ds:
            children[d].append(tid)

    duration = {
        t.id: (0.0 if t.owner == "agent" else t.effective_hours / capacity) for t in plannable
    }

    # --- Backward pass: latest allowed finish -------------------------------
    own_deadline: dict[str, Optional[float]] = {}
    for t in plannable:
        candidates = [_days_until(t.due_date, now)]
        if t.milestone and t.milestone in milestone_by_id:
            candidates.append(_days_until(milestone_by_id[t.milestone].due_date, now))
        known = [c for c in candidates if c is not None]
        own_deadline[t.id] = min(known) if known else None

    latest: dict[str, Optional[float]] = {}

    def latest_finish(tid: str) -> Optional[float]:
        if tid in latest:
            return latest[tid]
        options = [own_deadline[tid]] if own_deadline[tid] is not None else []
        for child in children[tid]:
            lf_child = latest_finish(child)
            if lf_child is not None:
                options.append(lf_child - duration[child])
        latest[tid] = min(options) if options else None
        return latest[tid]

    for tid in by_id:
        latest_finish(tid)

    # --- Forward pass: one owner, tasks one after another --------------------
    file_index = {t.id: i for i, t in enumerate(tasks_fm.tasks)}
    remaining_deps = {tid: set(ds) for tid, ds in deps.items()}
    finish: dict[str, float] = {}
    start: dict[str, float] = {}
    cursor = 0.0
    ready = [tid for tid, ds in remaining_deps.items() if not ds]

    not_before: dict[str, float] = {}
    for t in plannable:
        deferred = _days_until(t.deferred_until, now) if t.deferred_until else None
        if deferred is not None and deferred > 0:
            not_before[t.id] = deferred
    for tid, days in (not_before_days or {}).items():
        if tid in by_id:
            not_before[tid] = max(not_before.get(tid, 0.0), days)

    def sort_key(tid: str) -> tuple:
        lf = latest[tid]
        return (
            by_id[tid].status in ("blocked", "snoozed"),
            lf is None,
            lf if lf is not None else 0.0,
            PRIORITY_ORDER.get(by_id[tid].priority, 1),
            file_index[tid],
        )

    while ready:
        # Agent tasks need no owner time; human tasks are available once their "not before"
        # time is reached. If only deferred tasks are left, the owner's clock jumps ahead.
        ready.sort(key=sort_key)

        def is_available(t: str) -> bool:
            return by_id[t].owner == "agent" or not_before.get(t, 0.0) <= cursor + 1e-9

        best = ready[0]
        if is_available(best):
            tid = best
        else:
            # The most urgent task can't start yet. Fill the gap only with work that finishes
            # before it can start; otherwise wait for it.
            gap_end = not_before.get(best, 0.0)
            fits = [t for t in ready if is_available(t) and cursor + duration[t] <= gap_end + 1e-9]
            if not fits:
                cursor = max(cursor, gap_end)
                continue
            tid = fits[0]
        ready.remove(tid)
        deps_done = max((finish[d] for d in deps[tid]), default=0.0)
        deps_done = max(deps_done, not_before.get(tid, 0.0))
        if by_id[tid].owner == "agent":
            start[tid] = deps_done
            finish[tid] = deps_done
        else:
            start[tid] = max(cursor, deps_done)
            finish[tid] = start[tid] + duration[tid]
            cursor = finish[tid]
        result.order.append(tid)
        for child in children[tid]:
            remaining_deps[child].discard(tid)
            if not remaining_deps[child] and child not in finish and child not in ready:
                ready.append(child)

    # --- Timings and slack ----------------------------------------------------
    for tid in result.order:
        lf = latest[tid]
        slack = None if lf is None else lf - finish[tid]
        result.timings[tid] = TaskTiming(
            task_id=tid,
            duration_days=duration[tid],
            planned_start_days=start[tid],
            planned_finish_days=finish[tid],
            latest_finish_days=lf,
            slack_days=slack,
            critical=slack is not None and slack < critical_slack_days,
        )
        if slack is not None and slack < 0:
            result.warnings.append(
                f"{tid} is projected to finish {abs(slack):.1f} days after its deadline."
            )

    # --- Milestones ------------------------------------------------------------
    for ms in tasks_fm.milestones:
        members = [tid for tid in result.order if by_id[tid].milestone == ms.id]
        due = _days_until(ms.due_date, now)
        projected = max((finish[tid] for tid in members), default=None)
        buffer = None if (due is None or projected is None) else due - projected
        chain: list[str] = []
        if members:
            cur: Optional[str] = max(members, key=lambda x: finish[x])
            while cur is not None:
                chain.append(cur)
                cur = max(deps[cur], key=lambda d: finish[d], default=None)
            chain.reverse()
        result.milestones[ms.id] = MilestoneStatus(
            milestone_id=ms.id,
            due_in_days=due,
            projected_finish_days=projected,
            buffer_days=buffer,
            chain=chain,
            hard_deadline=ms.hard_deadline,
        )
        if buffer is not None and 0 <= buffer < milestone_warning_buffer_days:
            result.warnings.append(
                f"Milestone {ms.id} has only {buffer:.1f} days of buffer left."
            )
        elif buffer is not None and buffer < 0:
            result.warnings.append(
                f"Milestone {ms.id} is projected to be {abs(buffer):.1f} days late."
            )

    unplanned = open_ids - set(result.order) - in_cycle
    if unplanned:
        result.warnings.append("Could not plan: " + ", ".join(sorted(unplanned)) + ".")
    return result


def describe_delay_impact(
    tasks_fm: TasksFrontmatter, analysis: ScheduleAnalysis, task_id: str, delay_days: float
) -> str:
    """Plain-language impact of starting task_id `delay_days` later than planned.

    Re-runs the schedule with the task held back and compares the result, so milestone risk is
    found even when only the last task in a chain carries the milestone.
    """
    timing = analysis.timings.get(task_id)
    if timing is None:
        return f"{task_id} is not an open, plannable task."
    shifted = analyze_schedule(
        tasks_fm,
        analysis.now,
        analysis.daily_capacity_hours,
        critical_slack_days=analysis.critical_slack_days,
        milestone_warning_buffer_days=analysis.milestone_warning_buffer_days,
        not_before_days={task_id: timing.planned_start_days + delay_days},
    )
    moved = [
        tid
        for tid in shifted.order
        if tid != task_id
        and tid in analysis.timings
        and shifted.timings[tid].planned_finish_days - analysis.timings[tid].planned_finish_days > 0.01
    ]
    newly_late = [
        tid
        for tid in shifted.order
        if tid in analysis.timings
        and shifted.timings[tid].slack_days is not None
        and shifted.timings[tid].slack_days < 0
        and (analysis.timings[tid].slack_days is None or analysis.timings[tid].slack_days >= 0)
    ]
    parts: list[str] = []
    if newly_late:
        parts.append(f"Delaying {task_id} by {delay_days:g} days makes these late: {', '.join(newly_late)}.")
    elif timing.slack_days is None:
        parts.append(f"{task_id} has no deadline depending on it, so a {delay_days:g}-day delay hits nothing.")
    else:
        parts.append(f"A {delay_days:g}-day delay of {task_id} hits no deadline.")
    if moved:
        parts.append("Tasks that move with it: " + ", ".join(moved) + ".")
    for mid, before in analysis.milestones.items():
        after = shifted.milestones.get(mid)
        if before.buffer_days is None or after is None or after.buffer_days is None:
            continue
        if before.buffer_days - after.buffer_days > 0.01:
            state = (
                f"at risk ({abs(after.buffer_days):.1f} days late)"
                if after.buffer_days < 0
                else f"{after.buffer_days:.1f} days of buffer left (was {before.buffer_days:.1f})"
            )
            parts.append(f"Milestone {mid}: {state}.")
    return " ".join(parts)
