"""Windows 11 Task Scheduler registration via PowerShell ScheduledTasks cmdlets."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Literal

TASK_NAMES = (
    "AgentPM_HourlyTick",
    "AgentPM_WakeCatchUp",
    "AgentPM_WeeklyPortfolio",
)


def build_schedule_ps_script(
    action: Literal["enable", "disable", "status"],
    data_dir: Path,
    python_exe: str | None = None,
    pm_script: Path | None = None,
) -> str:
    py = (python_exe or sys.executable).replace("'", "''")
    pm_py = str((pm_script or (Path(__file__).resolve().parent.parent / "pm.py")).resolve()).replace("'", "''")
    dd = str(data_dir.resolve()).replace("'", "''")

    if action == "status":
        names_list = ", ".join(f"'{n}'" for n in TASK_NAMES)
        return (
            f"$names = @({names_list}); "
            "foreach ($n in $names) { "
            "$t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue; "
            "if ($t) { Write-Output \"$($t.TaskName): $($t.State)\" } "
            "else { Write-Output \"${n}: Not Registered\" } }"
        )

    if action == "disable":
        names_list = ", ".join(f"'{n}'" for n in TASK_NAMES)
        return (
            f"$names = @({names_list}); "
            "foreach ($n in $names) { "
            "if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) { "
            "Unregister-ScheduledTask -TaskName $n -Confirm:$false; Write-Output \"Removed $n\" } "
            "else { Write-Output \"Not found: $n\" } }"
        )

    # enable
    return f"""
$py = '{py}'
$pm = '{pm_py}'
$dd = '{dd}'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$aTick = New-ScheduledTaskAction -Execute $py -Argument "`"$pm`" --data-dir `"$dd`" tick"
$tHourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'AgentPM_HourlyTick' -Action $aTick -Trigger $tHourly -Settings $settings -Force | Out-Null

$tLogon = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName 'AgentPM_WakeCatchUp' -Action $aTick -Trigger $tLogon -Settings $settings -Force | Out-Null

$aWeekly = New-ScheduledTaskAction -Execute $py -Argument "`"$pm`" --data-dir `"$dd`" portfolio-review"
$tSunday = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 09:00
Register-ScheduledTask -TaskName 'AgentPM_WeeklyPortfolio' -Action $aWeekly -Trigger $tSunday -Settings $settings -Force | Out-Null

Write-Output 'Registered AgentPM_HourlyTick, AgentPM_WakeCatchUp, AgentPM_WeeklyPortfolio'
""".strip()


def manage_windows_schedule(action: Literal["enable", "disable", "status"], data_dir: Path) -> str:
    script = build_schedule_ps_script(action, data_dir)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return (proc.stdout or "").strip()
