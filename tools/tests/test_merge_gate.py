"""Ворота слияния: решение, проверка спецификации, клиент API."""
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from pipeline import ghapi, gitutil, merge_gate, merge_gate_run, policy as policy_module

from test_cli import GIT_ENV, TempRepoCase  # noqa: F401

import dataclasses

REAL_POLICY = policy_module.load()
# Механизм одобрений проверяется на заданных числах, а не на текущих настройках команды:
# число в policy.toml можно менять, не ломая тесты (то, что настроено в политике, проверяют тесты REAL_POLICY ниже).
POLICY = dataclasses.replace(REAL_POLICY, merge_approvals={"low": 0, "medium": 1, "high": 2}, merge_maintainers=())
ID_PATTERN = POLICY.trace_id_pattern
KNOWN = {"REQ-FUN-001", "REQ-FUN-002"}

GOOD_ISSUE = """### Цель

Клиент может подать заявку.

### Требования

REQ-FUN-001

### Критерии приёмки

- КОГДА клиент заполнил форму, ТОГДА заявка сохраняется
- КОГДА поле пустое, ТОГДА показана ошибка
"""

HEAD = "a" * 40
OLD = "b" * 40


def pr(**overrides):
    base = {
        "number": 7, "state": "open", "draft": False, "title": "feat: подача заявки",
        "body": "Closes #12", "labels": [{"name": POLICY.merge_label}],
        "head": {"sha": HEAD}, "base": {"ref": "main"}, "user": {"login": "author"},
    }
    base.update(overrides)
    return base


def review(login, state="APPROVED", commit=HEAD, kind="User", at="2026-10-20T10:00:00Z", rid=1):
    return {"id": rid, "user": {"login": login, "type": kind}, "state": state, "commit_id": commit, "submitted_at": at}


def run(name, status="completed", conclusion="success", rid=1):
    return {"id": rid, "name": name, "status": status, "conclusion": conclusion}


GREEN = [run("pipeline"), run("workflow lint", rid=2)]


def decide(**overrides):
    args = dict(pr=pr(), reviews=[review("alice")], check_runs=GREEN, files=["src/app.py"],
                issues={12: GOOD_ISSUE}, known_ids=KNOWN, policy=POLICY)
    args.update(overrides)
    return merge_gate.decide(**args)


class SpecLintTests(unittest.TestCase):
    def lint(self, body, known=KNOWN):
        return merge_gate.spec_lint(body, known, ID_PATTERN)

    def test_good_spec(self):
        self.assertEqual(self.lint(GOOD_ISSUE), [])

    def tech_issue(self, requirements):
        return GOOD_ISSUE.replace("REQ-FUN-001", requirements)

    def test_technical_task_with_a_reason_is_a_valid_spec(self):
        for text in ["нет: настройка CI, не выводится из требований продукта", "Нет — рефакторинг без изменения поведения", "none: инфраструктура сборки"]:
            self.assertEqual(self.lint(self.tech_issue(text)), [], text)

    def test_technical_task_needs_a_real_reason(self):
        for text in ["нет", "нет:", "нет: ок", "нет: тех. долг"]:
            reasons = self.lint(self.tech_issue(text))
            self.assertTrue(any("нет: причина" in r for r in reasons), (text, reasons))

    def test_no_requirement_does_not_excuse_unknown_ids(self):
        reasons = self.lint(self.tech_issue("нет: настройка CI, но REQ-FUN-999"))
        self.assertTrue(any("REQ-FUN-999" in r for r in reasons), reasons)

    def test_empty_body(self):
        self.assertEqual(len(self.lint("")), 3)
        self.assertEqual(len(self.lint(None)), 3)

    def test_placeholder_sections_do_not_count(self):
        body = GOOD_ISSUE.replace("Клиент может подать заявку.", "_No response_")
        self.assertTrue(any("Цель" in r for r in self.lint(body)))

    def test_comment_only_section_does_not_count(self):
        body = GOOD_ISSUE.replace("Клиент может подать заявку.", "<!-- опишите -->")
        self.assertTrue(any("Цель" in r for r in self.lint(body)))

    def test_criteria_must_be_a_list(self):
        body = GOOD_ISSUE.split("### Критерии приёмки")[0] + "### Критерии приёмки\n\nПросто текст без пунктов\n"
        self.assertTrue(any("списком" in r for r in self.lint(body)))

    def test_requirements_need_ids(self):
        body = GOOD_ISSUE.replace("REQ-FUN-001", "потом придумаем")
        self.assertTrue(any("идентификаторов" in r for r in self.lint(body)))

    def test_unknown_requirement(self):
        body = GOOD_ISSUE.replace("REQ-FUN-001", "REQ-FUN-001, REQ-FUN-999")
        reasons = self.lint(body)
        self.assertTrue(any("REQ-FUN-999" in r for r in reasons))

    def test_heading_levels_two_to_four_accepted(self):
        self.assertEqual(self.lint(GOOD_ISSUE.replace("###", "##")), [])
        self.assertEqual(self.lint(GOOD_ISSUE.replace("###", "####")), [])

    def test_section_names_case_insensitive(self):
        self.assertEqual(self.lint(GOOD_ISSUE.replace("Критерии приёмки", "критерии ПРИЁМКИ")), [])


