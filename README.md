# Agent PM Engine

**Author:** Ahmed Adoha

> **One reusable engine repository. Multiple independent projects anywhere on your PC. Accountable AI Project Managers that prepare real work before tapping you on the shoulder.**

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
- **Unsticks Overdue Tasks Automatically:** If a task is deferred `2+` times or is more than 48 hours overdue, the agent explains the delay impact, splits it into a `<= 15`-minute starter step, and drafts the starter file. After `3` deferrals, it stops task-level nagging and escalates the task to `WEEKLY_PLAN.md`.
- **Proposes Adaptive Check-In Schedules:** Suggests when to wake up next (`+1d`, `+3d`, or `snooze_until`), subject to deterministic Python safety rules (48-hour hard-deadline cap and 30-day maximum snooze ceiling).
- **Never Touches Your Real Files:** Cannot edit or delete your Zone 3 project files, cannot spend money, and cannot pause/kill a project without your 2-step `confirm <token>` reply.

### What the Portfolio Manager Agent Does
Instead of multiple Project Manager Agents all claiming their project is Priority `#1`, one **Portfolio Manager Agent** supervises all of them:
- Reads every project's 1-page `STATUS.md` summary, requested hours, urgency, and any escalated tasks.
- Checks your weekly capacity (`weekly_available_hours` in `portfolio_config.yaml`, or optional read-only ICS calendar free hours).
- Resolves competing priorities, assigns tiers (`high`, `medium`, `low`, `paused`) and allowed check-in intervals (`allowed_interval_days`), and reviews any long (`>14d`) or out-of-tier snooze requests.
- Writes one calm, consolidated `WEEKLY_PLAN.md` for your week.

---

## 2. Pre-requisites

- **OS:** Windows 11 (PowerShell)
- **Python:** Python `3.11+`
- **Git:** Installed and available on `PATH`
- **AI Provider (at least one):**
  - **Gemini API** (`GEMINI_API_KEY`) — recommended for fast, low-cost daily PM check-ins (`gemini-2.5-flash`).
  - **Claude CLI** (`claude`) — uses an existing Claude Pro/Max CLI login (`claude -p` in read-only mode) for weekly strategic reviews.
  - **OpenAI / Groq / Anthropic API** (`OPENAI_API_KEY`, `GROQ_API_KEY`, or `ANTHROPIC_API_KEY`) — optional alternatives.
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

```powershell
# Basic command: register ONE project (local folder) with a 3-day check-in pace
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my-app --path "C:\Projects\my-app" --pace "3d"
```

