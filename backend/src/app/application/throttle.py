"""Ограничение частоты действий клиента: подача заявок и сообщения в поддержку (ADR-0020).

Сотрудников банка лимит не касается: он защищает от потока действий снаружи, а поддержка
отвечает подряд на много обращений. Повтор той же подачи (тот же ключ) не считается новой
подачей: идемпотентность важнее лимита."""

from enum import StrEnum

from app.application.applications import SubmissionRequest
from app.application.runtime import Runtime
from app.domain.dossier import User


class Limited(StrEnum):
    SUBMISSION = "submission"
    MESSAGE = "message"


def seconds_to_wait(rt: Runtime, user: User, action: Limited) -> int | None:
    """Через сколько секунд повторить, если лимит действия исчерпан; иначе `None`."""
    if rt.limiter is None or user.is_staff:
        return None
    limit = (
        rt.ops.submissions_per_minute
        if action is Limited.SUBMISSION
        else rt.ops.messages_per_minute
    )
    return rt.limiter.hit(f"{action.value}:{user.id}", limit, rt.clock.now())


def submission_wait(rt: Runtime, user: User, submission: SubmissionRequest) -> int | None:
    """Как `seconds_to_wait` для подачи, но повтор уже поданной заявки лимит не тратит."""
    with rt.storage.transaction() as repos:
        repeat = repos.applications.find_by_key(submission.company_id, submission.request_key)
    if repeat is not None:
        return None
    return seconds_to_wait(rt, user, Limited.SUBMISSION)
