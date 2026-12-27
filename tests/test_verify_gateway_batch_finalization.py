from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class GatewayBatchFinalizationVerifierImportTests(unittest.TestCase):
    def test_verifier_script_resolves_gateway_package_from_repository_root(self):
        completed = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "verify_gateway_batch_finalization.py"),
                "--help",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--report-file", completed.stdout)


if __name__ == "__main__":
    unittest.main()
