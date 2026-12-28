from __future__ import annotations
import hashlib
import json
from pathlib import Path
import unittest

from gateway.trusted_bootstrap_repair import (
    MARKER, TrustedBootstrapRepairError, parse_trusted_bootstrap_repair,
    validate_trusted_bootstrap_repair,
)

BASE, HEAD = "1" * 40, "2" * 40
BEFORE, AFTER = hashlib.sha256(b"old").hexdigest(), hashlib.sha256(b"new").hexdigest()
RESILIENT_PATH = "scripts/check_commit_identity.py"
BOOTSTRAP_PATH = "tests/fixtures/trusted-bootstrap-repair-test.txt"


def payload(**overrides):
    value = {
        "schema_version": 1, "request_id": "repair-request-20261228-01",
        "repository": "mojtaba-arvin/resilient-delivery", "default_branch": "main",
        "base_sha": BASE, "head_sha": HEAD, "profile": "compare-api-head-sha-v1",
        "actor": {"id": 6056661, "login": "mojtaba-arvin"},
        "source_issue_number": 358,
        "changes": [{"path": RESILIENT_PATH, "expected_current_sha256": BEFORE, "proposed_sha256": AFTER}],
    }
    value.update(overrides)
    return value


def bootstrap_payload(**overrides):
    value = payload(
        request_id="bootstrap-self-test-20261228-01",
        repository="mojtaba-arvin/github-repository-bootstrap",
        profile="bootstrap-protected-self-test-v1",
        source_issue_number=1170,
        changes=[{"path": BOOTSTRAP_PATH, "expected_current_sha256": BEFORE, "proposed_sha256": AFTER}],
    )
    value.update(overrides)
    return value

def body(value):
    return MARKER + "\n" + json.dumps(value)


def validate(request, *, repository="mojtaba-arvin/resilient-delivery", path=RESILIENT_PATH, **overrides):
    facts = {
        "authenticated_actor_id": 6056661, "authenticated_actor_login": "mojtaba-arvin",
        "authenticated_installation_id": 123456, "actual_repository": repository,
        "actual_default_branch": "main", "actual_base_sha": BASE, "actual_head_sha": HEAD,
        "current_file_sha256": {path: BEFORE}, "proposed_file_sha256": {path: AFTER},
    }
    facts.update(overrides)
    return validate_trusted_bootstrap_repair(request, **facts)


class TrustedBootstrapRepairTests(unittest.TestCase):
    def test_schema_is_strict_and_profiles_are_repository_bound(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas/trusted-bootstrap-repair-v1.schema.json").read_text())
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            schema["properties"]["profile"]["enum"],
            ["compare-api-head-sha-v1", "bootstrap-protected-self-test-v1"],
        )
        branches = schema["allOf"]
        self.assertEqual(branches[0]["then"]["properties"]["repository"]["const"], "mojtaba-arvin/resilient-delivery")
        self.assertEqual(branches[0]["then"]["properties"]["changes"]["items"]["properties"]["path"]["const"], RESILIENT_PATH)
        self.assertEqual(branches[1]["then"]["properties"]["repository"]["const"], "mojtaba-arvin/github-repository-bootstrap")
        self.assertEqual(branches[1]["then"]["properties"]["changes"]["items"]["properties"]["path"]["const"], BOOTSTRAP_PATH)

    def test_accepts_exact_authenticated_proposal_and_returns_digest(self):
        request = parse_trusted_bootstrap_repair(body(payload()))
        self.assertEqual(len(validate(request)), 64)

    def test_accepts_repository_bound_bootstrap_self_test_profile(self):
        request = parse_trusted_bootstrap_repair(body(bootstrap_payload()))
        self.assertEqual(
            len(validate(request, repository="mojtaba-arvin/github-repository-bootstrap", path=BOOTSTRAP_PATH)),
            64,
        )

    def test_rejects_cross_repository_and_cross_profile_path_substitution(self):
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "repository"):
            parse_trusted_bootstrap_repair(body(payload(repository="mojtaba-arvin/github-repository-bootstrap")))
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "repository"):
            parse_trusted_bootstrap_repair(body(bootstrap_payload(repository="mojtaba-arvin/resilient-delivery")))
        invalid = bootstrap_payload()
        invalid["changes"][0]["path"] = RESILIENT_PATH
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "path"):
            parse_trusted_bootstrap_repair(body(invalid))

    def test_rejects_unknown_fields_and_duplicate_json_keys(self):
        invalid = payload()
        invalid["shell"] = "run arbitrary code"
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair(body(invalid))
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair(MARKER + '\n{"schema_version":1,"schema_version":1}')

    def test_rejects_arbitrary_paths_and_profiles(self):
        invalid = payload()
        invalid["changes"][0]["path"] = ".github/workflows/trusted-policy-gates.yml"
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair(body(invalid))
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair(body(payload(profile="arbitrary")))

    def test_rejects_actor_or_installation_mismatch(self):
        request = parse_trusted_bootstrap_repair(body(payload()))
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "actor"):
            validate(request, authenticated_actor_id=7)
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "installation"):
            validate(request, authenticated_installation_id=0)
        self.assertNotEqual(
            validate(request),
            validate(request, authenticated_installation_id=123457),
        )

    def test_rejects_changed_repository_base_or_head(self):
        request = parse_trusted_bootstrap_repair(body(payload()))
        for key, value in [
            ("actual_repository", "attacker/repo"), ("actual_default_branch", "develop"),
            ("actual_base_sha", "3" * 40), ("actual_head_sha", "4" * 40),
        ]:
            with self.subTest(key=key), self.assertRaises(TrustedBootstrapRepairError):
                validate(request, **{key: value})

    def test_rejects_content_digest_mismatch(self):
        request = parse_trusted_bootstrap_repair(body(payload()))
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "current file"):
            validate(request, current_file_sha256={RESILIENT_PATH: AFTER})
        with self.assertRaisesRegex(TrustedBootstrapRepairError, "proposed file"):
            validate(request, proposed_file_sha256={RESILIENT_PATH: BEFORE})

    def test_rejects_empty_and_oversized_bodies(self):
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair("")
        with self.assertRaises(TrustedBootstrapRepairError):
            parse_trusted_bootstrap_repair(MARKER + "\n" + " " * 17000)


if __name__ == "__main__":
    unittest.main()
