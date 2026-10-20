"""Шаблоны путей с поддержкой **.

Путь сравнивается целиком, от корня репозитория, с разделителем '/'.
  *    любые символы внутри одного каталога
  **   любая глубина (в том числе нулевая, если за ней идёт '/')
  ?    один символ внутри каталога
Чтобы совпасть на любой глубине, шаблон начинают с '**/'.
"""
from __future__ import annotations

import re
from functools import lru_cache


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif char == "*":
            out.append("[^/]*")
            i += 1
        elif char == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(char))
            i += 1
    return re.compile("".join(out) + r"\Z")


def match(path: str, pattern: str) -> bool:
    return _compile(pattern).match(path.replace("\\", "/")) is not None


def match_any(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(match(path, pattern) for pattern in patterns)
