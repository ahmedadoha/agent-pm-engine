"""Control Room state store, run.lock, and local-only Git Undo management."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import yaml

from engine.schemas import (
    DailyCounters,
    PortfolioConfig,
    PortfolioState,
    ProjectConfig,
    atomic_write_json,
    atomic_write_text,
)

DEFAULT_DATA_DIR = Path(r"C:\AI-Studio\PM_Data") if os.name == "nt" else Path.home() / "PM_Data"


class LockBusyError(RuntimeError):
    """Raised when another active pm.py process holds run.lock."""


class ValidationRollbackError(RuntimeError):
    """Raised when a modified Control Room file fails Pydantic validation and is reverted."""


def resolve_data_dir(explicit: Optional[str] = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("AGENT_PM_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return DEFAULT_DATA_DIR


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class RunLock:
    """File lock inside PM_Data with stale-PID detection."""

    def __init__(self, data_dir: Path) -> None:
        self.lock_path = data_dir / "run.lock"
        self._acquired = False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.lock_path.exists():
            try:
                payload = json.loads(self.lock_path.read_text(encoding="utf-8"))
                old_pid = int(payload.get("pid", -1))
            except Exception:
                old_pid = -1
            if _is_pid_alive(old_pid):
                raise LockBusyError(f"Another pm.py run is active (PID {old_pid}).")
            self.lock_path.unlink(missing_ok=True)

        atomic_write_json(
            self.lock_path,
            {"pid": os.getpid(), "acquired_at": datetime.now().astimezone().isoformat()},
        )
        self._acquired = True

    def release(self) -> None:
        if self._acquired:
            self.lock_path.unlink(missing_ok=True)
            self._acquired = False

    def __enter__(self) -> "RunLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def _run_git(data_dir: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(data_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
    )


def ensure_local_git_repo(data_dir: Path) -> None:
    """Initialize PM_Data as a local-only Git repo (no remote) for instant Undo."""
    data_dir.mkdir(parents=True, exist_ok=True)
    gitignore_path = data_dir / ".gitignore"
    desired_ignore = ".env\nrun.lock\n__pycache__/\n*.tmp\n.scan_snapshot.json\n"
    if not gitignore_path.exists():
        atomic_write_text(gitignore_path, desired_ignore)
    else:
        existing = gitignore_path.read_text(encoding="utf-8")
        missing = [line for line in [".env", "run.lock", ".scan_snapshot.json"] if line not in existing.splitlines()]
        if missing:
            atomic_write_text(gitignore_path, existing.rstrip() + "\n" + "\n".join(missing) + "\n")

    if not (data_dir / ".git").exists():
        _run_git(data_dir, ["init"])
        _run_git(data_dir, ["config", "user.name", "Agent PM Local Undo"])
        _run_git(data_dir, ["config", "user.email", "pm-local@localhost"])


def git_has_remote(data_dir: Path) -> bool:
    if not (data_dir / ".git").exists():
        return False
    res = _run_git(data_dir, ["remote"], check=False)
    return bool(res.stdout.strip())


def git_commit_all(data_dir: Path, message: str) -> bool:
    """Stage all non-ignored files in PM_Data and commit if changes exist."""
    ensure_local_git_repo(data_dir)
    _run_git(data_dir, ["add", "-A"])
    status = _run_git(data_dir, ["status", "--porcelain"])
    if not status.stdout.strip():
        return False
    _run_git(data_dir, ["commit", "-m", message])
    return True


def git_revert_paths(data_dir: Path, paths: list[Path]) -> None:
    """Revert modified tracked files or delete untracked invalid files in PM_Data."""
    if not (data_dir / ".git").exists():
        return
    tracked_args: list[str] = []
    for path in paths:
        rel = path.resolve().relative_to(data_dir.resolve())
        res = _run_git(data_dir, ["ls-files", "--error-unmatch", str(rel)], check=False)
        if res.returncode == 0:
            tracked_args.append(str(rel))
        elif path.exists():
            path.unlink(missing_ok=True)
    if tracked_args:
        _run_git(data_dir, ["checkout", "--", *tracked_args])


def load_config(data_dir: Path) -> PortfolioConfig:
    cfg_path = data_dir / "portfolio_config.yaml"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Missing {cfg_path}. Run `pm.py init` first.")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return PortfolioConfig.model_validate(raw)


def load_state(data_dir: Path, tz_name: str = "Europe/Berlin") -> PortfolioState:
    state_path = data_dir / "portfolio_state.json"
    now = datetime.now(ZoneInfo(tz_name))
    today = now.date().isoformat()
    month = now.strftime("%Y-%m")
    if not state_path.exists():
        return PortfolioState(
            daily_counters=DailyCounters(date=today),
            spend_month=month,
        )
    raw = json.loads(state_path.read_text(encoding="utf-8"))
    state = PortfolioState.model_validate(raw)
    if state.daily_counters.date != today:
        state.daily_counters = DailyCounters(date=today)
    if state.spend_month != month:
        state.spend_month = month
        state.monthly_spend_usd = 0.0
    return state


def save_state(data_dir: Path, state: PortfolioState) -> None:
    atomic_write_json(data_dir / "portfolio_state.json", state.model_dump(mode="json"))


def load_project_config(data_dir: Path, slug: str) -> ProjectConfig:
    cfg_path = data_dir / "projects" / slug / "config.json"
    if not cfg_path.exists():
        raise FileNotFoundError(f"Project '{slug}' not found at {cfg_path}.")
    return ProjectConfig.model_validate(json.loads(cfg_path.read_text(encoding="utf-8")))


def list_project_configs(data_dir: Path) -> list[ProjectConfig]:
    projects_dir = data_dir / "projects"
    if not projects_dir.exists():
        return []
    configs: list[ProjectConfig] = []
    for sub in sorted(projects_dir.iterdir()):
        cfg_file = sub / "config.json"
        if sub.is_dir() and cfg_file.exists():
            configs.append(ProjectConfig.model_validate(json.loads(cfg_file.read_text(encoding="utf-8"))))
    return configs
