from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TRANSIENT_STATUSES = frozenset({502, 503, 504})
LOCAL_RETRY_DELAYS = (1, 2)
MAX_RETRY_AFTER_SECONDS = 900
DEFAULT_RETRY_SECONDS = 300


class SourceIssueReadError(RuntimeError):
    def __init__(self, *, category: str, code: str, status: int | None,
                 retryable: bool, retry_at: str = "", summary: str):
        super().__init__(summary)
        self.category = category
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_at = retry_at
        self.summary = summary


def _retry_after_seconds(value: str | None, now: datetime) -> int:
    if value:
        try:
            delay = int(value.strip())
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = int((retry_at - now).total_seconds())
            except (TypeError, ValueError, OverflowError):
                delay = DEFAULT_RETRY_SECONDS
    else:
        delay = DEFAULT_RETRY_SECONDS
    return max(60, min(MAX_RETRY_AFTER_SECONDS, delay))


def bounded_retry_at(headers, now: datetime) -> str:
    value = headers.get("Retry-After") if headers is not None else None
    delay = _retry_after_seconds(value, now)
    return (now + timedelta(seconds=delay)).astimezone(timezone.utc).replace(
        microsecond=0
    ).isoformat().replace("+00:00", "Z")


def fetch_source_issue(issue_url: str, token: str, *, opener=urlopen,
                       sleep=time.sleep, now=lambda: datetime.now(timezone.utc)):
    request = Request(
        issue_url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "github-agent-gateway-source-issue-reader",
        },
    )
    last_error = None
    for attempt in range(len(LOCAL_RETRY_DELAYS) + 1):
        try:
            with opener(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise SourceIssueReadError(
                    category="SOURCE_ISSUE_READ_FAILED", code="INVALID_RESPONSE",
                    status=None, retryable=False,
                    summary="Source Issue response was not a JSON object.",
                )
            return payload
        except HTTPError as exc:
            last_error = exc
            if exc.code not in TRANSIENT_STATUSES:
                raise SourceIssueReadError(
                    category="SOURCE_ISSUE_READ_FAILED", code=f"HTTP_{exc.code}",
                    status=exc.code, retryable=False,
                    summary=f"Source Issue read failed with HTTP {exc.code}.",
                ) from exc
            if attempt < len(LOCAL_RETRY_DELAYS):
                sleep(LOCAL_RETRY_DELAYS[attempt])
                continue
            retry_at = bounded_retry_at(exc.headers, now())
            raise SourceIssueReadError(
                category="UPSTREAM_ERROR", code="UPSTREAM_ERROR",
                status=exc.code, retryable=True, retry_at=retry_at,
                summary=f"GitHub source Issue read remained unavailable (HTTP {exc.code}) after bounded retries.",
            ) from exc
        except URLError as exc:
            raise SourceIssueReadError(
                category="SOURCE_ISSUE_READ_FAILED", code="GITHUB_TRANSPORT_ERROR",
                status=None, retryable=False,
                summary="GitHub source Issue read failed at the transport layer.",
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SourceIssueReadError(
                category="SOURCE_ISSUE_READ_FAILED", code="INVALID_RESPONSE",
                status=None, retryable=False,
                summary="GitHub source Issue response was not valid UTF-8 JSON.",
            ) from exc
    raise SourceIssueReadError(
        category="UPSTREAM_ERROR", code="UPSTREAM_ERROR",
        status=getattr(last_error, "code", None), retryable=True,
        retry_at=bounded_retry_at(getattr(last_error, "headers", None), now()),
        summary="GitHub source Issue read remained unavailable after bounded retries.",
    )


def write_error_outputs(error: SourceIssueReadError, output_path: str) -> None:
    values = {
        "error_category": error.category,
        "error_code": error.code,
        "error_http_status": str(error.status or ""),
        "error_stage": "source_issue_read",
        "error_retryable": str(error.retryable).lower(),
        "error_retry_at": error.retry_at,
        "error_summary": error.summary,
    }
    with Path(output_path).open("a", encoding="utf-8") as output:
        for key, value in values.items():
            output.write(f"{key}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--issue-number", required=True)
    parser.add_argument("--expected-actor-id", required=True)
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    issue_url = f"https://api.github.com/repos/{repository}/issues/{args.issue_number}"
    try:
        issue = fetch_source_issue(issue_url, token)
        user = issue.get("user") or {}
        if "pull_request" in issue or issue.get("state") != "open":
            raise SourceIssueReadError(
                category="SOURCE_ISSUE_READ_FAILED", code="SOURCE_NOT_OPEN_ISSUE",
                status=200, retryable=False,
                summary="Source is not an open Issue.",
            )
        if user.get("type") != "User" or str(user.get("id")) != args.expected_actor_id:
            raise SourceIssueReadError(
                category="SOURCE_ISSUE_READ_FAILED", code="SOURCE_ACTOR_MISMATCH",
                status=200, retryable=False,
                summary="Source Issue actor identity mismatch.",
            )
        login = user.get("login")
        if not isinstance(login, str) or not __import__("re").fullmatch(r"[A-Za-z0-9-]+", login):
            raise SourceIssueReadError(
                category="SOURCE_ISSUE_READ_FAILED", code="SOURCE_ACTOR_INVALID",
                status=200, retryable=False,
                summary="Source Issue actor login is invalid.",
            )
        with Path("source-issue.json").open("w", encoding="utf-8") as target:
            json.dump(issue, target, ensure_ascii=False)
        Path("gateway-request.txt").write_text(issue.get("body") or "", encoding="utf-8")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"actor_login={login}\n")
            output.write("error_retryable=false\n")
        return 0
    except SourceIssueReadError as error:
        write_error_outputs(error, os.environ["GITHUB_OUTPUT"])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
