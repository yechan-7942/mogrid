import json
import os
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.loop import (
    STUCK_ABORT_THRESHOLD,
    AgentLoopError,
    add_edit_mismatch_context,
    add_not_found_hint,
    duplicate_call_reason,
    build_system_prompt,
    claims_unverified_file_action,
    extract_json,
    MAX_STEPS,
    requires_confirmation,
    resolve_max_steps,
    run_agent,
)
from router.fallback import AllProvidersFailedError
from tools.registry import ToolError
from tools.sandbox import PROJECT_ROOT_ENV
from tools.task_tracker import render_task_list


class BuildSystemPromptSkillsTests(unittest.TestCase):
    def test_no_skills_omits_section_and_load_skill_tool(self):
        # 스킬이 없는데 load_skill을 광고하면 약한 모델이 헛스텝을 쓴다.
        prompt = build_system_prompt("")
        self.assertNotIn("사용 가능한 스킬", prompt)
        self.assertNotIn("load_skill", prompt)

    def test_skill_index_is_included_with_load_skill_tool(self):
        prompt = build_system_prompt("- run-tests: 테스트를 실행하는 절차")
        self.assertIn("사용 가능한 스킬", prompt)
        self.assertIn("run-tests", prompt)
        self.assertIn("load_skill", prompt)


class ExtractJsonTests(unittest.TestCase):
    def test_parses_plain_json(self):
        self.assertEqual(extract_json('{"final": "답"}'), {"final": "답"})

    def test_parses_json_with_surrounding_text(self):
        text = 'here you go: {"tool": "list_files", "args": {}} thanks'
        self.assertEqual(extract_json(text), {"tool": "list_files", "args": {}})

    def test_no_braces_raises(self):
        with self.assertRaises(AgentLoopError):
            extract_json("설명만 있고 JSON은 없음")

    def test_invalid_json_raises(self):
        with self.assertRaises(AgentLoopError):
            extract_json('{"tool": "list_files", "args": }')

    def test_ignores_trailing_content_after_valid_json(self):
        # Qwen 같은 hybrid-thinking 모델이 JSON 뒤에 </think> 태그나 JSON을 한 번 더
        # 붙여서 반환하는 경우 (실사용 중 재현됨) — 첫 번째 완전한 JSON만 뽑아야 한다.
        text = '{"tool": "list_files", "args": {"path": "."}}\n</think>\n\n{"tool": "list_files", "args": {"path": "."}}'
        self.assertEqual(
            extract_json(text), {"tool": "list_files", "args": {"path": "."}}
        )

    def test_ignores_duplicate_trailing_brace(self):
        text = '{"tool": "read_file", "args": {"path": "calc.py"}}}'
        self.assertEqual(
            extract_json(text), {"tool": "read_file", "args": {"path": "calc.py"}}
        )


class RequiresConfirmationTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._env_patch = patch.dict(os.environ, {PROJECT_ROOT_ENV: self._tmpdir.name})
        self._env_patch.start()

    def tearDown(self):
        self._env_patch.stop()
        self._tmpdir.cleanup()

    def test_run_command_always_requires_confirmation(self):
        reason = requires_confirmation("run_command", {"command": "git push"})
        self.assertIsNotNone(reason)
        self.assertIn("git push", reason)

    @patch("sys.stderr")
    def test_run_command_auto_approved_by_env(self, mock_stderr):
        with patch.dict(os.environ, {"MOGRID_AUTO_APPROVE_COMMANDS": "1"}):
            self.assertIsNone(requires_confirmation("run_command", {"command": "npm test"}))

    def test_auto_approve_commands_env_does_not_skip_overwrite_confirmation(self):
        existing = os.path.join(self._tmpdir.name, "existing.txt")
        open(existing, "w").close()
        with patch.dict(os.environ, {"MOGRID_AUTO_APPROVE_COMMANDS": "1"}):
            self.assertIsNotNone(
                requires_confirmation("write_file", {"path": "existing.txt", "content": "x"})
            )

    def test_write_file_to_new_path_does_not_require_confirmation(self):
        self.assertIsNone(
            requires_confirmation("write_file", {"path": "new.txt", "content": "x"})
        )

    def test_write_file_overwriting_existing_file_requires_confirmation(self):
        existing = os.path.join(self._tmpdir.name, "existing.txt")
        open(existing, "w").close()
        reason = requires_confirmation("write_file", {"path": "existing.txt", "content": "x"})
        self.assertIsNotNone(reason)

    def test_overwrite_confirmation_includes_diff(self):
        existing = os.path.join(self._tmpdir.name, "existing.txt")
        with open(existing, "w", encoding="utf-8") as f:
            f.write("keep\nold line\n")
        reason = requires_confirmation(
            "write_file", {"path": "existing.txt", "content": "keep\nnew line\n"}
        )
        self.assertIn("-old line", reason)
        self.assertIn("+new line", reason)

    def test_overwrite_confirmation_survives_binary_target(self):
        existing = os.path.join(self._tmpdir.name, "bin.dat")
        with open(existing, "wb") as f:
            f.write(b"\xff\xfe\x00")
        reason = requires_confirmation("write_file", {"path": "bin.dat", "content": "x"})
        self.assertIn("기존 파일 덮어쓰기", reason)

    def test_write_file_outside_sandbox_does_not_require_confirmation(self):
        # call_tool 단계에서 어차피 ToolError로 막히므로 확인 단계에서는 그냥 통과시킨다.
        self.assertIsNone(
            requires_confirmation("write_file", {"path": "../escape.txt", "content": "x"})
        )

    def test_other_tools_do_not_require_confirmation(self):
        safe_tools = [
            "edit_file", "append_file", "make_dir", "read_file", "list_files",
            "search_files", "update_task_list", "start_process", "check_process",
            "stop_process",
        ]
        for name in safe_tools:
            self.assertIsNone(requires_confirmation(name, {}))


class ClaimsUnverifiedFileActionTests(unittest.TestCase):
    def test_flags_completion_claim_with_no_tool_calls(self):
        final_text = (
            "가계부 프로그램 생성이 완료되었습니다. `household_account/account_book.py` "
            "파일이 생성되었습니다."
        )
        self.assertTrue(claims_unverified_file_action(final_text, []))

    def test_allows_completion_claim_backed_by_a_tool_call(self):
        final_text = "`account_book.py` 파일이 생성되었습니다."
        history = ["[1] tool=write_file args={'path': 'account_book.py'} -> 저장 완료"]
        self.assertFalse(claims_unverified_file_action(final_text, history))

    def test_allows_answers_without_a_file_path(self):
        self.assertFalse(claims_unverified_file_action("작업이 완료되었습니다.", []))

    def test_allows_answers_that_do_not_claim_completion(self):
        final_text = "`account_book.py`라는 파일은 존재하지 않는 것을 확인했습니다."
        self.assertFalse(claims_unverified_file_action(final_text, []))


class AddNotFoundHintTests(unittest.TestCase):
    def test_appends_hint_when_lookup_tool_reports_not_found(self):
        result = add_not_found_hint("read_file", "에러: 파일을 찾을 수 없습니다: foo.py")
        self.assertIn("search_files", result)

    def test_leaves_other_errors_untouched(self):
        result = "에러: offset은 1 이상이어야 합니다."
        self.assertEqual(add_not_found_hint("read_file", result), result)

    def test_leaves_non_lookup_tools_untouched(self):
        result = "에러: 파일을 찾을 수 없습니다: foo.py"
        self.assertEqual(add_not_found_hint("write_file", result), result)

    def test_leaves_successful_results_untouched(self):
        result = "파일 내용입니다"
        self.assertEqual(add_not_found_hint("read_file", result), result)


