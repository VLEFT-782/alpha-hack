"""Охрана main: решение (чистая функция) и исполнение на настоящих git-репозиториях с «сервером»."""
import datetime as dt
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from pipeline import ghapi, gitutil, guard, policy as policy_module

from test_cli import GIT_ENV

import dataclasses

BASE_POLICY = policy_module.load()
POLICY = dataclasses.replace(BASE_POLICY, guard_mode="enforce")  # поведение режима alert проверяется отдельно
NOW = dt.datetime(2026, 10, 20, 12, 0, 0, tzinfo=dt.timezone.utc)
ZERO = "0" * 40


def fact(sha, message="feat: x", merged=False):
    return guard.CommitFact(sha, message, merged)


def evaluate(**overrides):
    args = dict(before="b" * 40, forced=False, before_known=True, descends=True, commits=[], policy=POLICY)
    args.update(overrides)
    return guard.evaluate(**args)


class EvaluateTests(unittest.TestCase):
    def test_bootstrap(self):
        self.assertEqual(evaluate(before=ZERO).action, guard.BOOTSTRAP)

    def test_unknown_before_raises_alert_not_revert(self):
        self.assertEqual(evaluate(before_known=False).action, guard.ALERT)

    def test_force_push_restores(self):
        self.assertEqual(evaluate(forced=True).action, guard.RESTORE)

    def test_non_fast_forward_restores(self):
        self.assertEqual(evaluate(descends=False).action, guard.RESTORE)

    def test_merged_commits_are_fine(self):
        verdict = evaluate(commits=[fact("1" * 40, merged=True), fact("2" * 40, merged=True)])
        self.assertEqual((verdict.action, verdict.commits), (guard.OK, []))

    def test_direct_commit_is_reverted(self):
        verdict = evaluate(commits=[fact("1" * 40, merged=True), fact("2" * 40)])
        self.assertEqual((verdict.action, verdict.commits), (guard.REVERT, ["2" * 40]))

    def test_break_glass_is_allowed_but_reported(self):
        message = "fix: срочно\n\nBreak-Glass: прод лежит, нет времени на PR"
        verdict = evaluate(commits=[fact("1" * 40, message)])
        self.assertEqual(verdict.action, guard.OK)
        self.assertEqual(verdict.break_glass, [("1" * 40, "прод лежит, нет времени на PR")])

    def test_break_glass_needs_a_reason(self):
        verdict = evaluate(commits=[fact("1" * 40, "fix: x\n\nBreak-Glass:")])
        self.assertEqual(verdict.action, guard.REVERT)

    def test_break_glass_is_case_insensitive_and_line_anchored(self):
        self.assertIsNotNone(guard.break_glass_reason("x\n\nbreak-glass: причина", "Break-Glass"))
        self.assertIsNone(guard.break_glass_reason("текст Break-Glass: причина в середине", "Break-Glass"))

    def test_mixed_direct_and_glass(self):
        commits = [fact("1" * 40, "fix: a\n\nBreak-Glass: причина"), fact("2" * 40)]
        verdict = evaluate(commits=commits)
        self.assertEqual((verdict.action, verdict.commits, len(verdict.break_glass)), (guard.REVERT, ["2" * 40], 1))


class LookupTests(unittest.TestCase):
    class Api:
        def __init__(self, answers):
            self.answers, self.calls = list(answers), 0

        def get(self, path):
            self.calls += 1
            value = self.answers.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

    MERGED = {"merged_at": "2026-10-20T10:00:00Z", "base": {"ref": "main"}}

    def lookup(self, api, sleep=lambda s: None):
        return guard.merged_pr_lookup(api, "main", sleep)

    def test_merged_pr_found(self):
        self.assertTrue(self.lookup(self.Api([[self.MERGED]]))("a" * 40))

    def test_unmerged_pr_is_not_legit(self):
        api = self.Api([[{"merged_at": None, "base": {"ref": "main"}}]] * 3)
        self.assertFalse(self.lookup(api)("a" * 40))

    def test_pr_merged_into_another_branch_does_not_legitimize_a_commit(self):
        api = self.Api([[{"merged_at": "t", "base": {"ref": "feat/x"}}]] * 3)
        self.assertFalse(self.lookup(api)("a" * 40))

    def test_retries_for_any_commit_because_association_lags(self):
        api = self.Api([[], [], [self.MERGED]])
        sleeps = []
        self.assertTrue(self.lookup(api, sleeps.append)("a" * 40))
        self.assertEqual((api.calls, len(sleeps)), (3, 2))

    def test_gives_up_after_three_attempts(self):
        api = self.Api([[], [], []])
        self.assertFalse(self.lookup(api)("a" * 40))
        self.assertEqual(api.calls, 3)

    def test_api_error_propagates(self):
        api = self.Api([ghapi.ApiError(500, "boom")])
        with self.assertRaises(ghapi.ApiError):
            self.lookup(api)("a" * 40)


