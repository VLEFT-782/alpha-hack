"""Ограничение частоты действий клиента: подача заявок и сообщения в поддержку (ADR-0020)."""

from enum import StrEnum

from app.application.runtime import Runtime
from app.domain.dossier import User


class Limited(StrEnum):
    SUBMISSION = "submission"
    MESSAGE = "message"


def seconds_to_wait(rt: Runtime, user: User, action: Limited) -> int | None:
    """Через сколько секунд повторить, если лимит действия исчерпан; иначе `None`."""
    if rt.limiter is None:
        return None
    limit = (
        rt.ops.submissions_per_minute
        if action is Limited.SUBMISSION
        else rt.ops.messages_per_minute
    )
    return rt.limiter.hit(f"{action.value}:{user.id}", limit, rt.clock.now())