class RunAgentConfirmationGatingTests(unittest.TestCase):
    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_denied_confirmation_blocks_tool_and_is_reported_in_history(
        self, mock_call_llm, mock_call_tool
    ):
        mock_call_llm.side_effect = [
            json.dumps({"tool": "run_command", "args": {"command": "git push"}}),
            json.dumps({"final": "취소됨"}),
        ]
        result = run_agent("작업", confirm=lambda reason: False)
        self.assertEqual(result, "취소됨")
        mock_call_tool.assert_not_called()
        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("승인하지 않아", second_prompt)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_approved_confirmation_proceeds_with_tool_call(self, mock_call_llm, mock_call_tool):
        mock_call_llm.side_effect = [
            json.dumps({"tool": "run_command", "args": {"command": "git status"}}),
            json.dumps({"final": "완료"}),
        ]
        mock_call_tool.return_value = "ok"
        result = run_agent("작업", confirm=lambda reason: True)
        self.assertEqual(result, "완료")
        mock_call_tool.assert_called_once_with("run_command", {"command": "git status"})

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_no_confirm_callback_means_no_gating(self, mock_call_llm, mock_call_tool):
        mock_call_llm.side_effect = [
            json.dumps({"tool": "run_command", "args": {"command": "git status"}}),
            json.dumps({"final": "완료"}),
        ]
        mock_call_tool.return_value = "ok"
        result = run_agent("작업")
        self.assertEqual(result, "완료")
        mock_call_tool.assert_called_once()


