"""Подключение ИИ: docs/features/ai-connector/spec.md (ADR-0021).

Требования: REQ-FUN-024 (основной сценарий работает без ИИ), REQ-CON-007 (только открытые веса),
REQ-CON-001 (без платных ресурсов). Сеть не используется: адаптер проверяется на подменённом
транспорте httpx, модель в веб-тестах и тестах обёртки — заглушка.
"""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace

import httpx
import pytest
from browser import Browser
from world import World

from app.adapters.ai import DisabledAiModel, OpenAiCompatibleModel, new_ai_client
from app.application.ai import ask_ai
from app.application.runtime import WORKER_NAME
from app.application.system import system_state
from app.domain.base import InvariantError
from app.domain.dossier import UserRole
from app.domain.system import Health
from app.ports.services import AiAnswer, AiModel, AiRequest, AiUnavailableError
from app.settings import AiSettings, load_ai_settings, load_app_settings

MODEL_URL = "http://model.test:8080"
ENDPOINT = "http://model.test:8080/v1/chat/completions"
MODEL_NAME = "qwen-test"
API_KEY = "example-ai-key-0001"
INSTRUCTION = "СЕКРЕТНАЯ-ИНСТРУКЦИЯ-МОДЕЛИ"
INPUT_TEXT = "ТЕКСТ-КЛИЕНТА-ООО-РОМАШКА"
ANSWER_TEXT = "ОТВЕТ-МОДЕЛИ-СИНТЕТИЧЕСКИЙ"
TASK = "support-draft"
LOGGER = "app.application.ai"
OFFICER = "ai-officer@example.ru"
DATABASE_URL = "postgresql+psycopg://alpha@localhost:5432/alpha"
AI_VARIABLES = ("AI_URL", "AI_MODEL", "AI_API_KEY", "AI_TIMEOUT_SECONDS")

type Handler = Callable[[httpx.Request], httpx.Response]


def make_request(*, choices: tuple[str, ...] = ()) -> AiRequest:
    return AiRequest(task=TASK, instruction=INSTRUCTION, text=INPUT_TEXT, choices=choices)


def completion(content: object) -> dict[str, object]:
    return {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}


