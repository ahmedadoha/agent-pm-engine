# Design: Dependency-Aware Scheduling & Portfolio Governance

**Status:** Approved in concept (2026-12-16) — not implemented yet.
**Replaces:** proposals #1, #2 and #3 in [`IMPROVEMENT_PROPOSALS.md`](IMPROVEMENT_PROPOSALS.md).

---

## 1. Goal

Make the engine behave like an experienced PM organization:

- **Code calculates** what can be calculated (timeline, slack, critical path, deferrals).
- **AI suggests** what needs judgment (estimates, dependencies, options, wording).
- **The Portfolio Manager referees** day-to-day decisions within rules agreed with the owner.
- **The owner decides** only what really needs them: hard deadlines, milestones, clashes between projects and anything the rules don't cover.

---

## 2. Overview

```mermaid
flowchart TD
    C["Portfolio Charter<br/>(agreed between owner and Portfolio Manager)"]
    T["Task file per project<br/>IDs, estimates, dependencies, milestones"]
    S["Scheduler (Python)<br/>timeline, slack, critical path"]
    R["Rule engine (Python)<br/>watches triggers"]
    N["Normal reminders<br/>cadence set by priority tier"]
    Q{"Critical task<br/>slipping?"}
    A["Adjust schedule quietly<br/>(logged)"]
    D["AI writes decision card<br/>impact + options"]
    O["Owner decides on Telegram<br/>picks option, one-line reason"]
    P["Project Manager proposes<br/>task-list changes"]
    G{"Risk level?"}
    AUTO["Applied automatically<br/>(logged, undoable)"]
    PM{"Covered by<br/>the Charter?"}
    PMOK["Portfolio Manager approves<br/>(logs the rule it used)"]
    ASK["Escalated to owner<br/>(one daily digest)"]
    L["Log and learn<br/>actual vs. estimated time"]

    C --> PM
    T --> S --> R
    R --> N
    R --> Q
    Q -- No --> A
    Q -- Yes --> D --> O --> L
    P --> G
    G -- Low --> AUTO
    G -- High --> PM
    PM -- Yes --> PMOK
    PM -- No --> ASK
    ASK -- "answer added to Charter" --> C
    AUTO --> T
    PMOK --> T
    O --> T
    L --> T
```

---

## 3. Components

### 3.1 Task file (per project)

Each task gets these fields in addition to today's:

| Field | Meaning |
| :--- | :--- |
| `id` | Stable task ID |
| `est_hours` | Estimate (AI drafts it, owner can correct it) |
| `depends_on` | List of task IDs that must finish first |
| `milestone` | The milestone or deliverable this task feeds |
| `deadline` + `deadline_type` | `hard` (can't move without the owner) or `soft` |
| `defer_count`, `defer_reasons` | **Written only by code**, never by the AI |
| `actual_hours` | Filled in when the task is done, used for learning |

**Onboarding:** when a project is added, the AI drafts tasks, estimates, dependencies and
milestones from the project plan. The owner reviews them **once** in Telegram and fixes what's
wrong. After that, changes follow the change-control rules in 3.5.

### 3.2 Scheduler (plain Python, deterministic)

Runs on every hourly tick, with no LLM calls:

- Builds the dependency graph and rejects loops.
- Calculates earliest/latest dates, **slack** per task, and the **critical path** to each milestone.
- Calculates the **remaining buffer** for each milestone.

### 3.3 Rule engine (plain Python, deterministic)

Watches for triggers:

| Trigger | Action |
| :--- | :--- |
| A critical-path task slips | Decision card to the owner (3.4) |
| A task with slack slips | Reschedule quietly, log it |
| A milestone's buffer drops below 3 days (configurable) | Early warning to the owner |
| Dependency loop or impossible schedule | Ask the Project Manager AI to propose a fix |
| Owner replies `later <task>` | `defer_count + 1` (code, not AI); ignored reminders stay neutral |

### 3.4 Reminders and decision cards

**Normal reminders stay for every task.** Slack never silences a reminder: doing a task early is
often the best use of free time. When the owner has free time, the agent suggests the best next
task, which is often a task with slack, so the owner gets ahead.

Reminder cadence follows the Portfolio Manager's priority tiers:

| Tier | Reminder cadence |
| :--- | :--- |
| `high` | Daily |
| `medium` | Every few days |
| `low` | Sunday review only |
| `paused` | Silent |

**Decision cards are an extra message**, sent only when a critical task slips. The card says what
slipped, what it pushes back (dependent tasks, milestone, submission date) and the options:

- Add hours this week
- Run something in parallel
- Cut scope
- Move the milestone
- Accept the risk

The owner taps one option and adds a one-line reason. Both are logged.

**Delay with impact first.** When the owner delays a task, the engine first shows the knock-on
effect ("pushing this 2 days moves T-07 and puts Friday's upload at risk"), then asks the reason:

| Reason | Consequence |
| :--- | :--- |
| No time | Moves the task to a day with free hours |
| Busy with higher priorities | Leaves it alone, puts it in the Sunday review for the Portfolio Manager |
| Blocked | Asks what it's waiting for, pauses reminders until that's resolved |
| Unclear | Drafts a first step or short plan so the task is easier to start |
| Not important anymore | Offers to drop or park it, with owner confirmation |

A delay that hits a **hard deadline** is never accepted quietly. It's flagged clearly and needs
the owner's confirmation.

### 3.5 Change control: AI proposes, code applies

The AI no longer returns a full replacement task list. It returns **operations**
(`add_task`, `update_task(id, fields)`, `propose_done(id)`, …), sorted by risk:

| Risk | Examples | Who approves |
| :--- | :--- | :--- |
| Low | Add notes, split a task into steps, adjust an estimate | Applied automatically, logged, undoable via local Git |
| High | Delete a task, change a dependency, change a milestone | Portfolio Manager, if the Charter covers it |
| Owner-level | Move a hard deadline, cross-project clash, anything the Charter doesn't cover | Owner, in **one daily digest** with an "approve all" button |

Hard rule in code: a task that existed before a run still exists after it, unless it was marked
done or a deletion was approved.

### 3.6 Portfolio Charter and the Portfolio Manager as referee

Each Project Manager pushes for its own tasks, which is fine. The **Portfolio Manager** decides
between them, guided by a short **Portfolio Charter** (`CHARTER.md`) agreed with the owner:

- Which projects matter most this quarter, and why
- Hours budget per project
- What may slip, and what must never slip
- How to settle conflicts between projects

**How the Charter is built:** the Portfolio Manager interviews the owner. When it meets a
question the Charter doesn't cover, it asks the owner and adds the answer to the Charter (with
the owner's okay). Over time, it asks less and less.

With the Charter, the Portfolio Manager can answer most Project Manager questions on its own:
approving a delay, accepting a task-list change, setting reminder cadence. **Every decision is
logged with the Charter rule it used** and is shown in the Sunday review, so the owner can check
and correct it.

### 3.7 Learning

When a task is done, its actual time is compared with its estimate. Over a few weeks, estimates
get calibrated to the owner's real pace, so the slack calculations get more accurate.

---

## 4. Behavior: today vs. after

| Area | Today | After |
| :--- | :--- | :--- |
| Reminders | Scheduled nudges | Same nudges, cadence set by priority tier, plus "best next task" suggestions |
| When a task slips | AI guesses, defer count depends on the AI | Code counts it, shows the impact, asks the reason |
| Critical slips | Not detected | Decision card with impact and options |
| Task list | AI rewrites it every run | AI proposes changes, approved by risk level |
| Owner's load | Every decision is the owner's | Portfolio Manager referees within the Charter |
| Milestones | No early warning | Warning when the buffer drops below the threshold |
| Sunday plan | Based on the AI's impression | Based on slack, logged decisions and actual hours |
| Setup | Write YAML by hand | AI drafts it, owner checks once |

---

## 5. Open questions

- ~~If the owner ignores a reminder completely (no reply), does that count as a deferral?~~ **Decided 2026-12-16: no, it stays neutral.** Deferrals are counted only when the owner says `later`; slipping dates still show up through slack and milestone warnings. (Setting: `count_unanswered_reminders_as_deferrals`, default `false`.)
- Default threshold for the milestone early warning (3 days proposed).
- What time of day the daily approval digest is sent (must respect quiet hours).

---

## 6. Suggested implementation steps

1. Extend the task schema (`depends_on`, `milestone`, `deadline_type`, `est_hours`, `actual_hours`); migrate existing `TASKS.md` files.
2. Scheduler module: dependency graph, slack, critical path, plus tests.
3. Switch the AI output contract to operations + risk-based change control + code-owned fields.
4. Rule engine triggers, deterministic deferral counting and Telegram delay-reason buttons.
5. Decision cards and the daily approval digest in Telegram.
6. `CHARTER.md`, the Portfolio Manager interview, and decision logging.
7. Actual-vs-estimate learning and Sunday review metrics.
