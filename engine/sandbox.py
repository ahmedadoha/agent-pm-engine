"""Strictly Read-Only external project scanner and write_scope confinement."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from engine.schemas import ProjectConfig, atomic_write_text

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".cache",
    "Library",
    "Temp",
    "Logs",
}

SECRET_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    "credentials.json",
    "token.json",
    "secrets.json",
}

TEXT_EXTENSIONS = {
    ".md",
    ".txt",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".csv",
    ".html",
    ".css",
    ".sql",
    ".ps1",
    ".lua",
    ".luau",
    ".cs",
    ".cpp",
    ".h",
    ".rs",
    ".go",
}

PRIORITY_NAMES = ("readme.md", "plan.md", "roadmap.md", "todo.md", "notes.md", "brief.md")


class SandboxViolationError(PermissionError):
    """Raised when a path escapes the allowed draft drop-box or ready_for_review folder."""


@dataclass
class FileMeta:
    rel_path: str
    size_bytes: int
    modified_iso: str


@dataclass
class ProjectScanResult:
    exists: bool
    target_dir: str
    error: Optional[str] = None
    files: list[FileMeta] = field(default_factory=list)
    excerpts: dict[str, str] = field(default_factory=dict)
    total_files_seen: int = 0


def check_target_exists(target_dir: str) -> tuple[bool, str]:
    path = Path(target_dir)
    if not path.exists():
        return False, f"External project path does not exist: {target_dir}"
    if not path.is_dir():
        return False, f"External project path is not a directory: {target_dir}"
    return True, "OK"


def scan_project_readonly(
    target_dir: str,
    max_files: int = 200,
    max_read_files: int = 10,
    max_bytes_per_file: int = 8000,
    max_total_bytes: int = 40000,
) -> ProjectScanResult:
    """Scan an external project folder strictly read-only."""
    ok, msg = check_target_exists(target_dir)
    if not ok:
        return ProjectScanResult(exists=False, target_dir=target_dir, error=msg)

    root = Path(target_dir).resolve()
    collected: list[tuple[float, Path, FileMeta]] = []
    total_seen = 0

    for current_root, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.lower() in SECRET_FILENAMES:
                continue
            fpath = Path(current_root) / fname
            try:
                stat = fpath.stat()
            except OSError:
                continue
            total_seen += 1
            rel = fpath.relative_to(root).as_posix()
            mtime_iso = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
            meta = FileMeta(rel_path=rel, size_bytes=stat.st_size, modified_iso=mtime_iso)
            collected.append((stat.st_mtime, fpath, meta))
            if len(collected) >= max_files:
                break
        if len(collected) >= max_files:
            break

    # Prioritize README/PLAN/TODO docs, then most recently modified text files
    def _sort_key(item: tuple[float, Path, FileMeta]) -> tuple[int, float]:
        mtime, fpath, _ = item
        is_priority = 0 if fpath.name.lower() in PRIORITY_NAMES else 1
        return (is_priority, -mtime)

    excerpts: dict[str, str] = {}
    total_bytes_read = 0
    for _, fpath, meta in sorted(collected, key=_sort_key):
        if len(excerpts) >= max_read_files or total_bytes_read >= max_total_bytes:
            break
        if fpath.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        if meta.size_bytes == 0:
            continue
        try:
            with fpath.open("rb") as handle:
                raw = handle.read(max_bytes_per_file)
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8", errors="replace")
            if meta.size_bytes > max_bytes_per_file:
                text += "\n... [truncated]"
            excerpts[meta.rel_path] = text
            total_bytes_read += len(raw)
        except OSError:
            continue

    return ProjectScanResult(
        exists=True,
        target_dir=str(root),
        files=[item[2] for item in collected],
        excerpts=excerpts,
        total_files_seen=total_seen,
    )


def get_allowed_output_dir(data_dir: Path, project_cfg: ProjectConfig) -> Path:
    if project_cfg.write_scope:
        return Path(project_cfg.write_scope).resolve()
    return (data_dir / "projects" / project_cfg.slug / "ready_for_review").resolve()


def resolve_write_path(data_dir: Path, project_cfg: ProjectConfig, filename: str) -> Path:
    """Resolve and strictly confine a prepared draft path."""
    if not filename or Path(filename).is_absolute() or ".." in Path(filename).parts:
        raise SandboxViolationError(f"Unsafe draft filename rejected: {filename!r}")
    base_dir = get_allowed_output_dir(data_dir, project_cfg)
    candidate = (base_dir / filename).resolve()
    if not candidate.is_relative_to(base_dir):
        raise SandboxViolationError(
            f"Path traversal blocked: {candidate} is outside {base_dir}"
        )
    return candidate


def write_prepared_draft(data_dir: Path, project_cfg: ProjectConfig, filename: str, content: str) -> Path:
    if not content.strip():
        raise ValueError("Prepared draft content cannot be empty.")
    dest = resolve_write_path(data_dir, project_cfg, filename)
    atomic_write_text(dest, content)
    return dest


def verify_prepared_artifact(
    data_dir: Path,
    project_cfg: ProjectConfig,
    artifact_file: Optional[str],
) -> tuple[bool, Optional[Path], str]:
    """Verify artifact_file points to a real, non-empty file inside ready_for_review/ or write_scope."""
    if not artifact_file or not artifact_file.strip():
        return False, None, "No artifact_file specified."
    try:
        candidate = resolve_write_path(data_dir, project_cfg, artifact_file.strip())
    except SandboxViolationError as exc:
        return False, None, str(exc)

    if not candidate.exists() or not candidate.is_file():
        return False, candidate, f"Prepared artifact does not exist: {candidate}"
    if candidate.stat().st_size == 0:
        return False, candidate, f"Prepared artifact is empty: {candidate}"
    return True, candidate, "OK"


def snapshot_project(target_dir: str, max_files: int = 5000) -> dict[str, list]:
    """Name → [size, mtime] for every file (media included), read-only. Used to spot changes."""
    ok, _ = check_target_exists(target_dir)
    if not ok:
        return {}
    root = Path(target_dir).resolve()
    snap: dict[str, list] = {}
    for current_root, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            if fname.lower() in SECRET_FILENAMES:
                continue
            fpath = Path(current_root) / fname
            try:
                stat = fpath.stat()
            except OSError:
                continue
            snap[fpath.relative_to(root).as_posix()] = [stat.st_size, int(stat.st_mtime)]
            if len(snap) >= max_files:
                return snap
    return snap


def compare_snapshots(old: dict[str, list], new: dict[str, list], limit: int = 40) -> dict[str, list]:
    """What changed since the last check: added / modified / deleted files (with sizes)."""
    added = [f"{p} ({new[p][0]} bytes)" for p in sorted(set(new) - set(old))]
    deleted = sorted(set(old) - set(new))
    modified = [f"{p} ({new[p][0]} bytes)" for p in sorted(set(new) & set(old)) if new[p] != old[p]]
    return {"added": added[:limit], "modified": modified[:limit], "deleted": deleted[:limit],
            "counts": [len(added), len(modified), len(deleted)]}


def git_log_since(target_dir: str, since_iso: Optional[str], max_commits: int = 30) -> list[str]:
    """Commit messages since the last check, if the project folder is a Git repo (read-only)."""
    import subprocess

    root = Path(target_dir)
    if not (root / ".git").exists():
        return []
    cmd = ["git", "-C", str(root), "log", "--oneline", f"-n{max_commits}"]
    if since_iso:
        cmd.append(f"--since={since_iso}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line for line in (proc.stdout or "").splitlines() if line.strip()] if proc.returncode == 0 else []