class FakeModelServer:
    """Сервер модели на подменённом транспорте: запоминает запросы, отвечает заданным образом."""

    def __init__(self, reply: Handler | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self._reply = reply or (lambda _request: httpx.Response(200, json=completion("Готово")))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self._reply(request)

    def model(self, *, url: str = MODEL_URL, api_key: str | None = None) -> OpenAiCompatibleModel:
        client = httpx.Client(transport=httpx.MockTransport(self.handle))
        return OpenAiCompatibleModel(url=url, model=MODEL_NAME, client=client, api_key=api_key)


def answering(content: object) -> FakeModelServer:
    return FakeModelServer(lambda _request: httpx.Response(200, json=completion(content)))


class FakeAiModel:
    """Настроенная модель-заглушка: отвечает заданным текстом и считает вызовы."""

    def __init__(self, name: str = MODEL_NAME, text: str = ANSWER_TEXT) -> None:
        self._name = name
        self._text = text
        self.asked: list[AiRequest] = []

    @property
    def model(self) -> str | None:
        return self._name

    def ask(self, request: AiRequest) -> AiAnswer:
        self.asked.append(request)
        return AiAnswer(text=self._text, choice=None, model=self._name)


class FakeUnavailableAiModel:
    """Настроенная модель, сервер которой не отвечает."""

    @property
    def model(self) -> str | None:
        return MODEL_NAME

    def ask(self, request: AiRequest) -> AiAnswer:
        raise AiUnavailableError(request.task)


def staff_browser(world: World, email: str) -> Browser:
    world.staff(UserRole.CREDIT_OFFICER, email)
    browser = Browser(world)
    assert browser.login(email).status_code == 303
    return browser


def ai_log_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


# --- запрос к модели: код задачи (REQ-FUN-024) ---


@pytest.mark.parametrize(
    "task", ["support-draft", "second-opinion-2", "Statement-Markup", "a", "7"]
)
def test_request_with_valid_task_code_is_created(task: str) -> None:
    # REQ-FUN-024: код задачи — латиница, цифры, дефис.
    request = AiRequest(task=task, instruction=INSTRUCTION, text=INPUT_TEXT)
    assert request.task == task
    assert request.choices == ()


@pytest.mark.parametrize(
    "task",
    ["", "черновик", "support draft", "support_draft", "support.draft", "a/b", " support", "x\n"],
)
def test_request_with_invalid_task_code_is_not_created(task: str) -> None:
    # REQ-FUN-024: пустой код или знаки кроме латиницы, цифр и дефиса — запрос не создаётся.
    with pytest.raises(InvariantError):
        AiRequest(task=task, instruction=INSTRUCTION, text=INPUT_TEXT)


def test_request_replace_revalidates_task_code() -> None:
    # REQ-FUN-024
    with pytest.raises(InvariantError):
        replace(make_request(), task="плохой код")


def test_request_cannot_be_changed() -> None:
    request = make_request()
    with pytest.raises(FrozenInstanceError):
        request.task = "other"  # type: ignore[misc]


# --- выключенный модуль ---


def test_disabled_model_is_unavailable_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    # REQ-FUN-024: AI_URL не задан — «модель недоступна», обращений к сети нет.
    sent: list[httpx.Request] = []

    def forbidden_send(
        _client: httpx.Client, request: httpx.Request, **_: object
    ) -> httpx.Response:
        sent.append(request)
        raise httpx.ConnectError("сеть запрещена в тесте", request=request)

    monkeypatch.setattr(httpx.Client, "send", forbidden_send)
    model = DisabledAiModel()
    with pytest.raises(AiUnavailableError):
        model.ask(make_request())
    assert model.model is None
    assert sent == []


# --- модель по протоколу Chat Completions ---


@pytest.mark.parametrize("url", [MODEL_URL, f"{MODEL_URL}/"])
def test_request_goes_to_chat_completions_with_protocol_fields(url: str) -> None:
    # REQ-CON-007: протокол локальных серверов моделей с открытыми весами.
    server = answering("Черновик ответа")
    answer = server.model(url=url).ask(make_request())
    assert answer == AiAnswer(text="Черновик ответа", choice=None, model=MODEL_NAME)
    assert len(server.seen) == 1
    sent = server.seen[0]
    assert sent.method == "POST"
    assert str(sent.url) == ENDPOINT
    assert json.loads(sent.content) == {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": INSTRUCTION},
            {"role": "user", "content": INPUT_TEXT},
        ],
        "temperature": 0,
        "stream": False,
    }


def test_api_key_is_sent_as_bearer_header() -> None:
    server = answering("Готово")
    server.model(api_key=API_KEY).ask(make_request())
    assert server.seen[0].headers["Authorization"] == f"Bearer {API_KEY}"


def test_no_authorization_header_without_api_key() -> None:
    server = answering("Готово")
    server.model().ask(make_request())
    assert "Authorization" not in server.seen[0].headers


def _raise_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("нет связи", request=request)


def _raise_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("время ожидания истекло", request=request)


def _status(code: int) -> Handler:
    return lambda _request: httpx.Response(code, json=completion("Готово"))


def _body(content: bytes) -> Handler:
    return lambda _request: httpx.Response(200, content=content)


def _payload(payload: object) -> Handler:
    return lambda _request: httpx.Response(200, json=payload)


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(_raise_connect, id="нет-связи"),
        pytest.param(_raise_timeout, id="таймаут"),
        pytest.param(_status(500), id="код-500"),
        pytest.param(_status(503), id="код-503"),
        pytest.param(_status(404), id="код-404"),
        pytest.param(_status(401), id="код-401"),
        pytest.param(_body(b"<html>not json</html>"), id="не-json"),
        pytest.param(_body(b""), id="пустое-тело"),
        pytest.param(_payload([]), id="json-список"),
        pytest.param(_payload({}), id="нет-choices"),
        pytest.param(_payload({"choices": []}), id="пустой-choices"),
        pytest.param(_payload({"choices": [{"index": 0}]}), id="нет-message"),
        pytest.param(_payload({"choices": [{"message": {"role": "assistant"}}]}), id="нет-content"),
        pytest.param(_payload(completion(None)), id="content-null"),
        pytest.param(_payload(completion(42)), id="content-число"),
    ],
)
def test_any_model_failure_is_unavailable(reply: Handler) -> None:
    # REQ-FUN-024: любой сбой модели — «модель недоступна», а не ошибка страницы.
    model = FakeModelServer(reply).model()
    with pytest.raises(AiUnavailableError):
        model.ask(make_request())


