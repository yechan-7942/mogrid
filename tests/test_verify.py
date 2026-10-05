import json
import os
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.loop import MAX_AUTO_VERIFY_ROUNDS, run_agent
from tools.sandbox import PROJECT_ROOT_ENV
from tools.verify import (
    AUTO_VERIFY_ENV,
    VERIFY_COMMAND_ENV,
    auto_verify_enabled,
    detect_verify_command,
    verification_failed,
)


class DetectVerifyCommandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self._env = patch.dict(os.environ, {PROJECT_ROOT_ENV: self.root})
        self._env.start()
        os.environ.pop(VERIFY_COMMAND_ENV, None)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def write(self, rel, content=""):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_empty_project_has_no_command(self):
        self.assertIsNone(detect_verify_command())

    def test_package_json_test_script(self):
        self.write("package.json", json.dumps({"scripts": {"test": "jest"}}))
        self.assertEqual(detect_verify_command(), "npm test")

    def test_npm_init_placeholder_is_ignored(self):
        placeholder = 'echo "Error: no test specified" && exit 1'
        self.write("package.json", json.dumps({"scripts": {"test": placeholder}}))
        self.assertIsNone(detect_verify_command())

    def test_pytest_config_selects_pytest(self):
        self.write("pyproject.toml", "[tool.pytest.ini_options]\nminversion = '7'\n")
        self.assertEqual(detect_verify_command(), "python3 -m pytest -q")

    def test_plain_tests_dir_selects_unittest(self):
        self.write("tests/test_a.py", "")
        self.assertIn("unittest", detect_verify_command())

    def test_override_wins_but_must_be_allowed(self):
        with patch.dict(os.environ, {VERIFY_COMMAND_ENV: "pytest tests/test_a.py"}):
            self.assertEqual(detect_verify_command(), "pytest tests/test_a.py")
        with patch.dict(os.environ, {VERIFY_COMMAND_ENV: "rm -rf /"}):
            self.assertIsNone(detect_verify_command())

    def test_broken_package_json_does_not_crash(self):
        self.write("package.json", "{not json")
        self.assertIsNone(detect_verify_command())


class EnabledTests(unittest.TestCase):
    def test_off_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(auto_verify_enabled())

    def test_flag_or_override_enables(self):
        with patch.dict(os.environ, {AUTO_VERIFY_ENV: "1"}, clear=True):
            self.assertTrue(auto_verify_enabled())
        with patch.dict(os.environ, {VERIFY_COMMAND_ENV: "pytest"}, clear=True):
            self.assertTrue(auto_verify_enabled())

    def test_exit_code_parsing(self):
        self.assertFalse(verification_failed("(exit code: 0)\nok"))
        self.assertTrue(verification_failed("(exit code: 1)\nboom"))


EDIT = json.dumps({"tool": "edit_file", "args": {"path": "a.py", "old_string": "a", "new_string": "b"}})
FINAL = json.dumps({"final": "수정 완료"})


class RunAgentAutoVerifyTests(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ, {VERIFY_COMMAND_ENV: "pytest -q"})
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def _tool(self, name, args):
        return "(exit code: 0)\nok" if name == "run_command" else "교체 완료"

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_passing_verification_returns_final(self, mock_llm, mock_tool):
        mock_llm.side_effect = [EDIT, FINAL]
        mock_tool.side_effect = self._tool
        self.assertEqual(run_agent("작업"), "수정 완료")
        mock_tool.assert_any_call("run_command", {"command": "pytest -q"})

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_failing_verification_sends_model_back_to_fix(self, mock_llm, mock_tool):
        results = iter(["(exit code: 1)\nFAILED test_x", "(exit code: 0)\nok"])

        def tool(name, args):
            return next(results) if name == "run_command" else "교체 완료"

        mock_tool.side_effect = tool
        mock_llm.side_effect = [EDIT, FINAL, EDIT, FINAL]
        self.assertEqual(run_agent("작업"), "수정 완료")
        self.assertIn("자동 검증 실패", mock_llm.call_args_list[2].args[0])
        self.assertIn("FAILED test_x", mock_llm.call_args_list[2].args[0])

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_gives_up_after_max_rounds_and_warns(self, mock_llm, mock_tool):
        mock_tool.side_effect = lambda n, a: "(exit code: 1)\nboom" if n == "run_command" else "ok"
        mock_llm.side_effect = [EDIT, FINAL] * MAX_AUTO_VERIFY_ROUNDS
        result = run_agent("작업")
        self.assertIn("경고", result)
        self.assertIn("boom", result)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_no_verification_when_no_file_was_changed(self, mock_llm, mock_tool):
        mock_llm.side_effect = [FINAL]
        run_agent("작업")
        mock_tool.assert_not_called()

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_declined_confirmation_skips_verification(self, mock_llm, mock_tool):
        mock_tool.side_effect = self._tool
        mock_llm.side_effect = [EDIT, FINAL]
        self.assertEqual(run_agent("작업", confirm=lambda reason: False), "수정 완료")
        self.assertNotIn(("run_command", {"command": "pytest -q"}), [c.args for c in mock_tool.call_args_list])

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_disabled_by_default(self, mock_llm, mock_tool):
        mock_tool.side_effect = self._tool
        mock_llm.side_effect = [EDIT, FINAL]
        with patch.dict(os.environ, {}, clear=True):
            run_agent("작업")
        self.assertEqual(mock_tool.call_count, 1)
