"""Сквозные тесты: настоящий git, настоящие хуки, настоящая командная строка.

Каждый тест работает во временном репозитории, в который скопированы tools/,
policy.toml и .githooks. Так проверяется весь путь, а не только функции.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _bootstrap import ROOT

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "author@example.com",
    "GIT_COMMITTER_NAME": "Test Author",
    "GIT_COMMITTER_EMAIL": "author@example.com",
}

CLAUDE_TRAILER = "Co-Authored-By: " + "Claude <noreply@" + "anthropic.com>"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


class TempRepoCase(unittest.TestCase):
    """Временный git-репозиторий с копией пайплайна."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        self.git("init", "-q", "-b", "main")
        shutil.copytree(
            ROOT / "tools", self.repo / "tools", ignore=shutil.ignore_patterns("__pycache__", "tests", "README.md")
        )
        shutil.copy(ROOT / "policy.toml", self.repo / "policy.toml")
        shutil.copytree(ROOT / ".githooks", self.repo / ".githooks")

    def git(self, *args, check=True, input_text=None):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=GIT_ENV, capture_output=True, text=True,
            check=check, input=input_text,
        )

    def check(self, *args):
        return subprocess.run(
            [sys.executable, str(self.repo / "tools" / "check"), *args],
            cwd=self.repo, env=GIT_ENV, capture_output=True, text=True,
        )

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def commit(self, message):
        return self.git("commit", "-q", "-m", message, "--no-verify")


class FileChecksCliTests(TempRepoCase):
    def test_staged_env_file_fails_fast(self):
        self.write(".env", "A=1\n")
        self.git("add", ".env")
        result = self.check("fast")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("forbidden-file", result.stderr)

    def test_staged_secret_fails_and_is_not_printed(self):
        self.write("app.txt", f"key = {AWS_KEY}\n")
        self.git("add", "app.txt")
        result = self.check("fast")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("secret:aws-access-key", result.stderr)
        self.assertNotIn(AWS_KEY, result.stderr + result.stdout)

    def test_clean_staged_file_passes(self):
        self.write("ok.txt", "hello\n")
        self.git("add", "ok.txt")
        self.assertEqual(self.check("fast").returncode, 0)

    def test_fast_checks_staged_content_not_worktree(self):
        self.write("a.txt", "clean\n")
        self.git("add", "a.txt")
        self.write("a.txt", f"key = {AWS_KEY}\n")  # плохое изменение не добавлено в индекс
        self.assertEqual(self.check("fast").returncode, 0)

    def test_full_sees_untracked_files(self):
        self.write(".env", "A=1\n")
        result = self.check("full")
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_full_respects_gitignore(self):
        self.write(".gitignore", ".env\n")
        self.write(".env", "A=1\n")
        self.assertEqual(self.check("full").returncode, 0)

    def test_warning_does_not_fail(self):
        self.write("cfg.txt", 'password = "' + "hunter2" * 2 + '"\n')
        result = self.check("full")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARN", result.stderr)