def test_new_client_waits_no_longer_than_the_timeout() -> None:
    # AI_TIMEOUT_SECONDS ограничивает ожидание ответа модели.
    client = new_ai_client(3)
    try:
        assert client.timeout.read == 3
        assert client.timeout.connect == 3
    finally:
        client.close()


# --- выбор варианта ---


@pytest.mark.parametrize(
    ("content", "choices", "expected"),
    [
        ("да", ("да", "нет"), "да"),
        ("  НЕТ \n", ("да", "нет"), "нет"),
        ("approve", ("Approve", "Reject"), "Approve"),
        ("REJECT", ("Approve", " Reject "), " Reject "),
    ],
)
def test_answer_matching_a_choice_selects_the_original_choice(
    content: str, choices: tuple[str, ...], expected: str
) -> None:
    server = answering(content)
    answer = server.model().ask(make_request(choices=choices))
    assert answer.choice == expected
    assert answer.model == MODEL_NAME


@pytest.mark.parametrize(
    ("content", "choices"),
    [
        ("возможно", ("да", "нет")),
        ("да, наверное", ("да", "нет")),
        ("д", ("да", "нет")),
        ("да", ()),
    ],
)
def test_answer_not_matching_any_choice_keeps_the_text(
    content: str, choices: tuple[str, ...]
) -> None:
    server = answering(content)
    answer = server.model().ask(make_request(choices=choices))
    assert answer == AiAnswer(text=content, choice=None, model=MODEL_NAME)


# --- безопасный вызов ---


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(None, id="не-задана"),
        pytest.param(DisabledAiModel(), id="выключена"),
        pytest.param(FakeUnavailableAiModel(), id="недоступна"),
    ],
)
def test_safe_call_returns_no_answer_when_model_is_unavailable(model: AiModel | None) -> None:
    # REQ-FUN-024: «ответа нет» без исключения; сценарий идёт по запасному пути.
    world = World(ai=model)
    assert ask_ai(world.rt, make_request()) is None


def test_safe_call_without_ai_in_runtime_returns_no_answer() -> None:
    # REQ-FUN-024: по умолчанию модуль выключен.
    world = World()
    assert world.rt.ai is None
    assert ask_ai(world.rt, make_request()) is None


def test_safe_call_returns_the_model_answer() -> None:
    model = FakeAiModel()
    world = World(ai=model)
    answer = ask_ai(world.rt, make_request())
    assert answer == AiAnswer(text=ANSWER_TEXT, choice=None, model=MODEL_NAME)
    assert model.asked == [make_request()]


def test_safe_call_logs_task_model_duration_and_answer_without_texts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # REQ-FUN-024: в журнале код задачи, модель, длительность, исход; без текста запроса и ответа.
    caplog.set_level(logging.INFO, logger=LOGGER)
    ask_ai(World(ai=FakeAiModel()).rt, make_request())
    messages = ai_log_messages(caplog)
    assert len(messages) == 1
    line = messages[0]
    assert TASK in line
    assert MODEL_NAME in line
    assert re.search(r"\d+\s*мс", line)
    assert "ответ" in line
    assert "недоступна" not in line
    for secret in (INSTRUCTION, INPUT_TEXT, ANSWER_TEXT):
        assert secret not in caplog.text


