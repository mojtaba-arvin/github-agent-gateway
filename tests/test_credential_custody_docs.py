from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AppCredentialCustodyDocumentationTests(unittest.TestCase):
    def test_gateway_app_private_key_is_fork_repository_secret_only(self):
        paths = (
            "README.md",
            "AGENTS.md",
            "docs/product/architecture.md",
            "docs/operator/fork-setup.md",
            "docs/product/gateway-api-execution.md",
        )
        for relative in paths:
            text = (ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertIn("GATEWAY_APP_PRIVATE_KEY", text)
                self.assertIn("GATEWAY_APP_ID", text)

        architecture = (ROOT / "docs/product/architecture.md").read_text(encoding="utf-8")
        self.assertIn("only in the Gateway fork's repository Actions secret", architecture)
        self.assertIn("never be copied into any target repository", architecture)

        apply_workflow = (ROOT / ".github/workflows/gateway-inbox-apply.yml").read_text(encoding="utf-8")
        self.assertIn("secrets.GATEWAY_APP_PRIVATE_KEY", apply_workflow)
        self.assertIn("vars.GATEWAY_APP_ID", apply_workflow)
        target_workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", target_workflow)
        self.assertNotIn("GATEWAY_PROJECTS_TOKEN", target_workflow)
        self.assertNotIn("create-github-app-token", target_workflow)

    def test_personal_projects_credential_remains_isolated_legacy_exception(self):
        docs = (ROOT / "docs/maintainers/projects-v2.md").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/projects-v2-app.yml").read_text(encoding="utf-8")
        self.assertIn("only the `project` scope", docs)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", docs)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", workflow)
        self.assertIn("secrets.GATEWAY_PROJECTS_TOKEN", workflow)
        self.assertIn("protected `github-admin` Environment", docs)


if __name__ == "__main__":
    unittest.main()
