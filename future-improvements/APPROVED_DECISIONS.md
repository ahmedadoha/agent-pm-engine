# Approved Decisions — Improvement Review

Decisions made with the owner while walking through
[`IMPROVEMENT_PROPOSALS.md`](IMPROVEMENT_PROPOSALS.md) one idea at a time.
Where a decision differs from the original proposal, **this file wins**.

**Implementation status (2026-12-16):** all decisions are implemented — #1–#3 in PR #5 (step 1),
#14–#15 in PR #7 (step 2A), #4, #5, #9 in PR #8 (step 2B), #8 in PR #9 (step 3), #6, #7, #11 and the
Charter / negotiation parts of #14–#15 in PR #10 (step 4), #10, #12, #13 in step 5. Tested with unit
tests and mocked models only; first real run on the owner's PC still to do.

| # | Proposal | Status | Date |
| :--- | :--- | :--- | :--- |
| 1–3 | Deferrals, task-list rewrites, engine-owned fields | Approved, merged into [`DESIGN_scheduling_and_governance.md`](DESIGN_scheduling_and_governance.md) | 2026-12-16 |
| 4 | Send prepared drafts to the phone | Approved with changes | 2026-12-16 |
| 5 | Send the weekly plan | Approved with additions | 2026-12-16 |
| 6 | Strategic review | Approved, redesigned | 2026-12-16 |
| 7 | Change-aware project scan | Approved | 2026-12-16 |
| 8 | Easier onboarding | Approved, redesigned | 2026-12-16 |
| 9 | Telegram usability + plain language | Approved with additions | 2026-12-16 |
| 10 | Runs only while the PC is on | Approved: option 1 (stay local) | 2026-12-16 |
| 11 | Feedback loop | Approved with changes | 2026-12-16 |
| 12 | Weekly scorecard | Approved | 2026-12-16 |
| 13 | Hours, cost and model routing | Approved with additions | 2026-12-16 |
| 14 | Context-aware PM playbook (replaces blind 15-min split) | Approved, merged into [`DESIGN_scheduling_and_governance.md` §3.4](DESIGN_scheduling_and_governance.md) | 2026-12-16 |
| 15 | How the PM works out why a task is delayed (no upfront explanation) | Approved | 2026-12-16 |

---

## #4 — Prepared drafts reach the phone

- **Rule: show it if it fits on a phone, summarize it if it doesn't.**
  - Short drafts (checklist, email, short brief) are sent in full in the Telegram message.
  - Long text drafts (e.g. a full script) are sent as a short preview plus the file attached.
  - Work that can't be previewed on a phone (Blender scenes, 3D models, large code changes)
    gets a short summary: what was prepared, why, and where the file is.
- Buttons under each draft: **Useful · Redo · Done · Later**.
- Per-project setting to keep drafts on the PC only.
- Screenshots / quick renders of visual work are **optional and off by default**, because they
  need tools like Blender running. Everything else stays light.

## #5 — Weekly plan sent to Telegram

- Sunday morning: short version in Telegram + full `WEEKLY_PLAN.md` attached.
- The message also lists the **decisions the Portfolio Manager made on its own** that week,
  each with the Charter rule it used.
- Buttons: **Approve plan** · **Change something** (owner replies in their own words, and the
  Portfolio Manager adjusts the plan with one short AI run).
- Respects quiet hours: a plan ready at night waits until morning.

## #6 — Strategic review (redesigned)

- Two questions are kept separate:
  - **Weekly plan** (Portfolio Manager): how to split the hours this week.
  - **Strategic review** (per project): is this project still going in the right direction —
    feasible, worth the time, profitable; has new information appeared (market changes, new
    tools); is there a better strategy?
- Runs automatically, **before** the Sunday weekly plan, so its findings feed the plan.
- **No fixed kill criteria set by the owner.** Risks can be many, in different directions, and
  change with the market and new tools, so the reviewer judges them itself.
- **Quiet by default.** It only drops the owner **one or two lines** when it sees a high risk or a
  needed change of strategy. The owner decides whether to discuss it in depth.
