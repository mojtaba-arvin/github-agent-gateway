from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GatewayOwnershipArchitectureTests(unittest.TestCase):
    def test_personal_first_and_organization_optional_principles_are_explicit(self):
        architecture = (ROOT / "docs/product/architecture.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        setup = (ROOT / "docs/operator/fork-setup.md").read_text(encoding="utf-8")
        self.assertIn("### 1. Personal-first", architecture)
        self.assertIn("### 2. Organization-optional", architecture)
        self.assertIn("### 3. No ownership coupling", architecture)
        self.assertIn("No Organization is required", readme)
        self.assertIn("A Personal GitHub account is sufficient", setup)

    def test_gateway_owner_does_not_determine_target_owner(self):
        architecture = (ROOT / "docs/product/architecture.md").read_text(encoding="utf-8")
        guidance = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        executor = (ROOT / "gateway/api_executor.py").read_text(encoding="utf-8")
        self.assertIn("The owner of the Gateway repository is not implicitly the owner of any target repository", architecture)
        self.assertIn("Never infer the target owner from the Gateway owner", guidance)
        self.assertIn("request.repository.split", executor)

    def test_gh018_remains_same_organization_scoped_and_optional(self):
        architecture = (ROOT / "docs/product/architecture.md").read_text(encoding="utf-8")
        capabilities = (ROOT / "docs/product/capabilities.md").read_text(encoding="utf-8")
        self.assertIn("its target repository must belong to that same Organization", architecture)
        self.assertIn("GH-018", capabilities)
        self.assertIn("organization-owned Projects only", capabilities)

    def test_gateway_transfer_is_operator_side_and_not_claimed_verified(self):
        architecture = (ROOT / "docs/product/architecture.md").read_text(encoding="utf-8")
        setup = (ROOT / "docs/operator/fork-setup.md").read_text(encoding="utf-8")
        self.assertIn("Moving the Gateway repository into an Organization must not require moving Personal-owned targets", architecture)
        self.assertIn("this transfer behavior is not yet live-verified", architecture)
        self.assertIn("This has not yet been live-verified", setup)


if __name__ == "__main__":
    unittest.main()
