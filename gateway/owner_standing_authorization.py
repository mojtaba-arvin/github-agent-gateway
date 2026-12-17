"""Protected owner-scoped standing authorization for GH-005 lifecycle work."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "owner-standing-branch-policy.json"


def owner_standing_authorization(
    actor_id: int | None,
    actor_login: str | None,
    repository: str,
) -> dict[str, Any] | None:
    """Return a protected policy attestation only for the configured owner and owned targets."""
    raw = POLICY_PATH.read_bytes()
    policy = json.loads(raw.decode("utf-8"))
    required = {
        "schema_version", "policy_version", "enabled", "owner_id", "owner_login",
        "target_owner_login", "allowed_operations", "non_atomic_sha_preflight_acknowledged",
    }
    if not isinstance(policy, dict) or set(policy) != required:
        raise ValueError("owner standing authorization policy has an invalid shape")
    if (
        type(policy["schema_version"]) is not int
        or policy["schema_version"] != 1
        or policy["policy_version"] != "owner-branch-lifecycle-authorization:v1"
        or type(policy["enabled"]) is not bool
        or type(policy["owner_id"]) is not int
        or not isinstance(policy["owner_login"], str)
        or not isinstance(policy["target_owner_login"], str)
        or not isinstance(policy["allowed_operations"], list)
        or policy["non_atomic_sha_preflight_acknowledged"] is not True
    ):
        raise ValueError("owner standing authorization policy is invalid or has not acknowledged GH-005 semantics")
    target_owner = repository.split("/", 1)[0] if isinstance(repository, str) and "/" in repository else ""
    if (
        not policy["enabled"]
        or type(actor_id) is not int
        or actor_id != policy["owner_id"]
        or not isinstance(actor_login, str)
        or actor_login.casefold() != policy["owner_login"].casefold()
        or target_owner.casefold() != policy["target_owner_login"].casefold()
        or "rest.refs.delete" not in policy["allowed_operations"]
    ):
        return None
    return {
        "authorization_type": "owner_standing_policy",
        "policy_version": policy["policy_version"],
        "policy_sha256": hashlib.sha256(raw).hexdigest(),
        "owner_id": policy["owner_id"],
        "owner_login": policy["owner_login"],
        "target_owner_login": policy["target_owner_login"],
        "non_atomic_sha_preflight_acknowledged": True,
    }
