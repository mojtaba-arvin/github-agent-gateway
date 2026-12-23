from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.promote_gateway_self_pin import promote_self_pin
from scripts.validate_gateway_self_pin import SelfPinValidationError, validate_self_pin

REPOSITORY = "mojtaba-arvin/github-agent-gateway"
CONFIG_PATH = ".github/agent-gateway.json"
LOCK_PATH = ".github/agent-gateway-skill.json"
SKILL_PATH = "skills/github-agent-gateway/SKILL.md"


class GatewaySelfPinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        (self.root / ".github").mkdir()
        (self.root / "skills/github-agent-gateway").mkdir(parents=True)
        (self.root / "VERSION").write_text("1.2.0\n", encoding="utf-8")
        (self.root / SKILL_PATH).write_text("# Skill v1.2.0\n", encoding="utf-8")
        config = {
            "schema_version": 1, "gateway_repository": REPOSITORY,
            "gateway_ref": "0" * 40, "gateway_skill_version": "1.1.0",
        }
        lock = {
            "schema_version": 1, "document_type": "gateway_agent_skill_lock",
            "skill": "github-agent-gateway",
            "source": {
                "repository_config": CONFIG_PATH, "repository_field": "gateway_repository",
                "ref_field": "gateway_ref", "ref": "0" * 40, "path": SKILL_PATH,
                "version_file": "VERSION",
            },
            "version": "1.1.0",
        }
        (self.root / CONFIG_PATH).write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        (self.root / LOCK_PATH).write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        manifest = {
            "gateway": {"repository": REPOSITORY, "commit": "0" * 40, "skill_version": "1.1.0"},
            "desired_state": {"components": {"github-agent-gateway": {
                "repository": REPOSITORY, "commit": "0" * 40, "version": "1.1.0"
            }}},
        }
        (self.root / "bootstrap-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        self.target_sha = self.commit("release source v1.2.0")

    def tearDown(self):
        self.temp.cleanup()

    def commit(self, message):
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "--allow-empty", "-qm", message], check=True)
        return subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()

    def prepare_promoted_commit(self):
        self.assertTrue(promote_self_pin(self.root, self.target_sha, "1.2.0", REPOSITORY))
        return self.commit("chore(release): promote self-consumer pin")

    def test_promotes_both_pins_and_version(self):
        self.prepare_promoted_commit()
        config = json.loads((self.root / CONFIG_PATH).read_text())
        lock = json.loads((self.root / LOCK_PATH).read_text())
        self.assertEqual(config["gateway_ref"], self.target_sha)
        self.assertEqual(config["gateway_skill_version"], "1.2.0")
        self.assertEqual(lock["source"]["ref"], self.target_sha)
        self.assertEqual(lock["version"], "1.2.0")
        manifest = json.loads((self.root / "bootstrap-manifest.json").read_text())
        self.assertEqual(manifest["gateway"]["commit"], self.target_sha)
        self.assertEqual(manifest["desired_state"]["components"]["github-agent-gateway"]["commit"], self.target_sha)
        self.assertEqual(manifest["gateway"]["skill_version"], "1.2.0")
        self.assertEqual(manifest["desired_state"]["components"]["github-agent-gateway"]["version"], "1.2.0")

    def test_promotion_is_idempotent(self):
        self.assertTrue(promote_self_pin(self.root, self.target_sha, "1.2.0", REPOSITORY))
        before = [(self.root / p).read_bytes() for p in (CONFIG_PATH, LOCK_PATH, "bootstrap-manifest.json")]
        self.assertFalse(promote_self_pin(self.root, self.target_sha, "1.2.0", REPOSITORY))
        after = [(self.root / p).read_bytes() for p in (CONFIG_PATH, LOCK_PATH, "bootstrap-manifest.json")]
        self.assertEqual(before, after)

    def test_accepts_consistent_ancestor_pin(self):
        self.prepare_promoted_commit()
        result = validate_self_pin(self.root, self.commit("release tag target"), REPOSITORY)
        self.assertEqual(result["gateway_ref"], self.target_sha)
        self.assertEqual(result["version"], "1.2.0")
        validate_self_pin(self.root, self.commit("next release"), REPOSITORY, self.target_sha, "1.2.0")
        with self.assertRaisesRegex(SelfPinValidationError, "latest published release"):
            validate_self_pin(self.root, self.commit("stale pin candidate"), REPOSITORY, "2" * 40, "1.2.0")

    def test_rejects_mismatched_ref_fields(self):
        self.prepare_promoted_commit()
        config_path = self.root / CONFIG_PATH
        config = json.loads(config_path.read_text())
        config["gateway_ref"] = "1" * 40
        config_path.write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(SelfPinValidationError, "must be identical"):
            validate_self_pin(self.root, self.commit("bad config"), REPOSITORY)

    def test_rejects_lock_version_not_matching_pinned_commit(self):
        self.prepare_promoted_commit()
        lock_path = self.root / LOCK_PATH
        lock = json.loads(lock_path.read_text())
        lock["version"] = "1.1.0"
        config_path = self.root / CONFIG_PATH
        config = json.loads(config_path.read_text())
        config["gateway_skill_version"] = "1.1.0"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        manifest_path = self.root / "bootstrap-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["gateway"]["skill_version"] = "1.1.0"
        manifest["desired_state"]["components"]["github-agent-gateway"]["version"] = "1.1.0"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(SelfPinValidationError, "does not match Skill lock"):
            validate_self_pin(self.root, self.commit("bad lock"), REPOSITORY)

    def test_rejects_self_reference(self):
        self.prepare_promoted_commit()
        target = self.commit("release tag target")
        config_path = self.root / CONFIG_PATH
        config = json.loads(config_path.read_text())
        lock_path = self.root / LOCK_PATH
        lock = json.loads(lock_path.read_text())
        config["gateway_ref"] = target
        lock["source"]["ref"] = target
        config_path.write_text(json.dumps(config), encoding="utf-8")
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        with self.assertRaisesRegex(SelfPinValidationError, "prior source commit"):
            validate_self_pin(self.root, target, REPOSITORY)

    def test_rejects_non_ancestor_pin(self):
        self.prepare_promoted_commit()
        subprocess.run(["git", "-C", str(self.root), "checkout", "--orphan", "unrelated"], check=True, capture_output=True)
        (self.root / ".github").mkdir(parents=True, exist_ok=True)
        (self.root / "skills/github-agent-gateway").mkdir(parents=True, exist_ok=True)
        (self.root / "VERSION").write_text("1.2.0\n", encoding="utf-8")
        (self.root / SKILL_PATH).write_text("# Skill v1.2.0\n", encoding="utf-8")
        config = {"schema_version": 1, "gateway_repository": REPOSITORY,
                  "gateway_ref": self.target_sha, "gateway_skill_version": "1.2.0"}
        lock = {"schema_version": 1, "document_type": "gateway_agent_skill_lock",
                "skill": "github-agent-gateway",
                "source": {"repository_config": CONFIG_PATH, "repository_field": "gateway_repository",
                           "ref_field": "gateway_ref", "ref": self.target_sha, "path": SKILL_PATH,
                           "version_file": "VERSION"},
                "version": "1.2.0"}
        (self.root / CONFIG_PATH).write_text(json.dumps(config), encoding="utf-8")
        (self.root / LOCK_PATH).write_text(json.dumps(lock), encoding="utf-8")
        manifest = {"gateway": {"repository": REPOSITORY, "commit": self.target_sha, "skill_version": "1.2.0"},
                    "desired_state": {"components": {"github-agent-gateway": {
                        "repository": REPOSITORY, "commit": self.target_sha, "version": "1.2.0"
                    }}}}
        (self.root / "bootstrap-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        target = self.commit("unrelated release target")
        with self.assertRaisesRegex(SelfPinValidationError, "ancestor"):
            validate_self_pin(self.root, target, REPOSITORY)


if __name__ == "__main__":
    unittest.main()
