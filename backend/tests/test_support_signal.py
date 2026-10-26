"""Отметка нового ответа в поддержке: кружок у вкладки «Поддержка» и у «Обращений» (ADR-0022).

Клиенту сервер сообщает, когда поддержка писала в последний раз, а «прочитано» помнит браузер.
Сотруднику сообщает, сколько открытых обращений ждут его ответа.
"""

import re
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from browser import Browser
from test_bank_web import staff_browser
from test_web import signed_in
from world import World

from app.application.support import (
    NewTicket,
    SupportSignal,
    TicketSaved,
    close_ticket,
    open_ticket,
    post_message,
    support_signal,
    take_ticket,
)
from app.domain.dossier import User, UserRole
from app.domain.support import TicketTopic

SUPPORT_EMAIL = "support@example.ru"


@pytest.fixture
def world() -> World:
    return World()


def ticket(world: World, client: User) -> UUID:
    new = NewTicket(topic=TicketTopic.QUESTION, subject="Срок решения", text="Когда решение?")
    result = open_ticket(world.rt, client, new)
    assert isinstance(result, TicketSaved)
    return result.ticket.id


def test_client_without_replies_has_no_signal(world: World) -> None:
    client = world.register()
    assert support_signal(world.rt, client) == SupportSignal(last_reply_at=None, waiting=0)
    ticket(world, client)
    assert support_signal(world.rt, client).last_reply_at is None


def test_client_learns_when_support_wrote_last(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    support = world.staff(UserRole.SUPPORT, SUPPORT_EMAIL)
    take_ticket(world.rt, support, ticket_id)
    world.clock.advance(timedelta(minutes=2))
    replied_at = world.clock.now()
    post_message(world.rt, support, ticket_id, "Обычно несколько минут", None)
    world.clock.advance(timedelta(minutes=1))
    post_message(world.rt, client, ticket_id, "Спасибо", None)
    assert support_signal(world.rt, client).last_reply_at == replied_at


def test_support_counts_tickets_waiting_for_its_answer(world: World) -> None:
    first_client = world.register()
    first = ticket(world, first_client)
    ticket(world, world.register("boris@example.ru"))
    mine = world.staff(UserRole.SUPPORT, SUPPORT_EMAIL)
    other = world.staff(UserRole.SUPPORT, "other@example.ru")
    assert support_signal(world.rt, mine).waiting == 2
    take_ticket(world.rt, mine, first)
    assert support_signal(world.rt, mine).waiting == 2
    assert support_signal(world.rt, other).waiting == 1
    post_message(world.rt, mine, first, "Смотрим", None)
    assert support_signal(world.rt, mine).waiting == 1
    post_message(world.rt, first_client, first, "Жду", None)
    assert support_signal(world.rt, mine).waiting == 2


def test_closed_tickets_do_not_wait(world: World) -> None:
    client = world.register()
    ticket_id = ticket(world, client)
    support = world.staff(UserRole.SUPPORT, SUPPORT_EMAIL)
    take_ticket(world.rt, support, ticket_id)
    close_ticket(world.rt, support, ticket_id)
    assert support_signal(world.rt, support).waiting == 0


def test_officer_has_no_support_signal(world: World) -> None:
    ticket(world, world.register())
    officer = world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    assert support_signal(world.rt, officer) == SupportSignal(last_reply_at=None, waiting=0)


def test_pulse_needs_login() -> None:
    response = Browser(World()).client.get("/pulse")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_pulse_tells_client_about_reply_and_chat_marks_it(world: World) -> None:
    browser = signed_in(world)
    browser.post("/support", "/support", topic="question", subject="Срок", text="Когда решение?")
    assert 'data-reply=""' in browser.client.get("/pulse").text
    ticket_id = world.tables.tickets[0].id
    support = world.staff(UserRole.SUPPORT, SUPPORT_EMAIL)
    take_ticket(world.rt, support, ticket_id)
    world.clock.advance(timedelta(minutes=1))
    post_message(world.rt, support, ticket_id, "Скоро ответим", None)
    reply = world.clock.now().isoformat()
    assert f'data-reply="{reply}"' in browser.client.get("/pulse").text
    page = browser.client.get(f"/support/{ticket_id}").text
    assert f'data-last-reply="{reply}"' in page
    assert f'data-from="support" data-at="{reply}"' in page


def test_pulse_tells_support_how_many_wait(world: World) -> None:
    ticket(world, world.register())
    browser = staff_browser(world, UserRole.SUPPORT, SUPPORT_EMAIL)
    assert 'data-waiting="1"' in browser.client.get("/pulse").text


def test_unread_dot_fades_once_the_reply_was_on_screen() -> None:
    """Точка «новое» гаснет сама через несколько секунд просмотра (в браузере проверено)."""
    static = Path(__file__).parents[1] / "src/app/web/static"
    script = (static / "app.js").read_text()
    styles = (static / "app.css").read_text()
    assert "READ_AFTER_MS" in script
    assert 'classList.remove("is-new")' in script
    assert re.search(r"\.bubble::after \{[^}]*transition: opacity", styles)
    assert ".bubble.is-new::after { opacity: 1" in styles


def test_support_pulse_carries_when_the_client_wrote_last(world: World) -> None:
    ticket(world, world.register())
    browser = staff_browser(world, UserRole.SUPPORT, SUPPORT_EMAIL)
    wrote = world.clock.now().isoformat()
    assert f'data-client="{wrote}"' in browser.client.get("/pulse").text
