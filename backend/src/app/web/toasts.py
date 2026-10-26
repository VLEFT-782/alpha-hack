"""Короткие уведомления о результате действия: закрытый список, передаётся через cookie."""

from enum import StrEnum
from types import MappingProxyType

from fastapi import Request, Response
from fastapi.responses import RedirectResponse

TOAST_COOKIE = "toast"
TOAST_MAX_AGE_SECONDS = 30
SEE_OTHER = 303


class Toast(StrEnum):
    SUBMITTED = "submitted"
    OFFER_ACCEPTED = "offer_accepted"
    OFFER_DECLINED = "offer_declined"
    WITHDRAWN = "withdrawn"
    SIGNED = "signed"
    DECISION_SAVED = "decision_saved"
    MESSAGE_SENT = "message_sent"
    INVITED = "invited"


TOAST_TEXT = MappingProxyType(
    {
        Toast.SUBMITTED: "Заявка подана. Мы сообщим о решении здесь.",
        Toast.OFFER_ACCEPTED: "Условия приняты.",
        Toast.OFFER_DECLINED: "Вы отказались от условий, заявка закрыта.",
        Toast.WITHDRAWN: "Заявка отозвана.",
        Toast.SIGNED: "Договор подписан. Перечисляем средства.",
        Toast.DECISION_SAVED: "Решение сохранено.",
        Toast.MESSAGE_SENT: "Сообщение отправлено.",
        Toast.INVITED: (
            "Приглашение отправлено. Если у человека есть кабинет с этим адресом, "
            "оно придёт к нему."
        ),
    }
)


def remember_toast(response: Response, toast: Toast) -> None:
    """Уведомление, которое следующая страница покажет один раз."""
    response.set_cookie(
        TOAST_COOKIE, toast.value, max_age=TOAST_MAX_AGE_SECONDS, httponly=True, samesite="lax"
    )


def redirect_with_toast(url: str, toast: Toast) -> RedirectResponse:
    response = RedirectResponse(url, status_code=SEE_OTHER)
    remember_toast(response, toast)
    return response


def read_toast(request: Request) -> str | None:
    """Текст уведомления из закрытого списка; неизвестное значение игнорируется."""
    raw = request.cookies.get(TOAST_COOKIE)
    try:
        return TOAST_TEXT[Toast(raw)] if raw else None
    except ValueError:
        return None


def clear_toast(response: Response) -> None:
    response.delete_cookie(TOAST_COOKIE)