class RunAgentTests(unittest.TestCase):
    @patch("agent_loop.loop.call_llm")
    def test_immediate_final_answer(self, mock_call_llm):
        mock_call_llm.return_value = json.dumps({"final": "정답입니다"})
        self.assertEqual(run_agent("아무 작업"), "정답입니다")
        self.assertEqual(mock_call_llm.call_count, 1)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_tool_call_then_final(self, mock_call_llm, mock_call_tool):
        mock_call_llm.side_effect = [
            json.dumps({"tool": "list_files", "args": {"path": "."}}),
            json.dumps({"final": "완료"}),
        ]
        mock_call_tool.return_value = "a.txt\nb.txt"

        result = run_agent("파일 목록 확인")

        self.assertEqual(result, "완료")
        mock_call_tool.assert_called_once_with("list_files", {"path": "."})
        self.assertEqual(mock_call_llm.call_count, 2)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_tool_error_is_reported_back_to_model_not_raised(self, mock_call_llm, mock_call_tool):
        mock_call_llm.side_effect = [
            json.dumps({"tool": "read_file", "args": {"path": "no-such.txt"}}),
            json.dumps({"final": "파일이 없다고 확인했습니다"}),
        ]
        mock_call_tool.side_effect = ToolError("파일을 찾을 수 없습니다: no-such.txt")

        result = run_agent("파일 읽기 시도")

        self.assertEqual(result, "파일이 없다고 확인했습니다")
        # 두 번째 프롬프트에 에러 내용이 기록으로 전달됐는지 확인
        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("에러", second_prompt)
        self.assertIn("파일을 찾을 수 없습니다", second_prompt)
        # 경로를 잘못 추측했을 때 또 추측하는 대신 search_files를 쓰라는 힌트가
        # 붙어서 다음 프롬프트로 전달되는지 확인 (간접 표현 작업 지시 처리 개선)
        self.assertIn("search_files", second_prompt)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_guessed_path_failure_nudges_model_to_search_files(
        self, mock_call_llm, mock_call_tool
    ):
        # 함수/파일 이름을 직접 언급하지 않는 간접적인 지시("시스템 프롬프트를 만드는
        # 함수를 찾아줘")에 약한 모델이 엉뚱한 경로를 추측했다가 실패하는 상황을 재현.
        # search_files 힌트를 본 모델이 다음 스텝에서 search_files로 전환하는지 확인.
        mock_call_llm.side_effect = [
            json.dumps({"tool": "read_file", "args": {"path": "prompt.py"}}),
            json.dumps({"tool": "search_files", "args": {"keyword": "system_prompt"}}),
            json.dumps({"final": "agent_loop/loop.py의 build_system_prompt에 있습니다"}),
        ]
        mock_call_tool.side_effect = [
            ToolError("파일을 찾을 수 없습니다: prompt.py"),
            "agent_loop/loop.py:70: def build_system_prompt() -> str:",
        ]

        result = run_agent("시스템 프롬프트를 만드는 함수를 찾아줘")

        self.assertEqual(result, "agent_loop/loop.py의 build_system_prompt에 있습니다")
        self.assertEqual(
            [call.args[0] for call in mock_call_tool.call_args_list],
            ["read_file", "search_files"],
        )

    @patch("agent_loop.loop.call_llm")
    def test_exceeds_max_steps_raises(self, mock_call_llm):
        mock_call_llm.return_value = json.dumps({"tool": "list_files", "args": {}})
        with patch("agent_loop.loop.call_tool", return_value="ok"):
            with self.assertRaises(AgentLoopError):
                run_agent("끝나지 않는 작업", max_steps=2)
        self.assertEqual(mock_call_llm.call_count, 2)

    @patch("agent_loop.loop.call_llm")
    def test_max_steps_env_overrides_default(self, mock_call_llm):
        mock_call_llm.return_value = json.dumps({"tool": "list_files", "args": {}})
        with patch.dict(os.environ, {"MOGRID_MAX_STEPS": "3"}):
            with patch("agent_loop.loop.call_tool", return_value="ok"):
                with self.assertRaises(AgentLoopError):
                    run_agent("끝나지 않는 작업")
        self.assertEqual(mock_call_llm.call_count, 3)

    def test_invalid_max_steps_env_falls_back_to_default(self):
        for raw in ("abc", "0", "-5"):
            with patch.dict(os.environ, {"MOGRID_MAX_STEPS": raw}), patch("sys.stderr"):
                self.assertEqual(resolve_max_steps(), MAX_STEPS)

    def test_max_steps_default_when_env_unset(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MOGRID_MAX_STEPS", None)
            self.assertEqual(resolve_max_steps(), MAX_STEPS)

    @patch("agent_loop.loop.call_llm")
    def test_response_without_tool_or_final_is_recoverable(self, mock_call_llm):
        mock_call_llm.side_effect = [
            json.dumps({"unexpected": "shape"}),
            json.dumps({"final": "복구됨"}),
        ]
        result = run_agent("아무 작업")
        self.assertEqual(result, "복구됨")
        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("에러", second_prompt)

    @patch("agent_loop.loop.call_llm")
    def test_persistent_missing_tool_or_final_eventually_raises(self, mock_call_llm):
        mock_call_llm.return_value = json.dumps({"unexpected": "shape"})
        with self.assertRaises(AgentLoopError):
            run_agent("아무 작업", max_steps=2)
        self.assertEqual(mock_call_llm.call_count, 2)

    @patch("agent_loop.loop.call_llm")
    def test_malformed_json_response_is_recoverable(self, mock_call_llm):
        mock_call_llm.side_effect = [
            "이건 JSON이 아니라 그냥 텍스트",
            json.dumps({"final": "복구됨"}),
        ]
        result = run_agent("아무 작업")
        self.assertEqual(result, "복구됨")
        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("올바른 JSON이 아니었다", second_prompt)

    @patch("agent_loop.loop.call_llm")
    def test_persistent_malformed_json_eventually_raises(self, mock_call_llm):
        mock_call_llm.return_value = "계속 JSON이 아님"
        with self.assertRaises(AgentLoopError):
            run_agent("아무 작업", max_steps=2)
        self.assertEqual(mock_call_llm.call_count, 2)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_final_claiming_file_creation_without_tool_call_is_rejected(
        self, mock_call_llm, mock_call_tool
    ):
        # 실사용 중 재현된 버그: 모델이 write_file을 호출하지 않고 "파일을 만들었다"고
        # 말로만 답변함 — 재시도를 요구해서 실제로 write_file을 호출하게 만들어야 한다.
        mock_call_llm.side_effect = [
            json.dumps({"final": "`account_book.py` 파일이 생성되었습니다."}),
            json.dumps(
                {"tool": "write_file", "args": {"path": "account_book.py", "content": "x"}}
            ),
            json.dumps({"final": "`account_book.py` 파일이 생성되었습니다."}),
        ]
        mock_call_tool.return_value = "저장 완료"

        result = run_agent("가계부 만들어줘")

        self.assertEqual(result, "`account_book.py` 파일이 생성되었습니다.")
        mock_call_tool.assert_called_once_with(
            "write_file", {"path": "account_book.py", "content": "x"}
        )
        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("호출하지 않았는데 파일을", second_prompt)

    @patch("agent_loop.loop.call_llm")
    def test_task_list_rendered_into_next_prompt(self, mock_call_llm):
        mock_call_llm.side_effect = [
            json.dumps(
                {
                    "tool": "update_task_list",
                    "args": {"tasks": [{"content": "첫 하위 작업", "status": "in_progress"}]},
                }
            ),
            json.dumps({"final": "완료"}),
        ]

        run_agent("여러 단계짜리 작업")

        second_prompt = mock_call_llm.call_args_list[1].args[0]
        self.assertIn("첫 하위 작업", second_prompt)

    @patch("agent_loop.loop.call_llm")
    def test_task_list_reset_between_separate_runs(self, mock_call_llm):
        from tools.task_tracker import update_task_list

        update_task_list([{"content": "이전 작업 잔재", "status": "pending"}])
        mock_call_llm.return_value = json.dumps({"final": "완료"})

        run_agent("새 작업")

        self.assertNotIn("이전 작업 잔재", render_task_list())

    @patch("agent_loop.loop.call_llm")
    def test_all_providers_failed_raises_agent_loop_error_immediately(self, mock_call_llm):
        # 모든 provider가 실패하면 재시도해도 나아질 여지가 없으므로, history에 남겨
        # 스텝을 반복하지 말고 즉시 AgentLoopError로 보고해야 한다 (main.py가 잡을 수 있게).
        mock_call_llm.side_effect = AllProvidersFailedError("모든 provider가 실패했습니다.")
        with self.assertRaises(AgentLoopError):
            run_agent("아무 작업", max_steps=10)
        self.assertEqual(mock_call_llm.call_count, 1)

    @patch("agent_loop.loop.call_llm")
    def test_session_history_included_in_prompt(self, mock_call_llm):
        mock_call_llm.return_value = json.dumps({"final": "정답"})
        run_agent("작업", session_history=["작업: 이전 작업\n결과: 이전 결과"])
        prompt = mock_call_llm.call_args.args[0]
        self.assertIn("이전 작업", prompt)
        self.assertIn("이전 결과", prompt)

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_in_task_history_is_capped_to_recent_entries(self, mock_call_llm, mock_call_tool):
        # MAX_STEPS를 올리면서 history도 같이 캡을 씌웠으므로, 오래된 스텝은
        # 프롬프트에서 빠지고 최근 스텝만 남는지 확인한다.
        with patch("agent_loop.loop.MAX_HISTORY_ENTRIES", 2):
            mock_call_llm.side_effect = [
                json.dumps({"tool": "list_files", "args": {"path": "1"}}),
                json.dumps({"tool": "list_files", "args": {"path": "2"}}),
                json.dumps({"tool": "list_files", "args": {"path": "3"}}),
                json.dumps({"final": "완료"}),
            ]
            mock_call_tool.return_value = "ok"

            run_agent("여러 스텝 작업", max_steps=10)

            last_prompt = mock_call_llm.call_args.args[0]
            self.assertNotIn("'path': '1'", last_prompt)
            self.assertIn("'path': '3'", last_prompt)


if __name__ == "__main__":
    unittest.main()


class AddEditMismatchContextTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {PROJECT_ROOT_ENV: self._tmpdir.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmpdir.cleanup()

    def _write(self, name, content):
        with open(os.path.join(self._tmpdir.name, name), "w", encoding="utf-8") as f:
            f.write(content)

    def test_appends_current_file_content_on_mismatch(self):
        self._write("a.py", "real content\n")
        result = add_edit_mismatch_context(
            "edit_file", {"path": "a.py"}, "에러: old_string을 파일에서 찾을 수 없습니다: a.py"
        )
        self.assertIn("real content", result)

    def test_long_file_is_truncated_with_notice(self):
        self._write("big.txt", "x" * 10000)
        result = add_edit_mismatch_context(
            "edit_file", {"path": "big.txt"}, "에러: old_string을 파일에서 찾을 수 없습니다: big.txt"
        )
        self.assertLess(len(result), 3000)
        self.assertIn("offset/limit", result)

    def test_other_errors_and_tools_are_untouched(self):
        self._write("a.py", "x")
        for tool, text in [
            ("edit_file", "에러: old_string이 파일 안에 2번 등장합니다"),
            ("read_file", "에러: old_string을 파일에서 찾을 수 없습니다"),
        ]:
            self.assertEqual(add_edit_mismatch_context(tool, {"path": "a.py"}, text), text)

    def test_unreadable_file_keeps_original_error(self):
        text = "에러: old_string을 파일에서 찾을 수 없습니다: gone.py"
        self.assertEqual(add_edit_mismatch_context("edit_file", {"path": "gone.py"}, text), text)


class DuplicateCallReasonTests(unittest.TestCase):
    def test_readonly_tool_identical_to_last_call_is_blocked(self):
        key = ("read_file", '{"path": "a.py"}')
        self.assertIsNotNone(duplicate_call_reason("read_file", {"path": "a.py"}, key, set()))

    def test_readonly_tool_with_different_last_call_is_allowed(self):
        key = ("read_file", '{"path": "b.py"}')
        self.assertIsNone(duplicate_call_reason("read_file", {"path": "a.py"}, key, set()))

    def test_previously_failed_call_is_blocked(self):
        key = ("edit_file", '{"new_string": "b", "old_string": "a", "path": "x"}')
        args = {"path": "x", "old_string": "a", "new_string": "b"}
        self.assertIsNotNone(duplicate_call_reason("edit_file", args, None, {key}))

    def test_commands_and_polling_are_never_blocked(self):
        for tool in ("run_command", "check_process"):
            args = {"command": "pytest"}
            key = (tool, '{"command": "pytest"}')
            self.assertIsNone(duplicate_call_reason(tool, args, key, {key}))


class RunAgentStuckRecoveryTests(unittest.TestCase):
    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_identical_readonly_call_is_not_executed_twice(self, mock_call_llm, mock_call_tool):
        call = json.dumps({"tool": "list_files", "args": {"path": "."}})
        mock_call_llm.side_effect = [call, call, json.dumps({"final": "끝"})]
        mock_call_tool.return_value = "a.txt"
        self.assertEqual(run_agent("작업"), "끝")
        mock_call_tool.assert_called_once()
        self.assertIn("똑같은 호출", mock_call_llm.call_args_list[2].args[0])

    @patch("agent_loop.loop.call_llm")
    def test_endless_invalid_json_aborts_early(self, mock_call_llm):
        mock_call_llm.return_value = "JSON이 아닌 응답"
        with self.assertRaises(AgentLoopError) as ctx:
            run_agent("작업", max_steps=50)
        self.assertEqual(mock_call_llm.call_count, STUCK_ABORT_THRESHOLD)
        self.assertIn("연속", str(ctx.exception))

    @patch("agent_loop.loop.call_llm")
    def test_nudge_appears_after_three_failures(self, mock_call_llm):
        mock_call_llm.side_effect = ["x", "x", "x", json.dumps({"final": "보고"})]
        run_agent("작업")
        self.assertIn("연속으로 3번 실패", mock_call_llm.call_args_list[3].args[0])

    @patch("agent_loop.loop.call_tool")
    @patch("agent_loop.loop.call_llm")
    def test_success_resets_failure_streak(self, mock_call_llm, mock_call_tool):
        mock_call_llm.side_effect = (
            ["x"] * 2
            + [json.dumps({"tool": "make_dir", "args": {"path": "d"}})]
            + ["x"] * 2
            + [json.dumps({"final": "끝"})]
        )
        mock_call_tool.return_value = "ok"
        self.assertEqual(run_agent("작업"), "끝")
