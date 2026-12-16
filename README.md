# Agent PM Engine

**Author:** Ahmed Adoha

> **One reusable engine repository. Multiple independent projects anywhere on your PC. Accountable AI Project Managers that prepare real work before tapping you on the shoulder.**

---

## What It Looks Like

*Illustrative example: the projects, tasks and files below are made up to show the experience.*

**Tuesday 10:05 — a Telegram message from one of your Project Manager Agents:**

```text
[my_app_pm] Prepared launch checklist in ready_for_review/APP-01_launch_checklist.md
(12 items, 3 marked "verify first").
Next 15-min step: decide between the 2 pricing tiers drafted in section 3.
```

**You reply from your phone, in one line:**

```text
done APP-01                    → task marked done in TASKS.md
snooze video_series_pm 3d      → that agent sleeps 3 days (never past a hard deadline)
@my_app_pm focus on onboarding → agent wakes on the next hourly check with your instruction
```

**Sunday 09:00 — the Portfolio Manager writes one calm plan for the week (`WEEKLY_PLAN.md`):**

```markdown
# Weekly Portfolio Plan — 15 h available

| Project      | Tier   | Hours | #1 Next Action                        |
|--------------|--------|-------|---------------------------------------|
| My App       | high   | 8 h   | Ship onboarding flow (hard deadline Fri) |
| Video Series | medium | 5 h   | Record episode 4 from prepared script |
| Side Project | paused | 0 h   | Resume after 2027-01-15               |

Escalated: "Write pricing page" deferred 3 times. Re-scope or drop?
```

**What you get:** fewer things to remember, work that's already half-done when you're reminded, and one honest answer to *"what should I work on this week?"* across all your projects.

---

## 1. Description

When you work on multiple projects at once (a business, a software app, a video series, or a creative venture), standard AI chats wait passively for you to remember everything. **Agent PM Engine** gives **each project its own dedicated Project Manager Agent**, coordinated by one central **Portfolio Manager Agent** and a **\$0 / 0-token Python Alarm-Clock Runner**.

### How the 3-Zone Architecture Keeps Everything Safe
1. **Zone 1 — Engine Repo (`C:\Repos\agent-pm-engine`):** Generic Python CLI, scheduler, prompts, and tests. Contains **zero** personal data or API keys.
2. **Zone 2 — Local Control Room (`C:\PM_Data` or any folder you choose):** A private, local-only Git repository on your PC (never pushed to GitHub). Stores your `.env` keys, schedules, `PLAN.md`, `TASKS.md`, `WEEKLY_PLAN.md`, and prepared drafts — with automatic local Git commits for instant Undo.
3. **Zone 3 — Your Real Project Folders (Anywhere on your PC):** Plain folders or separate GitHub repos. **Strictly Read-Only** — the engine never edits, deletes, or adds sidecar clutter to your real project repositories.

### What Each Project Manager Agent Does
Every project you register gets its own independent **Project Manager Agent** that:
- **Owns `PLAN.md`, `TASKS.md`, and `DECISIONS_RISKS.md`:** Tracks your scope, milestones, deadlines, and risks, while separating `verified` facts from `assumed` guesses.
- **Scans Your Project Read-Only:** Reads folder structure and text/doc files (skipping `.git`, `node_modules`, `.venv`, `.env` secrets, and binary/media blobs) so it knows what actually changed.
- **Prepares Real Work Before Nudging You (Prepared-Work Gate):** Code physically blocks the agent from sending a Telegram reminder unless it has already written a concrete, non-empty draft, checklist, script, or brief into `ready_for_review/` (or an explicit `_agent_drafts` drop-box).
- **Handles Delayed Tasks Like a Real PM:** You never have to explain why something is late. The agent works it out in a fixed order — a known block, then a priority conflict from the Portfolio Manager, otherwise it assumes you're short on time or putting it off — and acts on it: *Unblocking Mode* for blocked tasks (workaround, ready follow-up message, check back on the expected date), a decision for priority conflicts, a 70% draft when a task is unclear, a resume date when you have no time, and warm, varied persistence when you're putting it off (a 30-second A/B choice → the near-term win → honest co-founder talk after 2 explicit "later"s; after 3 it stops and raises it in `WEEKLY_PLAN.md`). Deep work (Blender, 3D, editing, complex code) is never chopped into fake small steps: you get a complete Execution Pack instead. Any reply from you, or one command, corrects its guess.
- **Proposes Adaptive Check-In Schedules:** Suggests when to wake up next (`+1d`, `+3d`, or `snooze_until`), subject to deterministic Python safety rules (48-hour hard-deadline cap and 30-day maximum snooze ceiling).
- **Never Touches Your Real Files:** Cannot edit or delete your Zone 3 project files, cannot spend money, and cannot pause/kill a project without your 2-step `confirm <token>` reply.

