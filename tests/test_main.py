import os
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.session import (
    MAX_ENTRY_CHARS,
    MAX_SESSION_ENTRIES,
    PROMPT_MAX_ENTRY_CHARS,
    PROMPT_RECENT_ENTRIES,
)
from agent_loop.summarizer import SUMMARY_PREFIX
from main import (
    PROVIDER_SETUP,
    interactive_confirm,
    one_shot_confirm,
    read_line,
    run_check_models,
    run_setup,
    run_status,
    run_subcommand,
    run_task,
    summarize_session_if_needed,
)
from router.fallback import AllProvidersFailedError
from router.usage import UsageError


class RunSetupTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.env_path = os.path.join(self._tmpdir.name, ".env")
        open(self.env_path, "a", encoding="utf-8").close()

        self._find_dotenv_patch = patch("main.find_dotenv", return_value=self.env_path)
        self._find_dotenv_patch.start()
        self._load_dotenv_patch = patch("main.load_dotenv")
        self._load_dotenv_patch.start()
        self._webbrowser_patch = patch("main.webbrowser.open", return_value=True)
        self.mock_webbrowser = self._webbrowser_patch.start()

        self._env_patch = patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        for env_var, _, _ in PROVIDER_SETUP:
            os.environ.pop(env_var, None)

    def tearDown(self):
        self._find_dotenv_patch.stop()
        self._load_dotenv_patch.stop()
        self._webbrowser_patch.stop()
        self._env_patch.stop()
        self._tmpdir.cleanup()

    @patch("main.set_key")
    @patch("main.getpass", return_value="")
    @patch("main.input", return_value="")
    def test_blank_input_skips_every_provider(self, mock_input, mock_getpass, mock_set_key):
        run_setup()
        mock_set_key.assert_not_called()

    @patch("main.set_key")
    @patch("main.getpass")
    @patch("main.input", return_value="")
    def test_saves_key_when_provided(self, mock_input, mock_getpass, mock_set_key):
        mock_getpass.side_effect = ["key-groq", "", "", "", ""]
        run_setup()
        mock_set_key.assert_called_once_with(self.env_path, "GROQ_API_KEY", "key-groq")
        self.assertEqual(os.environ["GROQ_API_KEY"], "key-groq")

    @patch("main.set_key")
    @patch("main.getpass", return_value="")
    @patch("main.input", return_value="")
    def test_does_not_ask_to_overwrite_when_key_absent(self, mock_input, mock_getpass, mock_set_key):
        run_setup()
        mock_input.assert_not_called()

    @patch("main.set_key")
    @patch("main.getpass", return_value="")
    @patch("main.input", return_value="n")
    def test_declining_overwrite_skips_provider(self, mock_input, mock_getpass, mock_set_key):
        os.environ["GROQ_API_KEY"] = "existing"
        run_setup()
        mock_set_key.assert_not_called()
        self.assertEqual(mock_getpass.call_count, len(PROVIDER_SETUP) - 1)

    @patch("main.set_key")
    @patch("main.getpass", return_value="new-key")
    @patch("main.input", return_value="y")
    def test_confirming_overwrite_replaces_key(self, mock_input, mock_getpass, mock_set_key):
        os.environ["GROQ_API_KEY"] = "existing"
        run_setup()
        mock_set_key.assert_any_call(self.env_path, "GROQ_API_KEY", "new-key")

    @patch("main.set_key")
    @patch("main.getpass", return_value="")
    @patch("main.input", return_value="")
    def test_opens_browser_for_every_provider_url(self, mock_input, mock_getpass, mock_set_key):
        run_setup()
        expected_urls = [url for _, _, url in PROVIDER_SETUP]
        actual_urls = [c.args[0] for c in self.mock_webbrowser.call_args_list]
        self.assertEqual(actual_urls, expected_urls)

    @patch("main.set_key")
    @patch("main.getpass", return_value="key-value")
    @patch("main.input", return_value="")
    def test_saved_key_never_printed_to_stdout(self, mock_input, mock_getpass, mock_set_key):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            run_setup()
        self.assertNotIn("key-value", buf.getvalue())


