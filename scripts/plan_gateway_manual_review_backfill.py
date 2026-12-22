'''Produce a bounded, read-only disposition plan for legacy Gateway manual-review Issues.'''
from __future__ import annotations
import json, os, sys
from pathlib import Path
from typing import Any
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from gateway.issue_lifecycle import close_reason_for_result
from scripts.process_gateway_queue import api, parse_marker, terminal_record, verified_result_comments_for_record, MARKER, TRUSTED_RESULT_AUTHORS
MAX_ISSUES = 200

def classify_record(record: dict[str, Any] | None, verified_comments: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {'classification': 'unparseable_or_missing_marker', 'reason': 'No valid trusted queue marker was found.'}
    reconciled = terminal_record(record, verified_comments)
    if not isinstance(reconciled, dict):
        return {'classification': 'manual_review_unresolved', 'request_id': record.get('request_id'), 'reason': 'No matching trusted terminal result exists for this queue marker.'}
    status = reconciled.get('status')
    terminal_status = reconciled.get('terminal_status')
    payload = reconciled.get('terminal_result_payload')
    close_reason = close_reason_for_result(terminal_status, payload) if terminal_status else None
    if status == 'awaiting_merge':
        data = payload.get('data') if isinstance(payload, dict) else None
        pr_number = data.get('pull_request_number') if isinstance(data, dict) else None
        return {'classification': 'awaiting_merge_migration_candidate', 'request_id': record.get('request_id'), 'terminal_status': terminal_status, 'pull_request_number': pr_number, 'reason': reconciled.get('reason', 'Exact consumer PR merge and audit are still required.')}
    if close_reason is not None:
        return {'classification': 'terminal_close_candidate', 'request_id': record.get('request_id'), 'terminal_status': terminal_status, 'close_reason': close_reason, 'reason': 'Trusted terminal result maps to a deterministic close reason; target-specific reconciliation still runs before applying closure.'}
    if status == 'manual_review':
        return {'classification': 'manual_review_unresolved', 'request_id': record.get('request_id'), 'terminal_status': terminal_status, 'reason': reconciled.get('reason', 'No safe terminal disposition is proven.')}
    return {'classification': 'needs_operation_specific_readback', 'request_id': record.get('request_id'), 'terminal_status': terminal_status, 'reason': 'Available marker/result is insufficient for a safe automated transition.'}

def _all_pages(token: str, path: str) -> list[dict[str, Any]]:
    result = []
    for page in range(1, 11):
        sep = '&' if '?' in path else '?'
        items, _ = api(token, 'GET', path + sep + 'per_page=100&page=' + str(page))
        if not isinstance(items, list): raise ValueError('GitHub collection response is invalid')
        result.extend(item for item in items if isinstance(item, dict))
        if len(items) < 100: break
    else:
        raise ValueError('manual-review comment pagination exceeded ten pages')
    return result

def _latest_queue_record(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    for comment in reversed(comments):
        author = (comment.get('user') or {}).get('login')
        body = comment.get('body') or ''
        if author not in TRUSTED_RESULT_AUTHORS or not isinstance(body, str) or not body.startswith(MARKER): continue
        record = parse_marker(body)
        if isinstance(record, dict): return record
    return None

def build_plan(token: str, repository: str) -> dict[str, Any]:
    owner, name = repository.split('/', 1)
    issues = []
    for page in range(1, 3):
        items, _ = api(token, 'GET', f'/repos/{owner}/{name}/issues?state=open&labels=gateway-manual-review&per_page=100&page={page}')
        if not isinstance(items, list): raise ValueError('Gateway manual-review inventory is invalid')
        issues.extend(item for item in items if isinstance(item, dict) and 'pull_request' not in item)
        if len(items) < 100: break
    if len(issues) > MAX_ISSUES: raise ValueError('manual-review inventory exceeds the bounded 200-Issue limit')
    rows = []
    for issue in issues:
        number = issue.get('number')
        if type(number) is not int or number <= 0: continue
        comments = _all_pages(token, f'/repos/{owner}/{name}/issues/{number}/comments')
        record = _latest_queue_record(comments)
        verified = verified_result_comments_for_record(token, repository, record, comments, os.environ.get('GITHUB_SERVER_URL', 'https://github.com'), number) if isinstance(record, dict) else []
        rows.append({'issue_number': number, **classify_record(record, verified)})
    counts = {}
    for row in rows:
        key = row['classification']; counts[key] = counts.get(key, 0) + 1
    return {'schema_version': 1, 'repository': repository, 'dry_run': True, 'inventory_complete': len(issues) < MAX_ISSUES, 'selected_count': len(rows), 'counts': counts, 'items': sorted(rows, key=lambda row: row['issue_number'])}

def main() -> int:
    token = os.environ['GH_TOKEN']
    repository = os.environ.get('GITHUB_REPOSITORY', '')
    if repository.count('/') != 1: raise SystemExit('GITHUB_REPOSITORY must be owner/name')
    plan = build_plan(token, repository)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        lines = ['## Legacy Gateway manual-review dry run', '', '- Inventory complete: ' + str(plan['inventory_complete']), '- Selected Issues: ' + str(plan['selected_count']), '', '| Disposition | Count |', '|---|---:|']
        lines.extend('| ' + key + ' | ' + str(value) + ' |' for key, value in sorted(plan['counts'].items()))
        lines.extend(['', 'No Issues, labels, comments, refs, or target resources were modified.'])
        with open(summary, 'a', encoding='utf-8') as handle: handle.write('\n'.join(lines) + '\n')
    print(json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2))
    return 0

if __name__ == '__main__': raise SystemExit(main())
