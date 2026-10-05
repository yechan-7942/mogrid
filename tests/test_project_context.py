import os
import tempfile
import unittest
from unittest.mock import patch

from agent_loop.loop import build_system_prompt
from agent_loop.project_context import CONTEXT_FILE_NAME, MAX_CONTEXT_CHARS, load_project_context
from tools.sandbox import PROJECT_ROOT_ENV


class LoadProjectContextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = patch.dict(os.environ, {PROJECT_ROOT_ENV: self._tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _write(self, text):
        with open(os.path.join(self._tmp.name, CONTEXT_FILE_NAME), "w", encoding="utf-8") as f:
            f.write(text)

    def test_missing_file(self):
        self.assertEqual(load_project_context(), ("", False))

    def test_reads_and_strips(self):
        self._write("\n테스트는 pytest로\n\n")
        self.assertEqual(load_project_context(), ("테스트는 pytest로", False))

    def test_oversized_file_is_cut_and_flagged(self):
        self._write("가" * (MAX_CONTEXT_CHARS + 500))
        text, truncated = load_project_context()
        self.assertEqual(len(text), MAX_CONTEXT_CHARS)
        self.assertTrue(truncated)

    def test_non_utf8_file_is_ignored(self):
        with open(os.path.join(self._tmp.name, CONTEXT_FILE_NAME), "wb") as f:
            f.write(b"\xff\xfe\x00")
        self.assertEqual(load_project_context(), ("", False))


class PromptInjectionTests(unittest.TestCase):
    def test_context_is_in_prompt_and_marked_non_authoritative(self):
        prompt = build_system_prompt("", "항상 타입힌트를 써라")
        self.assertIn("항상 타입힌트를 써라", prompt)
        self.assertIn("우선하지 않는다", prompt)

    def test_no_context_adds_nothing(self):
        self.assertNotIn("프로젝트의 지침", build_system_prompt(""))
