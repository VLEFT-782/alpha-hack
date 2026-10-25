"""Помощник тестов: лента кредитов приходит порциями, этот код дочитывает её до конца."""

import html as html_lib
import re

from fastapi.testclient import TestClient

SENTINEL = re.compile(r'class="feed-more" hx-get="([^"]+)"')
HX = {"HX-Request": "true"}
MAX_CHUNKS = 60


def expand(client: TestClient, first: str) -> str:
    """Страница плюс все порции, которые браузер подгрузил бы при прокрутке."""
    result = current = first
    for _ in range(MAX_CHUNKS):
        found = SENTINEL.search(current)
        if found is None:
            return result
        current = client.get(html_lib.unescape(found.group(1)), headers=HX).text
        result += current
    raise AssertionError("лента не заканчивается")
