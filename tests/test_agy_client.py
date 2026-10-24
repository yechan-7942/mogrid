import json
import os
import subprocess
import unittest
from unittest.mock import patch

from router.agy_client import AgyError, call_agy
from router.health_check import check_agy


class AgyTests(unittest.TestCase):
    @patch("router.agy_client.subprocess.run")
    def test_json_response_and_isolated_plan_mode(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps({
            "status": "SUCCESS", "response": " MOGRID_OK\n"}), "")
        with patch.dict(os.environ, {"MOGRID_AGY_BIN": "custom-agy", "MOGRID_AGY_MODEL": "custom-model"}):
            self.assertEqual(call_agy("--a prompt"), "MOGRID_OK")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "custom-agy")
        self.assertIn("custom-model", cmd)
        self.assertEqual(cmd[cmd.index("--mode") + 1], "plan")
        self.assertIn("--sandbox", cmd)
        self.assertIn("--print=--a prompt", cmd)
        self.assertNotIn("--disable-slash-commands", cmd)
        self.assertFalse(os.path.exists(run.call_args.kwargs["cwd"]))

    @patch("router.agy_client.subprocess.run")
    def test_execution_errors_are_provider_errors(self, run):
        for error in [FileNotFoundError(), OSError("argument too long"), subprocess.TimeoutExpired("agy", 1)]:
            with self.subTest(error=error):
                run.side_effect = error
                with self.assertRaises(AgyError):
                    call_agy("hello")

    @patch("router.agy_client.subprocess.run")
    def test_failure_or_invalid_response_never_returns_success(self, run):
        for code, output in [(1, "denied"), (0, "not json"), (0, "[]"),
                             (0, '{"status":"ERROR","response":"partial"}'),
                             (0, '{"status":"SUCCESS","response":" "}')]:
            with self.subTest(code=code, output=output):
                run.return_value = subprocess.CompletedProcess([], code, output, "")
                with self.assertRaises(AgyError):
                    call_agy("hello")

    @patch("router.health_check.subprocess.run")
    def test_check_uses_model_ids_not_display_names(self, run):
        with patch.dict(os.environ, {"MOGRID_AGY_MODEL": "target"}):
            run.return_value = subprocess.CompletedProcess([], 0, "target\tTarget Model\n", "")
            self.assertEqual(check_agy()[1], "ok")
            run.return_value = subprocess.CompletedProcess([], 0, "other\ttarget\n", "")
            self.assertEqual(check_agy()[1], "missing")
            run.return_value = subprocess.CompletedProcess([], 1, "", "login required")
            self.assertEqual(check_agy()[1], "error")
            run.side_effect = FileNotFoundError()
            self.assertEqual(check_agy()[1], "skipped")

    def test_router_registers_agy_and_excludes_it_from_rotation_starts(self):
        from router.fallback import PROVIDERS, _rotation_start_indices
        self.assertIn("agy", [name for name, _, _ in PROVIDERS])
        self.assertNotIn("agy", [PROVIDERS[i][0] for i in _rotation_start_indices()])
