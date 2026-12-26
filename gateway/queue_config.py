"""Bounded configuration for controlled Gateway queue throughput experiments."""

from __future__ import annotations

import os
import re
from typing import Mapping, Any

DEFAULT_QUEUE_MAX_BATCH = 5
MAX_QUEUE_MAX_BATCH = 100
DEFAULT_DISPATCH_MAX_WORKERS = 1
MAX_DISPATCH_MAX_WORKERS = 20
_POSITIVE_INTEGER = re.compile(r"^[1-9][0-9]{0,2}$")


def _bounded_environment_integer(
    name: str,
    default: int,
    maximum: int,
    environ: Mapping[str, Any] | None = None,
) -> int:
    source = os.environ if environ is None else environ
    raw = source.get(name, str(default))
    if isinstance(raw, bool):
        raise ValueError(f"{name} must be an integer between 1 and {maximum}")
    rendered = str(raw).strip()
    if not _POSITIVE_INTEGER.fullmatch(rendered):
        raise ValueError(f"{name} must be an integer between 1 and {maximum}")
    value = int(rendered)
    if value > maximum:
        raise ValueError(f"{name} must be an integer between 1 and {maximum}")
    return value


def queue_max_batch(environ: Mapping[str, Any] | None = None) -> int:
    """Return the effective queue batch bound; the production default remains five."""
    return _bounded_environment_integer(
        "GATEWAY_QUEUE_MAX_BATCH",
        DEFAULT_QUEUE_MAX_BATCH,
        MAX_QUEUE_MAX_BATCH,
        environ,
    )


def dispatch_max_workers(environ: Mapping[str, Any] | None = None) -> int:
    """Return the effective bounded dispatch worker count; the production default remains one."""
    return _bounded_environment_integer(
        "GATEWAY_DISPATCH_MAX_WORKERS",
        DEFAULT_DISPATCH_MAX_WORKERS,
        MAX_DISPATCH_MAX_WORKERS,
        environ,
    )
