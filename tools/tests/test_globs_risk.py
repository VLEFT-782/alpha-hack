"""Шаблоны путей и уровни риска."""
import unittest

import _bootstrap  # noqa: F401
from pipeline import globs, policy as policy_module, risk

POLICY = policy_module.load()


class GlobTests(unittest.TestCase):
    CASES = [
        ("policy.toml", "policy.toml", True),
        ("sub/policy.toml", "policy.toml", False),
        ("tools/check", "tools/**", True),
        ("tools/a/b/c.py", "tools/**", True),
        ("tools", "tools/**", False),
        ("docs/a.md", "docs/**/*.md", True),
        ("docs/x/y/a.md", "docs/**/*.md", True),
        ("docs/a.txt", "docs/**/*.md", False),
        ("README.md", "**/*.md", True),
        ("a/b/README.md", "**/*.md", True),
        ("src/tests/x.py", "**/tests/**", True),
        ("tests/x.py", "**/tests/**", True),
        ("src/x_test.py", "**/*_test.*", True),
        ("src/a/b.test.ts", "**/*.test.*", True),
        ("docs/decisions/0001-x.md", "docs/decisions/*.md", True),
        ("docs/decisions/sub/0001-x.md", "docs/decisions/*.md", False),
        ("a.b", "a?b", True),
        ("a/b", "a?b", False),
        (".github/workflows/ci.yml", ".github/**", True),
    ]

    def test_cases(self):
        for path, pattern, expected in self.CASES:
            with self.subTest(path=path, pattern=pattern):
                self.assertEqual(globs.match(path, pattern), expected)

    def test_backslashes_normalised(self):
        self.assertTrue(globs.match("tools\\check", "tools/**"))

    def test_special_characters_are_literal(self):
        self.assertTrue(globs.match("a+b.md", "a+b.md"))
        self.assertFalse(globs.match("aab.md", "a+b.md"))

    def test_match_any(self):
        self.assertTrue(globs.match_any("x.md", ["*.py", "*.md"]))
        self.assertFalse(globs.match_any("x.txt", ["*.py", "*.md"]))


class RiskTests(unittest.TestCase):
    def test_high_paths(self):
        for path in ["policy.toml", "tools/check", ".githooks/pre-commit", ".github/workflows/ci.yml", ".mcp.json",
                     ".claude/settings.json", ".claude/agents/x.md", "AGENTS.md", "CLAUDE.md"]:
            with self.subTest(path=path):
                self.assertEqual(risk.tier_of(path, POLICY), "high")

    def test_low_paths(self):
        self.assertEqual(risk.tier_of("docs/journal/2026-10-20.md", POLICY), "low")
        for path in ["docs/product/vision.md", "README.md", "docs/README.md"]:
            self.assertEqual(risk.tier_of(path, POLICY), "low", path)

    def test_normative_docs_stay_medium(self):
        for path in ["docs/requirements/functional.md", "docs/decisions/0004-x.md", "docs/process/workflow.md"]:
            self.assertEqual(risk.tier_of(path, POLICY), "medium", path)

    def test_default_is_medium(self):
        for path in ["src/app.py", "docs/requirements/quality.md", "docs/decisions/0001-x.md"]:
            with self.subTest(path=path):
                self.assertEqual(risk.tier_of(path, POLICY), "medium")

    def test_overall_takes_maximum(self):
        self.assertEqual(risk.overall(["docs/journal/a.md", "src/x.py"], POLICY), "medium")
        self.assertEqual(risk.overall(["docs/journal/a.md", "src/x.py", "tools/check"], POLICY), "high")
        self.assertEqual(risk.overall(["docs/journal/a.md"], POLICY), "low")

    def test_empty_change_is_low(self):
        self.assertEqual(risk.overall([], POLICY), "low")


if __name__ == "__main__":
    unittest.main()
