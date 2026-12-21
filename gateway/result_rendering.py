from __future__ import annotations

import json
from typing import Any

MAX_RESULT_JSON_CHARS = 60_000
PREVIEW_BINDING_KEYS = ("destination_base_sha", "plan_digest", "idempotency_key")


def prioritize_preview_bindings(result: Any) -> Any:
    """Place exact Apply bindings before potentially large preview-plan data."""
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    if not isinstance(data, dict):
        return result

    ordered_data = {
        key: data[key]
        for key in PREVIEW_BINDING_KEYS
        if key in data
    }
    ordered_data.update({
        key: value
        for key, value in data.items()
        if key not in ordered_data
    })
    ordered_result = dict(result)
    ordered_result["data"] = ordered_data
    return ordered_result


def render_result_json(result: Any, *, max_chars: int = MAX_RESULT_JSON_CHARS) -> str:
    """Render a complete, compact result or fail closed; never publish partial JSON."""
    prioritized = prioritize_preview_bindings(result)
    rendered = json.dumps(prioritized, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) > max_chars:
        raise ValueError(
            f"gateway result exceeds the {max_chars}-character comment budget; refusing partial JSON"
        )
    return rendered
