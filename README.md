# Agent PM Engine

> **One reusable engine repo. Multiple independent projects anywhere on your PC. Accountable AI partners that prepare real work before tapping you on the shoulder.**

See `c:\AI-Studio\Agent_PMs\AGENT_PM_ENGINE_README.md` for the full architectural overview.

## Quick Start (Windows 11 Pro / PowerShell)

```powershell
Set-Location C:\Repos\agent-pm-engine
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1. Initialize your private local Control Room outside this repo
.\.venv\Scripts\python.exe pm.py init --data-dir "C:\AI-Studio\PM_Data"

# 2. Register an external project (strictly Read-Only)
.\.venv\Scripts\python.exe pm.py add spielnova --path "C:\Business\Spielnova" --pace "1d"

# 3. Check portfolio status and run health checks
.\.venv\Scripts\python.exe pm.py status
.\.venv\Scripts\python.exe pm.py doctor

# 4. Run a manual Project Partner or Portfolio Manager review
.\.venv\Scripts\python.exe pm.py run --project spielnova
.\.venv\Scripts\python.exe pm.py portfolio-review

# 5. Enable automatic Windows Task Scheduler checks
.\.venv\Scripts\python.exe pm.py schedule --enable
```
