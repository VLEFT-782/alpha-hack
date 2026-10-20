"""Журналы и решения только дополняются: на настоящем git."""
import unittest

from test_cli import TempRepoCase

ADR = "---\ntype: decision\nid: ADR-0001\ndate: 2026-10-20\nstatus: proposed\n---\n\n# Решение\n\nТекст.\n"


class AppendOnlyTests(TempRepoCase):
    def setUp(self):
        super().setUp()
        self.write("docs/decisions/0001-x.md", ADR)
        self.write("docs/journal/2026-10-20.md", "---\ntype: journal\ndate: 2026-10-20\nstatus: draft\n---\n\nзапись 1\n")
        self.write("src/app.txt", "line 1\n")
        self.git("add", "-A")
        self.commit("feat: base")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    def change_and_check(self, relative, content):
        self.write(relative, content)
        self.git("add", "-A")
        self.commit("feat: change")
        return self.check("append-only", f"{self.base}..HEAD")

    def test_appending_lines_is_allowed(self):
        result = self.change_and_check("docs/journal/2026-10-20.md", (self.repo / "docs/journal/2026-10-20.md").read_text() + "запись 2\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rewriting_existing_line_fails(self):
        result = self.change_and_check("docs/decisions/0001-x.md", ADR.replace("Текст.", "Другой текст."))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("append-only-edit", result.stderr)

    def test_status_change_is_allowed(self):
        result = self.change_and_check("docs/decisions/0001-x.md", ADR.replace("status: proposed", "status: accepted"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_status_change_together_with_rewrite_fails(self):
        changed = ADR.replace("status: proposed", "status: accepted").replace("Текст.", "Другой текст.")
        self.assertEqual(self.change_and_check("docs/decisions/0001-x.md", changed).returncode, 1)

    def test_deleting_entry_fails(self):
        (self.repo / "docs/journal/2026-10-20.md").unlink()
        self.git("add", "-A")
        self.commit("feat: delete")
        result = self.check("append-only", f"{self.base}..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("append-only-delete", result.stderr)

    def test_adding_new_entry_is_allowed(self):
        result = self.change_and_check("docs/decisions/0002-y.md", ADR.replace("0001", "0002"))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unprotected_paths_may_be_rewritten(self):
        result = self.change_and_check("src/app.txt", "completely different\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_first_push_range_is_skipped(self):
        result = self.check("append-only", "0" * 40 + "..HEAD")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_diff_is_against_merge_base_not_tip(self):
        """PR, отставший от main, не должен получать чужие правки main как свои нарушения."""
        self.git("checkout", "-q", "-b", "feat/side")
        self.write("src/other.txt", "x\n")
        self.git("add", "-A")
        self.commit("feat: side")
        side = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("checkout", "-q", "main")
        journal = self.repo / "docs/journal/2026-10-20.md"
        self.write("docs/journal/2026-10-20.md", journal.read_text() + "запись, добавленная в main позже\n")
        self.git("add", "-A")
        self.commit("docs: main moves on")
        main_tip = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.check("append-only", f"{main_tip}..{side}")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
