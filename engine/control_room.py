"""Control Room initialization, project registration, .env loading, and status formatting."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from engine.sandbox import check_target_exists
from engine.scheduler import parse_pace_days
from engine.schemas import (
    ProjectConfig,
    ProjectScheduleState,
    TasksFrontmatter,
    atomic_write_json,
    atomic_write_text,
    load_validated_frontmatter,
)
from engine.state_store import (
    ensure_local_git_repo,
    git_commit_all,
    list_project_configs,
    load_config,
    load_state,
    save_state,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def load_dotenv_into_env(data_dir: Path) -> None:
    """Load key=value pairs from PM_Data/.env into os.environ without overriding existing vars."""
    env_path = data_dir / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ and value:
            os.environ[key] = value


def _render_template(template_name: str, replacements: dict[str, str]) -> str:
    text = (TEMPLATES_DIR / template_name).read_text(encoding="utf-8")
    for k, v in replacements.items():
        text = text.replace(f"{{{{{k}}}}}", v)
    return text


def init_control_room(data_dir: Path) -> Path:
    """Initialize Zone 2 Control Room with local-only Git Undo and starter templates."""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "projects").mkdir(parents=True, exist_ok=True)
    ensure_local_git_repo(data_dir)

    for fname in ("portfolio_config.yaml", ".env.example", "WEEKLY_PLAN.md", "DAILY_BRIEF.md"):
        dest = data_dir / fname
        if not dest.exists():
            atomic_write_text(dest, (TEMPLATES_DIR / fname).read_text(encoding="utf-8"))

    env_path = data_dir / ".env"
    if not env_path.exists():
        atomic_write_text(env_path, (TEMPLATES_DIR / ".env.example").read_text(encoding="utf-8"))

    cfg = load_config(data_dir)
    if not (data_dir / "portfolio_state.json").exists():
        state = load_state(data_dir, cfg.quiet_hours.timezone)
        save_state(data_dir, state)

    git_commit_all(data_dir, "Initialize Agent PM Control Room")
    return data_dir


def add_project(
    data_dir: Path,
    slug: str,
    target_dir: str,
    display_name: Optional[str] = None,
    pace: str = "3d",
    snooze_until: Optional[str] = None,
    dropbox: Optional[str] = None,
) -> ProjectConfig:
    """Register an external Zone 3 project into PM_Data without touching target_dir."""
    ok, msg = check_target_exists(target_dir)
    if not ok:
        raise FileNotFoundError(msg)

    cfg = load_config(data_dir)
    tz = ZoneInfo(cfg.quiet_hours.timezone)
    now = datetime.now(tz)

    resolved_target = str(Path(target_dir).expanduser().resolve())
    resolved_dropbox = str(Path(dropbox).expanduser().resolve()) if dropbox else None
    if resolved_dropbox:
        Path(resolved_dropbox).mkdir(parents=True, exist_ok=True)

    proj_cfg = ProjectConfig(
        slug=slug,
        display_name=display_name or slug.replace("-", " ").replace("_", " ").title(),
        target_dir=resolved_target,
        write_scope=resolved_dropbox,
    )

    proj_dir = data_dir / "projects" / proj_cfg.slug
    if (proj_dir / "config.json").exists():
        raise FileExistsError(f"Project '{proj_cfg.slug}' is already registered.")

    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "ready_for_review").mkdir(parents=True, exist_ok=True)
    atomic_write_json(proj_dir / "config.json", proj_cfg.model_dump(mode="json"))

    replacements = {
        "slug": proj_cfg.slug,
        "display_name": proj_cfg.display_name,
        "updated_at": now.isoformat(timespec="seconds"),
    }
    for md_name in ("PLAN.md", "TASKS.md", "DECISIONS_RISKS.md", "STATUS.md"):
        atomic_write_text(proj_dir / md_name, _render_template(md_name, replacements))

    pace_days = parse_pace_days(pace)
    if snooze_until:
        if len(snooze_until.strip()) == 10:
            snooze_dt = datetime.fromisoformat(f"{snooze_until.strip()}T09:00:00").replace(tzinfo=tz)
        else:
            snooze_dt = datetime.fromisoformat(snooze_until.strip())
            if snooze_dt.tzinfo is None:
                snooze_dt = snooze_dt.replace(tzinfo=tz)
        max_ceiling = now + timedelta(days=cfg.schedule_bounds.max_snooze_ceiling_days)
        if snooze_dt > max_ceiling:
            snooze_dt = max_ceiling
        next_check_dt = snooze_dt
        snooze_iso: Optional[str] = snooze_dt.isoformat(timespec="seconds")
    else:
        next_check_dt = now + timedelta(days=pace_days)
        snooze_iso = None

    tier = "high" if pace_days <= 1 else ("medium" if pace_days <= 4 else "low")
    allowed_range = (1, 3) if tier == "high" else ((2, 5) if tier == "medium" else (5, 14))

    state = load_state(data_dir, cfg.quiet_hours.timezone)
    state.projects[proj_cfg.slug] = ProjectScheduleState(
        priority_tier=tier,
        allowed_interval_days=allowed_range,
        next_check=next_check_dt.isoformat(timespec="seconds"),
        snooze_until=snooze_iso,
        earliest_hard_deadline=None,
        wake_reason="scheduled_partner_check",
        set_by="cli_add",
    )
    save_state(data_dir, state)
    git_commit_all(data_dir, f"Add project {proj_cfg.slug}")
    return proj_cfg


def format_status_table(data_dir: Path) -> str:
    cfg = load_config(data_dir)
    state = load_state(data_dir, cfg.quiet_hours.timezone)
    projects = list_project_configs(data_dir)
    if not projects:
        return "No projects registered yet. Run `python pm.py add <slug> --path <dir>`."

    headers = ["Project", "Tier", "Next Check", "Snooze Until", "Hard Deadline", "#1 Next Action", "Path OK"]
    rows: list[list[str]] = []
    for proj in projects:
        st = state.projects.get(proj.slug)
        tasks_path = data_dir / "projects" / proj.slug / "TASKS.md"
        top_action = "-"
        if tasks_path.exists():
            tasks_fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
            open_tasks = [t for t in tasks_fm.tasks if t.status in ("todo", "in_progress", "blocked")]
            if open_tasks:
                open_tasks.sort(key=lambda t: (t.priority, t.due_date or "9999"))
                top_action = f"{open_tasks[0].id}: {open_tasks[0].title[:32]}"
        ok, _ = check_target_exists(proj.target_dir)
        rows.append([
            proj.slug,
            st.priority_tier if st else "-",
            (st.next_check[:16] if st and st.next_check else "-"),
            (st.snooze_until[:10] if st and st.snooze_until else "-"),
            (st.earliest_hard_deadline[:10] if st and st.earliest_hard_deadline else "-"),
            top_action,
            "OK" if ok else "MISSING",
        ])

    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    sep = " | "
    out = [
        sep.join(h.ljust(widths[i]) for i, h in enumerate(headers)),
        "-+-".join("-" * w for w in widths),
    ]
    for r in rows:
        out.append(sep.join(r[i].ljust(widths[i]) for i in range(len(headers))))
    return "\n".join(out)


def remove_project(data_dir: Path, slug: str) -> Path:
    """Stop managing a project: move its Control Room folder to archive/. Never touches the real project folder."""
    import shutil

    proj_dir = data_dir / "projects" / slug
    if not (proj_dir / "config.json").exists():
        raise FileNotFoundError(f"Project '{slug}' not found.")
    cfg = load_config(data_dir)
    stamp = datetime.now(ZoneInfo(cfg.quiet_hours.timezone)).strftime("%Y%m%d-%H%M%S")
    archive = data_dir / "archive" / f"{slug}-{stamp}"
    archive.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(proj_dir), str(archive))
    state = load_state(data_dir, cfg.quiet_hours.timezone)
    state.projects.pop(slug, None)
    state.queued_notifications = [q for q in state.queued_notifications if q.project != slug]
    save_state(data_dir, state)
    git_commit_all(data_dir, f"Remove project {slug} (archived)")
    return archive


def rename_project(data_dir: Path, slug: str, new_slug: str, display_name: Optional[str] = None) -> ProjectConfig:
    """Rename a project's ID (and optionally its display name) everywhere in the Control Room."""
    from engine.schemas import TasksFrontmatter, load_validated_frontmatter, render_tasks_markdown

    old_dir = data_dir / "projects" / slug
    if not (old_dir / "config.json").exists():
        raise FileNotFoundError(f"Project '{slug}' not found.")
    proj = ProjectConfig.model_validate_json((old_dir / "config.json").read_text(encoding="utf-8"))
    new = ProjectConfig.model_validate({**proj.model_dump(mode="json"), "slug": new_slug})
    if display_name:
        new.display_name = display_name
    new_dir = data_dir / "projects" / new.slug
    if new.slug != slug:
        if new_dir.exists():
            raise FileExistsError(f"Project '{new.slug}' already exists.")
        old_dir.rename(new_dir)
    atomic_write_json(new_dir / "config.json", new.model_dump(mode="json"))
    tasks_path = new_dir / "TASKS.md"
    if tasks_path.exists():
        fm, _ = load_validated_frontmatter(tasks_path, TasksFrontmatter)
        fm.project = new.slug
        atomic_write_text(tasks_path, render_tasks_markdown(fm))
    cfg = load_config(data_dir)
    state = load_state(data_dir, cfg.quiet_hours.timezone)
    if slug in state.projects:
        state.projects[new.slug] = state.projects.pop(slug)
    save_state(data_dir, state)
    git_commit_all(data_dir, f"Rename project {slug} -> {new.slug}")
    return new


def set_project_path(data_dir: Path, slug: str, target_dir: str) -> ProjectConfig:
    """Point a project at its real folder (read-only for the agents)."""
    ok, msg = check_target_exists(target_dir)
    if not ok:
        raise FileNotFoundError(msg)
    proj_dir = data_dir / "projects" / slug
    if not (proj_dir / "config.json").exists():
        raise FileNotFoundError(f"Project '{slug}' not found.")
    proj = ProjectConfig.model_validate_json((proj_dir / "config.json").read_text(encoding="utf-8"))
    proj.target_dir = str(Path(target_dir).expanduser().resolve())
    atomic_write_json(proj_dir / "config.json", proj.model_dump(mode="json"))
    git_commit_all(data_dir, f"Set folder for {slug}")
    return proj