class CommitMessageCliTests(TempRepoCase):
    def message_file(self, text):
        return str(self.write("MSG", text))

    def test_attribution_fails(self):
        result = self.check("commit-msg", self.message_file(f"feat: x\n\n{CLAUDE_TRAILER}\n"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("attribution", result.stderr)

    def test_clean_message_passes(self):
        self.assertEqual(self.check("commit-msg", self.message_file("feat: add x\n")).returncode, 0)

    def test_bad_format_only_warns(self):
        result = self.check("commit-msg", self.message_file("did some things\n"))
        self.assertEqual(result.returncode, 0)
        self.assertIn("WARN", result.stderr)

    def test_empty_message_fails(self):
        self.assertEqual(self.check("commit-msg", self.message_file("\n")).returncode, 1)

    def test_missing_file_is_usage_error(self):
        self.assertEqual(self.check("commit-msg", str(self.repo / "nope")).returncode, 2)


class CommitRangeCliTests(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write("a.txt", "1\n")
        self.git("add", "a.txt")
        self.commit("feat: first")
        self.write("a.txt", "2\n")
        self.git("add", "a.txt")
        self.commit(f"feat: second\n\n{CLAUDE_TRAILER}")

    def test_range_with_attribution_fails(self):
        result = self.check("commits", "HEAD~1..HEAD")
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_range_without_bad_commit_passes(self):
        self.assertEqual(self.check("commits", "HEAD~1").returncode, 0)

    def test_zero_base_checks_whole_history(self):
        result = self.check("commits", "0" * 40 + "..HEAD")
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_bad_range_is_usage_error(self):
        self.assertEqual(self.check("commits", "no-such-ref..HEAD").returncode, 2)


class BranchAndTextCliTests(TempRepoCase):
    def test_bad_branch_warns_only(self):
        result = self.check("branch", "my-branch")
        self.assertEqual(result.returncode, 0)
        self.assertIn("branch-name", result.stderr)

    def test_good_branch_clean(self):
        result = self.check("branch", "feat/x")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("WARN", result.stderr)

    def test_current_branch_in_empty_repo(self):
        self.assertEqual(self.check("branch").returncode, 0)

    def test_text_with_attribution_fails(self):
        path = self.write("pr.md", "Title\n\n\U0001F916 Generated with Claude Code\n")
        self.assertEqual(self.check("text", str(path)).returncode, 1)

    def test_clean_text_passes(self):
        path = self.write("pr.md", "Title\n\nSome description\n")
        self.assertEqual(self.check("text", str(path)).returncode, 0)


class PolicyCliTests(TempRepoCase):
    def test_broken_policy_is_usage_error(self):
        self.write("policy.toml", "this is = not [valid toml\n")
        self.assertEqual(self.check("full").returncode, 2)

    def test_missing_policy_is_usage_error(self):
        (self.repo / "policy.toml").unlink()
        self.assertEqual(self.check("full").returncode, 2)


class HooksEndToEndTests(TempRepoCase):
    """Настоящие git-хуки: плохой коммит должен быть отклонён самим git."""

    def setUp(self):
        super().setUp()
        installer = self.repo / "tools" / "install-hooks"
        subprocess.run([sys.executable, str(installer)], cwd=self.repo, env=GIT_ENV, check=True, capture_output=True)

    def attempt_commit(self, message):
        return self.git("commit", "-q", "-m", message, check=False)

    def test_hooks_are_reported_installed(self):
        installer = self.repo / "tools" / "install-hooks"
        result = subprocess.run(
            [sys.executable, str(installer), "--check"], cwd=self.repo, env=GIT_ENV, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_commit_with_ai_signature_rejected(self):
        self.write("ok.txt", "x\n")
        self.git("add", "ok.txt")
        result = self.attempt_commit(f"feat: x\n\n{CLAUDE_TRAILER}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("attribution", result.stderr)
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0, "коммит не должен создаться")

    def test_commit_with_secret_rejected(self):
        self.write("leak.txt", f"key = {AWS_KEY}\n")
        self.git("add", "leak.txt")
        result = self.attempt_commit("feat: add leak")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret:aws-access-key", result.stderr)

    def test_clean_commit_accepted(self):
        self.write("ok.txt", "x\n")
        self.git("add", "ok.txt")
        result = self.attempt_commit("feat: add ok file")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_verify_bypasses_hooks(self):
        """Фиксируем известное ограничение: хуки обходятся, поэтому нужен CI."""
        self.write("leak.txt", f"key = {AWS_KEY}\n")
        self.git("add", "leak.txt")
        result = self.git("commit", "-q", "-m", "feat: bypass", "--no-verify", check=False)
        self.assertEqual(result.returncode, 0)
        # ...но CI-проверка полной рабочей копии это поймает.
        self.assertEqual(self.check("full").returncode, 1)


if __name__ == "__main__":
    unittest.main()