class HelperTests(unittest.TestCase):
    def test_issue_links(self):
        self.assertEqual(merge_gate.extract_issue_numbers("Closes #12, refs #3\nfixes #12"), [3, 12])
        self.assertEqual(merge_gate.extract_issue_numbers("see #5"), [])
        self.assertEqual(merge_gate.extract_issue_numbers(None), [])

    def test_latest_check_run_wins(self):
        runs = [run("pipeline", conclusion="failure", rid=1), run("pipeline", conclusion="success", rid=5)]
        self.assertEqual(merge_gate.verify_checks(runs, ("pipeline",)), [])
        runs = [run("pipeline", conclusion="success", rid=1), run("pipeline", conclusion="failure", rid=5)]
        self.assertTrue(merge_gate.verify_checks(runs, ("pipeline",)))

    def test_missing_pending_failed_checks(self):
        self.assertTrue(merge_gate.verify_checks([], ("pipeline",)))
        self.assertTrue(merge_gate.verify_checks([run("pipeline", status="in_progress", conclusion=None)], ("pipeline",)))
        self.assertTrue(merge_gate.verify_checks([run("pipeline", conclusion="cancelled")], ("pipeline",)))

    def test_latest_meaningful_review_per_user(self):
        reviews = [review("alice", "APPROVED", rid=1, at="2026-10-20T10:00:00Z"),
                   review("alice", "CHANGES_REQUESTED", rid=2, at="2026-10-20T11:00:00Z")]
        approvers, blockers = merge_gate.review_state(reviews, HEAD, "author")
        self.assertEqual((approvers, blockers), (set(), {"alice"}))

    def test_comment_does_not_cancel_approval(self):
        reviews = [review("alice", "APPROVED", rid=1), review("alice", "COMMENTED", rid=2, at="2026-10-20T12:00:00Z")]
        self.assertEqual(merge_gate.review_state(reviews, HEAD, "author")[0], {"alice"})

    def test_dismissed_approval_does_not_count(self):
        reviews = [review("alice", "APPROVED", rid=1), review("alice", "DISMISSED", rid=2, at="2026-10-20T12:00:00Z")]
        self.assertEqual(merge_gate.review_state(reviews, HEAD, "author")[0], set())


