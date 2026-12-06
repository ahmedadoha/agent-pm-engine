"""Optional read-only calendar free-hours helper (graceful fallback to config)."""

from __future__ import annotations

import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from engine.schemas import PortfolioConfig


def _parse_ics_busy_hours(ics_text: str, week_start: datetime, week_end: datetime) -> float:
    """Estimate busy hours inside [week_start, week_end] from standard VEVENT DTSTART/DTEND."""
    busy_hours = 0.0
    in_event = False
    dt_start: datetime | None = None
    dt_end: datetime | None = None

    for raw_line in ics_text.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            in_event = True
            dt_start = None
            dt_end = None
        elif line == "END:VEVENT":
            if in_event and dt_start and dt_end and dt_end > dt_start:
                if dt_start.tzinfo is None:
                    dt_start = dt_start.replace(tzinfo=week_start.tzinfo)
                if dt_end.tzinfo is None:
                    dt_end = dt_end.replace(tzinfo=week_start.tzinfo)
                overlap_start = max(dt_start, week_start)
                overlap_end = min(dt_end, week_end)
                if overlap_end > overlap_start:
                    busy_hours += (overlap_end - overlap_start).total_seconds() / 3600.0
            in_event = False
        elif in_event and ":" in line:
            key_part, val = line.split(":", 1)
            key = key_part.split(";", 1)[0].upper()
            if key in ("DTSTART", "DTEND"):
                clean = val.strip()
                parsed: datetime | None = None
                for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d"):
                    try:
                        parsed = datetime.strptime(clean, fmt)
                        break
                    except ValueError:
                        continue
                if parsed is not None:
                    if key == "DTSTART":
                        dt_start = parsed
                    else:
                        dt_end = parsed
    return busy_hours


def get_weekly_free_hours(cfg: PortfolioConfig, now: datetime) -> float:
    """Return available weekly hours, subtracting ICS busy time if enabled."""
    base_hours = float(cfg.weekly_available_hours)
    if not cfg.calendar.enabled or not cfg.calendar.ics_url_or_path:
        return base_hours

    source = cfg.calendar.ics_url_or_path.strip()
    try:
        if source.startswith(("http://", "https://")):
            with urllib.request.urlopen(source, timeout=10) as resp:
                ics_text = resp.read().decode("utf-8", errors="replace")
        else:
            ics_path = Path(source).expanduser()
            if not ics_path.exists():
                return base_hours
            ics_text = ics_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return base_hours

    busy = _parse_ics_busy_hours(ics_text, now, now + timedelta(days=7))
    return max(1.0, round(base_hours - busy, 1))
