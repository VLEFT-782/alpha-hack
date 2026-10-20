"""Спецификации фич, раскладка каталогов и tools/status."""
import dataclasses
import json
import unittest

import _bootstrap  # noqa: F401
from pipeline import policy as policy_module, status
from pipeline.checks import features

from test_cli import TempRepoCase

POLICY = policy_module.load()

READY = """---
type: feature
status: ready
owner: anna
touches: screen:S-cabinet, state:submitted
---

# Фича: подача заявки

## Цель

Клиент подаёт заявку.

## Требования

REQ-FUN-006

## Критерии приёмки

- Когда клиент заполнил форму, тогда заявка сохраняется

## Открытые вопросы

- [x] Нужен ли черновик? Да, сохраняется автоматически.
"""

ARCH = "# Экраны\n\n### S-cabinet: кабинет клиента\n\n# Состояния\n\n- submitted: заявка подана\n"


def run(paths_texts, policy=POLICY, files=None):
    texts = dict(paths_texts)
    return features.check(_FakeRoot(files or {}), sorted(set(texts) | set(files or {})), texts, policy)


class _FakeRoot:
    """Путь-заглушка: файлы, которых нет в texts, читаются из словаря (картинки)."""

    def __init__(self, files):
        self.files = files

    def __truediv__(self, path):
        return _FakeFile(self.files.get(path))


class _FakeFile:
    def __init__(self, size):
        self.size = size

    def exists(self):
        return self.size is not None

    def stat(self):
        return type("S", (), {"st_size": self.size})()

    def read_text(self, **_):
        raise FileNotFoundError


def rules(findings, severity=None):
    return sorted({f.rule for f in findings if severity is None or f.severity == severity})