class DecideTests(unittest.TestCase):
    def test_good_medium_change_is_allowed(self):
        decision = decide()
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual(decision.tier, "medium")
        self.assertEqual(decision.approvals, ["alice"])

    def test_missing_label(self):
        self.assertFalse(decide(pr=pr(labels=[])).allowed)

    def test_draft_closed_and_wrong_base(self):
        self.assertFalse(decide(pr=pr(draft=True)).allowed)
        self.assertFalse(decide(pr=pr(state="closed")).allowed)
        self.assertFalse(decide(pr=pr(base={"ref": "develop"})).allowed)

    def test_failing_checks_block(self):
        self.assertFalse(decide(check_runs=[run("pipeline", conclusion="failure"), run("workflow lint", rid=2)]).allowed)
        self.assertFalse(decide(check_runs=[run("pipeline")]).allowed)

    def test_no_approval_blocks(self):
        decision = decide(reviews=[])
        self.assertFalse(decision.allowed)
        self.assertTrue(any("одобрений" in r for r in decision.reasons))

    def test_bot_approval_does_not_count(self):
        self.assertFalse(decide(reviews=[review("ci-bot", kind="Bot")]).allowed)

    def test_author_cannot_approve_own_pr(self):
        self.assertFalse(decide(reviews=[review("author")]).allowed)

    def test_stale_approval_does_not_count(self):
        self.assertFalse(decide(reviews=[review("alice", commit=OLD)]).allowed)

    def test_changes_requested_blocks_even_with_approvals(self):
        reviews = [review("alice"), review("bob", "CHANGES_REQUESTED", rid=2)]
        decision = decide(reviews=reviews)
        self.assertFalse(decision.allowed)
        self.assertTrue(any("запрос изменений" in r for r in decision.reasons))

    def test_high_risk_needs_two_approvals(self):
        files = ["tools/check"]
        self.assertFalse(decide(files=files, reviews=[review("alice")]).allowed)
        decision = decide(files=files, reviews=[review("alice"), review("bob", rid=2)])
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual(decision.tier, "high")

    def test_rename_out_of_protected_path_counts_as_high(self):
        decision = decide(files=["src/check", "tools/check"], reviews=[review("alice")])
        self.assertEqual(decision.tier, "high")
        self.assertFalse(decision.allowed)

    def test_low_risk_needs_no_approval_and_no_issue(self):
        decision = decide(files=["docs/journal/2026-10-20.md"], reviews=[], pr=pr(body=""), issues={})
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual(decision.tier, "low")

    def test_team_settings_need_no_approval_for_ordinary_changes(self):
        decision = decide(reviews=[], policy=REAL_POLICY)
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual(decision.required_approvals, 0)

    def test_team_settings_still_let_anyone_block_with_changes_requested(self):
        decision = decide(reviews=[review("bob", "CHANGES_REQUESTED")], policy=REAL_POLICY)
        self.assertFalse(decision.allowed)

    def test_team_settings_need_no_approval_even_for_protected_paths(self):
        maintainer = REAL_POLICY.merge_maintainers[0] if REAL_POLICY.merge_maintainers else None
        decision = decide(files=["tools/check"], reviews=[], policy=REAL_POLICY, label_actor=maintainer)
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual((decision.tier, decision.required_approvals), ("high", 0))

    def test_team_settings_protected_paths_need_the_label_of_a_maintainer(self):
        self.assertTrue(REAL_POLICY.merge_maintainers, "список мейнтейнеров в policy.toml пуст: метку для закрытых путей ставит кто угодно")
        decision = decide(files=["tools/check"], reviews=[], policy=REAL_POLICY, label_actor="stranger")
        self.assertFalse(decision.allowed)

    def test_team_settings_still_require_label_checks_and_spec_for_protected_paths(self):
        files = ["tools/check"]
        self.assertFalse(decide(files=files, pr=pr(labels=[]), policy=REAL_POLICY).allowed)
        self.assertFalse(decide(files=files, issues={12: None}, policy=REAL_POLICY).allowed)
        self.assertFalse(decide(files=files, check_runs=[run("pipeline")], policy=REAL_POLICY).allowed)

    def test_never_more_demanding_for_lower_risk(self):
        approvals = REAL_POLICY.merge_approvals
        self.assertLessEqual(approvals["low"], approvals["medium"])
        self.assertLessEqual(approvals["medium"], approvals["high"])

    def test_label_by_maintainer_required_for_high_when_maintainers_configured(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=("Maint",))
        files = ["tools/check"]
        other = decide(files=files, reviews=[], policy=policy, label_actor="bob")
        self.assertFalse(other.allowed)
        self.assertTrue(any("должен поставить мейнтейнер" in r and "bob" in r for r in other.reasons), other.summary())
        self.assertTrue(decide(files=files, reviews=[], policy=policy, label_actor="maint").allowed)  # регистр не важен

    def test_unknown_label_actor_blocks_high_when_maintainers_configured(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=("maint",))
        decision = decide(files=["tools/check"], reviews=[], policy=policy, label_actor=None)
        self.assertFalse(decision.allowed)
        self.assertTrue(any("не удалось определить" in r for r in decision.reasons), decision.summary())

    def test_label_actor_does_not_matter_below_high(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=("maint",))
        self.assertTrue(decide(files=["src/app.py"], reviews=[], policy=policy, label_actor="bob").allowed)

    def test_maintainers_do_not_bring_back_approvals(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=("maint",))
        decision = decide(files=["tools/check"], reviews=[], policy=policy, label_actor="maint")
        self.assertTrue(decision.allowed, decision.summary())
        self.assertEqual(decision.required_approvals, 0)

    def test_empty_maintainers_let_anyone_label_high(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=())
        self.assertTrue(decide(files=["tools/check"], reviews=[], policy=policy, label_actor="bob").allowed)

    def test_issue_link_required_for_medium(self):
        decision = decide(pr=pr(body="без ссылки"))
        self.assertFalse(decision.allowed)
        self.assertTrue(any("ссылки на задачу" in r for r in decision.reasons))

    def test_issue_must_be_a_valid_spec(self):
        decision = decide(issues={12: "### Цель\n\nпросто"})
        self.assertFalse(decision.allowed)
        self.assertTrue(any("#12" in r for r in decision.reasons))

    def test_missing_issue(self):
        self.assertFalse(decide(issues={12: None}).allowed)

    def test_one_valid_issue_among_several_is_enough(self):
        decision = decide(pr=pr(body="Closes #12, refs #13"), issues={12: GOOD_ISSUE, 13: "плохая"})
        self.assertTrue(decision.allowed, decision.summary())

    def test_ai_signature_in_title_blocks(self):
        title = "feat: x " + "\U0001F916 Generated with Claude"
        self.assertFalse(decide(pr=pr(title=title)).allowed)

    def test_summary_lists_reasons(self):
        text = decide(reviews=[]).summary()
        self.assertIn("ПОКА НЕЛЬЗЯ", text)
        self.assertIn("одобрений", text)


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode() if payload is not None else b""


