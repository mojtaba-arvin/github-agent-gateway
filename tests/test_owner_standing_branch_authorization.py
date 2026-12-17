from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OwnerStandingBranchAuthorizationTests(unittest.TestCase):
    def test_policy_is_owner_scoped_and_replaces_repeated_acknowledgement(self):
        policy = (ROOT / "docs/security/owner-standing-branch-lifecycle-authorization.md").read_text(encoding="utf-8")
        skill = (ROOT / ".agents/skills/branch-lifecycle/SKILL.md").read_text(encoding="utf-8")
        for text in (policy, skill):
            self.assertIn("owner-branch-lifecycle-authorization:v1", text)
            self.assertIn("per-branch", text)
            self.assertIn("non-atomic", text.lower())
            self.assertIn("read-after-delete", text.lower())

    def test_policy_preserves_protection_and_unique_work_guards(self):
        policy = (ROOT / "docs/security/owner-standing-branch-lifecycle-authorization.md").read_text(encoding="utf-8")
        for phrase in ("protected branches", "required checks", "exact full ref", "active workflow", "Unique content", "revocation"):
            self.assertIn(phrase, policy)


if __name__ == "__main__":
    unittest.main()