### What the Portfolio Manager Agent Does
Instead of multiple Project Manager Agents all claiming their project is Priority `#1`, one **Portfolio Manager Agent** supervises all of them:
- Reads every project's 1-page `STATUS.md` summary, requested hours, urgency, and any escalated tasks.
- Checks your weekly capacity (`weekly_available_hours` in `portfolio_config.yaml`, or optional read-only ICS calendar free hours).
- Resolves competing priorities, assigns tiers (`high`, `medium`, `low`, `paused`) and allowed check-in intervals (`allowed_interval_days`), and reviews any long (`>14d`) or out-of-tier snooze requests.
- Writes one calm, consolidated `WEEKLY_PLAN.md` for your week.

---


### Portfolio Charter, referee and strategic reviews

- **Charter:** send `charter` in Telegram (or run `pm.py charter`). The Portfolio Manager interviews you once — which projects matter most, hours per project, what must never slip, how to settle clashes — and saves the rules in `CHARTER.md` after you approve.
- **Referee:** with a Charter, the Portfolio Manager decides once a day what the rules cover — risky task changes the PMs proposed, and PMs' requests for hours when their task is being pushed back by other priorities (grant now, or wait until a set date). Every decision names the rule it used, is logged in `PORTFOLIO_DECISIONS.md`, and is listed in the Sunday plan. Anything not covered goes to you, with a suggested new rule you can add with one tap — so it asks you less over time. Hard deadlines always stay yours.
- **Strategic reviews:** before the Sunday plan, each high-priority project gets a strategic review every week (medium: monthly). It judges the project against what you want from it (income, learning, fun), stays quiet when things look fine, and only sends one or two lines — with evidence and confidence — when it sees a real risk or a better strategy. Tap **Discuss** to talk it through.
- **The PM sees what you did:** each check-in lists files added/changed/deleted since the last one (videos and 3D files included, by name and size) and new commit messages. Send `note <project> <text or link>` to give it context or evidence (view counts, articles).
- **It learns your taste:** your Useful / Redo taps are summed up weekly into `OWNER_PREFERENCES.md` (edit freely), which the PM reads before every draft. Ignored drafts count as neutral.

## 2. Pre-requisites

- **OS:** Windows 11 (PowerShell; automatic runs via Task Scheduler) — or macOS / Linux (automatic runs via your crontab; the commands below are the same with `python` instead of `.\.venv\Scripts\python.exe`). Default Control Room folder: `C:\AI-Studio\PM_Data` on Windows, `~/PM_Data` elsewhere.
- **Python:** Python `3.11+`
- **Git:** Installed and available on `PATH`
- **AI Provider (at least one):**
  - **Gemini API** (`GEMINI_API_KEY`) — recommended for fast, low-cost daily PM check-ins (`gemini-2.5-flash`).
  - **Claude CLI** (`claude`) — uses an existing Claude Pro/Max CLI login (`claude -p` in read-only mode) for weekly strategic reviews.
  - **OpenAI / Groq / Anthropic API** (`OPENAI_API_KEY`, `GROQ_API_KEY`, or `ANTHROPIC_API_KEY`) — optional alternatives.
  - **Codex CLI** (`codex`, signed in with your ChatGPT plan) — optional, used as the last free fallback for understanding Telegram messages.
- **Telegram Bot (Optional, for phone notifications & quick replies):**
  - Create a bot via `@BotFather` to get `TELEGRAM_BOT_TOKEN` and your `TELEGRAM_CHAT_ID`.

---

## 3. Installation & Setup Guide

### Step 1 — Install the Central Engine (Once)