class RunCheckModelsTests(unittest.TestCase):
    @patch("main.run_all_checks")
    def test_all_ok_returns_zero(self, mock_run_all_checks):
        mock_run_all_checks.return_value = [
            ("Groq", "ok", "모델 사용 가능"),
            ("Ollama", "skipped", "연결 불가"),
        ]
        self.assertEqual(run_check_models(), 0)

    @patch("main.run_all_checks")
    def test_missing_model_returns_nonzero(self, mock_run_all_checks):
        mock_run_all_checks.return_value = [("Groq", "missing", "모델이 사라짐")]
        self.assertEqual(run_check_models(), 1)

    @patch("main.run_all_checks")
    def test_error_returns_nonzero(self, mock_run_all_checks):
        mock_run_all_checks.return_value = [("Groq", "error", "조회 실패")]
        self.assertEqual(run_check_models(), 1)


class RunStatusTests(unittest.TestCase):
    @patch("main.load_usage")
    def test_reading_error_returns_nonzero(self, mock_load_usage):
        mock_load_usage.side_effect = UsageError("읽기 실패")
        self.assertEqual(run_status(), 1)

    @patch("main.load_usage")
    def test_no_usage_yet_returns_zero(self, mock_load_usage):
        mock_load_usage.return_value = {}
        self.assertEqual(run_status(), 0)

    @patch("main.load_usage")
    def test_provider_with_usage_is_shown(self, mock_load_usage):
        import io
        from contextlib import redirect_stdout

        mock_load_usage.return_value = {
            "groq": {
                "total_success": 3,
                "total_fail": 1,
                "today_success": 2,
                "today_fail": 0,
                "last_used": "2026-09-22T10:00:00",
                "last_error": "일부러 실패",
            }
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(run_status(), 0)
        output = buf.getvalue()
        self.assertIn("Groq", output)
        self.assertIn("3", output)
        self.assertIn("일부러 실패", output)
        # last_failed 필드가 생기기 전의 옛 기록
        self.assertIn("시각 미기록", output)

    def _status_output(self, record):
        import io
        from contextlib import redirect_stdout

        base = {"total_success": 1, "total_fail": 1, "today_success": 0, "today_fail": 0}
        buf = io.StringIO()
        with patch("main.load_usage", return_value={"nvidia": {**base, **record}}), redirect_stdout(buf):
            run_status()
        return buf.getvalue()

    def test_failure_followed_by_success_is_marked_resolved(self):
        output = self._status_output(
            {"last_used": "2026-09-28T11:24:54", "last_failed": "2026-09-20T09:00:00", "last_error": "키 없음"}
        )
        self.assertIn("2026-09-20T09:00:00, 이후 정상 호출됨", output)

    def test_failure_after_last_success_is_not_marked_resolved(self):
        output = self._status_output(
            {"last_used": "2026-09-20T09:00:00", "last_failed": "2026-09-28T11:24:54", "last_error": "키 없음"}
        )
        self.assertIn("2026-09-28T11:24:54", output)
        self.assertNotIn("이후 정상 호출됨", output)


class InteractiveConfirmTests(unittest.TestCase):
    @patch("main.input", return_value="y")
    def test_yes_returns_true(self, mock_input):
        self.assertTrue(interactive_confirm("위험한 작업"))

    @patch("main.input", return_value="n")
    def test_no_returns_false(self, mock_input):
        self.assertFalse(interactive_confirm("위험한 작업"))

    @patch("main.input", return_value="")
    def test_blank_returns_false(self, mock_input):
        self.assertFalse(interactive_confirm("위험한 작업"))


class ReadLineTests(unittest.TestCase):
    @patch("sys.stderr")
    @patch(
        "main.input",
        side_effect=[UnicodeDecodeError("utf-8", b"\xec\xa7", 0, 2, "invalid continuation byte"), "작업"],
    )
    def test_invalid_utf8_reprompts_instead_of_crashing(self, mock_input, mock_stderr):
        self.assertEqual(read_line("작업 > "), "작업")
        self.assertEqual(mock_input.call_count, 2)


class OneShotConfirmTests(unittest.TestCase):
    def test_auto_approve_true_always_allows(self):
        confirm = one_shot_confirm(True)
        self.assertTrue(confirm("위험한 작업"))

    def test_auto_approve_false_always_blocks(self):
        confirm = one_shot_confirm(False)
        self.assertFalse(confirm("위험한 작업"))


class RunTaskSessionCapTests(unittest.TestCase):
    @patch("main.print_no_key_hint_if_needed")
    @patch("main.run_agent", return_value="완료")
    def _run(self, session_history, mock_run_agent, mock_hint):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            run_task("작업", session_history)
        return mock_run_agent.call_args.kwargs["session_history"]

    def test_passes_prompt_capped_copy_to_agent(self):
        entries = ["x" * MAX_ENTRY_CHARS for _ in range(MAX_SESSION_ENTRIES)]
        passed = self._run(entries)
        for entry in passed[:-PROMPT_RECENT_ENTRIES]:
            self.assertLess(len(entry), PROMPT_MAX_ENTRY_CHARS)

    def test_caller_session_history_is_left_intact(self):
        entries = ["x" * MAX_ENTRY_CHARS for _ in range(MAX_SESSION_ENTRIES)]
        self._run(entries)
        self.assertTrue(all(len(entry) == MAX_ENTRY_CHARS for entry in entries))


class SummarizeSessionIfNeededTests(unittest.TestCase):
    def test_under_cap_returns_unchanged(self):
        entries = [f"entry-{i}" for i in range(MAX_SESSION_ENTRIES - 1)]
        self.assertEqual(summarize_session_if_needed(entries), entries)

    @patch("main.summarize_entries")
    def test_over_cap_summarizes_oldest_and_keeps_recent(self, mock_summarize):
        mock_summarize.return_value = "요약 결과"
        entries = [f"entry-{i}" for i in range(MAX_SESSION_ENTRIES + 1)]

        result = summarize_session_if_needed(entries)

        self.assertEqual(len(result), MAX_SESSION_ENTRIES)
        self.assertEqual(result[0], f"{SUMMARY_PREFIX}요약 결과")
        self.assertEqual(result[1:], entries[-(MAX_SESSION_ENTRIES - 1):])
        # 넘친 만큼(가장 오래된 것들)만 요약 대상으로 넘겼는지 확인
        summarized_entries = mock_summarize.call_args.args[0]
        self.assertEqual(summarized_entries, entries[: -(MAX_SESSION_ENTRIES - 1)])

    @patch("main.summarize_entries")
    def test_summarization_failure_falls_back_to_plain_trim(self, mock_summarize):
        mock_summarize.side_effect = AllProvidersFailedError("모든 provider가 실패했습니다.")
        entries = [f"entry-{i}" for i in range(MAX_SESSION_ENTRIES + 3)]

        result = summarize_session_if_needed(entries)

        self.assertEqual(len(result), MAX_SESSION_ENTRIES)
        self.assertEqual(result, entries[-MAX_SESSION_ENTRIES:])
        for entry in result:
            self.assertFalse(entry.startswith(SUMMARY_PREFIX))


class RunSubcommandTest(unittest.TestCase):
    def test_returns_none_for_plain_task_or_empty(self):
        self.assertIsNone(run_subcommand([]))
        self.assertIsNone(run_subcommand(["README 고쳐줘"]))
        self.assertIsNone(run_subcommand(["--yes"]))

    def test_dispatches_status_and_returns_its_exit_code(self):
        with patch("main.run_status", return_value=3) as mock_status:
            self.assertEqual(run_subcommand(["status"]), 3)
        mock_status.assert_called_once_with()

    def test_skills_new_gets_remaining_args(self):
        with patch("main.run_skills_new", return_value=0) as mock_new:
            self.assertEqual(run_subcommand(["skills", "new", "foo", "--global"]), 0)
        mock_new.assert_called_once_with(["foo", "--global"])

    def test_plain_skills_lists(self):
        with patch("main.run_skills", return_value=0) as mock_skills:
            self.assertEqual(run_subcommand(["skills"]), 0)
        mock_skills.assert_called_once_with()

    def test_eval_and_sessions_receive_args(self):
        with patch("main.run_eval", return_value=0) as mock_eval:
            run_subcommand(["eval", "fix-bug"])
        mock_eval.assert_called_once_with(["fix-bug"])
        with patch("main.run_sessions", return_value=0) as mock_sessions:
            run_subcommand(["sessions", "delete", "x"])
        mock_sessions.assert_called_once_with(["delete", "x"])


if __name__ == "__main__":
    unittest.main()