def test_safe_call_log_is_info_level(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    ask_ai(World(ai=FakeAiModel()).rt, make_request())
    levels = [record.levelno for record in caplog.records if record.name == LOGGER]
    assert levels == [logging.INFO]


def test_safe_call_logs_unavailable_model(caplog: pytest.LogCaptureFixture) -> None:
    # REQ-FUN-024
    caplog.set_level(logging.INFO, logger=LOGGER)
    ask_ai(World(ai=FakeUnavailableAiModel()).rt, make_request())
    messages = ai_log_messages(caplog)
    assert len(messages) == 1
    line = messages[0]
    assert TASK in line
    assert MODEL_NAME in line
    assert re.search(r"\d+\s*мс", line)
    assert "недоступна" in line
    for secret in (INSTRUCTION, INPUT_TEXT):
        assert secret not in caplog.text


@pytest.mark.parametrize("model", [None, DisabledAiModel()], ids=["не-задана", "выключена"])
def test_safe_call_logs_disabled_module_as_no_model(
    model: AiModel | None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    ask_ai(World(ai=model).rt, make_request())
    messages = ai_log_messages(caplog)
    assert len(messages) == 1
    assert TASK in messages[0]
    assert "нет" in messages[0]
    assert "недоступна" in messages[0]


# --- настройка окружением ---


@pytest.fixture
def clean_ai_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in AI_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_ai_settings_default_to_disabled(clean_ai_env: pytest.MonkeyPatch) -> None:
    assert load_ai_settings() == AiSettings(
        url=None, model="local-model", api_key=None, timeout_seconds=10
    )


def test_ai_settings_are_read_from_environment(clean_ai_env: pytest.MonkeyPatch) -> None:
    clean_ai_env.setenv("AI_URL", MODEL_URL)
    clean_ai_env.setenv("AI_MODEL", MODEL_NAME)
    clean_ai_env.setenv("AI_API_KEY", API_KEY)
    clean_ai_env.setenv("AI_TIMEOUT_SECONDS", "3")
    assert load_ai_settings() == AiSettings(
        url=MODEL_URL, model=MODEL_NAME, api_key=API_KEY, timeout_seconds=3
    )


def test_empty_ai_url_and_key_mean_not_set(clean_ai_env: pytest.MonkeyPatch) -> None:
    clean_ai_env.setenv("AI_URL", "")
    clean_ai_env.setenv("AI_API_KEY", "")
    settings = load_ai_settings()
    assert settings.url is None
    assert settings.api_key is None


@pytest.mark.parametrize(("raw", "expected"), [("abc", 10), ("", 10), ("0", 1), ("-5", 1)])
def test_invalid_timeout_falls_back(
    clean_ai_env: pytest.MonkeyPatch, raw: str, expected: int
) -> None:
    clean_ai_env.setenv("AI_TIMEOUT_SECONDS", raw)
    assert load_ai_settings().timeout_seconds == expected


def test_app_settings_carry_ai_settings(clean_ai_env: pytest.MonkeyPatch) -> None:
    clean_ai_env.setenv("DATABASE_URL", DATABASE_URL)
    clean_ai_env.setenv("AI_URL", MODEL_URL)
    assert load_app_settings().ai == load_ai_settings()


# --- страница «Система» ---


@pytest.mark.parametrize("path", ["/bank/system", "/bank/system/panel"])
def test_system_page_shows_ai_module_is_not_connected(path: str) -> None:
    # REQ-FUN-024: модуль выключен, основной сценарий работает без него.
    browser = staff_browser(World(), OFFICER)
    page = browser.client.get(path)
    assert page.status_code == 200
    assert "ИИ-модуль" in page.text
    assert "не подключён" in page.text


@pytest.mark.parametrize("path", ["/bank/system", "/bank/system/panel"])
def test_system_page_shows_configured_model_without_calling_it(path: str) -> None:
    # REQ-FUN-024: строка описывает настройку и не обращается к модели.
    model = FakeAiModel()
    browser = staff_browser(World(ai=model), OFFICER)
    page = browser.client.get(path)
    assert page.status_code == 200
    assert "ИИ-модуль" in page.text
    assert MODEL_NAME in page.text
    assert "не подключён" not in page.text
    assert model.asked == []


def healthy_world(ai: AiModel | None = None) -> World:
    """Система без сбоев: фоновая работа отметилась, общее состояние «работает»."""
    world = World(ai=ai)
    with world.storage.transaction() as repos:
        repos.heartbeats.start(WORKER_NAME, world.clock.now())
    return world


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(None, id="не-задана"),
        pytest.param(FakeAiModel(), id="настроена"),
        pytest.param(FakeUnavailableAiModel(), id="недоступна"),
        pytest.param(DisabledAiModel(), id="выключена"),
    ],
)
def test_ai_module_does_not_change_overall_system_state(model: AiModel | None) -> None:
    # REQ-FUN-024: модуль необязателен и в общее состояние не входит.
    assert system_state(healthy_world(model).rt).overall is Health.OK


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(FakeAiModel(), id="настроена"),
        pytest.param(DisabledAiModel(), id="выключена"),
    ],
)
def test_ai_module_keeps_a_down_system_down(model: AiModel) -> None:
    # REQ-FUN-024: настроенный модуль не скрывает сбой фоновой работы.
    without_ai = system_state(World().rt).overall
    assert without_ai is Health.DOWN
    assert system_state(World(ai=model).rt).overall is without_ai
