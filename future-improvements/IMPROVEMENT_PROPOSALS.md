# Agent PM Engine — Improvement Proposals

**Status:** All proposals reviewed with the owner on 2026-12-16. The approved versions (several changed during the review) are in [`APPROVED_DECISIONS.md`](APPROVED_DECISIONS.md) and [`DESIGN_scheduling_and_governance.md`](DESIGN_scheduling_and_governance.md), which take precedence over this file. Nothing is implemented yet.
**Based on:** review of commit `7cf4d85` (code read, not run end-to-end).
**Date:** 2026-12-15

---

## Summary

The engine's **safety and cost discipline is strong**: the read-only sandbox, the
Prepared-Work Gate, $0 hourly ticks, quiet hours, local Git undo and two-step
pause/kill confirmations are all well designed.

The weak spots are:

1. A few guarantees the README promises are **left to the LLM instead of enforced in code**.
2. The **"last mile"** — prepared work and weekly plans never actually reach the owner's phone.
3. There is **no feedback loop**, so the agents never learn whether their work was useful.
4. **Setup and day-to-day use take too much effort** (PowerShell, YAML, hand-edited JSON).

Proposals are grouped by priority. Each has a problem, a proposed change and where to make it.

---

## P0 — Correctness: make the code enforce what the README promises

> **Update 2026-12-16:** Proposals #1–#3 are approved and merged into the larger design in
> [`DESIGN_scheduling_and_governance.md`](DESIGN_scheduling_and_governance.md)
> (dependencies, slack, decision cards, risk-based change control and the Portfolio Charter).
> They're kept below for reference.

### 1. Deferral counting is never done by the engine

- **Problem:** `defer_count` (`engine/schemas.py:150`) is read by `_find_stuck_tasks`
  (`engine/runner.py:81`, `:97`), but no Python code ever increments it. The only way it
  changes is if the LLM writes a new value when it returns the task list. The
  "unstick after 2 deferrals" and "escalate after 3" rules therefore depend on the model
  honestly counting its own failures.
- **Proposal:**
  - Increment `defer_count` deterministically: when a task was nudged (`last_nudged` set)
    and is still not `done` at the next check-in, add 1.
  - Add a Telegram command `later <TASK_ID>` (and optionally `skip <TASK_ID>`) that
    explicitly increments it.
  - Treat `defer_count` as engine-owned: ignore any value the LLM returns for it.

### 2. The LLM rewrites the whole task list on every run

- **Problem:** `engine/runner.py:197` replaces `TASKS.md` with whatever task list the model
  returns. Validation only checks the schema, so the model can silently:
  - drop a task the owner created,
  - move a `due_date`,
  - change `priority` or `owner`,
  - switch `hard_deadline` from `true` to `false` — which also removes the 48-hour
    deadline guard in `engine/scheduler.py`.
- **Proposal:**
  - Change the output contract from "full task list" to **operations**:
    `add_task`, `update_task(id, fields)`, `propose_done(id)`.
  - Mark owner-set fields as **locked** (`due_date`, `hard_deadline`, `priority`, `title`
    of human-owned tasks). Changes to locked fields become *proposals* that the owner
    approves from Telegram (`approve <TOKEN>`).
  - Hard rule in code: a task present before the run must exist after the run, unless the
    owner marked it `done` or confirmed a kill.
  - Add unit tests for "model drops a task" and "model clears `hard_deadline`".

### 3. Engine-owned fields in general

- Fields like `last_nudged`, `defer_count` and `artifact_file` should be written only by
  Python. Strip them from the LLM's output before validation, so they can't be corrupted.

---

## P1 — The last mile: get the value to the owner

### 4. Prepared drafts never reach the phone

- **Problem:** The nudge says *"Prepared X in ready_for_review/…"*, but the file lives on the
  PC (`C:\PM_Data\…`). On the phone, the owner can't read the work that justified the nudge.
- **Proposal:**
  - Send the draft itself with the nudge: as a Telegram document (`sendDocument`) or the
    first ~1,000 characters inline, with "full file on PC" for longer drafts.
  - Add **inline keyboard buttons** under each nudge: `✅ Done` · `👍 Useful` · `🔁 Redo` ·
    `⏰ Later`. These map to existing and new commands, so the owner never types IDs.

### 5. The weekly plan is never sent

- **Problem:** `run_portfolio_review` only writes `WEEKLY_PLAN.md` to disk
  (`engine/runner.py:373`). Nothing pushes it to Telegram.
- **Proposal:** After the Sunday review, send a short version to Telegram (top 3 priorities,
  hours budget vs. requested, projects paused/escalated) plus the full file as a document.
  Respect quiet hours by queueing it like other notifications.

### 6. The strategic challenger never runs automatically