class ApiClientTests(unittest.TestCase):
    def test_request_sets_headers_and_url(self):
        transport = FakeTransport([(200, {"ok": 1})])
        api = ghapi.Api("tok", "owner/repo", transport)
        self.assertEqual(api.get("/pulls/1"), {"ok": 1})
        method, url, headers, _ = transport.calls[0]
        self.assertEqual((method, url), ("GET", "https://api.github.com/repos/owner/repo/pulls/1"))
        self.assertEqual(headers["Authorization"], "Bearer tok")

    def test_error_hides_token(self):
        transport = FakeTransport([(403, {"message": "bad token tok here"})])
        api = ghapi.Api("tok", "owner/repo", transport)
        with self.assertRaises(ghapi.ApiError) as ctx:
            api.get("/x")
        self.assertNotIn("tok", str(ctx.exception).replace("token", ""))
        self.assertEqual(ctx.exception.status, 403)

    def test_post_sends_json_body(self):
        transport = FakeTransport([(201, {"id": 1})])
        ghapi.Api("tok", "o/r", transport).request("POST", "/issues", {"title": "t"})
        self.assertEqual(json.loads(transport.calls[0][3]), {"title": "t"})

    def test_no_content_response(self):
        self.assertIsNone(ghapi.Api("tok", "o/r", FakeTransport([(204, None)])).request("POST", "/x", {}))

    def test_pagination(self):
        first = [{"n": i} for i in range(3)]
        transport = FakeTransport([(200, first), (200, [{"n": 3}])])
        items = ghapi.Api("tok", "o/r", transport).paginate("/things", per_page=3)
        self.assertEqual(len(items), 4)
        self.assertIn("page=2", transport.calls[1][1])

    def test_pagination_with_key(self):
        transport = FakeTransport([(200, {"check_runs": [{"id": 1}]})])
        self.assertEqual(ghapi.Api("tok", "o/r", transport).paginate("/runs", key="check_runs"), [{"id": 1}])

    def test_bad_construction(self):
        with self.assertRaises(ghapi.ApiError):
            ghapi.Api("", "o/r")
        with self.assertRaises(ghapi.ApiError):
            ghapi.Api("tok", "no-slash")


