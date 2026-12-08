from __future__ import annotations

import unittest

from gateway.api_cli import _safe_task_error
from gateway.task import TaskError


class SafeTaskErrorTests(unittest.TestCase):
    def test_normalizes_control_characters(self):
        self.assertEqual(_safe_task_error(TaskError("invalid\nrequest\tshape")), "invalid request shape")

    def test_truncates_long_messages(self):
        self.assertEqual(len(_safe_task_error(TaskError("x" * 1000))), 240)


if __name__ == "__main__":
    unittest.main()
