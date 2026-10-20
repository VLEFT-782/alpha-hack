"""Минимальный разбор шапки документа (плоские пары 'ключ: значение' между '---')."""
from __future__ import annotations


def parse(text: str) -> tuple[dict[str, str] | None, str]:
    """Возвращает (шапка или None, тело). Шапка None, если её нет или она не закрыта."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    header: dict[str, str] = {}
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            return header, "\n".join(lines[index + 1 :])
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            return None, text
        header[key.strip()] = value.strip().strip("'\"")
    return None, text
