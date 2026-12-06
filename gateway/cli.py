"""CLI entry point used by the reusable workflow."""
from __future__ import annotations
import argparse, json, os, sys
from .core import Command, CommandError, authorize, validate_payload
from .github_api import execute
from .redaction import redact
from .scheduler import IssueQueue
import base64

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--command", default=os.environ.get("GATEWAY_COMMAND_JSON", ""))
    v.add_argument("--actor-id", type=int, default=int(os.environ.get("GATEWAY_ACTOR_ID", "0")))
    v.add_argument("--trusted-actor-ids", default=os.environ.get("GATEWAY_TRUSTED_ACTOR_IDS", "[]"))
    v.add_argument("--allowed-repositories", default=os.environ.get("GATEWAY_ALLOWED_REPOSITORIES", "[]"))
    v.add_argument("--allowed-operations", default=os.environ.get("GATEWAY_ALLOWED_OPERATIONS", "[]"))
    s = sub.add_parser("select")
    s.add_argument("--queue", default=os.environ.get("GATEWAY_QUEUE_JSON", "[]"))
    e = sub.add_parser("execute")
    e.add_argument("--command", default=os.environ.get("GATEWAY_COMMAND_JSON", ""))
    e.add_argument("--actor-id", type=int, default=int(os.environ.get("GATEWAY_ACTOR_ID", "0")))
    e.add_argument("--trusted-actor-ids", default=os.environ.get("GATEWAY_TRUSTED_ACTOR_IDS", "[]"))
    e.add_argument("--allowed-repositories", default=os.environ.get("GATEWAY_ALLOWED_REPOSITORIES", "[]"))
    e.add_argument("--allowed-operations", default=os.environ.get("GATEWAY_ALLOWED_OPERATIONS", "[]"))
    args = parser.parse_args(argv)
    try:
        if args.action == "select":
            records = json.loads(args.queue)
            if not isinstance(records, list) or len(records) > 100:
                raise CommandError("queue must be an array of at most 100 records")
            selected = IssueQueue().choose(records)
            result = {"selected": selected}
            encoded = base64.b64encode(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).decode()
            print(encoded)
            return 0
        command = Command.parse(args.command)
        validate_payload(command)
        if command.actor_id != args.actor_id:
            raise CommandError("command actor_id does not match authenticated workflow actor")
        actors, repos, ops = json.loads(args.trusted_actor_ids), json.loads(args.allowed_repositories), json.loads(args.allowed_operations)
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in actors):
            raise CommandError("trusted actor policy must contain numeric IDs")
        if not all(isinstance(x, str) for x in repos + ops):
            raise CommandError("repository and operation policy must contain strings")
        authorize(command, actor_ids=actors, repositories=repos, operations=ops)
        if args.action == "validate":
            print(json.dumps({"valid": True, "request_id": command.request_id, "fingerprint": command.fingerprint()}))
            return 0
        print(json.dumps({"success": True, "request_id": command.request_id, "result": execute(command, authenticated_actor_id=args.actor_id, actor_ids=actors, repositories=repos, operations=ops)}, sort_keys=True))
        return 0
    except (CommandError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
