"""Helpers to pull JSON out of model output."""

from __future__ import annotations

import json
import re
from typing import Any, Optional


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output (with or without ```json fences)."""
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Model output JSON must be an object.")
    return parsed


def extract_json_lenient(raw_text: str) -> Optional[dict[str, Any]]:
    """Like extract_json_object, but returns None instead of raising."""
    try:
        return extract_json_object(raw_text)
    except (ValueError, json.JSONDecodeError):
        return None
