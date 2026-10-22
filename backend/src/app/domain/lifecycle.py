"""Допустимые переходы заявки и кто их выполняет: docs/architecture/state-machine.md."""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from app.domain.credit import ApplicationStatus


class ActorKind(StrEnum):
    SYSTEM = "system"
    CLIENT = "client"
    OFFICER = "officer"
    SUPPORT = "support"


_S = ApplicationStatus
_SYSTEM = frozenset({ActorKind.SYSTEM})
_CLIENT = frozenset({ActorKind.CLIENT})
_OFFICER = frozenset({ActorKind.OFFICER})

TRANSITIONS: Mapping[ApplicationStatus, Mapping[ApplicationStatus, frozenset[ActorKind]]] = (
    MappingProxyType(
        {
            _S.IN_PROCESSING: MappingProxyType(
                {
                    _S.APPROVED: _SYSTEM,
                    _S.REJECTED: _SYSTEM,
                    _S.MANUAL_REVIEW: _SYSTEM,
                    _S.WITHDRAWN: _CLIENT,
                }
            ),
            _S.MANUAL_REVIEW: MappingProxyType(
                {
                    _S.APPROVED: _OFFICER,
                    _S.REJECTED: _OFFICER,
                    _S.COUNTER_OFFER: _OFFICER,
                    _S.WITHDRAWN: _CLIENT,
                }
            ),
            _S.COUNTER_OFFER: MappingProxyType({_S.APPROVED: _CLIENT, _S.WITHDRAWN: _CLIENT}),
            _S.APPROVED: MappingProxyType({_S.SIGNED: _CLIENT, _S.WITHDRAWN: _CLIENT}),
            _S.SIGNED: MappingProxyType({_S.DISBURSED: _SYSTEM}),
            _S.REJECTED: MappingProxyType({}),
            _S.DISBURSED: MappingProxyType({}),
            _S.WITHDRAWN: MappingProxyType({}),
        }
    )
)

FINAL_STATUSES = frozenset(status for status, moves in TRANSITIONS.items() if not moves)


def is_open(status: ApplicationStatus, *, extended: bool) -> bool:
    """Занимает ли заявка компанию: без расширенного режима одобрение заканчивает путь."""
    if status is ApplicationStatus.APPROVED and not extended:
        return False
    return status not in FINAL_STATUSES


def can_move(current: ApplicationStatus, target: ApplicationStatus, actor: ActorKind) -> bool:
    """Разрешён ли переход из `current` в `target` этому исполнителю."""
    return actor in TRANSITIONS[current].get(target, frozenset())
