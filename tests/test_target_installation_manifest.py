import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TargetInstallationManifestTests(unittest.TestCase):
    def test_target_capabilities_doc_uses_standard_template_in_both_bundles(self):
        manifest = json.loads((ROOT / "templates/target-installation-manifest.json").read_text(encoding="utf-8"))
        for section in ("files", "bootstrap_child_files"):
            entries = [item for item in manifest[section] if item.get("destination") == ".github/agent-capabilities.md"]
            self.assertEqual(len(entries), 1, section)
            self.assertEqual(entries[0]["source"], "templates/agent-capabilities.md", section)

        template = (ROOT / "templates/agent-capabilities.md").read_text(encoding="utf-8")
        gateway_self_doc = (ROOT / ".github/agent-capabilities.md").read_text(encoding="utf-8")
        self.assertIn("# GitHub Agent Capabilities — Standard Contract", template)
        self.assertNotIn("# GitHub Agent Gateway capabilities", template)
        self.assertIn("# GitHub Agent Gateway capabilities", gateway_self_doc)


if __name__ == "__main__":
    unittest.main()
