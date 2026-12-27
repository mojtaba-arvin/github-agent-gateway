from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINTS = (
    "scripts/enforce_gateway_request_label.py",
    "scripts/process_gateway_batch_queue.py",
    "scripts/prepare_gateway_batch_apply.py",
    "scripts/finalize_gateway_batch.py",
    "scripts/aggregate_gateway_api_usage.py",
)


class GatewayEntrypointImportPathTests(unittest.TestCase):
    def test_standalone_entrypoints_import_gateway_without_repository_cwd(self):
        # Simulate `python scripts/<entrypoint>.py`: the script directory, not
        # the repository root, is sys.path[0]. Remove the test runner's cwd
        # entry so an accidental import from the checkout cannot mask a defect.
        code = (
            "import runpy, sys; "
            "root, script = sys.argv[1], sys.argv[2]; "
            "sys.path = [entry for entry in sys.path if entry not in ('', root)]; "
            "runpy.run_path(script, run_name='gateway_entrypoint_import_test')"
        )
        for relative in ENTRYPOINTS:
            with self.subTest(entrypoint=relative):
                result = subprocess.run(
                    [sys.executable, "-c", code, str(ROOT), str(ROOT / relative)],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=f"{relative} failed standalone imports:\n{result.stderr}",
                )


if __name__ == "__main__":
    unittest.main()
