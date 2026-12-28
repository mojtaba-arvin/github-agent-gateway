import json
import unittest

from gateway.api_contract import TaskError, parse_request
from gateway.api_executor import execute


REPOSITORY = "example/agent-native"
TARGET_SHA = "a" * 40
DEFAULT_SHA = "b" * 40
TAG_OBJECT_SHA = "c" * 40
RUN_ID = 123456789
ATTEMPT = 1
IMAGE_WORKFLOW = ".github/workflows/t02-image.yml"
FULL_PATH_WORKFLOW = ".github/workflows/t02-end-to-end-ci-rehearsal.yml"


def workflow_for(role):
    return FULL_PATH_WORKFLOW if role == "claim" else IMAGE_WORKFLOW


def tag_for(role, run_id=RUN_ID, attempt=ATTEMPT, preregistration_sha256=None):
    if role == "claim":
        return f"t02-cohort-claim-{preregistration_sha256}"
    return f"t02-ci-{run_id}-{attempt}-{role}"


def evidence_body(role, tag_name, target_sha, run_id, attempt, preregistration_sha256=None):
    lines = [
        "gateway-evidence-release:v1",
        "t02-gateway-precreated:v1",
        f"role:{role}",
        f"tag_name:{tag_name}",
        f"source_sha:{target_sha}",
        f"workflow_run_id:{run_id}",
        f"workflow_run_attempt:{attempt}",
    ]
    if role == "claim":
        lines.append(f"preregistration_sha256:{preregistration_sha256}")
    return "\n".join(lines) + "\n"


def request_body(role="preflight", *, target_sha=TARGET_SHA, workflow_path=None,
                 run_id=RUN_ID, attempt=ATTEMPT, request_tag=None,
                 preregistration_sha256=None, body=None):
    workflow_path = workflow_path or workflow_for(role)
    request_tag = request_tag or tag_for(role, run_id, attempt, preregistration_sha256)
    body = body if body is not None else evidence_body(
        role, request_tag, target_sha, run_id, attempt, preregistration_sha256
    )
    params = {
        "tag_name": request_tag,
        "target_sha": target_sha,
        "workflow_path": workflow_path,
        "workflow_run_id": run_id,
        "workflow_run_attempt": attempt,
        "role": role,
        "body": body,
        "idempotency_key": "evidence-release-idempotency-0001",
    }
    if preregistration_sha256 is not None:
        params["preregistration_sha256"] = preregistration_sha256
    payload = {
        "schema_version": 1,
        "request_id": "evidence-release-test-0001",
        "operation": "rest.releases.create_evidence",
        "target": {"repository": REPOSITORY},
        "params": params,
    }
    return "gateway-request:v1\n" + json.dumps(payload)