class FakeApi:
    """Поддельный клиент: маршрутизирует по префиксу пути."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def _find(self, path):
        # точное совпадение важнее префикса: /pulls/7/files не должен попасть в /pulls/7
        candidates = [prefix for prefix in self.routes if path == prefix]
        candidates = candidates or sorted((p for p in self.routes if path.startswith(p)), key=len, reverse=True)
        if not candidates:
            raise AssertionError(f"неожиданный запрос {path}")
        value = self.routes[candidates[0]]
        if isinstance(value, Exception):
            raise value
        return value

    def get(self, path):
        return self._find(path)

    def paginate(self, path, key=None, **kwargs):
        return self._find(path)

    def request(self, method, path, payload=None, ok=()):
        self.requests.append((method, path, payload))
        value = self.routes.get(f"{method} {path}")
        if isinstance(value, Exception):
            raise value
        return value


class CloseLinkedIssuesTests(unittest.TestCase):
    """После слияния ботом закрываются задачи с «Closes #N»; ссылки «Refs #N» не закрываются."""

    def test_only_closing_keywords_count(self):
        body = "Closes #5, fixes #6, resolved #7. Refs #8, relates to #9"
        self.assertEqual(merge_gate.extract_closing_issue_numbers(body), [5, 6, 7])
        self.assertEqual(merge_gate.extract_closing_issue_numbers(None), [])

    def test_open_issues_are_closed(self):
        api = FakeApi({"/issues/5": {"state": "open", "body": "x"}})
        self.assertEqual(merge_gate_run.close_linked_issues(api, {"body": "Closes #5"}), [5])
        patch = [(p, payload) for m, p, payload in api.requests if m == "PATCH"]
        self.assertEqual(patch, [("/issues/5", {"state": "closed", "state_reason": "completed"})])

    def test_already_closed_and_pull_requests_are_left_alone(self):
        api = FakeApi({"/issues/5": {"state": "closed"}, "/issues/6": {"state": "open", "pull_request": {"url": "x"}}})
        self.assertEqual(merge_gate_run.close_linked_issues(api, {"body": "Closes #5 closes #6"}), [])
        self.assertEqual(api.requests, [])

    def test_refs_are_not_closed(self):
        api = FakeApi({"/issues/8": {"state": "open"}})
        self.assertEqual(merge_gate_run.close_linked_issues(api, {"body": "Refs #8"}), [])
        self.assertEqual(api.requests, [])

    def test_errors_are_not_fatal_and_other_issues_still_close(self):
        api = FakeApi({
            "/issues/5": ghapi.ApiError(403, "no"),
            "/issues/6": {"state": "open"},
        })
        self.assertEqual(merge_gate_run.close_linked_issues(api, {"body": "Closes #5 Closes #6"}), [6])

    def test_merge_closes_linked_issues_after_the_merge(self):
        api = FakeApi({"/issues/12": {"state": "open"}})
        merge_gate_run.merge(api, 7, pr(body="Closes #12"), POLICY)
        methods = [(m, p) for m, p, _ in api.requests]
        self.assertEqual(methods[0], ("PUT", "/pulls/7/merge"))
        self.assertIn(("PATCH", "/issues/12"), methods)