```powershell
# 1. Clone the engine repository
git clone https://github.com/ahmedadoha/agent-pm-engine.git C:\Repos\agent-pm-engine
Set-Location C:\Repos\agent-pm-engine

# 2. Create a virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Initialize your private local Control Room (outside the repo)
.\.venv\Scripts\python.exe pm.py init --data-dir "C:\PM_Data"
```

*(Tip: If you use a custom Control Room folder like `C:\PM_Data`, pass `--data-dir "C:\PM_Data"` before each subcommand, or set `$env:AGENT_PM_DATA_DIR = "C:\PM_Data"` in your PowerShell session.)*

### Step 2 — Add Keys & Verify Health

Open `C:\PM_Data\.env` and add your API key(s) and Telegram credentials:

```env
GEMINI_API_KEY=your_key_here
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
```

Then run the built-in health check:

```powershell
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" doctor
```

### Step 3 — Add a Project (Creates 1 Project Manager Agent Per Project)

**One `pm.py add` command registers one project and creates one dedicated Project Manager Agent for it.** Repeat this command once for each project you want managed.

- **`my_app_pm`** in the example below is the **name of that Project Manager Agent**. You can choose any lowercase name you want (using letters, numbers, `-`, or `_`).
- **`--pace`** sets how often the agent wakes up to check in — for example `"1d"` (every day), `"3d"` (every 3 days), `"5d"` (every 5 days), `"7d"` (weekly), etc.

```powershell
# Basic command: create a Project Manager Agent named "my_app_pm" checking in every 3 days
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my_app_pm --path "C:\Projects\my-app" --pace "3d"
```

