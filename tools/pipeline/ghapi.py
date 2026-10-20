"""Минимальный клиент GitHub REST API на стандартной библиотеке.

Транспорт подменяемый, поэтому всё остальное тестируется без сети.
Токен нигде не выводится.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]

API_BASE = "https://api.github.com"


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (https, фиксированный хост)
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise ApiError(0, f"сеть недоступна: {exc.reason}") from exc


class Api:
    def __init__(self, token: str, repo: str, transport: Transport | None = None, base: str = API_BASE):
        if not token:
            raise ApiError(0, "не задан токен")
        if repo.count("/") != 1:
            raise ApiError(0, f"репозиторий должен иметь вид владелец/имя, получено '{repo}'")
        self._token = token
        self.repo = repo
        self._transport = transport or _urllib_transport
        self._base = base.rstrip("/")

    def request(self, method: str, path: str, payload: dict | None = None, ok: tuple[int, ...] = (200, 201, 202, 204)) -> Any:
        url = f"{self._base}/repos/{self.repo}{path}" if not path.startswith("http") else path
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "alpha-hack-pipeline",
        }
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, raw = self._transport(method, url, headers, body)
        if status not in ok:
            message = raw.decode("utf-8", errors="replace")[:300]
            raise ApiError(status, message.replace(self._token, "***"))
        if not raw:
            return None
        return json.loads(raw)

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def paginate(self, path: str, key: str | None = None, per_page: int = 100, max_pages: int = 20) -> list:
        """Все страницы списка. key задаёт поле со списком, если ответ — объект."""
        items: list = []
        separator = "&" if "?" in path else "?"
        for page in range(1, max_pages + 1):
            chunk = self.get(f"{path}{separator}per_page={per_page}&page={page}")
            batch = chunk[key] if key else chunk
            items += batch
            if len(batch) < per_page:
                break
        return items
