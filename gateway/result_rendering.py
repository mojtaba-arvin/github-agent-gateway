from __future__ import annotations

import json
from typing import Any

MAX_RESULT_JSON_CHARS = 60_000
PREVIEW_BINDING_KEYS = ("destination_base_sha", "plan_digest", "idempotency_key")
SUMMARY_DATA_KEYS = ("adoption_status", "changed_paths", "default_branch", "no_writes", "writes_performed", "template_update_mode", "source_commit", "summary")


def prioritize_preview_bindings(result: Any) -> Any:
    """Place exact Apply bindings before potentially large preview-plan data."""
    if not isinstance(result, dict):
        return result
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    ordered_data = {key: data[key] for key in PREVIEW_BINDING_KEYS if key in data}
    ordered_data.update({key: value for key, value in data.items() if key not in ordered_data})
    ordered_result = dict(result)
    ordered_result["data"] = ordered_data
    return ordered_result


def render_result_json(result: Any, *, max_chars: int = MAX_RESULT_JSON_CHARS) -> str:
    """Render a complete, compact result or fail closed; never publish partial JSON."""
    prioritized = prioritize_preview_bindings(result)
    rendered = json.dumps(prioritized, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) > max_chars:
        raise ValueError(f"gateway result exceeds the {max_chars}-character comment budget; refusing partial JSON")
    return rendered


def extract_result_json(body: str) -> dict[str, Any] | None:
    """Read legacy raw or fenced gateway-result JSON without interpreting Markdown."""
    if not isinstance(body, str):
        return None
    marker = "JSON result:\n"
    if marker not in body:
        return None
    raw = body.split(marker, 1)[1].strip()
    if raw.startswith("```json\n"):
        if not raw.endswith("\n```"):
            return None
        raw = raw[len("```json\n"):-len("\n```")]
    elif raw.startswith("```"):
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _bounded_items(value: Any, *, limit: int = 12) -> Any:
    if not isinstance(value, list):
        return value
    return {"count": len(value), "items": value[:limit], "truncated": len(value) > limit}


def _plan_summary(plan: Any) -> dict[str, Any] | None:
    if not isinstance(plan, dict):
        return None
    summary: dict[str, Any] = {}
    for key in ("status", "summary", "operation_count", "plan_id", "plan_digest", "file_decision_summary", "gateway_child_validation", "agents_integration"):
        if key not in plan:
            continue
        value = plan[key]
        if key == "gateway_child_validation" and isinstance(value, dict):
            summary[key] = {item: value[item] for item in ("status", "mode", "capability_base_commit", "capability_base_sha256", "capability_migration_id") if item in value}
            if isinstance(value.get("files"), list):
                summary[key]["files"] = _bounded_items(value["files"])
        elif key == "agents_integration" and isinstance(value, dict):
            summary[key] = {item: value[item] for item in ("status", "action", "path", "reason") if item in value}
        else:
            summary[key] = value
    for key in ("changed_paths", "conflicts", "preserved_destination_paths", "reconciliation_evidence"):
        if key in plan:
            summary[key] = _bounded_items(plan[key])
    return summary


def render_result_summary(
    result: Any,
    *,
    artifact_url: str | None = None,
    artifact_sha256: str | None = None,
    artifact_size_bytes: int | None = None,
    max_chars: int = MAX_RESULT_JSON_CHARS,
) -> str:
    """Render an allowlisted summary; non-object payloads require a verified complete artifact."""
    if artifact_url is not None:
        if not isinstance(artifact_url, str) or not artifact_url.startswith("https://"):
            raise ValueError("complete Gateway result artifact URL is malformed")
        if not isinstance(artifact_sha256, str) or not artifact_sha256:
            raise ValueError("complete Gateway result artifact digest is missing")
        if not isinstance(artifact_size_bytes, int) or artifact_size_bytes < 0:
            raise ValueError("complete Gateway result artifact size is missing")
    if not isinstance(result, dict):
        if artifact_url is None:
            raise ValueError("oversized Gateway result is not a structured object and has no complete artifact")
        summary = {
            "data": {
                "omitted": True,
                "reason": "See the verified complete result artifact for the full operation output.",
            },
            "complete_result_artifact": {
                "url": artifact_url,
                "sha256": artifact_sha256,
                "size_bytes": artifact_size_bytes,
                "format": "gateway-result:v1 JSON",
            },
        }
        rendered = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
        if len(rendered) > max_chars:
            raise ValueError(f"gateway result summary exceeds the {max_chars}-character comment budget")
        return rendered
    data = result.get("data")
    if not isinstance(data, dict):
        if artifact_url is None:
            raise ValueError("oversized Gateway result has no structured data and no complete artifact")
        summary_data = {
            "omitted": True,
            "reason": "See the verified complete result artifact for the full operation output.",
        }
    else:
        summary_data = {key: data[key] for key in PREVIEW_BINDING_KEYS if key in data}
        for key in SUMMARY_DATA_KEYS:
            if key in data and key not in summary_data:
                summary_data[key] = _bounded_items(data[key]) if key == "changed_paths" else data[key]
        plan = _plan_summary(data.get("plan"))
        if plan is not None:
            summary_data["plan_summary"] = plan
    summary = {key: result[key] for key in ("status", "operation", "request_id", "repository", "capability_id") if key in result}
    summary["data"] = summary_data
    if artifact_url is not None:
        summary["complete_result_artifact"] = {
            "url": artifact_url,
            "sha256": artifact_sha256,
            "size_bytes": artifact_size_bytes,
            "format": "gateway-result:v1 JSON",
        }
    rendered = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    if len(rendered) > max_chars:
        raise ValueError(f"gateway result summary exceeds the {max_chars}-character comment budget")
    return rendered