class FeatureSpecTests(unittest.TestCase):
    def test_ready_feature_with_described_architecture_passes(self):
        findings = run({"docs/features/apply/spec.md": READY, "docs/architecture/screens.md": ARCH})
        self.assertEqual(rules(findings, "error"), [], findings)

    def test_ready_with_open_question_is_not_ready(self):
        text = READY.replace("- [x] Нужен ли черновик?", "- [ ] Нужен ли черновик?")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-not-ready", rules(findings, "error"))

    def test_draft_with_open_questions_is_fine(self):
        text = READY.replace("status: ready", "status: draft").replace("- [x]", "- [ ]")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        self.assertEqual(rules(findings, "error"), [])

    def test_ready_needs_requirement_and_criteria_list(self):
        text = READY.replace("REQ-FUN-006", "потом").replace("- Когда клиент", "Когда клиент")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        messages = " ".join(f.message for f in findings)
        self.assertIn("REQ-", messages)
        self.assertIn("списком", messages)

    def test_touch_must_exist_in_architecture(self):
        findings = run({"docs/features/apply/spec.md": READY})  # архитектуры ещё нет
        self.assertIn("feature-touches", rules(findings, "error"))

    def test_unknown_touch_is_only_a_warning_for_draft(self):
        text = READY.replace("status: ready", "status: draft")
        findings = run({"docs/features/apply/spec.md": text})
        self.assertEqual(rules(findings, "error"), [])
        self.assertIn("feature-touches", rules(findings, "warn"))

    def test_touch_id_must_match_whole_token(self):
        arch = "### S-cabinet-old\n- submittedX\n"
        findings = run({"docs/features/apply/spec.md": READY, "docs/architecture/a.md": arch})
        self.assertIn("feature-touches", rules(findings, "error"))

    def test_bad_touch_kind(self):
        text = READY.replace("screen:S-cabinet", "window:S-cabinet")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-touches", rules(findings, "error"))

    def test_header_and_sections_required(self):
        findings = run({"docs/features/apply/spec.md": "# Без шапки\n"})
        self.assertIn("feature-header", rules(findings))
        text = READY.replace("## Открытые вопросы", "## Вопросы").replace("owner: anna\n", "")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-section", rules(findings))
        self.assertIn("feature-header", rules(findings))

    def test_status_must_be_known(self):
        text = READY.replace("status: ready", "status: done")
        findings = run({"docs/features/apply/spec.md": text, "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-header", rules(findings))

    def test_slug_format(self):
        findings = run({"docs/features/Apply_Form/spec.md": READY, "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-slug", rules(findings))

    def test_overlapping_features_warned(self):
        other = READY.replace("owner: anna", "owner: bob")
        findings = run({"docs/features/apply/spec.md": READY, "docs/features/promo/spec.md": other,
                        "docs/architecture/screens.md": ARCH})
        self.assertIn("feature-overlap", rules(findings, "warn"))
        self.assertEqual(rules(findings, "error"), [])

    def test_dropped_features_do_not_overlap(self):
        other = READY.replace("status: ready", "status: dropped")
        findings = run({"docs/features/apply/spec.md": READY, "docs/features/old/spec.md": other,
                        "docs/architecture/screens.md": ARCH})
        self.assertNotIn("feature-overlap", rules(findings))

    def test_image_must_be_described(self):
        files = {"docs/features/apply/design/01-form.png": 2048}
        texts = {"docs/features/apply/spec.md": READY, "docs/architecture/screens.md": ARCH}
        self.assertIn("feature-image", rules(run(texts, files=files), "error"))
        texts["docs/features/apply/design/design.md"] = "![форма](01-form.png)\n\nНа экране форма из трёх полей."
        self.assertNotIn("feature-image", rules(run(texts, files=files)))

    def test_image_referenced_from_other_feature_does_not_count(self):
        files = {"docs/features/apply/design/01-form.png": 10}
        texts = {"docs/features/apply/spec.md": READY, "docs/architecture/screens.md": ARCH,
                 "docs/features/other/spec.md": READY.replace("## Цель", "01-form.png\n\n## Цель")}
        self.assertIn("feature-image", rules(run(texts, files=files), "error"))

    def test_large_image_warned(self):
        files = {"docs/features/apply/design/big.png": 5 * 1024 * 1024}
        texts = {"docs/features/apply/spec.md": READY + "\nbig.png\n", "docs/architecture/screens.md": ARCH}
        self.assertIn("feature-image-size", rules(run(texts, files=files), "warn"))

    def test_parse_counts_open_questions(self):
        feature = features.parse("docs/features/x/spec.md", READY.replace("- [x]", "- [ ]") + "- [ ] Ещё?\n")
        self.assertEqual((feature.slug, feature.status, feature.owner, feature.open_questions), ("x", "ready", "anna", 2))


class LayoutTests(unittest.TestCase):
    def test_known_roots_and_docs_dirs_pass(self):
        paths = ["README.md", "docs/features/x/spec.md", "docs/architecture/a.md", "backend/src/app/x.py", "prompts/start.md"]
        self.assertEqual(features.check_layout(paths, POLICY), [])

    def test_new_root_rejected_once(self):
        findings = features.check_layout(["frontend/a.ts", "frontend/b.ts"], POLICY)
        self.assertEqual([f.rule for f in findings], ["layout-root"])

    def test_new_docs_dir_rejected(self):
        self.assertEqual([f.rule for f in features.check_layout(["docs/notes/a.md"], POLICY)], ["layout-docs"])

    def test_root_files_are_not_checked(self):
        self.assertEqual(features.check_layout(["notes.txt"], POLICY), [])

    def test_files_directly_in_docs_allowed(self):
        self.assertEqual(features.check_layout(["docs/README.md"], POLICY), [])

    def test_current_repository_fits_the_layout(self):
        from pipeline import gitutil
        from test_cli import ROOT
        self.assertEqual(features.check_layout(gitutil.worktree_files(ROOT), POLICY), [])


class PolicySectionsTests(unittest.TestCase):
    def test_sections_are_optional(self):
        import tomllib
        from test_cli import ROOT
        data = tomllib.loads((ROOT / "policy.toml").read_text(encoding="utf-8"))
        data.pop("layout"), data.pop("features")
        pol = policy_module.from_dict(data)
        self.assertEqual(pol.layout_allowed_roots, ())
        self.assertEqual(pol.features_statuses, ("draft", "ready", "dropped"))

    def test_real_policy_has_layout_and_two_maintainers(self):
        self.assertIn("docs", POLICY.layout_allowed_roots)
        self.assertIn("features", POLICY.layout_allowed_docs_dirs)
        self.assertGreaterEqual(len(POLICY.merge_maintainers), 2)

    def test_prompts_are_closed(self):
        from pipeline import risk
        self.assertEqual(risk.tier_of("prompts/modeling.md", POLICY), "high")

    def test_bad_image_limit_rejected(self):
        import tomllib
        from test_cli import ROOT
        data = tomllib.loads((ROOT / "policy.toml").read_text(encoding="utf-8"))
        data["features"]["max_image_kb"] = 0
        with self.assertRaises(policy_module.PolicyError):
            policy_module.from_dict(data)


class FullCheckTests(TempRepoCase):
    def test_check_full_reports_feature_problems(self):
        self.write("docs/features/apply/spec.md", READY)  # архитектуры нет: ready не проходит
        result = self.check("full")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("feature-touches", result.stderr)

    def test_check_full_reports_unknown_root(self):
        self.write("frontend/app.ts", "x\n")
        result = self.check("full")
        self.assertIn("layout-root", result.stderr)


class StatusTests(TempRepoCase):
    def test_collect_without_network_or_github(self):
        self.write("docs/features/apply/spec.md", READY.replace("- [x]", "- [ ]"))
        self.write(".pipeline/session.json", json.dumps({"mode": "modeling", "feature": "docs/features/apply/spec.md"}))
        self.git("add", "-A")
        self.commit("init")
        state = status.collect(self.repo, POLICY, fetch=False)
        self.assertEqual(state["features"][0]["slug"], "apply")
        self.assertEqual(state["features"][0]["open_questions"], 1)
        self.assertEqual(state["session"]["mode"], "modeling")
        names = {item["name"] for item in state["environment"]}
        self.assertTrue({"python", "git-хуки", "claude-code", "docker"} <= names)
        text = status.render(state)
        self.assertIn("apply: ready", text)
        self.assertIn("открытых вопросов: 1", text)

    def test_summary_is_markdown_without_environment(self):
        self.write("docs/features/apply/spec.md", READY)
        self.write("docs/requirements/functional.md", "### REQ-FUN-006: Подача\nПриоритет: must\nСтатус: approved\nИсточник: команда\n")
        self.git("add", "-A")
        self.commit("init")
        state = status.collect(self.repo, POLICY, fetch=False)
        text = status.render_summary(state)
        self.assertIn("**Требования:** требований 1", text)
        self.assertIn("| apply | ready | anna | 0 |", text)
        self.assertNotIn("python", text)
        self.assertNotIn("git-хуки", text)

    def test_summary_without_features(self):
        self.git("add", "-A")
        self.commit("init")
        text = status.render_summary(status.collect(self.repo, POLICY, fetch=False))
        self.assertIn("Пока нет ни одной", text)

    def test_version_parse(self):
        self.assertEqual(status._version("2.1.261 (Claude Code)"), (2, 1, 261))
        self.assertLess(status._version("2.1.261"), status.MIN_CLAUDE)
        self.assertIsNone(status._version("нет"))


if __name__ == "__main__":
    unittest.main()