- Safeguards:
  - The reviewer knows **what the owner wants from each project** (e.g. income, learning, fun),
    so it doesn't judge everything only on money.
  - Every alert states **the evidence it's based on and how confident it is**.
- During the week, it collects evidence (metrics, links, notes the owner sends — see #7), so the
  review doesn't start from zero.
- A clear, urgent signal mid-week is flagged right away instead of waiting for Sunday.
- Also checks the Charter, e.g. "the video series is top priority but got 2 of 8 hours three
  weeks in a row — change the priority or the hours?"
- Accepted suggestions that change tasks or deadlines go through the change-control rules in the
  scheduling & governance design.

## #7 — Change-aware project scan

The Project Manager sees three new things at each check-in:

1. **What changed since the last check:** new, changed and deleted files, **including video,
   image and 3D files by name and size** (not opened, just noticed).
2. **Git commit messages since the last check** for projects that are Git repos (read-only).
3. **Notes from the phone:** a quick Telegram message (e.g. "finished episode 4, waiting for
   music"), read first at the next check-in. The owner can also forward links, screenshots or
   articles as evidence for the strategic review (#6).

All three are light (file listing and commit messages cost almost nothing).

## #8 — Onboarding: freestyle brief → interview → standard project description

1. **Owner writes a freestyle brief** in a text file, in their own words: what the project is,
   its target, its strategic importance, what needs to be reached.
2. **Start keyword:** `new project` or `start new project`, accepted in:
   - **Telegram** (paste the text or attach the file)
   - **Claude Code**, **Antigravity** and **Codex desktop**, through a small command in the repo
     plus an instruction file each tool reads (e.g. `CLAUDE.md`, `AGENTS.md`).
3. **Interview:** the project's PM reads the brief and asks **only about gaps or unclear
   points**, never about things the brief already covers. Answers can come from Telegram or
   the PC.
4. **Standard project description:** the PM turns the brief + answers into a clean,
   well-organized description in **one standard format for every project** (goal, why it
   matters, what success looks like, deadlines, constraints, what the owner wants from it),
   plus the first plan and tasks (estimates, dependencies, milestones as in the scheduling
   design). The owner approves it once.
5. **That standard file is the single source** that every other part of the system reads,
   including the strategic reviewer (#6).
6. The original freestyle brief is kept. **If the owner edits the brief later, the PM notices
   and checks with the owner** what changed.
7. **Simple commands to remove, rename or edit a project**, with no manual editing of settings
   files.

## #9 — Telegram: buttons, "did you mean", plain language, free model chain

- **Tap buttons** for common actions (with #4 and #5), so the owner rarely types.
- **Never silent:** if a message isn't understood, reply "Did you mean …?" instead of ignoring it.
- New quick messages: **`add <task>`** (capture a task from the phone) and **`status`**
  (overview of all projects, same as `pm.py status`).
- **Plain language for everything:** e.g. "I finished the pricing page" or "push the video project
  to next week". A small, fast AI call turns the message into the right action, and **the bot
  confirms with the owner before acting**. The exact commands keep working as shortcuts.
- **Must cost nothing extra.** Free fallback chain for these small calls; if one fails or hits its
  limit, the next one is used automatically:
  1. **Gemini API, free tier** (API key from Google AI Studio). Note: this is separate from the
     Gemini Pro app subscription, which doesn't include API access.
  2. **Groq API, free tier** (different company, so it still works if Google is down).
  3. **Codex CLI** signed in with the owner's ChatGPT Plus account (slower; uses the plan's
     included Codex allowance).
- Heavy jobs (drafts, strategic reviews) keep using the owner's subscriptions (Claude CLI /
  Codex), not the free tiers.
- To check during implementation: free-tier limits change often (e.g. Groq's daily caps per
  model), and free-tier data may be used by the provider to improve models, so nothing
  sensitive should be sent through them.

## #10 — Runs only while the PC is on

- **No subscriptions** for hosting (cloud server ruled out).
- **Now: stay on the PC.** When the PC wakes up after being off or asleep, the engine catches up
  and sends **one summary message** ("I was offline for 14 hours, here's what I caught up on"),
  so gaps are visible instead of things silently running late.
- **Later, optional:** a small always-on device at home (e.g. Raspberry Pi, one-time cost, no
  subscription) for the hourly checks and Telegram; heavy jobs that need the owner's Claude /
  Codex login can still wait for the PC.
- Build the scheduler so moving to that device later needs no rewrite. The same work makes the
  engine run on **macOS and Linux**, not only Windows.

## #11 — Feedback loop: agents learn from the owner's taps

- Under each draft: **Useful** = good, do more like this. **Redo** = not good, do it differently.
  - **Redo** also makes a new version of that draft right away, using any words the owner adds
    (optional, e.g. "too long").
- **Ignored drafts are fully neutral.** Only the owner's taps teach the agent; not reacting never
  changes anything.
- Every tap is saved in a small log per project (which draft, useful/redo, optional comment).
- Once a week, the strategic reviewer reads the log, spots patterns and updates a short
  **owner preferences note** per project (e.g. "keep drafts short", "prefers bullet points").
- The agent reads that note **before every run**. No model training, just a note that keeps
  improving.
- The owner can read and edit the note at any time.

## #12 — Weekly scorecard

A short scorecard inside the Sunday Telegram message (#5), e.g.:

- Tasks done this week vs. planned
- Drafts marked useful vs. redo
- Hours planned (`weekly_available_hours`) vs. hours the projects asked for
- AI cost this month (free tiers / subscriptions / paid API)

**Display only.** The scorecard never takes action on its own (e.g. never pauses a project). If
the numbers look bad, the Portfolio Manager may raise it as a question; the owner decides.
Light: it only counts things the system already records.

## #13 — Hours, cost tracking and model routing

**Hours:** covered by the scheduling & governance design. Hours requested per project come from
task estimates (`est_hours`), corrected over time by actual hours, instead of an AI guess.

**Cost tracking:**

- Today `_estimate_cost` (`engine/llm_router.py`) multiplies **characters** by prices typed into
  the code, and counts `claude_cli` runs as $0.
- After: use the **token counts the provider reports** in each response, and prices
  **per million tokens (input and output separately)** from the settings file, so a price change
  means editing one line, not code.
- Free tiers show $0 but still count **usage against their daily limits**.
- Subscription runs (Claude CLI, Codex CLI) get their **own counter** (e.g. "12 Codex runs this
  week"), so the scorecard (#12) shows how much of the allowance the tool uses.

**Model routing (which PM uses which AI model):**

- Set in the settings file **by job type**, each with a fallback chain, for example:

  | Job type | Default |
  | :--- | :--- |
  | Telegram plain-language messages (#9) | Free chain: Gemini API → Groq → Codex CLI |
  | Routine check-ins | Free chain or a light model |
  | Drafts / prepared work | Subscription model (Claude CLI or Codex CLI) |
  | Strategic review (#6), weekly portfolio plan, onboarding interview (#8) | Strongest subscription model |

- **Per-PM overrides** on top (e.g. the video series PM always uses Claude for drafts).
- Extends today's `models.routine_partner` / `models.weekly_strategic` settings rather than
  replacing them.

## #14 — Context-aware PM playbook (replaces blind 15-minute split)

Reviewed with the owner on 2026-12-16 after merging Step 1 (`PR #5`). Full table lives in
[`DESIGN_scheduling_and_governance.md` §3.4](DESIGN_scheduling_and_governance.md). Key rules for
Step 2 (delay reasons & unstick refactoring) and Step 4 (PM ↔ Portfolio Manager governance):

- **Drop the rigid "split every stuck task into a `<=15-minute` starter step" rule** in
  `engine/runner.py` (`_find_stuck_tasks` / `UNSTICK DIRECTIVE`). Match the PM's move to *why* the
  task is delayed and *what kind of work* it is:
  1. **Blocked:** a real PM does **not** just go silent. Track the blocker + owner + **expected
     unblock date**, suggest **workarounds** or alternative paths, offer concrete help to clear the
     block (e.g. draft a follow-up message), pull independent tasks forward, and check back on the
     expected unblock date.
  2. **No time / higher priorities:** the Project Manager calculates the concrete delay impact and
     **negotiates with the Portfolio Manager** to prioritize the task if the slip hurts. If the
     Portfolio Manager declines under the Charter, the PM sets an explicit **expected resume date**
     (`deferred_until`) and updates the **timeline and milestone projections** instead of leaving
     stale dates on paper.
  3. **Deep work (Blender, 3D, video, complex code):** **never fragment** into fake 15-minute
     sub-tasks. Prepare a complete **Execution Pack** (simple step-by-step how-to guide, checklist,
     assets, references) and reserve an uninterrupted focused time block (e.g. 2 hours) so zero
     setup time is wasted.
  4. **Unclear / blank-page ambiguity:** draft ~70% of the structure or concrete options so the
     owner edits/chooses instead of starting from zero.
  5. **Procrastination / low energy:** use **warm, varied persistence** without guilt-tripping —
     (a) 30-second A/B curiosity hook ("react, don't create"), (b) pull by near-term win/milestone,
     (c) optional 10-minute "low-energy deal" in chat without cluttering `TASKS.md`, and (d) after
     2 skips, friendly co-founder candor offering either to take over more tedious prep or
     officially park the task until a chosen day.

## #15 — How the PM works out why a task is delayed (no upfront explanation)

Refines #14. The owner should **never have to explain upfront** why a task is late; asking for
reasons every time would make the system tiring and the owner would stop using it.

1. **The PM works the reason out itself, in this order, from what it already knows:**
   1. **Technical / external block?** Is there a recorded blocker (status `blocked`, a waiting
      dependency, a note or file showing it waits on a person or asset)? → **Blocked**.
   2. **Priority conflict?** Has the Portfolio Manager pushed this project or task down for
      something more important (tier, weekly plan, Charter decision)? → **Higher priorities**.
      (Until Step 4, the PM uses the Portfolio Manager's tiers and weekly plan.)
   3. **Neither?** Then it's on the owner: **short on time or putting it off**. The PM assumes
      putting it off and starts the warm 4-step persistence from #14 (A/B hook → near win →
      10-minute deal → co-founder candor). It never lectures or guilt-trips.
2. **It listens to any reply and re-classifies.** If the owner answers in their own words, even
   casually ("it's blocked, waiting for the music guy", "no time this week, Friday"), the PM
   picks up the new information, changes the reason (e.g. to **Blocked**, recording the blocker
   and expected date), and switches to the matching behaviour from #14.
3. **One tap is enough when the guess is wrong.** Buttons such as "no time", "blocked",
   "higher priority" let the owner correct the reason without typing. Typing is optional.
4. **Work type is inferred too.** The PM infers whether a task is deep work (Blender, 3D, video,
   recording, complex code) from its title, notes and project files; the owner only corrects it
   when it's wrong.
5. **What counts as a "skip"** (for "after 2 skips" in #14): only when the owner says `later` or
   taps a delay button. **Ignored reminders stay neutral** (consistent with the earlier decision).
6. **Who decides what — labels:** the **AI sets labels** on a task (delay reason, blocker with
   who/until when, work type) from what it can see: the owner's replies, the Portfolio Manager's
   priorities, and what the task is. **The owner can set or change any label with one tap, and the
   owner's label always wins** over the AI's. **The code never reads free text and never guesses a
   label:** it only reads the label that is there and applies a small fixed table
   (blocked → Unblocking Mode, deep work → Execution Pack, unclear → 70% draft, no label / time /
   putting off → the 4 friendly steps, not important → offer to drop or park). The AI then writes
   the content (drafts, Execution Pack, A/B options, follow-up messages).
7. **Until Step 4 (Charter):** when a task slips because of priorities, the PM sends the owner a
   decision card instead of negotiating with the Portfolio Manager, and focus-time blocks are
   suggested to the owner rather than booked.

