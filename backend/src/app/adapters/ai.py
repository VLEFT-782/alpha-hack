import logging
from collections.abc import Mapping
from typing import Final

import httpx

from app.ports.services import AiAnswer, AiRequest, AiUnavailableError

COMPLETIONS_PATH: Final = "/v1/chat/completions"
logger = logging.getLogger(__name__)


def new_ai_client(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds)


class DisabledAiModel:
    """Модуль ИИ выключен: любой запрос недоступен, сеть не используется."""

    @property
    def model(self) -> str | None:
        return None

    def ask(self, request: AiRequest) -> AiAnswer:
        raise AiUnavailableError(request.task)


class OpenAiCompatibleModel:
    """Модель по протоколу Chat Completions: так отвечают локальные серверы Ollama и llama.cpp."""

    def __init__(
        self, url: str, model: str, client: httpx.Client, api_key: str | None = None
    ) -> None:
        self._endpoint = url.rstrip("/") + COMPLETIONS_PATH
        self._model = model
        self._client = client
        self._api_key = api_key

    @property
    def model(self) -> str | None:
        return self._model

    def ask(self, request: AiRequest) -> AiAnswer:
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": request.instruction},
                {"role": "user", "content": request.text},
            ],
            "temperature": 0,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            response = self._client.post(self._endpoint, json=body, headers=headers)
        except httpx.HTTPError as error:
            logger.warning("Модель ИИ не ответила: %s", type(error).__name__)
            raise AiUnavailableError(request.task) from error
        if not response.is_success:
            logger.warning("Модель ИИ вернула код %s", response.status_code)
            raise AiUnavailableError(request.task)
        text = _reply_text(response)
        return AiAnswer(text=text, choice=_chosen(text, request.choices), model=self._model)


def _reply_text(response: httpx.Response) -> str:
    """Текст из `choices[0].message.content`; всё остальное — ответ не по протоколу."""
    try:
        payload = response.json()
    except ValueError as error:
        raise AiUnavailableError from error
    choices = payload.get("choices") if isinstance(payload, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, Mapping) else None
    content = message.get("content") if isinstance(message, Mapping) else None
    if not isinstance(content, str):
        logger.warning("В ответе модели ИИ нет текста")
        raise AiUnavailableError
    return content


def _chosen(text: str, choices: tuple[str, ...]) -> str | None:
    said = text.strip().casefold()
    return next((choice for choice in choices if choice.strip().casefold() == said), None)