class GitServerCase(unittest.TestCase):
    """«Сервер» (bare-репозиторий), «разработчик» и «runner охраны» как три клона."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.origin = base / "origin.git"
        self.dev = base / "dev"
        self.runner = base / "runner"
        self.sh(base, "git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.sh(base, "git", "clone", "-q", str(self.origin), str(self.dev))
        self.write(self.dev, "app.txt", "v1\n")
        self.git(self.dev, "add", "-A")
        self.git(self.dev, "commit", "-q", "-m", "feat: base")
        self.git(self.dev, "push", "-q", "origin", "HEAD:main")
        self.a = self.rev(self.dev)

    def sh(self, cwd, *args):
        return subprocess.run(args, cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=True)

    def git(self, cwd, *args, check=True):
        return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=check)

    def write(self, repo, name, text):
        (Path(repo) / name).write_text(text, encoding="utf-8")

    def rev(self, repo, ref="HEAD"):
        return self.git(repo, "rev-parse", ref).stdout.strip()

    def origin_main(self):
        return self.git(self.origin, "rev-parse", "refs/heads/main").stdout.strip()

    def commit_and_push(self, text, message="fix: direct", force=False):
        self.write(self.dev, "app.txt", text)
        self.git(self.dev, "add", "-A")
        self.git(self.dev, "commit", "-q", "-m", message)
        args = ["push", "-q"] + (["--force"] if force else []) + ["origin", "HEAD:main"]
        self.git(self.dev, *args)
        return self.rev(self.dev)

    def start_runner(self):
        """Как actions/checkout: полный клон на момент после пуша."""
        self.sh(self.origin.parent, "git", "clone", "-q", str(self.origin), str(self.runner))
        return gitutil.toplevel(self.runner)

    def event(self, before, after, forced=False):
        return {"ref": "refs/heads/main", "before": before, "after": after, "forced": forced, "pusher": {"name": "dev"}}


class DirectPushTests(GitServerCase):
    def test_direct_commit_is_reverted_on_the_server(self):
        b = self.commit_and_push("v2\n")
        root = self.start_runner()
        verdict, log = guard.run(root, self.event(self.a, b), POLICY, None, apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.REVERT, log)
        self.assertNotEqual(self.origin_main(), b)
        self.git(self.dev, "pull", "-q", "origin", "main")
        self.assertEqual((self.dev / "app.txt").read_text(), "v1\n")
        history = self.git(self.dev, "log", "--format=%s").stdout
        self.assertIn("Revert", history)
        self.assertIn("fix: direct", history, "история не теряется")

    def test_dry_run_changes_nothing(self):
        b = self.commit_and_push("v2\n")
        root = self.start_runner()
        verdict, _ = guard.run(root, self.event(self.a, b), POLICY, None, apply_changes=False)
        self.assertEqual(verdict.action, guard.REVERT)
        self.assertEqual(self.origin_main(), b)

    def test_merged_commit_is_left_alone(self):
        b = self.commit_and_push("v2\n", "feat: подача заявки (#3)")
        root = self.start_runner()

        class Api:
            def get(self, path):
                return [{"merged_at": "2026-10-20T10:00:00Z", "base": {"ref": "main"}}]

            def request(self, *args, **kwargs):
                return None

        verdict, log = guard.run(root, self.event(self.a, b), POLICY, Api(), apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.OK, log)
        self.assertEqual(self.origin_main(), b)
        self.assertEqual(self.git(self.origin, "tag", "-l", "backup/main/*").stdout.split(), [], "снимки на каждое слияние не делаются: их делает ежедневный workflow")

    def test_break_glass_commit_is_kept_and_reported(self):
        b = self.commit_and_push("v2\n", "fix: срочно\n\nBreak-Glass: инцидент")
        root = self.start_runner()
        issues = []

        class Api:
            def get(self, path):
                return []

            def request(self, method, path, payload=None, **kwargs):
                issues.append((path, payload))

        verdict, _ = guard.run(root, self.event(self.a, b), POLICY, Api(), apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.OK)
        self.assertEqual(self.origin_main(), b)
        self.assertEqual(len(issues), 1)
        self.assertIn("инцидент", issues[0][1]["body"])

    def test_bootstrap_push_is_allowed(self):
        root = self.start_runner()
        verdict, _ = guard.run(root, self.event(ZERO, self.a), POLICY, None, apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.BOOTSTRAP)
        self.assertEqual(len(self.git(self.origin, "tag", "-l", "backup/main/*").stdout.split()), 1, "первый пуш получает снимок")

    def test_push_to_other_branch_is_ignored(self):
        root = self.start_runner()
        event = self.event(self.a, self.a)
        event["ref"] = "refs/heads/feat/x"
        verdict, _ = guard.run(root, event, POLICY, None, apply_changes=True)
        self.assertEqual(verdict.action, guard.OK)

    def test_api_failure_raises_alert_and_does_not_revert(self):
        b = self.commit_and_push("v2\n")
        root = self.start_runner()

        class Api:
            def get(self, path):
                raise ghapi.ApiError(500, "down")

            def request(self, *args, **kwargs):
                return None

        verdict, _ = guard.run(root, self.event(self.a, b), POLICY, Api(), apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.ALERT)
        self.assertEqual(self.origin_main(), b, "при сомнении ничего не откатываем")

    def test_conflicting_revert_aborts_cleanly_and_alerts(self):
        b = self.commit_and_push("v2\n", "fix: direct")
        c = self.commit_and_push("v3\n", "feat: legit (#4)")
        root = self.start_runner()

        class Api:
            def get(self, path):
                sha = path.split("/")[2]
                return [{"merged_at": "t", "base": {"ref": "main"}}] if sha == c else []

            def request(self, *args, **kwargs):
                return None

        verdict, log = guard.run(root, self.event(self.a, c), POLICY, Api(), apply_changes=True, now=NOW, sleep=lambda s: None)
        self.assertEqual(verdict.action, guard.REVERT)
        self.assertEqual(self.origin_main(), c, "конфликт: автоматический откат не выполнен")
        self.assertTrue(any("не удался" in line for line in log), log)
        status = self.git(root, "status", "--porcelain").stdout
        self.assertEqual(status.strip(), "", "рабочая копия чиста после abort")


class AlertModeTests(GitServerCase):
    """Режим alert (по умолчанию в policy.toml): охрана только сообщает и ничего не меняет в main."""

    ALERT = dataclasses.replace(BASE_POLICY, guard_mode="alert")

    class Api:
        def __init__(self):
            self.issues = []

        def get(self, path):
            return []

        def request(self, method, path, payload=None, **kwargs):
            self.issues.append(payload)

    def test_unknown_mode_is_rejected_by_the_policy_loader(self):
        text = (policy_module.DEFAULT_PATH).read_text(encoding="utf-8").replace('mode = "alert"', 'mode = "maybe"')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.toml"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(policy_module.PolicyError):
                policy_module.load(path)

    def test_default_policy_starts_in_alert_mode(self):
        self.assertEqual(BASE_POLICY.guard_mode, "alert")

    def test_direct_commit_is_reported_not_reverted(self):
        b = self.commit_and_push("v2\n")
        root = self.start_runner()
        api = self.Api()
        verdict, log = guard.run(root, self.event(self.a, b), self.ALERT, api, apply_changes=True, now=NOW, sleep=lambda s: None)
        self.assertEqual(verdict.action, guard.REVERT, "вердикт тот же, меняется только действие")
        self.assertEqual(self.origin_main(), b)
        self.assertEqual(len(api.issues), 1)
        self.assertIn(f"git revert --no-edit {b}", api.issues[0]["body"])

    def test_force_push_is_reported_with_restore_commands(self):
        b = self.commit_and_push("v2\n", "feat: legit (#2)")
        self.git(self.dev, "reset", "-q", "--hard", self.a)
        c = self.commit_and_push("evil\n", "feat: rewrite", force=True)
        root = self.start_runner()
        api = self.Api()
        verdict, _ = guard.run(root, self.event(b, c, forced=True), self.ALERT, api, apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.RESTORE)
        self.assertEqual(self.origin_main(), c)
        self.assertIn(f"{b}:main", api.issues[0]["body"])

    def test_legitimate_merge_changes_nothing(self):
        b = self.commit_and_push("v2\n", "feat: подача заявки (#3)")
        root = self.start_runner()

        class Merged(self.Api):
            def get(self, path):
                return [{"merged_at": "t", "base": {"ref": "main"}}]

        verdict, _ = guard.run(root, self.event(self.a, b), self.ALERT, Merged(), apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.OK)
        self.assertEqual(self.origin_main(), b)


class ForcePushTests(GitServerCase):
    def force_push_scenario(self):
        b = self.commit_and_push("v2\n", "feat: legit (#2)")
        self.git(self.dev, "reset", "-q", "--hard", self.a)
        c = self.commit_and_push("evil\n", "feat: rewrite", force=True)
        return b, c

    def test_force_push_is_restored(self):
        b, c = self.force_push_scenario()
        self.assertEqual(self.origin_main(), c)
        root = self.start_runner()
        verdict, log = guard.run(root, self.event(b, c, forced=True), POLICY, None, apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.RESTORE, log)
        self.assertEqual(self.origin_main(), b, "main возвращён на прежний коммит")
        self.assertIn("pre-restore", self.git(root, "tag", "-l").stdout)
        server_tags = self.git(self.origin, "tag", "-l", "backup/main/pre-restore-*").stdout.split()
        self.assertEqual(len(server_tags), 1, "испорченный коммит должен быть сохранён на сервере, а не только на runner'е")
        self.assertEqual(self.git(self.origin, "rev-parse", f"refs/tags/{server_tags[0]}^{{commit}}").stdout.strip(), c)

    def test_unfetchable_before_raises_manual_alert(self):
        b, c = self.force_push_scenario()
        self.git(self.origin, "reflog", "expire", "--expire=now", "--all")
        self.git(self.origin, "gc", "-q", "--prune=now")  # старый объект исчез и с сервера
        root = self.start_runner()
        verdict, _ = guard.run(root, self.event(b, c, forced=True), POLICY, None, apply_changes=True, now=NOW)
        self.assertEqual(verdict.action, guard.ALERT)
        self.assertEqual(self.origin_main(), c)


if __name__ == "__main__":
    unittest.main()
