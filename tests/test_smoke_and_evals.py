import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_loop.loop import AgentLoopError
from evals.run_evals import run_eval_task, run_evals
from evals.tasks import TASKS
from router.smoke import run_smoke_tests, smoke_test_provider
from tools.registry import call_tool
from tools.sandbox import PROJECT_ROOT_ENV


class FakeError(Exception):
    pass


class SmokeTests(unittest.TestCase):
    def test_valid_tool_json_is_ok(self):
        call = lambda p: json.dumps({"tool": "list_files", "args": {"path": "."}})
        self.assertEqual(smoke_test_provider("p", call, FakeError)[1], "ok")

    def test_json_wrapped_in_prose_is_still_ok(self):
        call = lambda p: '네! {"tool": "list_files", "args": {}} 입니다'
        self.assertEqual(smoke_test_provider("p", call, FakeError)[1], "ok")

    def test_non_json_is_bad_format(self):
        self.assertEqual(smoke_test_provider("p", lambda p: "hello", FakeError)[1], "bad_format")

    def test_wrong_tool_is_bad_format(self):
        call = lambda p: json.dumps({"final": "x"})
        self.assertEqual(smoke_test_provider("p", call, FakeError)[1], "bad_format")

    def test_missing_key_is_skipped_not_error(self):
        def call(p):
            raise FakeError("GROQ_API_KEY가 .env에 설정되어 있지 않습니다.")

        self.assertEqual(smoke_test_provider("p", call, FakeError)[1], "skipped")

    def test_provider_error_is_reported(self):
        def call(p):
            raise FakeError("서버 오류 (503)")

        result = smoke_test_provider("p", call, FakeError)
        self.assertEqual(result[1], "error")
        self.assertIn("503", result[2])

    def test_runs_every_provider_in_order(self):
        providers = [("a", lambda p: "x", FakeError), ("b", lambda p: "y", FakeError)]
        self.assertEqual([r[0] for r in run_smoke_tests(providers)], ["a", "b"])


class EvalTaskDefinitionTests(unittest.TestCase):
    def test_task_names_are_unique(self):
        names = [t.name for t in TASKS]
        self.assertEqual(len(names), len(set(names)))

    def test_checks_fail_on_untouched_project(self):
        # 아무것도 안 했는데 통과하는 평가는 평가가 아니다.
        for task in TASKS:
            with tempfile.TemporaryDirectory() as root:
                for rel, content in task.files.items():
                    path = os.path.join(root, rel)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(content)
                ok, _ = task.check(root)
                self.assertFalse(ok, task.name)

    def test_fix_bug_checks_the_expected_edit_without_executing_source(self):
        task = next(task for task in TASKS if task.name == "fix-bug")
        fixed = "def average(values):\n    return sum(values) / (len(values))\n"
        with tempfile.TemporaryDirectory() as root, patch("evals.tasks.exec", create=True) as execute:
            path = Path(root) / "mathutil.py"
            path.write_text("# fixed\n" + fixed, encoding="utf-8")
            self.assertTrue(task.check(root)[0])
            path.write_text("raise RuntimeError()\n" + fixed, encoding="utf-8")
            self.assertFalse(task.check(root)[0])
            execute.assert_not_called()


class RunEvalTests(unittest.TestCase):
    def test_agent_failure_is_reported_as_failed_task(self):
        with patch("evals.run_evals.run_agent", side_effect=AgentLoopError("boom")):
            ok, detail, _ = run_eval_task(TASKS[0])
        self.assertFalse(ok)
        self.assertIn("boom", detail)

    def test_passing_check_is_reported_and_runs_in_isolated_root(self):
        seen = {}

        def fake_agent(prompt, *, allowed_tools):
            root = os.environ[PROJECT_ROOT_ENV]
            seen["root"] = root
            with open(os.path.join(root, "hello.txt"), "w", encoding="utf-8") as f:
                f.write("안녕하세요")
            return "완료"

        with patch("evals.run_evals.run_agent", side_effect=fake_agent):
            ok, _, _ = run_eval_task(TASKS[0])
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(seen["root"]))  # 임시 폴더는 정리된다

    def test_name_filter(self):
        with patch("evals.run_evals.run_eval_task", return_value=(True, "", 0.0)):
            results = run_evals(["create-file"])
        self.assertEqual([r[0] for r in results], ["create-file"])

    def test_eval_blocks_process_tools_and_auto_verification(self):
        responses = [
            {"tool": "run_command", "args": {"command": "python3 -V"}},
            {"tool": "start_process", "args": {"command": "python3 -V"}},
            {"tool": "write_file", "args": {"path": "hello.txt", "content": "안녕하세요"}},
            {"final": "완료"},
        ]
        with (
            patch.dict(os.environ, {
                "MOGRID_VERIFY_COMMAND": "python3 -V",
                "MOGRID_AUTO_APPROVE_COMMANDS": "1",
                "MOGRID_MAX_STEPS": "5",
            }),
            patch("agent_loop.loop.call_llm", side_effect=map(json.dumps, responses)) as llm,
            patch("agent_loop.loop.call_tool", wraps=call_tool) as dispatch,
            patch("agent_loop.loop.discover_skills") as discover_skills,
            patch("agent_loop.loop.detect_verify_command") as detect_verify,
        ):
            ok, _, _ = run_eval_task(TASKS[0])

        self.assertTrue(ok)
        dispatch.assert_called_once_with("write_file", responses[2]["args"])
        discover_skills.assert_not_called()
        detect_verify.assert_not_called()
        first_prompt = llm.call_args_list[0].args[0]
        for name in ("run_command", "start_process", "load_skill"):
            self.assertNotIn(name, first_prompt)
        self.assertIn("사용할 수 없는 tool입니다", llm.call_args_list[1].args[0])