class EvidenceReleaseClient:
    def __init__(self, *, role="preflight", target_sha=TARGET_SHA, default_sha=DEFAULT_SHA,
                 tag_name=None, existing_release=None, run_overrides=None,
                 tag_type="tag", tag_target=None, target_reachable=True):
        self.role = role
        self.target_sha = target_sha
        self.default_sha = default_sha
        self.tag_name = tag_name or tag_for(role, preregistration_sha256="e" * 64)
        self.existing_release = existing_release
        self.run_overrides = run_overrides or {}
        self.tag_type = tag_type
        self.tag_target = tag_target or target_sha
        self.target_reachable = target_reachable
        self.mutations = []
        self.release = existing_release

    def get(self, path):
        prefix = f"/repos/{REPOSITORY}"
        if path == prefix:
            return {"id": 1234, "full_name": REPOSITORY, "default_branch": "main"}
        if path == f"{prefix}/actions/runs/{RUN_ID}":
            run = {
                "id": RUN_ID,
                "workflow_id": 55,
                "path": workflow_for(self.role) + "@refs/heads/main",
                "event": "workflow_run" if self.role == "claim" else "workflow_dispatch",
                "head_branch": "main",
                "head_sha": self.default_sha if self.role == "claim" else self.target_sha,
                "run_attempt": ATTEMPT,
                "status": "in_progress" if self.role == "claim" else "queued",
                "conclusion": None,
            }
            run.update(self.run_overrides)
            return run
        if path == f"{prefix}/git/ref/heads/main":
            return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.default_sha}}
        if path == f"{prefix}/compare/{self.default_sha}...{self.default_sha}":
            return {"status": "identical", "ahead_by": 0, "behind_by": 0}
        if path == f"{prefix}/compare/{self.target_sha}...{self.default_sha}":
            return {"status": "ahead" if self.target_reachable else "behind",
                    "ahead_by": 1 if self.target_reachable else 0,
                    "behind_by": 0 if self.target_reachable else 1}
        if path == f"{prefix}/git/ref/tags/{self.tag_name}":
            return {"ref": "refs/tags/" + self.tag_name,
                    "object": {"type": self.tag_type, "sha": TAG_OBJECT_SHA}}
        if path == f"{prefix}/git/tags/{TAG_OBJECT_SHA}":
            return {"tag": self.tag_name, "message": "Gateway evidence tag",
                    "object": {"type": "commit", "sha": self.tag_target}}
        if path == f"{prefix}/commits/{self.tag_target}":
            return {"sha": self.tag_target, "commit": {"sha": self.tag_target}}
        if path == f"{prefix}/releases/77":
            return self.release
        raise AssertionError(f"unexpected GET path: {path}")

    def paginate(self, path):
        prefix = f"/repos/{REPOSITORY}"
        if path == prefix + "/actions/workflows":
            return [{"id": 55, "path": workflow_for(self.role), "state": "active"}]
        if path == prefix + "/releases?per_page=100":
            return [self.existing_release] if self.existing_release else []
        raise AssertionError(f"unexpected paginate path: {path}")

    def request(self, method, path, payload=None, **kwargs):
        self.mutations.append((method, path, payload))
        if method == "POST" and path == f"/repos/{REPOSITORY}/releases":
            self.release = {
                "id": 77,
                "html_url": "https://github.com/" + REPOSITORY + "/releases/tag/" + payload["tag_name"],
                "tag_name": payload["tag_name"],
                "name": payload["name"],
                "body": payload["body"],
                "draft": payload["draft"],
                "prerelease": payload["prerelease"],
                "published_at": "2026-12-28T17:00:00Z",
                "assets": [],
            }
            return self.release, {}
        raise AssertionError(f"unexpected mutation: {method} {path}")


