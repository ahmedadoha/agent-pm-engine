"""macOS / Linux scheduling with the user's crontab (the Windows version uses Task Scheduler).

Same three jobs as on Windows: hourly tick, catch-up after reboot, Sunday 09:00 portfolio review.
Entries are tagged so they can be found and removed again; other crontab lines are left alone.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path
from typing import Literal

TAG = "# agent-pm-engine"


def build_cron_lines(data_dir: Path, python_exe: str | None = None, pm_script: Path | None = None) -> list[str]:
    py = shlex.quote(python_exe or sys.executable)
    pm = shlex.quote(str((pm_script or (Path(__file__).resolve().parent.parent / "pm.py")).resolve()))
    dd = shlex.quote(str(data_dir.resolve()))
    base = f"{py} {pm} --data-dir {dd}"
    return [
        f"0 * * * * {base} tick >/dev/null 2>&1 {TAG}",
        f"@reboot sleep 120 && {base} tick >/dev/null 2>&1 {TAG}",
        f"0 9 * * 0 {base} portfolio-review >/dev/null 2>&1 {TAG}",
    ]


def merge_crontab(existing: str, new_lines: list[str]) -> str:
    kept = [line for line in existing.splitlines() if TAG not in line]
    return "\n".join([*kept, *new_lines]).strip() + "\n"


def _read_crontab() -> str:
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else ""


def _write_crontab(content: str) -> None:
    subprocess.run(["crontab", "-"], input=content, text=True, check=True)


def manage_cron_schedule(action: Literal["enable", "disable", "status"], data_dir: Path) -> str:
    import shutil

    if shutil.which("crontab") is None:
        lines = "\n".join(build_cron_lines(data_dir))
        return (
            "crontab isn't installed on this computer. Install cron, or add these lines to your "
            f"scheduler by hand:\n{lines}"
        )
    current = _read_crontab()
    if action == "status":
        ours = [line for line in current.splitlines() if TAG in line]
        return "\n".join(ours) if ours else "No Agent PM entries in your crontab."
    if action == "disable":
        _write_crontab(merge_crontab(current, []))
        return "Removed Agent PM entries from your crontab."
    _write_crontab(merge_crontab(current, build_cron_lines(data_dir)))
    return "Added hourly tick, catch-up after reboot and Sunday 09:00 portfolio review to your crontab."
