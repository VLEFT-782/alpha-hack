from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from types import MappingProxyType

from app.domain.audit import AuditAction
from app.domain.base import value_object
from app.domain.credit import ApplicationStatus, RiskGrade
from app.domain.dossier import MembershipStatus, ParticipantRole, TaxSystem
from app.domain.facts import FactCode, FactKind, FactValue, definition_of
from app.domain.money import Money
from app.domain.support import TicketTopic
from app.logic.formatting import format_money

ROLE_LABELS = MappingProxyType(
    {
        ParticipantRole.DIRECTOR: "Руководитель",
        ParticipantRole.OWNER: "Собственник",
        ParticipantRole.ACCOUNTANT: "Главный бухгалтер",
        ParticipantRole.OTHER: "Другая роль",
    }
)

TAX_LABELS = MappingProxyType(
    {
        TaxSystem.USN_INCOME: "УСН «доходы»",
        TaxSystem.USN_INCOME_EXPENSES: "УСН «доходы минус расходы»",
        TaxSystem.OSNO: "ОСНО",
        TaxSystem.PATENT: "Патент",
        TaxSystem.OTHER: "Другая",
    }
)

GRADE_LABELS = MappingProxyType(
    {
        RiskGrade.LOW: "низкий",
        RiskGrade.MEDIUM: "средний",
        RiskGrade.HIGH: "высокий",
    }
)

STATUS_LABELS = MappingProxyType({"active": "Действует", "liquidated": "Ликвидирована"})
HISTORY_LABELS = MappingProxyType({"present": "Есть", "none": "Нет кредитной истории"})
MOSCOW = timezone(timedelta(hours=3), "МСК")
YES = "Да"
NO = "Нет"


def role_label(raw: str) -> str:
    try:
        return ROLE_LABELS[ParticipantRole(raw)]
    except ValueError:
        return raw


def tax_label(raw: str) -> str:
    try:
        return TAX_LABELS[TaxSystem(raw)]
    except ValueError:
        return raw


def money_text(value: Money | Decimal | str) -> str:
    amount = value.amount if isinstance(value, Money) else Decimal(value)
    return format_money(Money(amount=amount))


def share_text(share: Decimal) -> str:
    """Доля выручки в процентах, целым числом: «27%»."""
    return f"{(share * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)}%"


def date_text(raw: str) -> str:
    return date.fromisoformat(raw).strftime("%d.%m.%Y")


def _bool_text(value: FactValue) -> str:
    return YES if value is True else NO


def _label_from(labels: Mapping[str, str]) -> Callable[[str], str]:
    return lambda raw: labels.get(raw, raw)


_KIND_FORMATTERS: Mapping[FactKind, Callable[[FactValue], str]] = MappingProxyType(
    {
        FactKind.BOOLEAN: _bool_text,
        FactKind.MONEY: lambda value: money_text(str(value)),
        FactKind.DATE: lambda value: date_text(str(value)),
    }
)

_CODE_FORMATTERS: Mapping[FactCode, Callable[[str], str]] = MappingProxyType(
    {
        FactCode.CLIENT_ROLE: role_label,
        FactCode.TAX_SYSTEM: tax_label,
        FactCode.REGISTRY_STATUS: _label_from(STATUS_LABELS),
        FactCode.BUREAU_HISTORY: _label_from(HISTORY_LABELS),
    }
)


def fact_value_text(code: FactCode, value: FactValue) -> str:
    """Значение факта для показа клиенту."""
    by_kind = _KIND_FORMATTERS.get(definition_of(code).kind)
    if by_kind is not None:
        return by_kind(value)
    return _CODE_FORMATTERS.get(code, str)(str(value))


@value_object
class StatusLabel:
    """Как статус выглядит для человека: название, цвет значка и что делать дальше."""

    title: str
    tone: str
    next_step: str


