import os
import tempfile
import unittest
from unittest.mock import patch

import tools.undo as undo
from tools.diff_preview import MAX_DIFF_LINES, render_diff
from tools.registry import call_tool
from tools.sandbox import PROJECT_ROOT_ENV
from tools.file_tools import ToolError


class UndoTestCase(unittest.TestCase):
    def setUp(self):
        self._project = tempfile.TemporaryDirectory()
        self._undo_dir = tempfile.TemporaryDirectory()
        self.tmp = self._project.name
        self._patches = [
            patch.dict(os.environ, {PROJECT_ROOT_ENV: self.tmp}),
            patch.object(undo, "UNDO_DIR", self._undo_dir.name),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        undo.end_run()
        for p in self._patches:
            p.stop()
        self._project.cleanup()
        self._undo_dir.cleanup()

    def path(self, name):
        return os.path.join(self.tmp, name)

    def write(self, name, content):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(content)

    def read(self, name):
        with open(self.path(name), "r", encoding="utf-8") as f:
            return f.read()


class SnapshotTests(UndoTestCase):
    def test_no_active_run_does_nothing(self):
        self.write("a.txt", "원본")
        call_tool("write_file", {"path": "a.txt", "content": "변경"})
        self.assertEqual(undo.list_runs(), [])

    def test_read_only_run_leaves_no_backup(self):
        self.write("a.txt", "원본")
        undo.begin_run()
        call_tool("read_file", {"path": "a.txt"})
        self.assertEqual(undo.list_runs(), [])


class UndoLastRunTests(UndoTestCase):
    def test_restores_overwritten_file(self):
        self.write("a.txt", "원본")
        undo.begin_run()
        call_tool("write_file", {"path": "a.txt", "content": "변경"})
        undo.end_run()
        undo.undo_last_run()
        self.assertEqual(self.read("a.txt"), "원본")

    def test_restores_to_state_before_first_change_when_edited_many_times(self):
        self.write("a.txt", "v0")
        undo.begin_run()
        call_tool("edit_file", {"path": "a.txt", "old_string": "v0", "new_string": "v1"})
        call_tool("append_file", {"path": "a.txt", "content": "+추가"})
        call_tool("write_file", {"path": "a.txt", "content": "v3"})
        undo.end_run()
        undo.undo_last_run()
        self.assertEqual(self.read("a.txt"), "v0")

    def test_deletes_file_created_during_run(self):
        undo.begin_run()
        call_tool("write_file", {"path": "new.txt", "content": "신규"})
        undo.end_run()
        report = undo.undo_last_run()
        self.assertFalse(os.path.exists(self.path("new.txt")))
        self.assertTrue(any("new.txt" in line for line in report))

    def test_only_most_recent_run_is_undone(self):
        self.write("a.txt", "v0")
        undo.begin_run()
        call_tool("write_file", {"path": "a.txt", "content": "v1"})
        undo.end_run()
        undo.begin_run()
        call_tool("write_file", {"path": "a.txt", "content": "v2"})
        undo.end_run()
        undo.undo_last_run()
        self.assertEqual(self.read("a.txt"), "v1")
        undo.undo_last_run()
        self.assertEqual(self.read("a.txt"), "v0")

    def test_run_record_is_consumed_after_undo(self):
        undo.begin_run()
        call_tool("write_file", {"path": "x.txt", "content": "1"})
        undo.end_run()
        undo.undo_last_run()
        with self.assertRaises(undo.UndoError):
            undo.undo_last_run()

    def test_nothing_to_undo_raises(self):
        with self.assertRaises(undo.UndoError):
            undo.undo_last_run()

    def test_sandbox_escape_is_not_snapshotted(self):
        undo.begin_run()
        with self.assertRaises(ToolError):
            call_tool("write_file", {"path": "../outside.txt", "content": "x"})
        self.assertEqual(undo.list_runs(), [])

    def test_runs_are_pruned_to_limit(self):
        with patch.object(undo, "MAX_UNDO_RUNS", 2):
            for i in range(4):
                undo.begin_run()
                call_tool("write_file", {"path": f"f{i}.txt", "content": "x"})
                undo.end_run()
        self.assertEqual(len(undo.list_runs()), 2)

    def test_backup_failure_blocks_the_write(self):
        self.write("a.txt", "원본")
        undo.begin_run()
        with patch("tools.undo.shutil.copy2", side_effect=OSError("disk full")):
            with self.assertRaises(ToolError):
                call_tool("write_file", {"path": "a.txt", "content": "변경"})
        self.assertEqual(self.read("a.txt"), "원본")


class RenderDiffTests(unittest.TestCase):
    def test_shows_added_and_removed_lines(self):
        diff = render_diff("a\nb\nc", "a\nB\nc", "f.txt")
        self.assertIn("-b", diff)
        self.assertIn("+B", diff)

    def test_identical_content(self):
        self.assertEqual(render_diff("same", "same", "f.txt"), "(내용 변경 없음)")

    def test_long_diff_is_truncated_with_count(self):
        diff = render_diff("", "\n".join(str(i) for i in range(500)), "f.txt")
        self.assertLessEqual(len(diff.splitlines()), MAX_DIFF_LINES + 1)
        self.assertIn("줄 더 있음", diff)
