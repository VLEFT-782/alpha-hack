"""Релизный гейт и проверка новых разделов политики."""
import copy
import dataclasses
import subprocess
import sys
import tomllib
import unittest

import _bootstrap  # noqa: F401
from _bootstrap import ROOT
from pipeline import ghapi, gitutil, policy as policy_module, release

from test_cli import GIT_ENV, TempRepoCase
from test_guard import GitServerCase

POLICY = policy_module.load()


class TagNameTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(release.tag_name("deadline", "release/"), "release/deadline")
        self.assertEqual(release.tag_name("v1.0-rc1", "release/"), "release/v1.0-rc1")

    def test_invalid(self):
        for name in ["", "Deadline", "-x", "a b", "a/b", "x" * 65, "../x"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                release.tag_name(name, "release/")


class VerifyTests(TempRepoCase):
    class Api:
        def __init__(self, remote_head, runs):
            self.remote_head, self.runs = remote_head, runs

        def get(self, path):
            return {"object": {"sha": self.remote_head}}

        def paginate(self, path, key=None, **kwargs):
            return self.runs

    def setUp(self):
        super().setUp()
        self.write("a.txt", "x\n")
        self.git("add", "-A")
        self.commit("feat: base")
        self.head = self.git("rev-parse", "HEAD").stdout.strip()
        self.green = [{"id": 1, "name": n, "status": "completed", "conclusion": "success"} for n in POLICY.merge_required_checks]
        self.relaxed = dataclasses.replace(POLICY, release_require_clean_room=False)

    def test_releasable(self):
        self.assertEqual(release.verify(self.Api(self.head, self.green), self.repo, self.relaxed), [])

    def test_newer_commits_on_main_block(self):
        reasons = release.verify(self.Api("f" * 40, self.green), self.repo, self.relaxed)
        self.assertTrue(any("новые коммиты" in r for r in reasons))

    def test_failed_checks_block(self):
        runs = [dict(r, conclusion="failure") for r in self.green]
        self.assertTrue(release.verify(self.Api(self.head, runs), self.repo, self.relaxed))

    def test_clean_room_required_but_missing(self):
        reasons = release.verify(self.Api(self.head, self.green), self.repo, POLICY)
        self.assertTrue(any("с нуля" in r for r in reasons))

    def test_clean_room_configured(self):
        self.write("compose.yaml", "services: {}\n")
        self.write("tools/smoke", "#!/bin/sh\n")
        self.assertTrue(release.clean_room_configured(self.repo))
        self.assertEqual(release.verify(self.Api(self.head, self.green), self.repo, POLICY), [])

    def test_clean_room_script_fails_until_configured(self):
        result = subprocess.run([sys.executable, str(self.repo / "tools" / "clean-room")], cwd=self.repo, env=GIT_ENV, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("не настроен", result.stderr)


class CreateTagTests(GitServerCase):
    def test_tag_created_and_pushed(self):
        self.git(self.dev, "config", "user.name", "t")
        self.git(self.dev, "config", "user.email", "t@example.com")
        release.create_tag(self.dev, "release/deadline", self.a)
        tags = self.git(self.origin, "tag", "-l", "release/*").stdout.split()
        self.assertEqual(tags, ["release/deadline"])
        self.assertEqual(self.git(self.origin, "rev-parse", "release/deadline^{commit}").stdout.strip(), self.a)

    def test_existing_tag_is_not_overwritten(self):
        self.git(self.dev, "config", "user.name", "t")
        self.git(self.dev, "config", "user.email", "t@example.com")
        release.create_tag(self.dev, "release/deadline", self.a)
        with self.assertRaises(ValueError):
            release.create_tag(self.dev, "release/deadline", self.a)


class PolicySectionTests(unittest.TestCase):
    def raw(self):
        with policy_module.DEFAULT_PATH.open("rb") as handle:
            return tomllib.load(handle)

    def assert_rejected(self, mutate):
        data = copy.deepcopy(self.raw())
        mutate(data)
        with self.assertRaises(policy_module.PolicyError):
            policy_module.from_dict(data)

    def test_every_new_section_is_required(self):
        for section in ["risk", "merge", "append_only", "docs", "traceability", "guard", "release", "agent"]:
            with self.subTest(section=section):
                self.assert_rejected(lambda d, s=section: d.pop(s))

    def test_bad_tier_rejected(self):
        self.assert_rejected(lambda d: d["risk"].__setitem__("default", "critical"))
        self.assert_rejected(lambda d: d["risk"]["rules"][0].__setitem__("tier", "x"))

    def test_negative_or_missing_approvals_rejected(self):
        self.assert_rejected(lambda d: d["merge"]["approvals"].__setitem__("high", -1))
        self.assert_rejected(lambda d: d["merge"]["approvals"].pop("low"))

    def test_bad_issue_tier_rejected(self):
        self.assert_rejected(lambda d: d["merge"].__setitem__("issue_required_tiers", ["nope"]))

    def test_bad_regexes_rejected(self):
        self.assert_rejected(lambda d: d["append_only"].__setitem__("allowed_removed_lines", ["(bad"]))
        self.assert_rejected(lambda d: d["traceability"].__setitem__("id_pattern", "(bad"))

    def test_wrong_types_rejected(self):
        self.assert_rejected(lambda d: d["traceability"].__setitem__("test_required_groups", "FUN"))
        self.assert_rejected(lambda d: d["release"].__setitem__("require_clean_room", 1))
        self.assert_rejected(lambda d: d["merge"].__setitem__("required_checks", "pipeline"))

    def test_unknown_missing_test_severity_rejected(self):
        self.assert_rejected(lambda d: d["traceability"].__setitem__("missing_test_severity", "fatal"))

    def test_front_matter_rules_validated(self):
        self.assert_rejected(lambda d: d["docs"]["front_matter"][0].pop("glob"))
        self.assert_rejected(lambda d: d["docs"]["front_matter"][0].__setitem__("required", "type"))

    def test_real_policy_has_adr_rule(self):
        """Проверка номеров решений привязана к тому же пути, что и правило шапки."""
        from pipeline.checks.docs import ADR_GLOB
        self.assertIn(ADR_GLOB, [rule.glob for rule in POLICY.docs_front_matter])

    def test_required_checks_match_workflow_job_names(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml")
        if not ci.is_file():
            self.skipTest("ci.yml ещё не на месте")
        text = ci.read_text(encoding="utf-8")
        for name in POLICY.merge_required_checks:
            self.assertIn(f"name: {name}", text, f"обязательная проверка «{name}» должна совпадать с именем задания в ci.yml")


if __name__ == "__main__":
    unittest.main()