_S = ApplicationStatus
CLIENT_STATUS = MappingProxyType(
    {
        _S.IN_PROCESSING: StatusLabel(
            title="В обработке",
            tone="warn",
            next_step="Ожидайте решения: страница обновится сама.",
        ),
        _S.MANUAL_REVIEW: StatusLabel(
            title="В обработке",
            tone="warn",
            next_step="Ожидайте решения: ответ появится здесь, обновлять страницу не нужно.",
        ),
        _S.COUNTER_OFFER: StatusLabel(
            title="Банк предлагает другие условия",
            tone="warn",
            next_step="Посмотрите условия ниже: примите их или откажитесь.",
        ),
        _S.APPROVED: StatusLabel(
            title="Одобрена",
            tone="ok",
            next_step="Перейдите к оформлению: проверьте договор и подпишите его.",
        ),
        _S.REJECTED: StatusLabel(
            title="Отказ",
            tone="bad",
            next_step="Причина указана выше. Можно подать новую заявку на другой продукт.",
        ),
        _S.SIGNED: StatusLabel(
            title="Договор подписан",
            tone="ok",
            next_step="Перечисляем средства на счёт компании, это займёт несколько секунд.",
        ),
        _S.DISBURSED: StatusLabel(
            title="Кредит выдан",
            tone="ok",
            next_step="Средства на счёте компании. Условия и график платежей указаны в договоре.",
        ),
        _S.WITHDRAWN: StatusLabel(
            title="Заявка отозвана",
            tone="muted",
            next_step="Можно подать новую заявку в любой момент.",
        ),
    }
)
APPROVED_NO_CLOSING = StatusLabel(
    title="Одобрена",
    tone="ok",
    next_step=(
        "Оформление договора и выдача в этой версии прототипа не моделируются: "
        "для подписания договора обратитесь в банк."
    ),
)


def client_status_label(status: ApplicationStatus, *, extended: bool) -> StatusLabel:
    """Подпись статуса для клиента; одобренная заявка без расширенного режима заканчивается там."""
    if status is ApplicationStatus.APPROVED and not extended:
        return APPROVED_NO_CLOSING
    return CLIENT_STATUS[status]


