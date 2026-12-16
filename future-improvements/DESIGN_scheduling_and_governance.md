# Design: Dependency-Aware Scheduling & Portfolio Governance

**Status:** Approved in concept (2026-12-16) — Step 1 foundation merged (PR #5); Steps 2–5 pending.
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

**Delay with impact first — and a real PM playbook instead of blind 15-minute task splitting.**
Earlier engine code (`_find_stuck_tasks` / `UNSTICK DIRECTIVE` in `engine/runner.py`) forced every
stuck or 48h-overdue task—even `blocked` tasks or 2-hour Blender/coding sessions—to be split into a
`<=15-minute` starter step. Owner review (2026-12-16) replaced that rigid rule: when a task is
delayed or stuck, the engine first shows the knock-on effect ("pushing this 2 days moves T-07 and
puts Friday's upload at risk"), identifies the reason / work type, and acts like an accountable PM:

| Reason / Work Type | Accountable PM Behavior |
| :--- | :--- |
| **Blocked** *(waiting on a person, asset, or technical blocker)* | **Never go silent and forget it — switch to Unblocking Mode:**<br>1. Ask/record the exact blocker, who owns it, and the **expected unblock date**.<br>2. Propose a **workaround** or alternative path (*"can we edit with a scratch track while waiting for music?"*, alternate tool/vendor).<br>3. Offer concrete unblocking help (draft a follow-up message to unblock it) and pull forward independent tasks so the project keeps moving.<br>4. Follow up on the expected unblock date (*"expected today — resolved, escalate, or switch to workaround?"*). |
| **No time / Busy with higher priorities** | **Negotiate first, then re-baseline cleanly (never leave dates floating):**<br>1. The Project Manager advocates for its project: computes concrete delay impact (slack eaten, milestone risk) and **negotiates with the Portfolio Manager** to prioritize the task when delay hurts.<br>2. If the Portfolio Manager agrees, hours are scheduled this week.<br>3. If the Portfolio Manager rules it lower priority under the Charter and says it must wait, the PM asks/sets **until when it will wait** (`deferred_until`), updates the **timeline and milestone projections**, and logs the trade-off. |
| **Deep work** *(Blender, 3D, video editing, recording, complex code)* | **Never fragment into fake 15-minute sub-tasks — prepare an Execution Pack:**<br>1. Keep the task whole (setup/focus ramp-up alone takes 15+ minutes).<br>2. Prepare a ready-to-run pack in `ready_for_review/`: a simple step-by-step how-to guide, checklist, references, scripts, and asset pointers so **zero setup time is wasted**.<br>3. Ask the Portfolio Manager to reserve an uninterrupted **focused time block** (e.g., 2 hours) so the owner can sit down and execute immediately. |
| **Unclear / hard to start** *(blank-page ambiguity)* | **Break blank-page paralysis:**<br>Draft ~70% of the starting structure or concrete options so the owner edits/chooses instead of starting from zero. Only split out a small starter step when it genuinely makes sense for the work. |
| **Procrastination / low energy** *(owner has time & clarity, just putting it off)* | **Warm, varied persistence — pull with curiosity, never guilt-trip** *(see 4-step escalation below)*. |
| **Not important anymore** | Offer to drop or park it, with owner confirmation. |

**Handling procrastination / low energy (insistent yet friendly, zero guilt):**
Repeating identical reminders or scolding (*"deferred 3 times"*) trains the owner to ignore the bot.
Instead, when a task is slipping from plain inertia, the PM rotates through four light tactics:

1. **React, don't create (30-second curiosity hook):** Do the tedious prep and ask a tiny choice on
   the phone (*"I drafted two intro angles for Episode 4 — reply A or B in 30 seconds"*). Answering
   breaks inertia without feeling like "starting work."
2. **Pull by near-term win, not guilt:** Connect the task to an immediate, rewarding finish line
   (*"this is the last small piece before Milestone 1 is ready for the weekend"*).
3. **Optional 10-minute "low-energy deal" (conversational, not task-list clutter):** Offer a tiny
   commitment in the message without splintering `TASKS.md` (*"no energy for a full session today?
   Give it 10 minutes over coffee to review the draft I prepared — stop right after if you want"*).
4. **Friendly co-founder candor (change the angle after 2 skips):** Drop standard reminder phrasing
   and ask warmly: *"This one seems heavy right now — is part of it tedious that I can prep/automate
   further, or should we officially move it to Thursday so I stop bugging you until then?"*

**How the reason is known (decision #15):** the owner never has to explain upfront. The PM
checks, in order: a known technical/external block → a priority conflict from the Portfolio
Manager → otherwise it assumes the owner is short on time or putting it off and starts the
4-step persistence above. Any reply from the owner (free text or one button tap) is read and the
reason is re-classified (e.g. to *Blocked*). Work type (deep work or not) is inferred the same way.
Only an explicit `later` / delay button counts as a skip; ignored reminders stay neutral.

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
