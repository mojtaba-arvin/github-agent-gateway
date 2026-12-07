from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AppCredentialCustodyDocumentationTests(unittest.TestCase):
    def test_gateway_app_private_key_is_gateway_environment_only(self):
        paths = (
            "README.md",
            "AGENTS.md",
            "docs/architecture.md",
            "docs/control-plane-architecture.md",
            "docs/control-plane-provisioning.md",
            "docs/privileged-operations.md",
            "docs/projects-v2.md",
        )
        for relative in paths:
            text = (ROOT / relative).read_text(encoding="utf-8").lower()
            with self.subTest(path=relative):
                self.assertIn("gateway_app_private_key", text)
                self.assertIn("github-admin", text)
        architecture = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
        self.assertIn("only in `mojtaba-arvin/github-agent-gateway`", architecture)
        self.assertIn("never be copied into `commands` or any target repository", architecture)

    def test_task_v1_workflow_never_receives_gateway_app_credentials(self):
        workflow = (ROOT / "templates/target-agent-task.yml").read_text(encoding="utf-8")
        self.assertNotIn("GATEWAY_APP_PRIVATE_KEY", workflow)
        self.assertNotIn("GATEWAY_PROJECTS_TOKEN", workflow)
        self.assertNotIn("create-github-app-token", workflow)

    def test_personal_projects_credential_isolated_to_gateway(self):
        docs = (ROOT / "docs/projects-v2.md").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/projects-v2-app.yml").read_text(encoding="utf-8")
        self.assertIn("only the `project` scope", docs)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", docs)
        self.assertIn("GATEWAY_PROJECTS_TOKEN", workflow)
        self.assertIn("secrets.GATEWAY_PROJECTS_TOKEN", workflow)
        self.assertIn("protected `github-admin` Environment", docs)


if __name__ == "__main__":
    unittest.main()