**Optional variations (pick only what you need):**
- **If the project is a GitHub repository:** Clone it to your PC first, then point `--path` at that local clone (the engine is strictly Read-Only, so your repo's `git status` stays completely clean):
  ```powershell
  git clone https://github.com/your-org/your-repo.git C:\Repos\your-repo
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add your_repo_pm --path "C:\Repos\your-repo" --pace "3d"
  ```
- **If you want prepared drafts saved directly inside a subfolder of your project (`--dropbox`):**
  By default, the agent saves prepared drafts inside `C:\PM_Data\projects\<agent_name>\ready_for_review\` so your real project folder stays 100% untouched. If you *want* drafts placed inside a specific subfolder of your project (for example `C:\Projects\my-media\_agent_drafts`), pass `--dropbox`:
  ```powershell
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my_media_pm --path "C:\Projects\my-media" --pace "3d" --dropbox "C:\Projects\my-media\_agent_drafts"
  ```
  The agent can then write drafts **only** inside that `_agent_drafts` folder — nowhere else in your project.
- **If a project is on hold until a future date (`--snooze-until`):**
  ```powershell
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add side_project_pm --path "C:\Projects\side-project" --snooze-until "2027-01-15"
  ```

### Easiest way — start a project with "new project"

Write a few lines about the project **in your own words** (what it is, why it matters, what you want to reach) and say **`new project`** — in Telegram (paste the text or attach a file), or in Claude Code, Codex or Antigravity inside this repo (they follow `AGENTS.md`; Claude Code also has `/new-project`). On the PC you can also run:

```powershell
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" new-project --brief my_brief.md --path "C:\Projects\my-app"
```

The project's PM reads your brief, asks **only about what's missing**, then shows a draft: a standard project description (`PROJECT.md`: goal, why it matters, what you want from it, success, deadlines, constraints), milestones and first tasks with estimates and dependencies. Approve it (or say what to change) and the project is created. Your original text stays in `BRIEF.md`; if you edit it later, the PM notices and checks with you. Manage projects with `pm.py remove <slug>` (archived, your folder untouched), `pm.py rename <slug> <new>`, `pm.py set-path <slug> <folder>` and `pm.py edit <slug>`.

The manual setup below still works if you prefer it.

### Step 4 — Introduce Each Project to Its Agent (Scope, Goals, Priorities & Milestones)

Right after you run `pm.py add <agent_name>`, the engine automatically creates starter files for that agent at `C:\PM_Data\projects\<agent_name>\`.

**Do these files need a specific format?**
- **`PLAN.md` and `TASKS.md`:** Yes — both have a structured **YAML frontmatter** block (`--- ... ---` at the top) validated by Python so deadlines, priorities, and schedules never break, followed by normal Markdown below. Starter templates are created for you automatically when you run `pm.py add`.
- **`DECISIONS_RISKS.md`:** No strict format — write plain Markdown in any structure you like.
- **Your real project folder (`--path`):** Free-form. If your project folder already has `README.md`, `PLAN.md`, `ROADMAP.md`, `TODO.md`, `NOTES.md`, or `BRIEF.md`, the agent reads them automatically.

**Templates for `C:\PM_Data\projects\<agent_name>\`:**

1. **`PLAN.md` template:**
   ```markdown
   ---
   project: "my_app_pm"
   last_strategic_review: null
   key_assumptions:
     - statement: "Users will pay $10/month for the pro tier."
       confidence: "assumed"   # "verified" or "assumed"
       source: "initial_setup"
       verified_at: null
   ---

   # Project Plan — My App

   ## Vision & Scope
   What this project does and what is out of scope.

   ## Milestones & Target Metrics
   - Milestone 1: MVP launch by 2026-12-20
   ```

2. **`TASKS.md` template** *(the Markdown table below the `---` block is auto-updated by the engine)*:
   ```markdown
   ---
   project: "my_app_pm"
   milestones:                 # optional
     - id: "M1"
       title: "MVP launch"
       due_date: "2026-12-20"
       hard_deadline: true
   tasks:
     - id: "APP-01"
       title: "Finish onboarding flow"
       status: "todo"          # todo | in_progress | blocked | done | snoozed | kill_requested
       priority: "p1"          # p1 | p2 | p3
       owner: "human"          # human | agent
       est_hours: 3            # or est_minutes
       milestone: "M1"         # optional: which milestone this task feeds
     - id: "APP-02"
       title: "Pricing page"
       depends_on: ["APP-01"]  # optional: tasks that must finish first
       milestone: "M1"
       due_date: "2026-12-18"  # optional own deadline
       hard_deadline: false    # true = agent cannot snooze past 48h before this date
   ---
   ```

   **How the engine uses these fields:** on every check-in, plain Python code (no AI) works out each open task's **slack** (how many days it can slip before a deadline is hit), which tasks are **critical**, and each milestone's **buffer**. It assumes you do human tasks one after another, using your `weekly_available_hours` split across active projects. Results appear in `STATUS.md` under *Schedule*, and warnings flag dependency loops, unknown IDs, late tasks and milestones with less than 3 days of buffer (`schedule_bounds.milestone_warning_buffer_days`).

   **Who may change tasks:** the agent only *proposes* changes. Small, safe ones (a new task of up to 2 hours with no own due date and not tied to a hard-deadline milestone, estimates, notes, `todo`/`in_progress`/`blocked`) are applied and logged in `CHANGE_LOG.md`. Removing a task, marking it done, or changing priority, dependencies, milestone or a due date waits for your approval; anything touching a hard deadline is always yours. Tasks are never dropped silently. Defer counts are kept by code, not the AI: a deferral is counted when you reply `later <TASK>`. Ignored reminders stay neutral (the schedule still notices slipping dates); set `schedule_bounds.count_unanswered_reminders_as_deferrals: true` to count them too.

3. **`DECISIONS_RISKS.md` template** *(free-form Markdown)*:
   ```markdown
   # Decisions & Risks — My App

   ## Recorded Decisions
   - Chose local-first storage for v1.

   ## Active Risks & Pause/Kill Triggers
   - Pause project if <10 signups after 2 weeks.
   ```

**Run the first check-in** so the agent reads your brief and prepares its first draft:
```powershell
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my_app_pm
```

### Step 5 — Adapt, Pause, or Delete a Project Manager Agent

Each agent's configuration lives in `C:\PM_Data\projects\<agent_name>\config.json`:

```json
{
  "slug": "my_app_pm",
  "display_name": "My App",
  "target_dir": "C:\\Projects\\my-app",
  "write_scope": null,
  "model_override": {
    "provider": "gemini",
    "model": "gemini-2.5-flash"
  },
  "enabled": true
}
```

| Field | Meaning | Possible Values |
| :--- | :--- | :--- |
| `slug` | Unique ID / name of the Project Manager Agent | Lowercase letters, numbers, `-`, `_` (e.g. `"my_app_pm"`) |
| `display_name` | Human-readable name shown in plans & headers | Any string (e.g. `"My App"`) |
| `target_dir` | Path to your real project folder (Read-Only) | Any valid local folder path (escaped `\\` in JSON) |
| `write_scope` | Optional drop-box folder where drafts may be written | `null` (default: uses `ready_for_review/`) or a folder path |
| `model_override` | Optional AI model just for this agent | `null` (uses global default) or `{"provider": ..., "model": ...}`.<br>`provider`: `"gemini"`, `"openai_compat"`, `"claude_cli"`, `"anthropic"` |
| `enabled` | Whether `tick` runs this agent automatically | `true` or `false` |

- **Pause or cancel via Telegram (2-step confirmation):**
  - Pause check-ins: `pause my_app_pm` → reply `confirm <TOKEN>`
  - Cancel/kill tracking: `kill my_app_pm` → reply `confirm <TOKEN>`
- **Disable temporarily:** Set `"enabled": false` in `config.json`.
- **Delete permanently (never touches your real project folder):**
  ```powershell
  Remove-Item -Recurse -Force "C:\PM_Data\projects\my_app_pm"
  ```
  *(Also remove the `"my_app_pm"` entry under `"projects"` in `C:\PM_Data\portfolio_state.json`.)*

---

## 4. Configuration & Daily Workflow (With Example)

### Configure Global Settings

Edit `C:\PM_Data\portfolio_config.yaml` to set your weekly available hours, quiet hours (notifications are queued to `DAILY_BRIEF.md` during quiet hours), daily nudge limits, and default AI models:

```yaml
owner_name: "Your Name"
weekly_available_hours: 15
quiet_hours:
  start: "20:00"
  end: "09:00"
  timezone: "America/New_York"   # Any valid IANA timezone
notifications:
  channel: "telegram"
  max_daily_nudges: 2
  max_wake_runs_per_day: 3
models:
  routine_partner:
    provider: "gemini"
    model: "gemini-2.5-flash"
  weekly_strategic:
    provider: "claude_cli"
    model: "sonnet"
  monthly_budget_usd_cap: 15.0
```

### Core CLI Commands

```powershell
Set-Location C:\Repos\agent-pm-engine

# View all agents, tiers, next check-ins, hard deadlines, and #1 next actions
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" status

# Manually run one Project Manager check-in (routine prep or deep strategic challenge)
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my_app_pm
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my_app_pm --strategic

# Run the Portfolio Manager across all agents to generate WEEKLY_PLAN.md
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" portfolio-review

# Review task changes the agents proposed, then approve or reject them
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" changes
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" approve C3F2A1
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" reject C3F2A1

# Run one hourly check manually (costs $0 / 0 tokens if no agent is due)
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" tick

# Enable, inspect, or disable automatic runs (Task Scheduler on Windows, crontab on macOS/Linux)
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --enable
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --status
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --disable
```

### End-to-End Example Workflow

1. **You create a Project Manager Agent and brief it:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my_app_pm --path "C:\Projects\my-app" --pace "1d"
   ```
   Then you add your goals/milestones in `C:\PM_Data\projects\my_app_pm\PLAN.md` and initial tasks in `TASKS.md`.
2. **You enable Windows Task Scheduler:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --enable
   ```
   This registers three tasks: `AgentPM_HourlyTick` (hourly), `AgentPM_WakeCatchUp` (at logon), and `AgentPM_WeeklyPortfolio` (Sundays at `09:00`).
3. **Hourly checks cost \$0 when nothing is due:**
   `pm.py tick` checks `portfolio_state.json`. If no agent is due and you sent no Telegram `@<agent_name>` message, it exits immediately with **0 LLM calls**.
4. **When `my_app_pm` wakes up:**
   - It reads `C:\Projects\my-app` (read-only) and `TASKS.md`.
   - It writes a concrete draft into `C:\PM_Data\projects\my_app_pm\ready_for_review\APP-01_launch_checklist.md`.
   - It commits the updated state to `PM_Data`'s local Git repo **first**, then sends a short Telegram message:
     > `[my_app_pm] Prepared launch checklist in ready_for_review/APP-01_launch_checklist.md. Next 15m step: review pricing tiers.`
5. **You reply right from Telegram:**
   - `done APP-01` — Marks `APP-01` as `done` in `TASKS.md` (`done APP-01 2h` also records the actual hours, so estimates can improve).
   - `later APP-01 2d waiting for designer` — Records a deferral (with optional days and reason), holds back reminders for that task until then (unless its hard deadline is within 48h), and replies with the impact: which tasks move with it and whether a milestone is at risk.
   - `blocked APP-03 waiting for designer until 2026-12-20` — Marks a task blocked (the agent switches to Unblocking Mode and checks back on that date); `unblocked APP-03` clears it.
   - `reason APP-03 no_time` — Corrects the agent's guess (`blocked`, `priorities`, `no_time`, `putting_off`, `unclear`, `not_important`). Your label always wins over the agent's.
   - `deep APP-03` / `normal APP-03` — Corrects whether a task is deep work.
   - **Or just write normally** ("push the recording to Wednesday", "the music guy is late"): the bot works out the matching action with a small free model chain (Gemini free tier → Groq free tier → Codex CLI on your ChatGPT plan) and asks **Yes / No** before doing anything. `help` lists the shortcuts; `status` gives a one-screen overview; `add <project> <task>` captures a task from your phone.
   - **Buttons:** every reminder carries **Useful · Redo · Done · Later**. Short drafts arrive in full in the message, long ones as a preview plus the attached file, and files that can't be previewed (e.g. a `.blend`) as a short summary plus attachment (turn off per project with `"send_drafts_to_phone": false` in its `config.json`). After **Later** you can tap a reason (optional).
   - **Decision cards:** when a critical task slips, you get one card with the impact and five options (add hours, run in parallel, cut scope, move the milestone, accept the risk); your choice is logged and the agent acts on it.
   - **Daily digest:** once a day, all changes waiting for approval in one message with **Approve all**.
   - `changes` — Lists task changes waiting for your approval; reply `approve C3F2A1` or `reject C3F2A1`.
   - `snooze my_app_pm 3d` — Snoozes `my_app_pm` for 3 days (automatically capped 48h before any hard deadline).
   - `@my_app_pm Focus the next sprint on onboarding` — Wakes `my_app_pm` on the next tick with your instruction.
   - `pause my_app_pm` → `confirm <TOKEN>` — Safely pauses the agent with 2-step confirmation.
6. **Every Sunday at `09:00`:**
   `pm.py portfolio-review` reads all `STATUS.md` files, balances hours against your `weekly_available_hours`, updates priority tiers, and writes `C:\PM_Data\WEEKLY_PLAN.md`. A short summary is sent to Telegram with the full plan attached and two buttons: **Approve plan** or **Change something** (reply in your own words and the plan is redone).

---

## Measuring, Costs and Models

- **Weekly scorecard** (in the Sunday message and at the end of `WEEKLY_PLAN.md`): tasks done vs. due, drafts marked useful vs. redo, hours available vs. hours the projects need, and AI usage — cost this month against your cap, free-tier calls, and how many runs used your Claude / Codex subscriptions. It only shows numbers; it never pauses or changes anything by itself.
- **Costs** use the token counts each provider reports. Mark free-tier models with `free_tier: true` (they then cost $0 but are still counted), or set `price_in_per_million` / `price_out_per_million` for paid APIs. Every call is logged in `USAGE_LOG.jsonl`.
- **Which model does which job** — set in `portfolio_config.yaml`:
  ```yaml
  models:
    jobs:                       # optional; unset jobs use the defaults below
      governance: {provider: "gemini", model: "gemini-2.5-flash", free_tier: true}
  ```
  Defaults: routine check-ins and governance → `routine_partner`; strategic reviews, the weekly plan, onboarding and the Charter → `weekly_strategic`; plain-language Telegram messages → `quick_chain`. A single project can override any job in its `config.json` (`"model_overrides": {"strategic": {...}}`).
- **Offline catch-up:** the engine runs on your computer. If it was asleep or off for 3+ hours, the first run afterwards catches up and tells you once ("I was offline for about 14 hours; caught up on: …"). An always-on device at home (e.g. a Raspberry Pi) can run it later without code changes.

---

## Running Unit Tests

```powershell
Set-Location C:\Repos\agent-pm-engine
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## License

Released under the [MIT License](LICENSE).