class ResetLabelTests(unittest.TestCase):
    """Новый коммит снимает метку слияния: она означала решение о прежней версии."""

    def test_label_is_removed_and_author_is_told(self):
        api = FakeApi({"/pulls/7": pr()})
        self.assertTrue(merge_gate_run.reset_label(api, 7, POLICY))
        methods = [(m, p) for m, p, _ in api.requests]
        self.assertIn(("DELETE", f"/issues/7/labels/{POLICY.merge_label}"), methods)
        comment = [payload for m, p, payload in api.requests if m == "POST" and p == "/issues/7/comments"]
        self.assertEqual(len(comment), 1)
        self.assertIn("снята", comment[0]["body"])

    def test_nothing_to_do_without_the_label(self):
        api = FakeApi({"/pulls/7": pr(labels=[{"name": "bug"}])})
        self.assertFalse(merge_gate_run.reset_label(api, 7, POLICY))
        self.assertEqual(api.requests, [])

    def test_other_labels_are_left_alone(self):
        api = FakeApi({"/pulls/7": pr(labels=[{"name": "bug"}, {"name": POLICY.merge_label}])})
        merge_gate_run.reset_label(api, 7, POLICY)
        deleted = [p for m, p, _ in api.requests if m == "DELETE"]
        self.assertEqual(deleted, [f"/issues/7/labels/{POLICY.merge_label}"])

    def test_already_removed_label_is_not_an_error(self):
        api = FakeApi({"/pulls/7": pr(), f"DELETE /issues/7/labels/{POLICY.merge_label}": ghapi.ApiError(404, "gone")})
        self.assertFalse(merge_gate_run.reset_label(api, 7, POLICY))
        self.assertFalse([1 for m, _, _ in api.requests if m == "POST"], "комментарий не нужен, если снимать было нечего")

    def test_other_api_errors_propagate(self):
        api = FakeApi({"/pulls/7": pr(), f"DELETE /issues/7/labels/{POLICY.merge_label}": ghapi.ApiError(500, "boom")})
        with self.assertRaises(ghapi.ApiError):
            merge_gate_run.reset_label(api, 7, POLICY)

    def test_failed_comment_does_not_undo_the_removal(self):
        api = FakeApi({"/pulls/7": pr(), "POST /issues/7/comments": ghapi.ApiError(403, "no")})
        self.assertTrue(merge_gate_run.reset_label(api, 7, POLICY))

    def test_cli_flag_removes_label_and_never_merges(self):
        api = FakeApi({"/pulls/7": pr()})
        original = merge_gate_run.Api
        merge_gate_run.Api = lambda token, repo: api
        self.addCleanup(setattr, merge_gate_run, "Api", original)
        # GITHUB_STEP_SUMMARY в CI указывает на настоящую сводку запуска: тест не должен писать в неё
        summary = Path(tempfile.mkdtemp()) / "summary.md"
        self.addCleanup(shutil.rmtree, summary.parent, True)
        env = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "GITHUB_STEP_SUMMARY": str(summary)}
        saved = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        code = merge_gate_run.main(["--pr", "7", "--reset-label"])
        self.assertEqual(code, 0)
        self.assertIn("PR #7", summary.read_text(encoding="utf-8"))
        self.assertFalse([p for m, p, _ in api.requests if m == "PUT"], "сливать нельзя")
        self.assertTrue([p for m, p, _ in api.requests if m == "DELETE"])


class LabelActorTests(unittest.TestCase):
    def labeled(self, login, at, rid, name=None):
        return {"id": rid, "event": "labeled", "created_at": at, "label": {"name": name or POLICY.merge_label}, "actor": {"login": login}}

    def test_last_labeler_wins(self):
        api = FakeApi({"/issues/7/events": [
            self.labeled("bob", "2026-10-20T10:00:00Z", 1),
            {"id": 2, "event": "unlabeled", "created_at": "2026-10-20T11:00:00Z", "label": {"name": POLICY.merge_label}, "actor": {"login": "bot"}},
            self.labeled("maint", "2026-10-20T12:00:00Z", 3),
        ]})
        self.assertEqual(merge_gate_run.label_actor(api, 7, POLICY.merge_label), "maint")

    def test_other_labels_are_ignored(self):
        api = FakeApi({"/issues/7/events": [self.labeled("bob", "2026-10-20T10:00:00Z", 1, name="bug")]})
        self.assertIsNone(merge_gate_run.label_actor(api, 7, POLICY.merge_label))

    def test_no_events(self):
        self.assertIsNone(merge_gate_run.label_actor(FakeApi({"/issues/7/events": []}), 7, POLICY.merge_label))

    def test_events_out_of_order_use_time(self):
        api = FakeApi({"/issues/7/events": [
            self.labeled("maint", "2026-10-20T12:00:00Z", 9),
            self.labeled("bob", "2026-10-20T10:00:00Z", 10),
        ]})
        self.assertEqual(merge_gate_run.label_actor(api, 7, POLICY.merge_label), "maint")


