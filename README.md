# Agent PM Engine

**Author:** Ahmed Adoha

> **One reusable engine repository. Multiple independent projects anywhere on your PC. Accountable AI Project Partners that prepare real work before tapping you on the shoulder.**

---

## 1. Description

When you juggle multiple projects at once (a business, a game, a video series, or new ideas), standard AI chats wait passively for you to remember everything. **Agent PM Engine** turns each project into an active partnership with a dedicated **Project Partner Agent**, coordinated by one central **Portfolio Manager Agent** and a **\$0/0-token Python Alarm-Clock Runner**.

### How the 3-Zone Architecture Keeps Everything Safe
1. **Zone 1 — Engine Repo (`C:\Repos\agent-pm-engine`):** Generic Python CLI, scheduler, prompts, and tests. Contains **zero** personal data or API keys.
2. **Zone 2 — Local Control Room (`C:\AI-Studio\PM_Data`):** Private, local-only Git repository on your PC (never pushed to GitHub). Stores your `.env` keys, schedules, `PLAN.md`, `TASKS.md`, `WEEKLY_PLAN.md`, and prepared drafts — with automatic local Git commits for instant Undo.
3. **Zone 3 — Your Real Project Folders (Anywhere on `C:\` or `D:\`):** Plain folders or separate GitHub repos. **Strictly Read-Only** — the engine never edits, deletes, or adds sidecar clutter to your real project repos.

### What Each Project Partner Agent Does
Each registered project gets its own Project Partner Agent that:
- **Owns `PLAN.md`, `TASKS.md`, and `DECISIONS_RISKS.md`:** Tracks your goals, deadlines, risks, and separates `verified` facts from `assumed` guesses.
- **Scans Your Project Read-Only:** Reads folder structure and text/doc files (skipping `.git`, `node_modules`, `.venv`, `.env` secrets, and binary/media blobs) so it knows what actually changed.
- **Prepares Real Work Before Nudging You (Prepared-Work Gate):** Code physically blocks the agent from sending a Telegram reminder unless it has already written a concrete, non-empty draft, checklist, script, or brief into `ready_for_review/` (or an explicit `_agent_drafts` drop-box).
- **Unsticks Overdue Tasks Automatically:** If a task is deferred `2+` times or is more than 48 hours overdue, the agent explains the delay impact, splits it into a `<= 15`-minute starter step, and drafts the starter file. After `3` deferrals, it stops task-level nagging and escalates the task to `WEEKLY_PLAN.md`.
- **Proposes Adaptive Check-In Schedules:** Suggests when to wake up next (`+1d`, `+3d`, or `snooze_until`), subject to deterministic Python safety rules (48-hour hard-deadline cap and 30-day maximum snooze ceiling).
- **Never Touches Your Real Files:** Cannot edit/delete your Zone 3 project files, cannot spend money, and cannot pause/kill a project without your 2-step `confirm <token>` reply.

### What the Portfolio Manager Agent Does
Instead of 5 project agents all claiming their project is Priority `#1`, one **Portfolio Manager Agent** supervises the whole portfolio:
- Reads every project's 1-page `STATUS.md` summary, requested hours, urgency, and any escalated tasks.
- Checks your weekly capacity (`weekly_available_hours` in `portfolio_config.yaml`, or optional read-only ICS calendar free hours).
- Resolves competing priorities, assigns tiers (`high`, `medium`, `low`, `paused`) and allowed check-in intervals (`allowed_interval_days`), and reviews any long (`>14d`) or out-of-tier snooze requests.
- Writes one calm, consolidated `WEEKLY_PLAN.md` for your week.

---

## 2. Pre-requisites

- **OS:** Windows 11 Pro (PowerShell)
- **Python:** Python `3.11+` (tested on `3.15`)
- **Git:** Installed and available on `PATH`
- **AI Provider (at least one):**
  - **Gemini API** (`GEMINI_API_KEY`) — recommended for fast, low-cost daily partner check-ins (`gemini-2.5-flash`).
  - **Claude CLI Subscription** (`~/.local/bin/claude.exe`) — uses your existing Claude Pro/Max login (`claude -p` in read-only mode) for `$0` extra API cost on weekly strategic reviews.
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
.\.venv\Scripts\python.exe pm.py init --data-dir "C:\AI-Studio\PM_Data"
```

### Step 2 — Add Keys & Verify Health

Open `C:\AI-Studio\PM_Data\.env` and add your API key(s) and Telegram credentials:

```env
GEMINI_API_KEY=your_key_here
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
```

Then run the built-in health check:

```powershell
.\.venv\Scripts\python.exe pm.py doctor
```

### Step 3 — Add a Project Partner Agent (Local Folder or GitHub Repo)

Your real projects stay wherever they live. If a project is on GitHub, clone it locally first (`git clone <repo-url> C:\Repos\MyProject`), then register its local path:

```powershell
# Daily high-priority project (drafts saved inside PM_Data\projects\spielnova\ready_for_review\)
.\.venv\Scripts\python.exe pm.py add spielnova --path "C:\Business\Spielnova" --pace "1d"

# GitHub repo cloned locally (strictly Read-Only; never dirties your repo's git status)
.\.venv\Scripts\python.exe pm.py add visual-novel --path "C:\Repos\VisualNovel" --pace "3d"

# Heavy media folder with an explicit drop-box folder where drafts may be written
.\.venv\Scripts\python.exe pm.py add in-this-town --path "D:\Videos\InThisTown" --pace "3d" --dropbox "D:\Videos\InThisTown\_agent_drafts"

# Project snoozed until a future date (auto-capped at 30 days max)
.\.venv\Scripts\python.exe pm.py add virtual-singer --path "D:\Music\VirtualSinger" --snooze-until "2027-01-15"
```

### Step 4 — Give Each Agent the Access It Needs

- **Read Access:** Automatic and strictly Read-Only on `--path`. Secrets (`.env`, `credentials.json`, `token.json`), `.git/`, `node_modules/`, `.venv/`, and binary files are automatically skipped.
- **Draft Write Access:**
  - **Default (`write_scope: null`):** Prepared drafts are written only to `C:\AI-Studio\PM_Data\projects\<slug>\ready_for_review\`.
  - **Drop-Box (`--dropbox`):** If you want drafts placed inside a specific subfolder of your project, pass `--dropbox "<subfolder>"`. Path-traversal checks (`is_relative_to`) physically block writing anywhere outside that exact folder.

### Step 5 — Adapt a Specific Project Agent

Each project has its own isolated folder in `C:\AI-Studio\PM_Data\projects\<slug>\`:
- **Change path, drop-box, or AI model:** Edit `C:\AI-Studio\PM_Data\projects\<slug>\config.json`:
  ```json
  {
    "slug": "spielnova",
    "display_name": "Spielnova",
    "target_dir": "C:\\Business\\Spielnova",
    "write_scope": null,
    "model_override": {
      "provider": "gemini",
      "model": "gemini-2.5-flash"
    },
    "enabled": true
  }
  ```
- **Update goals, metrics, or tasks:** Edit `PLAN.md` or `TASKS.md` inside `C:\AI-Studio\PM_Data\projects\<slug>\`.

### Step 6 — Pause, Cancel, or Delete a Project Agent

Your real project folder (Zone 3) is never modified or deleted when you pause or remove an agent.

- **Via Telegram (2-step confirmation):**
  - Pause check-ins: `pause spielnova` → reply `confirm <TOKEN>`
  - Cancel/kill project tracking: `kill spielnova` → reply `confirm <TOKEN>`
- **Temporarily disable via config:** Set `"enabled": false` in `C:\AI-Studio\PM_Data\projects\<slug>\config.json`.
- **Permanently remove from Control Room:**
  ```powershell
  # Removes only the PM_Data tracking folder (your real project folder stays untouched)
  Remove-Item -Recurse -Force "C:\AI-Studio\PM_Data\projects\spielnova"
  ```
  *(Also remove the `"spielnova"` entry under `"projects"` in `C:\AI-Studio\PM_Data\portfolio_state.json`.)*

---

## 4. Configuration & Daily Workflow (With Example)

### Configure Global Settings

Edit `C:\AI-Studio\PM_Data\portfolio_config.yaml` to set your weekly available hours, quiet hours (notifications are queued to `DAILY_BRIEF.md` during quiet hours), daily nudge limits, and models:

```yaml
owner_name: "Ahmed"
weekly_available_hours: 15
quiet_hours:
  start: "20:00"
  end: "09:00"
  timezone: "Europe/Berlin"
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
.\.venv\Scripts\python.exe pm.py status

# Manually run one Project Partner check-in (routine prep or deep strategic challenge)
.\.venv\Scripts\python.exe pm.py run --project spielnova
.\.venv\Scripts\python.exe pm.py run --project spielnova --strategic

# Run the Portfolio Manager across all projects to generate WEEKLY_PLAN.md
.\.venv\Scripts\python.exe pm.py portfolio-review

# Run one hourly check manually (costs $0 / 0 tokens if no project is due)
.\.venv\Scripts\python.exe pm.py tick

# Enable, inspect, or disable Windows 11 Task Scheduler automation
.\.venv\Scripts\python.exe pm.py schedule --enable
.\.venv\Scripts\python.exe pm.py schedule --status
.\.venv\Scripts\python.exe pm.py schedule --disable
```

### End-to-End Example Workflow

1. **You register a project:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py add spielnova --path "C:\Business\Spielnova" --pace "1d"
   ```
2. **You enable Windows Task Scheduler:**
   ```powershell
   .\.venv\Scripts\python.exe pm.py schedule --enable
   ```
   This registers three tasks: `AgentPM_HourlyTick` (hourly), `AgentPM_WakeCatchUp` (at logon), and `AgentPM_WeeklyPortfolio` (Sundays at `09:00`).
3. **Hourly checks cost \$0 when nothing is due:**
   `pm.py tick` checks `portfolio_state.json`. If no project is due and you sent no Telegram `@project` message, it exits immediately with **0 LLM calls**.
4. **When `spielnova` wakes up:**
   - The Partner reads `C:\Business\Spielnova` (read-only) and your `TASKS.md`.
   - It writes a concrete draft into `C:\AI-Studio\PM_Data\projects\spielnova\ready_for_review\SP-04_launch_checklist.md`.
   - It commits the updated state to `PM_Data`'s local Git repo **first**, then sends a short Telegram message:
     > `[spielnova] Prepared launch checklist in ready_for_review/SP-04_launch_checklist.md. Next 15m step: review pricing tiers.`
5. **You reply right from Telegram:**
   - `done SP-04` — Marks `SP-04` as `done` in `TASKS.md`.
   - `snooze spielnova 3d` — Snoozes `spielnova` for 3 days (automatically capped 48h before any hard deadline).
   - `@visual-novel Let's focus Chapter 2 on the rival character` — Wakes `visual-novel` on the next tick with your instruction.
   - `pause virtual-singer` → `confirm <TOKEN>` — Safely pauses a project with 2-step confirmation.
6. **Every Sunday at `09:00`:**
   `pm.py portfolio-review` reads all `STATUS.md` files, balances hours against your `weekly_available_hours`, updates priority tiers, and writes `C:\AI-Studio\PM_Data\WEEKLY_PLAN.md`.

---

## Running Unit Tests

```powershell
Set-Location C:\Repos\agent-pm-engine
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
