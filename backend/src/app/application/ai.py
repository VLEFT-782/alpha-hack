import logging
import time

from app.application.runtime import Runtime
from app.ports.services import AiAnswer, AiRequest, AiUnavailableError

NO_MODEL = "нет"
MS_IN_SECOND = 1000
logger = logging.getLogger(__name__)


def ask_ai(rt: Runtime, request: AiRequest) -> AiAnswer | None:
    """Единственный путь сценариев к модели: не бросает, при недоступности возвращает None.

    В журнал идут только код задачи, модель, длительность и исход: текст может содержать
    данные клиента (ADR-0021).
    """
    model = rt.ai.model if rt.ai is not None else None
    started = time.perf_counter()
    answer: AiAnswer | None = None
    if rt.ai is not None:
        try:
            answer = rt.ai.ask(request)
        except AiUnavailableError:
            answer = None
    elapsed = round((time.perf_counter() - started) * MS_IN_SECOND)
    outcome = "ответ" if answer is not None else "недоступна"
    logger.info(
        "Запрос к ИИ: задача %s, модель %s, %s мс, %s",
        request.task,
        model or NO_MODEL,
        elapsed,
        outcome,
    )
    return answer
