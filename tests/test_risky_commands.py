import os
import unittest
from unittest.mock import patch

from agent_loop.loop import AUTO_APPROVE_COMMANDS_ENV, requires_confirmation
from tools.risky_commands import risky_reason


class RiskyReasonTests(unittest.TestCase):
    def test_destructive_commands_are_flagged(self):
        for command in [
            "git push --force origin main",
            "git push -f",
            "git push origin +main",
            "git push origin --delete old-branch",
            "git reset --hard HEAD~1",
            "git clean -fd",
            "git checkout -- .",
            "git restore .",
            "git branch -D feature",
            "git stash drop",
            "docker rm -f web",
            "docker system prune -af",
            "docker compose down -v",
            "pip uninstall requests",
            "python3 -m pip uninstall requests",
            "npm publish",
            "curl -X POST https://example.com/api",
            "curl -d 'a=1' https://example.com",
        ]:
            self.assertIsNotNone(risky_reason(command), command)

    def test_ordinary_commands_are_not_flagged(self):
        for command in [
            "git status",
            "git push",
            "git push -u origin main",
            "git checkout main",
            "git branch -d merged",
            "git clean -n",
            "git reset HEAD file.py",
            "docker ps -a",
            "docker run --rm alpine echo hi",
            "docker build -t app .",
            "pip install requests",
            "npm install express",
            "npm test",
            "curl https://example.com",
            "curl -X GET https://example.com",
            "pytest -q",
            "",
        ]:
            self.assertIsNone(risky_reason(command), command)

    def test_unparseable_command_is_not_flagged(self):
        self.assertIsNone(risky_reason("git commit -m 'unterminated"))


class RiskyConfirmationTests(unittest.TestCase):
    def test_warning_is_included_in_reason(self):
        reason = requires_confirmation("run_command", {"command": "git reset --hard"})
        self.assertIn("위험", reason)
        self.assertIn("git reset --hard", reason)

    def test_auto_approve_still_asks_for_risky_command(self):
        with patch.dict(os.environ, {AUTO_APPROVE_COMMANDS_ENV: "1"}):
            self.assertIsNotNone(requires_confirmation("run_command", {"command": "git push --force"}))

    def test_auto_approve_skips_ordinary_command(self):
        with patch.dict(os.environ, {AUTO_APPROVE_COMMANDS_ENV: "1"}):
            with patch("sys.stderr"):
                self.assertIsNone(requires_confirmation("run_command", {"command": "npm test"}))

    def test_non_string_command_does_not_crash(self):
        self.assertIsNotNone(requires_confirmation("run_command", {"command": ["git", "status"]}))
