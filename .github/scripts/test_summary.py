#!/usr/bin/env python3
"""Сводка запуска pytest для страницы запуска в GitHub Actions (Markdown в stdout).

Использование: test_summary.py junit.xml [coverage.xml] >> "$GITHUB_STEP_SUMMARY". Только стандартная библиотека.
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SLOWEST = 8
MAX_FAILURES = 20


def load(path: Path) -> list[ET.Element]:
    root = ET.parse(path).getroot()
    return list(root.iter("testcase"))


def outcome(case: ET.Element) -> str:
    for tag, name in (("failure", "failed"), ("error", "failed"), ("skipped", "skipped")):
        if case.find(tag) is not None:
            return name
    return "passed"


def title(case: ET.Element) -> str:
    return f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")


def summary(cases: list[ET.Element]) -> str:
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    for case in cases:
        counts[outcome(case)] += 1
    total_time = sum(float(case.get("time", 0)) for case in cases)
    mark = "✅" if counts["failed"] == 0 else "❌"
    lines = [
        f"## {mark} Тесты бэкенда",
        "",
        "| Прошли | Упали | Пропущены | Всего | Время |",
        "|---:|---:|---:|---:|---:|",
        f"| {counts['passed']} | {counts['failed']} | {counts['skipped']} | {len(cases)} | {total_time:.0f} с |",
        "",
    ]
    failed = [case for case in cases if outcome(case) == "failed"]
    if failed:
        lines += ["### Упавшие", ""]
        for case in failed[:MAX_FAILURES]:
            node = case.find("failure") if case.find("failure") is not None else case.find("error")
            reason = (node.get("message", "") if node is not None else "").splitlines()
            lines.append(f"- `{title(case)}`: {reason[0][:200] if reason else ''}")
        lines.append("")
    slowest = sorted(cases, key=lambda case: float(case.get("time", 0)), reverse=True)[:SLOWEST]
    lines += ["<details><summary>Самые медленные тесты</summary>", "", "| Тест | Секунд |", "|---|---:|"]
    lines += [f"| `{title(case)}` | {float(case.get('time', 0)):.1f} |" for case in slowest]
    lines += ["", "</details>"]
    skipped = [case for case in cases if outcome(case) == "skipped"]
    if skipped:
        reasons = {case.find("skipped").get("message", "")[:120] for case in skipped}  # type: ignore[union-attr]
        lines += ["", f"Пропущено {len(skipped)}: " + "; ".join(sorted(reasons))]
    return "\n".join(lines)


def percent(value: str | None) -> str:
    return f"{float(value) * 100:.1f}%" if value else "н/д"


def coverage_summary(path: Path) -> str:
    root = ET.parse(path).getroot()
    lines = [
        "",
        "## Покрытие кода тестами",
        "",
        "| Строки | Ветвления |",
        "|---:|---:|",
        f"| {percent(root.get('line-rate'))} | {percent(root.get('branch-rate'))} |",
        "",
        "<details><summary>По пакетам (сначала наименее покрытые)</summary>",
        "",
        "| Пакет | Строки | Ветвления |",
        "|---|---:|---:|",
    ]
    packages = sorted(root.iter("package"), key=lambda item: float(item.get("line-rate", 1)))
    lines += [
        f"| `{item.get('name', '').removeprefix('src.')}` | {percent(item.get('line-rate'))} | {percent(item.get('branch-rate'))} |"
        for item in packages
    ]
    lines += ["", "</details>"]
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) not in (2, 3):
        sys.stderr.write("использование: test_summary.py junit.xml [coverage.xml]\n")
        return 2
    path = Path(sys.argv[1])
    if not path.is_file():
        print("## ❌ Тесты бэкенда\n\nФайл отчёта не создан: тесты не дошли до запуска.")
        return 0
    print(summary(load(path)))
    if len(sys.argv) == 3 and Path(sys.argv[2]).is_file():
        print(coverage_summary(Path(sys.argv[2])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