BANK_STATUS = MappingProxyType(
    {
        _S.IN_PROCESSING: StatusLabel(title="Автоматическая оценка", tone="warn", next_step=""),
        _S.MANUAL_REVIEW: StatusLabel(title="Ручное рассмотрение", tone="warn", next_step=""),
        _S.COUNTER_OFFER: StatusLabel(title="Ждём ответа клиента", tone="warn", next_step=""),
        _S.APPROVED: StatusLabel(title="Одобрена", tone="ok", next_step=""),
        _S.REJECTED: StatusLabel(title="Отказ", tone="bad", next_step=""),
        _S.SIGNED: StatusLabel(title="Подписан, идёт выдача", tone="ok", next_step=""),
        _S.DISBURSED: StatusLabel(title="Выдан", tone="ok", next_step=""),
        _S.WITHDRAWN: StatusLabel(title="Отозвана клиентом", tone="muted", next_step=""),
    }
)
CLIENT_STEPS = ("Подача", "Рассмотрение", "Решение", "Подписание", "Выдача")
STEP_OF_STATUS = MappingProxyType(
    {
        _S.IN_PROCESSING: 1,
        _S.MANUAL_REVIEW: 1,
        _S.COUNTER_OFFER: 2,
        _S.REJECTED: 2,
        _S.WITHDRAWN: 2,
        _S.APPROVED: 3,
        _S.SIGNED: 4,
        _S.DISBURSED: 5,
    }
)
WAITING_FOR_BANK = frozenset({_S.IN_PROCESSING, _S.MANUAL_REVIEW, _S.SIGNED})
AUDIT_LABELS = MappingProxyType(
    {
        AuditAction.APPLICATION_SUBMITTED: "Заявка подана",
        AuditAction.AUTO_DECISION: "Автоматическое решение",
        AuditAction.SENT_TO_REVIEW: "Передана специалисту",
        AuditAction.REVIEW_TAKEN: "Взята в работу",
        AuditAction.REVIEW_RELEASED: "Возвращена в очередь",
        AuditAction.APPROVED: "Одобрена",
        AuditAction.REJECTED: "Отказ",
        AuditAction.COUNTER_OFFERED: "Предложены другие условия",
        AuditAction.COUNTER_ACCEPTED: "Клиент принял условия",
        AuditAction.WITHDRAWN: "Отозвана",
        AuditAction.SIGNED: "Договор подписан",
        AuditAction.DISBURSED: "Выдача",
        AuditAction.TICKET_OPENED: "Обращение открыто",
        AuditAction.TICKET_TAKEN: "Обращение взято",
        AuditAction.TICKET_RETURNED: "Обращение возвращено в очередь",
        AuditAction.TICKET_CLOSED: "Обращение закрыто",
        AuditAction.TICKET_REOPENED: "Обращение открыто повторно",
        AuditAction.MESSAGE_SENT: "Сообщение",
        AuditAction.NAME_CORRECTED: "Исправлено ФИО",
        AuditAction.ACCESS_REQUESTED: "Запрос доступа",
        AuditAction.ACCESS_GRANTED: "Доступ открыт",
        AuditAction.ACCESS_DECLINED: "Доступ отклонён",
        AuditAction.MEMBER_INVITED: "Приглашение",
        AuditAction.INVITATION_ACCEPTED: "Приглашение принято",
        AuditAction.INVITATION_DECLINED: "Приглашение отклонено",
        AuditAction.APPLICATION_VIEWED: "Сотрудник открыл заявку",
        AuditAction.STUCK_HANDED_OVER: "Передана специалисту по таймауту",
        AuditAction.DEMO_FAULT_CHANGED: "Сбой режима показа",
        AuditAction.DEMO_RESET: "Сброс демонстрации",
        AuditAction.POLICY_DRAFTED: "Черновик политики",
        AuditAction.POLICY_ACTIVATED: "Включение политики",
        AuditAction.POLICY_DISCARDED: "Отклонение политики",
    }
)
TOPIC_LABELS = MappingProxyType(
    {
        TicketTopic.NAME_CORRECTION: "Исправить ФИО",
        TicketTopic.QUESTION: "Вопрос",
    }
)


def datetime_text(moment: datetime) -> str:
    """Время для показа: по Москве, без секунд."""
    return moment.astimezone(MOSCOW).strftime("%d.%m.%Y %H:%M")


def time_text(moment: datetime) -> str:
    """Время суток по Москве с секундами: «12:03:41»."""
    return moment.astimezone(MOSCOW).strftime("%H:%M:%S")


MINUTES_IN_HOUR = 60
HOURS_IN_DAY = 24


def duration_text(span: timedelta) -> str:
    """Сколько прошло, коротко: «меньше минуты», «12 мин», «1 ч 5 мин», «2 дн. 3 ч»."""
    minutes = int(span.total_seconds() // MINUTES_IN_HOUR)
    if minutes < 1:
        return "меньше минуты"
    hours, rest = divmod(minutes, MINUTES_IN_HOUR)
    if hours == 0:
        return f"{rest} мин"
    days, hours = divmod(hours, HOURS_IN_DAY)
    if days == 0:
        return f"{hours} ч {rest} мин" if rest else f"{hours} ч"
    return f"{days} дн. {hours} ч" if hours else f"{days} дн."


KILOBYTE = 1024


def size_text(size: int) -> str:
    if size < KILOBYTE:
        return f"{size} Б"
    return f"{size / KILOBYTE:.1f} КБ".replace(".", ",")


MEMBER_LABELS = MappingProxyType(
    {
        MembershipStatus.ACTIVE: "доступ есть",
        MembershipStatus.REQUESTED: "запросил доступ",
        MembershipStatus.INVITED: "приглашён",
        MembershipStatus.DECLINED: "отклонено",
        MembershipStatus.REVOKED: "доступ отозван",
        MembershipStatus.REMOVED: "удалён",
    }
)
