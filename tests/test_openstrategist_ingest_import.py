from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class OpenStrategistIngestImportTests(unittest.TestCase):
    def test_direct_script_help_bootstraps_repository_root_before_gateway_imports(self):
        repository_root = Path(__file__).resolve().parents[1]
        script = repository_root / "scripts" / "openstrategist_ingest.py"
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=tempfile.gettempdir(),
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("--collector-root", result.stdout)


if __name__ == "__main__":
    unittest.main()