- **Problem:** `weekly_challenger.md` is only used when the owner runs
  `pm.py run --project X --strategic` by hand (`pm.py:36`). The hourly tick and the Windows
  scheduler never trigger it, so the "challenge weak assumptions" value is effectively unused.
- **Proposal:** Schedule a strategic run automatically — weekly for `high` tier projects,
  monthly for `medium` — right before the Sunday portfolio review, so its findings feed the
  weekly plan. Record `last_strategic_review` in `PLAN.md` (the field already exists).

---

## P1 — Give the agents a better view of the project

### 7. The project scan is thin and not change-aware

- **Problem:** `scan_project_readonly` (`engine/sandbox.py:98`) reads at most 10 text files /
  40 KB, sorted by README-style names and then by modification time. The README says the
  agent "knows what actually changed", but there is no real diff since the last check-in.
  For media-heavy projects (videos, 3D, Blender, Roblox) the agent sees almost nothing.
- **Proposal:**
  - Store `last_scan_at` per project; pass a **"changed since last check"** list
    (new/modified/deleted files with sizes), including binary/media files by name and size.
  - If the target is a Git repo, include `git log --oneline` since the last check-in and a
    short `git diff --stat` (read-only commands; the repo stays clean).
  - Let the owner add context from the phone: `note <agent> <text>` (or a Telegram voice
    note, transcribed), stored in a `NOTES_FROM_OWNER.md` file the agent reads first.

---

## P2 — Make it easier to use

### 8. Onboarding is too heavy

- **Problem:** Adding a project means PowerShell commands, then hand-writing YAML frontmatter
  in `PLAN.md` / `TASKS.md`. Deleting a project means removing a folder **and** editing
  `portfolio_state.json` by hand.
- **Proposal:**
  - **Interview mode:** `pm.py add` (or Telegram `new project`) starts a short Q&A — goal,
    deadline, hours per week, first 3 tasks — and the agent writes valid `PLAN.md` and
    `TASKS.md` itself.
  - Add `pm.py remove <agent>` and `pm.py rename <agent>` that clean up all state safely.
  - Add `pm.py edit <agent>` that opens the project's files in the default editor.

### 9. Telegram interaction is command-strict

- **Problem:** Commands must match exact regexes (`done X`, `snooze X 3d`, …). Typos are
  silently "unknown".
- **Proposal:**
  - Inline buttons (see #4) for the most common actions.
  - Reply "Didn't understand — did you mean …?" for unknown messages instead of ignoring them.
  - `add <agent> <task title>` to capture a task from the phone in one message.
  - `status` command in Telegram that returns the same overview as `pm.py status`.

### 10. Runs only while the Windows PC is on

- **Problem:** Scheduling relies on Windows Task Scheduler. If the PC is asleep or off, ticks
  don't happen (the logon catch-up helps but delays everything).
- **Options (trade-off: privacy vs. availability):**
  - Keep local, but add a "missed runs" summary at catch-up.
  - Optional always-on mode on a small home server / Raspberry Pi, with the Control Room
    synced from the PC.

---

## P2 — Make the value measurable and self-improving

### 11. No feedback loop

- **Problem:** The engine never learns whether a draft was useful, redone or ignored.
- **Proposal:**
  - Record button feedback (`Useful` / `Redo` / ignored) per draft in a small log.
  - Keep a per-project `OWNER_PREFERENCES.md` (e.g. "prefers checklists over essays",
    "drafts in German for this client") that the agent reads before each run and the
    weekly challenger updates.

### 12. No scorecard

- **Problem:** There's no way to tell whether the system is helping.
- **Proposal:** Add a weekly scorecard to `WEEKLY_PLAN.md` and the Telegram summary:
  - tasks completed vs. planned,
  - nudges sent / acted on / ignored,
  - hours requested vs. `weekly_available_hours`,
  - LLM spend this month vs. the cap.
  - Rule: if an agent's nudges are ignored for 3 weeks in a row, the Portfolio Manager
    proposes pausing or re-scoping that project.

### 13. Hours and cost estimates are guesses

- `hours_requested_this_week` comes straight from the model. Compute it from the tasks'
  `est_minutes` instead, and let the model only adjust it with a reason.
- `_estimate_cost` (`engine/llm_router.py:79`) uses hard-coded prices and counts
  `claude_cli` as $0. Move prices to `portfolio_config.yaml` and track Claude CLI usage as
  "subscription calls" so the scorecard shows it.

---

## Suggested order of work

1. P0 items #1–#3 (engine-owned fields, task operations, locked fields) + tests.
2. #4 and #5 (drafts and weekly plan to Telegram, inline buttons).
3. #6 (auto strategic runs) and #7 (change-aware scan).
4. #8–#9 (onboarding and Telegram usability).
5. #11–#13 (feedback loop and scorecard).
