"""Complete, fail-closed public repository inventory for a GitHub App installation."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable

API = "https://api.github.com"
MAX_INSTALLATION_REPOSITORIES = 10_000
PAGE_SIZE = 100
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class InstallationInventoryError(ValueError):
    """The App installation inventory is unavailable, incomplete, or inconsistent."""


@dataclass(frozen=True)
class PublicInstallationInventory:
    repositories: tuple[str, ...]
    total_count: int
    fetched_count: int

    @property
    def complete(self) -> bool:
        return self.fetched_count == self.total_count


def _get_page(
    token: str,
    page: int,
    *,
    opener: Callable[..., Any],
) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{API}/installation/repositories?per_page={PAGE_SIZE}&page={page}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-installation-inventory",
        },
        method="GET",
    )
    try:
        with opener(request, timeout=20) as response:
            raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise InstallationInventoryError("App installation inventory page exceeded the response-size limit")
            payload = json.loads(raw.decode("utf-8"))
    except InstallationInventoryError:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        raise InstallationInventoryError("App installation inventory could not be read") from exc
    if not isinstance(payload, dict):
        raise InstallationInventoryError("App installation inventory response is malformed")
    return payload


def fetch_public_installation_inventory(
    token: str,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    max_repositories: int = MAX_INSTALLATION_REPOSITORIES,
) -> PublicInstallationInventory:
    """Fetch every installation repository and return only positively public targets.

    This endpoint is the visibility and installation proof used by Gateway Batch v1.
    Truncated pages, conflicting visibility fields, duplicates, and changing totals
    fail closed; callers must never pass a partial inventory to batch admission.
    """
    if not isinstance(token, str) or not token or "\n" in token or "\r" in token:
        raise InstallationInventoryError("App installation token is unavailable")
    if type(max_repositories) is not int or max_repositories < 0:
        raise InstallationInventoryError("maximum repository count is invalid")

    all_names: set[str] = set()
    public_names: dict[str, str] = {}
    total_count: int | None = None
    fetched_count = 0
    page = 1

    while True:
        if (page - 1) * PAGE_SIZE >= max_repositories and total_count not in {0, fetched_count}:
            raise InstallationInventoryError("App installation inventory exceeds the configured completeness bound")
        payload = _get_page(token, page, opener=opener)
        page_total = payload.get("total_count")
        repositories = payload.get("repositories")
        if type(page_total) is not int or page_total < 0 or not isinstance(repositories, list):
            raise InstallationInventoryError("App installation inventory page is incomplete")
        if total_count is None:
            total_count = page_total
            if total_count > max_repositories:
                raise InstallationInventoryError("App installation inventory exceeds the configured completeness bound")
        elif page_total != total_count:
            raise InstallationInventoryError("App installation inventory changed while pagination was in progress")
        if len(repositories) > PAGE_SIZE or fetched_count + len(repositories) > total_count:
            raise InstallationInventoryError("App installation inventory pagination is inconsistent")
        if not repositories and fetched_count < total_count:
            raise InstallationInventoryError("App installation inventory ended before total_count was reached")

        for item in repositories:
            if not isinstance(item, dict):
                raise InstallationInventoryError("App installation inventory contains an invalid repository")
            name = item.get("full_name")
            private = item.get("private")
            visibility = item.get("visibility")
            if not isinstance(name, str) or not REPOSITORY_RE.fullmatch(name) or type(private) is not bool:
                raise InstallationInventoryError("App installation inventory contains incomplete repository metadata")
            if visibility not in {None, "public", "private", "internal"}:
                raise InstallationInventoryError("App installation inventory contains an unknown visibility value")
            if visibility == "public" and private is not False:
                raise InstallationInventoryError("App installation visibility fields conflict")
            if visibility in {"private", "internal"} and private is not True:
                raise InstallationInventoryError("App installation visibility fields conflict")
            key = name.casefold()
            if key in all_names:
                raise InstallationInventoryError("App installation inventory contains duplicate repository identities")
            all_names.add(key)
            if private is False and visibility in {None, "public"}:
                public_names[key] = name

        fetched_count += len(repositories)
        if fetched_count == total_count:
            break
        if len(repositories) < PAGE_SIZE:
            raise InstallationInventoryError("App installation inventory pagination ended before total_count was reached")
        page += 1

    return PublicInstallationInventory(
        repositories=tuple(sorted(public_names.values(), key=str.casefold)),
        total_count=total_count or 0,
        fetched_count=fetched_count,
    )
