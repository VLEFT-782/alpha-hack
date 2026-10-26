"""Черновик ответа поддержки по шаблонам (docs/features/support-draft/spec.md): только то, что
клиент и так видит на своей странице, без скрытых порогов банка."""

import re
from typing import Final

from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus
from app.domain.support import TicketTopic
from app.logic.formatting import format_money

REQUEST_ID: Final = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)
CLOSING: Final = "Если остались вопросы — пишите здесь же."
FILE_RECEIVED: Final = (
    "Спасибо, документ получили. Проверим его и исправим ФИО в кабинете; данные реестра и бюро "
    "при этом не меняются."
)
FILE_NEEDED: Final = (
    "Чтобы исправить ФИО, приложите, пожалуйста, в этот чат скан или фото документа: "
    "свидетельства о браке или паспорта."
)
REQUEST_NOTED: Final = (
    "Спасибо за номер запроса: по нему видно, что произошло. Ваши данные не потеряны."
)
NO_APPLICATION: Final = (
    "Подать заявку можно со страницы компании: когда данные готовы, там есть кнопка "
    "«Подобрать продукт»."
)
MANUAL_APPROVED: Final = "Заявка на {amount} одобрена. Решение доступно на странице заявки."
STATUS_TEXT: Final = {
    ApplicationStatus.IN_PROCESSING: (
        "Заявка на {amount} по компании «{company}» обрабатывается: решение появится на странице "
        "заявки, обновлять её не нужно."
    ),
    ApplicationStatus.MANUAL_REVIEW: (
        "Заявка на {amount} по компании «{company}» у кредитного специалиста. Решение придёт на "
        "страницу заявки."
    ),
    ApplicationStatus.COUNTER_OFFER: (
        "По заявке на {amount} банк предложил другие условия: их можно принять или отклонить на "
        "странице заявки."
    ),
    ApplicationStatus.APPROVED: (
        "Заявка на {amount} одобрена. Осталось подписать договор на странице заявки."
    ),
    ApplicationStatus.REJECTED: (
        "По заявке на {amount} банк отказал. На странице заявки есть план: что можно изменить, "
        "чтобы подать снова."
    ),
    ApplicationStatus.SIGNED: (
        "Договор по заявке на {amount} подписан, средства перечисляются на счёт компании."
    ),
    ApplicationStatus.DISBURSED: (
        "Договор по заявке на {amount} подписан, средства перечислены на счёт компании."
    ),
    ApplicationStatus.WITHDRAWN: (
        "Заявка на {amount} отозвана: новую можно подать со страницы компании."
    ),
}


@value_object
class DraftContext:
    first_name: str
    patronymic: str | None
    topic: TicketTopic
    client_attached_file: bool
    last_client_text: str
    application: Application | None
    company_title: str | None
    extended_process: bool = True


def _greeting(context: DraftContext) -> str:
    name = (
        f"{context.first_name} {context.patronymic}" if context.patronymic else context.first_name
    )
    return f"Здравствуйте, {name}!"


def _topic(context: DraftContext) -> list[str]:
    parts: list[str] = []
    if context.topic is TicketTopic.NAME_CORRECTION:
        parts.append(FILE_RECEIVED if context.client_attached_file else FILE_NEEDED)
    if REQUEST_ID.search(context.last_client_text):
        parts.append(REQUEST_NOTED)
    return parts


def _application(context: DraftContext) -> str:
    application = context.application
    if application is None:
        return NO_APPLICATION
    text = STATUS_TEXT[application.status]
    if application.status is ApplicationStatus.APPROVED and not context.extended_process:
        text = MANUAL_APPROVED
    return text.format(
        amount=format_money(application.amount), company=context.company_title or "компании"
    )


def compose_draft(context: DraftContext) -> str:
    """Приветствие, ответ по теме, состояние последней заявки, завершение."""
    return "\n\n".join([_greeting(context), *_topic(context), _application(context), CLOSING])