**Common variations (pick only the flags you need):**
- **If the project is a GitHub repository:** Clone it to your PC first, then point `--path` at that local clone (the engine is strictly Read-Only, so your repo's `git status` stays completely clean):
  ```powershell
  git clone https://github.com/your-org/your-repo.git C:\Repos\your-repo
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add your-repo --path "C:\Repos\your-repo" --pace "3d"
  ```
- **If you want prepared drafts written inside a specific subfolder of that project:** Add `--dropbox`:
  ```powershell
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my-media --path "C:\Projects\my-media" --pace "3d" --dropbox "C:\Projects\my-media\_agent_drafts"
  ```
- **If a project is on hold until a future date:** Add `--snooze-until` (auto-capped at 30 days max):
  ```powershell
  .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add side-project --path "C:\Projects\side-project" --snooze-until "2027-01-15"
  ```

### Step 4 — Introduce Each Project to Its Agent (Scope, Goals, Priorities & Milestones)

Right after you run `pm.py add <slug>`, the engine creates a dedicated folder for that agent at `C:\PM_Data\projects\<slug>\`. The agent learns about its project from **two sources**:

1. **The Control Room Brief (`C:\PM_Data\projects\<slug>\`) — Edit these files to brief the agent:**
   - **`PLAN.md`:** Write the project's **Vision**, **Scope**, **Target Metrics**, **Milestones**, and `key_assumptions`.
   - **`TASKS.md`:** List initial tasks in the YAML frontmatter with `priority` (`p1`, `p2`, `p3`), `due_date`, and `hard_deadline: true` for fixed deadlines.
   - **`DECISIONS_RISKS.md`:** Record past decisions, constraints, and pause/kill triggers.

   Example `TASKS.md` entry inside `C:\PM_Data\projects\my-app\TASKS.md`:
   ```yaml
   ---
   project: "my-app"
   tasks:
     - id: "APP-01"
       title: "Finish onboarding flow and pricing page"
       status: "todo"
       priority: "p1"
       owner: "human"
       due_date: "2026-12-20"
       hard_deadline: true
       est_minutes: 60
   ---
   ```

2. **Your Real Project Folder (Automatic Read-Only Scan):**
   If your project folder (`--path`) already contains `README.md`, `PLAN.md`, `ROADMAP.md`, `TODO.md`, `NOTES.md`, or `BRIEF.md`, the agent automatically reads them on every check-in.

3. **Run the first check-in** so the agent absorbs your brief and prepares its first draft:
   ```powershell
   .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my-app
   ```

### Step 5 — Understand & Control Agent Access

- **Read Access:** Automatic and strictly Read-Only on `--path`. Secrets (`.env`, `credentials.json`, `token.json`), `.git/`, `node_modules/`, `.venv/`, and binary files are automatically skipped.
- **Draft Write Access:**
  - **Default (`write_scope: null`):** Prepared drafts are written only to `C:\PM_Data\projects\<slug>\ready_for_review\`.
  - **Drop-Box (`--dropbox`):** If configured, drafts are written only inside that exact subfolder. Path-traversal checks (`is_relative_to`) physically block writing anywhere else.

### Step 6 — Adapt, Pause, or Delete a Project Manager Agent

Each project's settings live in `C:\PM_Data\projects\<slug>\config.json`:

```json
{
  "slug": "my-app",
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

- **Adapt an agent:** Edit `config.json` (change `target_dir`, `write_scope`, or `model_override`), or update `PLAN.md` / `TASKS.md`. You can also steer it anytime from Telegram with `@my-app <new priority or instruction>`.
- **Pause or cancel via Telegram (2-step confirmation):**
  - Pause check-ins: `pause my-app` → reply `confirm <TOKEN>`
  - Cancel/kill tracking: `kill my-app` → reply `confirm <TOKEN>`
- **Disable temporarily:** Set `"enabled": false` in `C:\PM_Data\projects\<slug>\config.json`.
- **Delete permanently (never touches your real project folder):**
  ```powershell
  Remove-Item -Recurse -Force "C:\PM_Data\projects\my-app"
  ```
  *(Also remove the `"my-app"` entry under `"projects"` in `C:\PM_Data\portfolio_state.json`.)*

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

# View all projects, tiers, next check-ins, hard deadlines, and #1 next actions
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" status

# Manually run one Project Manager check-in (routine prep or deep strategic challenge)
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my-app
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" run --project my-app --strategic

# Run the Portfolio Manager across all projects to generate WEEKLY_PLAN.md
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" portfolio-review

# Run one hourly check manually (costs $0 / 0 tokens if no project is due)
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" tick

# Enable, inspect, or disable Windows Task Scheduler automation
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --enable
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --status
.\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --disable
```

### End-to-End Example Workflow

1. **You register a project and brief its agent:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" add my-app --path "C:\Projects\my-app" --pace "1d"
   ```
   Then you add your goals/milestones in `C:\PM_Data\projects\my-app\PLAN.md` and initial tasks in `TASKS.md`.
2. **You enable Windows Task Scheduler:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py --data-dir "C:\PM_Data" schedule --enable
   ```
   This registers three tasks: `AgentPM_HourlyTick` (hourly), `AgentPM_WakeCatchUp` (at logon), and `AgentPM_WeeklyPortfolio` (Sundays at `09:00`).
3. **Hourly checks cost \$0 when nothing is due:**
   `pm.py tick` checks `portfolio_state.json`. If no project is due and you sent no Telegram `@project` message, it exits immediately with **0 LLM calls**.
4. **When `my-app` wakes up:**
   - Its Project Manager Agent reads `C:\Projects\my-app` (read-only) and `TASKS.md`.
   - It writes a concrete draft into `C:\PM_Data\projects\my-app\ready_for_review\APP-01_launch_checklist.md`.
   - It commits the updated state to `PM_Data`'s local Git repo **first**, then sends a short Telegram message:
     > `[my-app] Prepared launch checklist in ready_for_review/APP-01_launch_checklist.md. Next 15m step: review pricing tiers.`
5. **You reply right from Telegram:**
   - `done APP-01` — Marks `APP-01` as `done` in `TASKS.md`.
   - `snooze my-app 3d` — Snoozes `my-app` for 3 days (automatically capped 48h before any hard deadline).
   - `@my-app Focus the next sprint on onboarding` — Wakes `my-app` on the next tick with your instruction.
   - `pause my-app` → `confirm <TOKEN>` — Safely pauses the project with 2-step confirmation.
6. **Every Sunday at `09:00`:**
   `pm.py portfolio-review` reads all `STATUS.md` files, balances hours against your `weekly_available_hours`, updates priority tiers, and writes `C:\PM_Data\WEEKLY_PLAN.md`.

---

## Running Unit Tests

```powershell
Set-Location C:\Repos\agent-pm-engine
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