class EvidenceReleaseTests(unittest.TestCase):
    def execute_request(self, client, **kwargs):
        request = parse_request(request_body(**kwargs))
        return execute(request, "token", client=client)

    def test_preflight_release_is_created_from_queued_exact_image_run(self):
        tag_name = tag_for("preflight")
        client = EvidenceReleaseClient(role="preflight", tag_name=tag_name)
        result = self.execute_request(client)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["release_id"], 77)
        self.assertEqual(result["data"]["target_sha"], TARGET_SHA)
        self.assertEqual(result["data"]["role"], "preflight")
        self.assertTrue(result["data"]["created"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(len(client.mutations), 1)
        self.assertEqual(client.mutations[0][0:2],
                         ("POST", f"/repos/{REPOSITORY}/releases"))

    def test_measured_release_uses_exact_run_attempt_and_tag_suffix(self):
        tag_name = tag_for("measured")
        client = EvidenceReleaseClient(role="measured", tag_name=tag_name)
        result = self.execute_request(client, role="measured", request_tag=tag_name)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["role"], "measured")
        self.assertEqual(result["data"]["tag_name"], tag_name)

    def test_claim_release_binds_frozen_preregistration_digest(self):
        preregistration_sha256 = "e" * 64
        tag_name = tag_for("claim", preregistration_sha256=preregistration_sha256)
        client = EvidenceReleaseClient(
            role="claim", tag_name=tag_name, tag_target=TARGET_SHA,
            run_overrides={
                "path": FULL_PATH_WORKFLOW + "@refs/heads/main",
                "event": "workflow_run",
                "head_sha": DEFAULT_SHA,
                "status": "in_progress",
            },
        )
        result = self.execute_request(
            client, role="claim", request_tag=tag_name,
            workflow_path=FULL_PATH_WORKFLOW,
            preregistration_sha256=preregistration_sha256,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["data"]["role"], "claim")
        self.assertEqual(result["data"]["tag_name"], tag_name)

    def test_completed_successful_image_run_cannot_create_a_new_release(self):
        tag_name = tag_for("preflight")
        client = EvidenceReleaseClient(role="preflight", tag_name=tag_name,
            run_overrides={"status": "completed", "conclusion": "success"})
        with self.assertRaises(TaskError):
            self.execute_request(client)
        self.assertEqual(client.mutations, [])

    def test_completed_successful_image_run_can_reconcile_an_exact_existing_release(self):
        tag_name = tag_for("preflight")
        body = evidence_body("preflight", tag_name, TARGET_SHA, RUN_ID, ATTEMPT)
        existing = {
            "id": 77, "html_url": "https://example.invalid/release",
            "tag_name": tag_name, "name": tag_name,
            "body": body + "Asset: preflight.tar.gz\\nRead-back: verified\\n",
            "draft": False, "prerelease": False,
            "published_at": "2026-12-28T17:00:00Z",
            "assets": [{"name": "preflight.tar.gz"}],
        }
        client = EvidenceReleaseClient(role="preflight", tag_name=tag_name,
            existing_release=existing,
            run_overrides={"status": "completed", "conclusion": "success"})
        result = self.execute_request(client)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["created"])
        self.assertTrue(result["data"]["verified"])
        self.assertEqual(client.mutations, [])

    def test_exact_existing_release_is_idempotently_reused_after_asset_upload(self):
        body = evidence_body("preflight", tag_for("preflight"), TARGET_SHA, RUN_ID, ATTEMPT)
        existing = {
            "id": 77, "html_url": "https://example.invalid/release",
            "tag_name": tag_for("preflight"), "name": tag_for("preflight"),
            "body": body + "Asset: preflight.tar.gz\nRead-back: verified\n",
            "draft": False, "prerelease": False,
            "published_at": "2026-12-28T17:00:00Z",
            "assets": [{"name": "preflight.tar.gz"}],
        }
        client = EvidenceReleaseClient(existing_release=existing, tag_name=tag_for("preflight"))
        result = self.execute_request(client)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["created"])
        self.assertEqual(client.mutations, [])

    def test_wrong_workflow_event_attempt_or_status_fails_before_mutation(self):
        variants = [
            {"event": "push"},
            {"run_attempt": 2},
            {"status": "completed", "conclusion": "failure"},
        ]
        for override in variants:
            with self.subTest(override=override):
                client = EvidenceReleaseClient(run_overrides=override, tag_name=tag_for("preflight"))
                with self.assertRaises(TaskError):
                    self.execute_request(client)
                self.assertEqual(client.mutations, [])

    def test_lightweight_tag_and_wrong_tag_target_are_rejected(self):
        for client in (
            EvidenceReleaseClient(tag_type="commit", tag_name=tag_for("preflight")),
            EvidenceReleaseClient(tag_target="d" * 40, tag_name=tag_for("preflight")),
        ):
            with self.subTest(client=client):
                with self.assertRaises(TaskError):
                    self.execute_request(client)
                self.assertEqual(client.mutations, [])

    def test_unreachable_target_and_missing_body_marker_are_rejected(self):
        client = EvidenceReleaseClient(target_reachable=False, tag_name=tag_for("preflight"))
        with self.assertRaises(TaskError):
            self.execute_request(client)
        self.assertEqual(client.mutations, [])

        malformed = "t02-gateway-precreated:v1\nrole:preflight\n"
        client = EvidenceReleaseClient(tag_name=tag_for("preflight"))
        with self.assertRaises(TaskError):
            self.execute_request(client, body=malformed)
        self.assertEqual(client.mutations, [])

    def test_claim_tag_cannot_be_reused_for_another_preregistration_digest(self):
        preregistration_sha256 = "e" * 64
        tag_name = "t02-cohort-claim-" + "f" * 64
        client = EvidenceReleaseClient(role="claim", tag_name=tag_name, tag_target=TARGET_SHA,
            run_overrides={
                "path": FULL_PATH_WORKFLOW + "@refs/heads/main",
                "event": "workflow_run",
                "head_sha": DEFAULT_SHA,
                "status": "in_progress",
            })
        with self.assertRaises(TaskError):
            self.execute_request(client, role="claim", request_tag=tag_name,
                workflow_path=FULL_PATH_WORKFLOW,
                preregistration_sha256=preregistration_sha256)
        self.assertEqual(client.mutations, [])

    def test_conflicting_existing_release_is_never_overwritten(self):
        existing = {
            "id": 77, "tag_name": tag_for("preflight"), "name": "different-name",
            "body": "conflict", "draft": False, "prerelease": False,
            "published_at": "2026-12-28T17:00:00Z", "assets": [],
        }
        client = EvidenceReleaseClient(existing_release=existing, tag_name=tag_for("preflight"))
        with self.assertRaises(TaskError):
            self.execute_request(client)
        self.assertEqual(client.mutations, [])


if __name__ == "__main__":
    unittest.main()
