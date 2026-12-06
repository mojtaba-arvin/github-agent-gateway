from __future__ import annotations
import json, unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from gateway.core import Command, CommandError, authorize, effective_priority, idempotency_marker, select_next, stale_claimed, transition, validate_payload
from gateway.redaction import redact
from gateway.scheduler import IssueQueue
from gateway.github_api import execute
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

def data(**changes):
    value = {"schema_version":1,"request_id":"request-0001","idempotency_key":"idem-key-0001","actor_id":6056661,"repository":"mojtaba-arvin/github-agent-gateway","operation":"issues.create","priority":"P2","payload":{"title":"Test request","body":"safe"},"created_at":(NOW-timedelta(minutes=5)).isoformat()}
    value.update(changes)
    return value

def command(**changes):
    return Command.parse(data(**changes))

class ValidationTests(unittest.TestCase):
    def test_exact_top_level_schema(self):
        value=data(); value["extra"]=True
        with self.assertRaises(CommandError): Command.parse(value)
        value=data(); del value["request_id"]
        with self.assertRaises(CommandError): Command.parse(value)
    def test_numeric_actor_id(self):
        for actor in (True,"6056661",0,-1):
            with self.subTest(actor=actor), self.assertRaises(CommandError): command(actor_id=actor)
    def test_default_deny_allowlists(self):
        c=command()
        with self.assertRaises(CommandError): authorize(c,actor_ids=[1],repositories=[c.repository])
        with self.assertRaises(CommandError): authorize(c,actor_ids=[c.actor_id],repositories=["elsewhere/repo"])
        with self.assertRaises(CommandError): authorize(c,actor_ids=[c.actor_id],repositories=[c.repository],operations=["repository.dispatch"])
    def test_operation_specific_payload(self):
        validate_payload(command())
        with self.assertRaises(CommandError): validate_payload(command(payload={"title":"ok","arbitrary_url":"https://example.invalid"}))
    def test_timestamp_requires_timezone(self):
        with self.assertRaises(CommandError): command(created_at="2026-12-06T12:00:00")

class SchedulerTests(unittest.TestCase):
    def test_priority_then_oldest(self):
        p2=command(request_id="request-0002",priority="P2")
        p1=command(request_id="request-0003",priority="P1")
        self.assertEqual(select_next([p2,p1],NOW).request_id,p1.request_id)
    def test_aging_promotes_background(self):
        old=command(request_id="request-0004",priority="P3",created_at=(NOW-timedelta(hours=4)).isoformat())
        fresh=command(request_id="request-0005",priority="P1",created_at=(NOW-timedelta(minutes=1)).isoformat())
        self.assertLess(effective_priority(old,NOW),effective_priority(fresh,NOW))
    def test_state_machine_and_terminal_replay(self):
        self.assertEqual(transition("queued","claimed"),"claimed")
        with self.assertRaises(CommandError): transition("succeeded","queued")
    def test_stale_claim_recovery(self):
        self.assertTrue(stale_claimed("running",NOW-timedelta(minutes=30),NOW,20))
        self.assertFalse(stale_claimed("running",NOW-timedelta(minutes=5),NOW,20))
    def test_idempotency_marker(self):
        marker=idempotency_marker("private-key")
        self.assertEqual(marker,idempotency_marker("private-key"))
        self.assertNotIn("private-key",marker)

class ExecutorTests(unittest.TestCase):
    def test_executor_enforces_authenticated_actor_and_allowlists(self):
        c=command()
        with patch("gateway.github_api._request") as request:
            with self.assertRaises(CommandError):
                execute(c, token="test-token", authenticated_actor_id=1,
                        actor_ids=[c.actor_id], repositories=[c.repository], operations=["issues.create"])
            request.assert_not_called()
    def test_executor_constructs_only_allowlisted_internal_endpoint(self):
        c=command()
        with patch("gateway.github_api._request", return_value={"number":77,"html_url":"https://github.com/example/repo/issues/77"}) as request:
            result=execute(c, token="test-token", authenticated_actor_id=c.actor_id,
                           actor_ids=[c.actor_id], repositories=[c.repository], operations=["issues.create"])
        request.assert_called_once_with("test-token","POST",f"/repos/{c.repository}/issues",{"title":"Test request","body":"safe"})
        self.assertEqual(result["number"],77)

class IssueQueueTests(unittest.TestCase):
    def test_selects_highest_effective_priority_from_open_queued_records(self):
        low=data(request_id="request-0002",priority="P3")
        high=data(request_id="request-0003",priority="P1")
        records=[
            {"issue_number":2,"state":"open","gateway_state":"queued","command":low},
            {"issue_number":3,"state":"open","gateway_state":"queued","command":high},
            {"issue_number":4,"state":"closed","gateway_state":"queued","command":data(request_id="request-0004",priority="P0")},
            {"issue_number":5,"state":"open","gateway_state":"running","command":data(request_id="request-0005",priority="P0")}
        ]
        selected=IssueQueue().choose(records,NOW)
        self.assertEqual(selected["issue_number"],3)
    def test_ignores_malformed_or_unlabeled_queue_records(self):
        records=[
            {"state":"open","gateway_state":"queued","command":"{}"},
            {"state":"open","command":data(request_id="request-0006",priority="P0")}
        ]
        self.assertIsNone(IssueQueue().choose(records,NOW))

class RedactionTests(unittest.TestCase):
    def test_redacts_secrets(self):
        value=redact("Authorization: Bearer abcdef ghp_"+"x"*30)
        self.assertNotIn("abcdef",value)
        self.assertNotIn("ghp_",value)

if __name__=="__main__": unittest.main()
