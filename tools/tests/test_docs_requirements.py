"""Проверки документации, реестр требований и трассировка."""
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from pipeline import frontmatter, policy as policy_module
from pipeline.checks import docs as docs_checks
from pipeline.checks import requirements
from pipeline.findings import ERROR

POLICY = policy_module.load()


def rules(findings):
    return {f.rule for f in findings}


class FrontMatterParseTests(unittest.TestCase):
    def test_parses_flat_header(self):
        header, body = frontmatter.parse("---\ntype: decision\nid: ADR-0001\n---\n# Title\n")
        self.assertEqual(header, {"type": "decision", "id": "ADR-0001"})
        self.assertIn("# Title", body)

    def test_no_header(self):
        self.assertIsNone(frontmatter.parse("# Title\n")[0])

    def test_unclosed_header_is_none(self):
        self.assertIsNone(frontmatter.parse("---\ntype: x\n# Title\n")[0])

    def test_quotes_stripped(self):
        self.assertEqual(frontmatter.parse("---\ntitle: 'a b'\n---\n")[0], {"title": "a b"})


class FrontMatterCheckTests(unittest.TestCase):
    GOOD_ADR = "---\ntype: decision\nid: ADR-0007\ndate: 2026-10-20\nstatus: accepted\n---\nbody\n"

    def test_valid_adr_passes(self):
        self.assertEqual(docs_checks.check_front_matter({"docs/decisions/0007-x.md": self.GOOD_ADR}, POLICY), [])

    def test_missing_header_fails(self):
        found = docs_checks.check_front_matter({"docs/decisions/0007-x.md": "# no header\n"}, POLICY)
        self.assertIn("front-matter", rules(found))

    def test_missing_fields_fail(self):
        text = "---\ntype: decision\nid: ADR-0007\n---\n"
        found = docs_checks.check_front_matter({"docs/decisions/0007-x.md": text}, POLICY)
        self.assertEqual(rules(found), {"front-matter"})
        self.assertIn("date", found[0].message)

    def test_adr_name_must_start_with_number(self):
        found = docs_checks.check_front_matter({"docs/decisions/choice.md": self.GOOD_ADR}, POLICY)
        self.assertIn("adr-name", rules(found))

    def test_adr_id_must_match_number(self):
        found = docs_checks.check_front_matter({"docs/decisions/0008-x.md": self.GOOD_ADR}, POLICY)
        self.assertIn("adr-id", rules(found))

    def test_duplicate_adr_number(self):
        texts = {"docs/decisions/0007-a.md": self.GOOD_ADR, "docs/decisions/0007-b.md": self.GOOD_ADR}
        self.assertIn("adr-duplicate", rules(docs_checks.check_front_matter(texts, POLICY)))

    def test_journal_file_name_and_date(self):
        header = "---\ntype: journal\ndate: 2026-10-20\nstatus: draft\n---\n"
        for name in ["2026-10-20.md", "2026-10-20-охрана-main.md", "2026-10-20-guard.md"]:
            self.assertEqual(docs_checks.check_front_matter({f"docs/journal/{name}": header}, POLICY), [], name)
        for name in ["notes.md", "20261020.md", "2026-10-20_x.md"]:
            found = docs_checks.check_front_matter({f"docs/journal/{name}": header}, POLICY)
            self.assertIn("journal-name", [f.rule for f in found], name)
        found = docs_checks.check_front_matter({"docs/journal/2026-10-21-x.md": header}, POLICY)
        self.assertIn("journal-date", [f.rule for f in found])

    def test_journal_needs_header(self):
        found = docs_checks.check_front_matter({"docs/journal/2026-10-20.md": "text\n"}, POLICY)
        self.assertIn("front-matter", rules(found))
        ok = "---\ntype: journal\ndate: 2026-10-20\nstatus: draft\n---\n"
        self.assertEqual(docs_checks.check_front_matter({"docs/journal/2026-10-20.md": ok}, POLICY), [])

    def test_other_docs_not_checked(self):
        self.assertEqual(docs_checks.check_front_matter({"docs/product/vision.md": "no header"}, POLICY), [])


class LinkCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "a.md").write_text("x")
        (self.root / "docs" / "sub").mkdir()
        (self.root / "img.png").write_bytes(b"x")

    def check(self, text, path="docs/page.md"):
        return docs_checks.check_links(self.root, {path: text}, POLICY)

    def test_valid_links_pass(self):
        text = "[a](a.md) [dir](sub/) [img](../img.png) ![i](../img.png) [anchor](a.md#part) [root](/img.png)"
        self.assertEqual(self.check(text), [])

    def test_broken_link_fails_with_line_number(self):
        found = self.check("ok\n[x](missing.md)\n")
        self.assertEqual(rules(found), {"broken-link"})
        self.assertEqual(found[0].location, "docs/page.md:2")

    def test_external_and_anchor_links_ignored(self):
        self.assertEqual(self.check("[w](https://example.com/x) [m](mailto:a@b.c) [h](#head)"), [])

    def test_code_blocks_and_inline_code_ignored(self):
        text = "```\n[x](nowhere.md)\n```\n`[y](nowhere.md)`\n"
        self.assertEqual(self.check(text), [])

    def test_url_encoded_path(self):
        (self.root / "docs" / "my file.md").write_text("x")
        self.assertEqual(self.check("[f](my%20file.md)"), [])

    def test_severity_from_policy(self):
        self.assertEqual(self.check("[x](missing.md)")[0].severity, ERROR)


REQ_DOC = """# Требования

### REQ-FUN-001: Подача заявки
Приоритет: must
Статус: approved
Источник: case-brief.pdf, стр. 6

Описание.

### REQ-FUN-002: Статус заявки
Приоритет: should
Статус: draft
Источник: команда
"""


class RequirementParseTests(unittest.TestCase):
    def parse(self, text):
        return requirements.parse(text, "docs/requirements/x.md", POLICY)

    def test_valid_document(self):
        reqs, findings = self.parse(REQ_DOC)
        self.assertEqual(findings, [])
        self.assertEqual([r.id for r in reqs], ["REQ-FUN-001", "REQ-FUN-002"])
        self.assertEqual(reqs[0].priority, "must")
        self.assertEqual(reqs[0].status, "approved")
        self.assertEqual(reqs[0].source, "case-brief.pdf, стр. 6")

    def test_missing_fields_reported(self):
        _, findings = self.parse("### REQ-FUN-003: Без полей\nТекст\n")
        self.assertEqual(rules(findings), {"req-priority", "req-status", "req-source"})

    def test_invalid_values(self):
        text = "### REQ-FUN-003: X\nПриоритет: urgent\nСтатус: done\nИсточник: команда\n"
        self.assertEqual(rules(self.parse(text)[1]), {"req-priority", "req-status"})

    def test_bad_id_and_heading(self):
        _, findings = self.parse("### REQ-1: Плохой\n\n### REQ-FUN-001 без двоеточия\n")
        self.assertEqual(rules(findings), {"req-id", "req-heading"})

    def test_fields_belong_to_their_requirement(self):
        reqs, _ = self.parse(REQ_DOC)
        self.assertEqual(reqs[1].priority, "should")

    def test_code_fences_ignored(self):
        text = "```\n### REQ-FUN-009: В коде\n```\n"
        self.assertEqual(self.parse(text), ([], []))

    def test_next_heading_ends_requirement(self):
        text = "### REQ-FUN-001: A\nПриоритет: must\n## Другой раздел\nСтатус: approved\nИсточник: x\n"
        _, findings = self.parse(text)
        self.assertIn("req-status", rules(findings))


class TraceabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.write("docs/requirements/functional.md", REQ_DOC)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_check(self):
        paths = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())
        return requirements.check(self.root, paths, POLICY)

    def test_approved_must_without_test_is_a_warning_by_default(self):
        findings, summary = self.run_check()
        no_test = [f for f in findings if f.rule == "req-no-test"]
        self.assertEqual(len(no_test), 1)
        self.assertEqual(no_test[0].severity, "warn")
        self.assertEqual((summary.approved_must, summary.covered_must), (1, 0))

    def test_release_mode_makes_missing_test_an_error(self):
        paths = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())
        findings, _ = requirements.check(self.root, paths, POLICY, strict=True)
        self.assertEqual([f.severity for f in findings if f.rule == "req-no-test"], ["error"])

    def test_missing_tests_are_reported_in_one_finding(self):
        many = "".join(
            f"### REQ-FUN-{n:03d}: T{n}\nПриоритет: must\nСтатус: approved\nИсточник: команда\n\n" for n in range(1, 21)
        )
        self.write("docs/requirements/functional.md", many)
        findings, summary = self.run_check()
        self.assertEqual(len([f for f in findings if f.rule == "req-no-test"]), 1)
        self.assertEqual(summary.approved_must, 20)

    def test_groups_outside_test_required_are_not_demanded_a_test(self):
        doc = REQ_DOC.replace("REQ-FUN-001", "REQ-DOC-001")
        self.write("docs/requirements/functional.md", doc)
        findings, summary = self.run_check()
        self.assertEqual([f for f in findings if f.rule == "req-no-test"], [])
        self.assertEqual(summary.approved_must, 0)

    def test_reference_in_test_covers_requirement(self):
        self.write("tests/test_apply.py", "# REQ-FUN-001\ndef test_apply():\n    pass\n")
        findings, summary = self.run_check()
        self.assertEqual(findings, [])
        self.assertEqual(summary.covered_must, 1)

    def test_draft_and_non_must_need_no_test(self):
        self.write("docs/requirements/functional.md", REQ_DOC.replace("Статус: approved", "Статус: draft"))
        findings, summary = self.run_check()
        self.assertEqual(findings, [])
        self.assertEqual(summary.approved_must, 0)

    def test_dangling_reference_in_test(self):
        self.write("tests/test_x.py", "# REQ-FUN-001 REQ-FUN-777\n")
        findings, _ = self.run_check()
        dangling = [f for f in findings if f.rule == "req-dangling"]
        self.assertEqual(len(dangling), 1)
        self.assertIn("REQ-FUN-777", dangling[0].message)

    def test_dangling_reference_in_doc(self):
        self.write("tests/test_x.py", "# REQ-FUN-001\n")
        self.write("docs/architecture/overview.md", "Реализует REQ-FUN-404.\n")
        findings, _ = self.run_check()
        self.assertIn("req-dangling", rules(findings))

    def test_references_in_journal_and_process_docs_ignored(self):
        self.write("tests/test_x.py", "# REQ-FUN-001\n")
        self.write("docs/journal/2026-10-20.md", "Пример REQ-FUN-404.\n")
        self.write("docs/process/documentation.md", "Пример REQ-FUN-405.\n")
        findings, _ = self.run_check()
        self.assertEqual(findings, [])

    def test_pipeline_tests_are_not_scanned(self):
        self.write("tests/test_x.py", "# REQ-FUN-001\n")
        self.write("tools/tests/test_fixture.py", "REQ-FUN-999\n")
        findings, _ = self.run_check()
        self.assertEqual(findings, [])

    def test_duplicate_requirement(self):
        self.write("docs/requirements/other.md", REQ_DOC)
        self.write("tests/test_x.py", "# REQ-FUN-001\n")
        findings, _ = self.run_check()
        self.assertIn("req-duplicate", rules(findings))

    def test_registry_ids(self):
        paths = ["docs/requirements/functional.md", "src/a.py"]
        ids = requirements.registry_ids(self.root, paths, POLICY)
        self.assertEqual(ids, {"REQ-FUN-001", "REQ-FUN-002"})

    def test_summary_format(self):
        _, summary = self.run_check()
        self.assertIn("требований 2", summary.format())


if __name__ == "__main__":
    unittest.main()