class GatherTests(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write("docs/requirements/functional.md", "### REQ-FUN-001: X\nПриоритет: must\nСтатус: draft\nИсточник: команда\n")

    def routes(self, **extra):
        routes = {
            "/pulls/7": pr(),
            "/pulls/7/reviews": [review("alice")],
            "/pulls/7/files": [{"filename": "src/app.py"}],
            f"/commits/{HEAD}/check-runs": GREEN,
            "/issues/12": {"body": GOOD_ISSUE},
            "/issues/7/events": [
                {"id": 1, "event": "labeled", "created_at": "2026-10-20T10:00:00Z",
                 "label": {"name": POLICY.merge_label}, "actor": {"login": "stranger"}},
            ],
        }
        routes.update(extra)
        return routes

    def test_gather_and_decide_allows(self):
        api = FakeApi(self.routes())
        _, decision = merge_gate_run.gather_and_decide(api, 7, self.repo, POLICY)
        self.assertTrue(decision.allowed, decision.summary())

    def test_rename_from_protected_path_raises_tier(self):
        files = [{"filename": "src/check", "previous_filename": "tools/check"}]
        api = FakeApi(self.routes(**{"/pulls/7/files": files}))
        _, decision = merge_gate_run.gather_and_decide(api, 7, self.repo, POLICY)
        self.assertEqual(decision.tier, "high")

    def test_protected_path_needs_label_by_maintainer(self):
        import dataclasses
        policy = dataclasses.replace(POLICY, merge_approvals={"low": 0, "medium": 0, "high": 0}, merge_maintainers=("maint",))
        files = {"/pulls/7/files": [{"filename": "policy.toml"}]}
        _, decision = merge_gate_run.gather_and_decide(FakeApi(self.routes(**files)), 7, self.repo, policy)
        self.assertFalse(decision.allowed)
        self.assertTrue(any("должен поставить мейнтейнер" in r for r in decision.reasons), decision.summary())
        by_maintainer = self.routes(**files, **{"/issues/7/events": [
            {"id": 1, "event": "labeled", "created_at": "2026-10-20T10:00:00Z",
             "label": {"name": policy.merge_label}, "actor": {"login": "maint"}}]})
        _, decision = merge_gate_run.gather_and_decide(FakeApi(by_maintainer), 7, self.repo, policy)
        self.assertTrue(decision.allowed, decision.summary())

    def test_unknown_requirement_in_issue_blocks(self):
        issue = {"body": GOOD_ISSUE.replace("REQ-FUN-001", "REQ-FUN-555")}
        _, decision = merge_gate_run.gather_and_decide(FakeApi(self.routes(**{"/issues/12": issue})), 7, self.repo, POLICY)
        self.assertFalse(decision.allowed)

    def test_pull_request_linked_as_issue_is_rejected(self):
        issue = {"body": GOOD_ISSUE, "pull_request": {"url": "x"}}
        _, decision = merge_gate_run.gather_and_decide(FakeApi(self.routes(**{"/issues/12": issue})), 7, self.repo, POLICY)
        self.assertFalse(decision.allowed)

    def test_missing_issue_404_is_a_reason_not_a_crash(self):
        api = FakeApi(self.routes(**{"/issues/12": ghapi.ApiError(404, "nf")}))
        _, decision = merge_gate_run.gather_and_decide(api, 7, self.repo, POLICY)
        self.assertFalse(decision.allowed)

    def test_other_api_errors_propagate(self):
        api = FakeApi(self.routes(**{"/issues/12": ghapi.ApiError(500, "boom")}))
        with self.assertRaises(ghapi.ApiError):
            merge_gate_run.gather_and_decide(api, 7, self.repo, POLICY)

    def test_merge_pins_head_sha_and_dispatches_ci(self):
        api = FakeApi({})
        merge_gate_run.merge(api, 7, pr(body=""), POLICY)  # без «Closes #N»: закрытие задач проверяют свои тесты
        method, path, payload = api.requests[0]
        self.assertEqual((method, path), ("PUT", "/pulls/7/merge"))
        self.assertEqual(payload["sha"], HEAD)
        self.assertEqual(payload["merge_method"], "squash")
        self.assertEqual(payload["commit_title"], "feat: подача заявки (#7)")
        self.assertEqual(api.requests[1][1], "/actions/workflows/ci.yml/dispatches")

    def test_failed_ci_dispatch_does_not_fail_merge(self):
        api = FakeApi({"POST /actions/workflows/ci.yml/dispatches": ghapi.ApiError(404, "no workflow")})
        merge_gate_run.merge(api, 7, pr(body=""), POLICY)  # не должно бросать


if __name__ == "__main__":
    unittest.main()
