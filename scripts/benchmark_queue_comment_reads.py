#!/usr/bin/env python3
"""Read-only, same-cohort benchmark for REST comment pagination vs bounded GraphQL batches."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import process_gateway_queue as queue


def reset_metrics() -> None:
    for key in queue.METRICS:
        queue.METRICS[key] = -1 if key == "graphql_comment_remaining" else 0


def percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1))
    return round(ordered[index], 2)


def comment_signature(comments: list[dict]) -> tuple[tuple[int, str], ...]:
    return tuple(
        (int(item["id"]), hashlib.sha256(str(item.get("body") or "").encode()).hexdigest())
        for item in sorted(comments, key=lambda item: int(item["id"]))
    )


def select_cohort(token: str, owner: str, name: str, repository: str,
                  repository_id: str, cohort_size: int) -> list[dict]:
    query = f'repo:{owner}/{name} is:issue is:closed in:comments "gateway-queue:v1"'
    issues: list[dict] = []
    for page in range(1, 6):
        path = "/search/issues?" + urlencode({
            "q": query, "per_page": 100, "page": page, "sort": "updated", "order": "desc"
        })
        result, _ = queue.api(token, "GET", path)
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            raise RuntimeError("GitHub Search returned an incomplete benchmark cohort")
        issues.extend(
            item for item in result["items"]
            if isinstance(item, dict)
            and item.get("state") == "closed"
            and queue.is_gateway_request_issue(item)
        )
        if len(issues) >= cohort_size or len(result["items"]) < 100:
            break
    if len(issues) < cohort_size:
        raise RuntimeError(
            f"benchmark cohort is too small: found {len(issues)}, require {cohort_size}"
        )
    return issues[:cohort_size]


def snapshot_metrics() -> dict:
    return dict(queue.METRICS)


def parity_diagnostics(baseline: list[dict], optimized: list[dict], issue_number: int, iteration: int) -> dict | None:
    """Describe parity drift by comment ID and body hash only; never emit comment text."""
    def indexed(items: list[dict]) -> dict[int, str]:
        return {int(item["id"]): hashlib.sha256(str(item.get("body") or "").encode()).hexdigest()
                for item in items}
    before = indexed(baseline)
    after = indexed(optimized)
    missing = sorted(set(before) - set(after))
    unexpected = sorted(set(after) - set(before))
    changed = sorted(key for key in set(before) & set(after) if before[key] != after[key])
    if not (missing or unexpected or changed):
        return None
    return {"issue_number": issue_number, "iteration": iteration,
            "baseline_comment_count": len(before), "optimized_comment_count": len(after),
            "missing_comment_ids": missing[:100], "unexpected_comment_ids": unexpected[:100],
            "body_hash_mismatch_comment_ids": changed[:100]}


def run_iteration(token: str, owner: str, name: str, repository: str,
                  repository_id: str, cohort: list[dict]) -> dict:
    baseline: dict[int, list[dict]] = {}
    reset_metrics()
    started = time.monotonic()
    for issue in cohort:
        number = issue["number"]
        baseline[number] = queue.pages(
            token,
            f"/repos/{owner}/{name}/issues/{number}/comments?per_page=100",
            repository,
            repository_id,
        )
    baseline_elapsed = round((time.monotonic() - started) * 1000, 2)
    baseline_metrics = snapshot_metrics()

    reset_metrics()
    started = time.monotonic()
    optimized = queue.load_issue_comments(
        token, owner, name, repository, repository_id, cohort
    )
    optimized_elapsed = round((time.monotonic() - started) * 1000, 2)
    optimized_metrics = snapshot_metrics()

    mismatch_details = [
        detail for issue in cohort
        if (detail := parity_diagnostics(
            baseline[issue["number"]], optimized.get(issue["number"], []),
            issue["number"], 0,
        )) is not None
    ]
    mismatches = len(mismatch_details)
    baseline_reads = baseline_metrics["comments_pages"]
    optimized_reads = (
        optimized_metrics["comments_pages"] + optimized_metrics["graphql_comment_batches"]
    )
    return {
        "baseline": {
            "elapsed_ms": baseline_elapsed,
            "comment_pages": baseline_metrics["comments_pages"],
            "api_reads": baseline_metrics["api_reads"],
            "comment_reads": baseline_reads,
        },
        "optimized": {
            "elapsed_ms": optimized_elapsed,
            "rest_comment_pages": optimized_metrics["comments_pages"],
            "graphql_batches": optimized_metrics["graphql_comment_batches"],
            "api_reads": optimized_metrics["api_reads"],
            "comment_reads": optimized_reads,
            "fallback_issues": optimized_metrics["graphql_comment_fallback_issues"],
            "marker_fallback_issues": optimized_metrics["graphql_comment_marker_fallback_issues"],
            "graphql_cost": optimized_metrics["graphql_comment_cost"],
            "graphql_errors": optimized_metrics["graphql_comment_errors"],
            "rate_limit_responses": optimized_metrics["rate_limit_responses"],
        },
        "status": "failed" if (
            mismatches
            or optimized_metrics["graphql_comment_errors"]
            or optimized_metrics["rate_limit_responses"]
        ) else "passed",
        "parity_mismatches": mismatches,
        "parity_mismatch_details": mismatch_details,
    }


def summarize(samples: list[dict], cohort: list[dict]) -> dict:
    baseline_elapsed = [sample["baseline"]["elapsed_ms"] for sample in samples]
    optimized_elapsed = [sample["optimized"]["elapsed_ms"] for sample in samples]
    baseline_reads = [sample["baseline"]["comment_reads"] for sample in samples]
    optimized_reads = [sample["optimized"]["comment_reads"] for sample in samples]
    baseline_median = statistics.median(baseline_reads)
    optimized_median = statistics.median(optimized_reads)
    reduction = 0 if baseline_median == 0 else round(
        (baseline_median - optimized_median) * 100 / baseline_median, 2
    )
    cohort_hash = hashlib.sha256(
        ",".join(str(item["number"]) for item in sorted(cohort, key=lambda item: item["number"])).encode()
    ).hexdigest()
    return {
        "cohort_type": "closed_historical_gateway_requests",
        "cohort_size": len(cohort),
        "cohort_sha256": cohort_hash,
        "iterations": len(samples),
        "parity_mismatches": sum(sample["parity_mismatches"] for sample in samples),
        "parity_mismatch_details": [
            {**detail, "iteration": iteration}
            for iteration, sample in enumerate(samples, start=1)
            for detail in sample.get("parity_mismatch_details", [])
        ],
        "baseline": {
            "comment_reads_median": baseline_median,
            "comment_reads_p95": percentile(baseline_reads, 0.95),
            "elapsed_ms_median": round(statistics.median(baseline_elapsed), 2),
            "elapsed_ms_p95": percentile(baseline_elapsed, 0.95),
        },
        "optimized": {
            "comment_reads_median": optimized_median,
            "comment_reads_p95": percentile(optimized_reads, 0.95),
            "elapsed_ms_median": round(statistics.median(optimized_elapsed), 2),
            "elapsed_ms_p95": percentile(optimized_elapsed, 0.95),
            "graphql_batches_median": statistics.median(
                [sample["optimized"]["graphql_batches"] for sample in samples]
            ),
            "rest_fallback_pages_median": statistics.median(
                [sample["optimized"]["rest_comment_pages"] for sample in samples]
            ),
            "fallback_issues_median": statistics.median(
                [sample["optimized"]["fallback_issues"] for sample in samples]
            ),
            "graphql_cost_median": statistics.median(
                [sample["optimized"]["graphql_cost"] for sample in samples]
            ),
            "graphql_errors": sum(sample["optimized"]["graphql_errors"] for sample in samples),
            "rate_limit_responses": sum(
                sample["optimized"]["rate_limit_responses"] for sample in samples
            ),
        },
        "comment_read_reduction_percent": reduction,
        "samples": samples,
    }


def write_summary(result: dict, output: Path) -> None:
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(result, indent=2, sort_keys=True) + "\n"
    output.write_text(serialized, encoding="utf-8")
    expected_size = len(serialized.encode("utf-8"))
    if not output.is_file() or output.stat().st_size != expected_size:
        raise RuntimeError(f"benchmark evidence was not durably written to {output}")
    print(f"Benchmark evidence written to {output} ({expected_size} bytes)")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    baseline = result["baseline"]
    optimized = result["optimized"]
    lines = [
        "## Queue comment-read benchmark",
        "",
        f"- Cohort: {result['cohort_size']} closed historical Gateway request Issues",
        f"- Cohort SHA-256: `{result['cohort_sha256']}`",
        f"- Repeated iterations: {result['iterations']}",
        f"- Comment parity mismatches: {result['parity_mismatches']}",
        "",
        "| Metric | REST-only baseline | Batched GraphQL + safe REST fallback |",
        "|---|---:|---:|",
        f"| Comment-read requests, median | {baseline['comment_reads_median']} | {optimized['comment_reads_median']} |",
        f"| Comment-read requests, p95 | {baseline['comment_reads_p95']} | {optimized['comment_reads_p95']} |",
        f"| Elapsed ms, median | {baseline['elapsed_ms_median']} | {optimized['elapsed_ms_median']} |",
        f"| Elapsed ms, p95 | {baseline['elapsed_ms_p95']} | {optimized['elapsed_ms_p95']} |",
        f"| GraphQL batches, median | 0 | {optimized['graphql_batches_median']} |",
        f"| REST fallback pages, median | {baseline['comment_reads_median']} | {optimized['rest_fallback_pages_median']} |",
        "",
        f"- Comment-read request reduction: {result['comment_read_reduction_percent']}%",
        f"- GraphQL errors: {optimized['graphql_errors']}",
        f"- Rate-limit responses: {optimized['rate_limit_responses']}",
        "",
        "This is a read-only historical-cohort comparison. It does not represent live active-queue throughput.",
    ]
    with Path(summary_path).open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort-size", type=int, default=56)
    parser.add_argument("--iterations", type=int, default=5)
    parser.add_argument("--output", type=Path, default=Path("queue-comment-benchmark.json"))
    args = parser.parse_args()
    if not 20 <= args.cohort_size <= 100:
        parser.error("--cohort-size must be between 20 and 100")
    if not 5 <= args.iterations <= 10:
        parser.error("--iterations must be between 5 and 10")

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    repository_id = os.environ.get("GITHUB_REPOSITORY_ID", "")
    if not token or "/" not in repository or not repository_id:
        raise RuntimeError("benchmark requires the Actions token and exact repository identity")
    owner, name = repository.split("/", 1)

    cohort = select_cohort(token, owner, name, repository, repository_id, args.cohort_size)
    original_api = queue.api
    original_graphql = queue.graphql_comment_batch

    def throttled_api(*call_args, **call_kwargs):
        if str(call_args[1]).upper() != "GET":
            raise RuntimeError("benchmark is read-only and refuses non-GET REST calls")
        time.sleep(0.33)
        return original_api(*call_args, **call_kwargs)

    def throttled_graphql(*call_args, **call_kwargs):
        time.sleep(0.33)
        return original_graphql(*call_args, **call_kwargs)

    queue.api = throttled_api
    queue.graphql_comment_batch = throttled_graphql
    try:
        samples = [
            run_iteration(token, owner, name, repository, repository_id, cohort)
            for _ in range(args.iterations)
        ]
    finally:
        queue.api = original_api
        queue.graphql_comment_batch = original_graphql

    result = summarize(samples, cohort)
    write_summary(result, args.output)
    print(
        "Queue benchmark: "
        f"cohort={result['cohort_size']} iterations={result['iterations']} "
        f"parity_mismatches={result['parity_mismatches']} "
        f"comment_read_reduction_percent={result['comment_read_reduction_percent']} "
        f"graphql_errors={result['optimized']['graphql_errors']} "
        f"rate_limit_responses={result['optimized']['rate_limit_responses']}"
    )
    if result["parity_mismatches"] or result["optimized"]["graphql_errors"] or result["optimized"]["rate_limit_responses"]:
        raise RuntimeError("benchmark did not satisfy parity and no-rate-limit acceptance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
