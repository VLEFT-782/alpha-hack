"""Поддержка: обращения клиента, общая очередь, переписка с файлами, исправление ФИО.

Поведение согласовано в docs/features/bank-workplace/spec.md, раздел «Поддержка».
"""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from app.application.audit import AuditDraft, actor_of, write_audit
from app.application.queries import list_applications
from app.application.results import Forbidden, NoAccess, Refused
from app.application.runtime import Runtime
from app.domain.audit import AuditAction, AuditEvent
from app.domain.base import InvariantError, require, value_object
from app.domain.dossier import User, UserRole
from app.domain.identity import PersonName
from app.domain.support import (
    MAX_FILENAME_LENGTH,
    Attachment,
    AttachmentInfo,
    AuthorKind,
    Message,
    Ticket,
    TicketStatus,
    TicketTopic,
    find_content_type,
)
from app.logic.drafts import DraftContext, compose_draft
from app.ports.repositories import DuplicateError, Repositories

UNSAFE_FILENAME = re.compile(r"[^\w\-. ()]")
DEFAULT_FILENAME = "document"
CHANGED_ELSEWHERE = "Обращение только что изменили. Обновите страницу."


@value_object
class Upload:
    """Файл от пользователя: имя очищается, тип определяется по содержимому."""

    filename: str
    content: bytes


@value_object
class NewTicket:
    topic: TicketTopic
    subject: str
    text: str
    upload: Upload | None = None


@value_object
class NameCorrection:
    name: PersonName
    reason: str

    def __post_init__(self) -> None:
        require(bool(self.reason.strip()), "Укажите основание исправления")


@value_object
class ChatLine:
    message: Message
    author_label: str
    attachment: AttachmentInfo | None


@value_object
class TicketView:
    ticket: Ticket
    client: User
    lines: tuple[ChatLine, ...]
    history: tuple[AuditEvent, ...]
    assignee_name: str | None

    @property
    def has_client_file(self) -> bool:
        return any(
            line.attachment is not None and line.message.author_kind is AuthorKind.CLIENT
            for line in self.lines
        )


@value_object
class SupportQueueItem:
    ticket: Ticket
    client_name: str
    assignee_name: str | None


@value_object
class SupportQueue:
    waiting: tuple[SupportQueueItem, ...]
    mine: tuple[SupportQueueItem, ...]
    others: tuple[SupportQueueItem, ...]


@value_object
class SupportSignal:
    """Для отметки у вкладки: клиенту — когда поддержка писала в последний раз, сотруднику — сколько
    открытых обращений ждут его ответа и когда клиент писал в последний раз. «Прочитано» помнит
    браузер, на сервере его нет."""

    last_reply_at: datetime | None
    waiting: int
    last_client_at: datetime | None = None


@value_object
class TicketSaved:
    ticket: Ticket


type SupportResult = TicketSaved | Refused | NoAccess | Forbidden


def clean_filename(raw: str) -> str:
    base = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = UNSAFE_FILENAME.sub("_", base)[:MAX_FILENAME_LENGTH].strip(" .")
    return cleaned or DEFAULT_FILENAME


def _attachment(rt: Runtime, user: User, ticket_id: UUID, upload: Upload) -> Attachment:
    content_type = find_content_type(upload.content)
    if content_type is None:
        raise InvariantError("Подходят только PDF, PNG и JPEG")
    return Attachment(
        id=rt.ids.new_id(),
        ticket_id=ticket_id,
        uploaded_by=user.id,
        filename=clean_filename(upload.filename),
        content_type=content_type,
        content=upload.content,
        created_at=rt.clock.now(),
    )


def _is_support(user: User) -> bool:
    return user.role is UserRole.SUPPORT


def _author_kind(user: User) -> AuthorKind:
    return AuthorKind.SUPPORT if _is_support(user) else AuthorKind.CLIENT


@value_object
class Post:
    ticket: Ticket
    text: str
    upload: Upload | None


def _add_message(rt: Runtime, repos: Repositories, user: User, post: Post) -> Message:
    """Сообщение с необязательным файлом; ошибка проверки файла отменяет всю транзакцию."""
    attachment = _attachment(rt, user, post.ticket.id, post.upload) if post.upload else None
    if attachment is not None:
        repos.attachments.add(attachment)
    message = Message(
        id=rt.ids.new_id(),
        ticket_id=post.ticket.id,
        author_id=user.id,
        author_kind=_author_kind(user),
        text=post.text.strip(),
        created_at=rt.clock.now(),
        attachment_id=attachment.id if attachment else None,
    )
    repos.messages.add(message)
    summary = "Сообщение в обращении" + (" с файлом" if attachment else "")
    draft = AuditDraft(
        action=AuditAction.MESSAGE_SENT,
        summary=summary,
        ticket_id=post.ticket.id,
        subject_user_id=post.ticket.user_id,
    )
    write_audit(repos, rt.ids, message.created_at, actor_of(user), draft)
    return message


def _reopen(rt: Runtime, repos: Repositories, user: User, ticket: Ticket) -> Ticket | None:
    """Новое сообщение клиента открывает закрытый чат; первоначальное время создания остаётся."""
    if ticket.is_open:
        return ticket
    reopened = replace(
        ticket,
        status=TicketStatus.OPEN,
        assignee_id=None,
        version=ticket.version + 1,
        updated_at=rt.clock.now(),
    )
    if not repos.tickets.save(reopened, ticket.version):
        return None
    draft = AuditDraft(
        action=AuditAction.TICKET_REOPENED,
        summary="Обращение открыто повторно новым сообщением клиента",
        ticket_id=ticket.id,
        subject_user_id=ticket.user_id,
    )
    write_audit(repos, rt.ids, reopened.updated_at, actor_of(user), draft)
    return reopened


def _create_ticket(rt: Runtime, repos: Repositories, user: User, new: NewTicket) -> Ticket:
    now = rt.clock.now()
    ticket = Ticket(
        id=rt.ids.new_id(),
        user_id=user.id,
        topic=new.topic,
        subject=new.subject.strip(),
        status=TicketStatus.OPEN,
        created_at=now,
        updated_at=now,
    )
    repos.tickets.add(ticket)
    draft = AuditDraft(
        action=AuditAction.TICKET_OPENED,
        summary=f"Открыто обращение: {ticket.subject}",
        ticket_id=ticket.id,
        subject_user_id=user.id,
    )
    write_audit(repos, rt.ids, now, actor_of(user), draft)
    return ticket


def _post_in_chat(rt: Runtime, user: User, new: NewTicket) -> Ticket | None:
    """Один чат на клиента: есть обращение, сообщение идёт в него; нет, создаётся новое."""
    with rt.storage.transaction() as repos:
        existing = next(iter(repos.tickets.list_for_user(user.id)), None)
        ticket = (
            _reopen(rt, repos, user, existing) if existing else _create_ticket(rt, repos, user, new)
        )
        if ticket is None:
            return None
        _add_message(rt, repos, user, Post(ticket=ticket, text=new.text, upload=new.upload))
    return ticket


def open_ticket(rt: Runtime, user: User, new: NewTicket) -> SupportResult:
    """Клиент пишет в поддержку: у клиента одно обращение, повторное письмо дописывает его."""
    if user.is_staff:
        return Forbidden()
    try:
        ticket = _post_in_chat(rt, user, new)
    except DuplicateError:
        ticket = _post_in_chat(rt, user, new)
    if ticket is None:
        return Refused(reason=CHANGED_ELSEWHERE)
    return TicketSaved(ticket=ticket)


def _visible(user: User, ticket: Ticket) -> bool:
    return ticket.user_id == user.id or _is_support(user)


def list_my_tickets(rt: Runtime, user: User) -> tuple[Ticket, ...]:
    with rt.storage.transaction() as repos:
        return repos.tickets.list_for_user(user.id)


def _name(repos: Repositories, user_id: UUID | None) -> str | None:
    if user_id is None:
        return None
    found = repos.users.find_by_id(user_id)
    return found.name.full if found else None


def _line(repos: Repositories, message: Message, files: tuple[AttachmentInfo, ...]) -> ChatLine:
    attachment = next((f for f in files if f.id == message.attachment_id), None)
    label = "Поддержка банка" if message.author_kind is AuthorKind.SUPPORT else None
    return ChatLine(
        message=message,
        author_label=label or _name(repos, message.author_id) or "Клиент",
        attachment=attachment,
    )


def get_ticket(rt: Runtime, user: User, ticket_id: UUID) -> TicketView | NoAccess:
    with rt.storage.transaction() as repos:
        ticket = repos.tickets.find_by_id(ticket_id)
        if ticket is None or not _visible(user, ticket):
            return NoAccess()
        client = repos.users.find_by_id(ticket.user_id)
        if client is None:
            return NoAccess()
        files = repos.attachments.list_info_for_ticket(ticket.id)
        lines = tuple(_line(repos, m, files) for m in repos.messages.list_for_ticket(ticket.id))
        history = repos.audit.list_for_ticket(ticket.id) if _is_support(user) else ()
        return TicketView(
            ticket=ticket,
            client=client,
            lines=lines,
            history=history,
            assignee_name=_name(repos, ticket.assignee_id),
        )


def _message_problem(user: User, ticket: Ticket) -> Refused | None:
    if not _is_support(user):
        return None
    if not ticket.is_open:
        return Refused(reason="Обращение закрыто: ответить можно после нового письма клиента")
    if ticket.assignee_id != user.id:
        return Refused(reason="Сначала возьмите обращение в работу")
    return None


def post_message(
    rt: Runtime, user: User, ticket_id: UUID, text: str, upload: Upload | None
) -> SupportResult:
    with rt.storage.transaction() as repos:
        ticket = repos.tickets.find_by_id(ticket_id)
        if ticket is None or not _visible(user, ticket):
            return NoAccess()
        problem = _message_problem(user, ticket)
        current = None if problem else _reopen(rt, repos, user, ticket)
        if problem is None and current is not None:
            _add_message(rt, repos, user, Post(ticket=current, text=text, upload=upload))
            return TicketSaved(ticket=current)
    return problem or Refused(reason=CHANGED_ELSEWHERE)


def _client_spoke_last(repos: Repositories, ticket: Ticket) -> datetime | None:
    """Когда клиент написал последним, если поддержка ему ещё не ответила."""
    messages = repos.messages.list_for_ticket(ticket.id)
    if messages and messages[-1].author_kind is AuthorKind.CLIENT:
        return messages[-1].created_at
    return None


def support_signal(rt: Runtime, user: User) -> SupportSignal:
    """Данные для кружка у вкладки поддержки; кредитному специалисту отметка не нужна."""
    with rt.storage.transaction() as repos:
        if _is_support(user):
            spoke = [
                at
                for ticket in repos.tickets.list_open()
                if ticket.assignee_id in {None, user.id}
                and (at := _client_spoke_last(repos, ticket)) is not None
            ]
            return SupportSignal(
                last_reply_at=None, waiting=len(spoke), last_client_at=max(spoke, default=None)
            )
        if user.is_staff:
            return SupportSignal(last_reply_at=None, waiting=0)
        replies = [
            message.created_at
            for ticket in repos.tickets.list_for_user(user.id)
            for message in repos.messages.list_for_ticket(ticket.id)
            if message.author_kind is AuthorKind.SUPPORT
        ]
        return SupportSignal(last_reply_at=max(replies, default=None), waiting=0)


def support_queue(rt: Runtime, staff: User) -> SupportQueue | Forbidden:
    """Общая очередь: открытые обращения от старых к новым по первоначальному времени создания."""
    if not _is_support(staff):
        return Forbidden()
    with rt.storage.transaction() as repos:
        items = tuple(
            SupportQueueItem(
                ticket=ticket,
                client_name=_name(repos, ticket.user_id) or "Клиент",
                assignee_name=_name(repos, ticket.assignee_id),
            )
            for ticket in repos.tickets.list_open()
        )
    return SupportQueue(
        waiting=tuple(i for i in items if i.ticket.assignee_id is None),
        mine=tuple(i for i in items if i.ticket.assignee_id == staff.id),
        others=tuple(i for i in items if i.ticket.assignee_id not in {None, staff.id}),
    )


@value_object
class TicketMove:
    before: Ticket
    expected_assignee: UUID | None
    after: Ticket
    action: AuditAction
    summary: str
    refusal: str


type TicketMoveBuilder = Callable[[Ticket, User, Runtime], TicketMove]


def _move_ticket(
    rt: Runtime, staff: User, ticket_id: UUID, build: TicketMoveBuilder
) -> SupportResult:
    if not _is_support(staff):
        return Forbidden()
    with rt.storage.transaction() as repos:
        ticket = repos.tickets.find_by_id(ticket_id)
        if ticket is None:
            return NoAccess()
        return _commit_move(rt, repos, staff, build(ticket, staff, rt))


def _commit_move(rt: Runtime, repos: Repositories, staff: User, move: TicketMove) -> SupportResult:
    before = move.before
    if not before.is_open or before.assignee_id != move.expected_assignee:
        return Refused(reason=move.refusal)
    if not repos.tickets.save(move.after, before.version):
        return Refused(reason=CHANGED_ELSEWHERE)
    draft = AuditDraft(
        action=move.action,
        summary=move.summary,
        ticket_id=before.id,
        subject_user_id=before.user_id,
    )
    write_audit(repos, rt.ids, move.after.updated_at, actor_of(staff), draft)
    return TicketSaved(ticket=move.after)


def _bumped(ticket: Ticket, rt: Runtime) -> Ticket:
    return replace(ticket, version=ticket.version + 1, updated_at=rt.clock.now())


def _take(ticket: Ticket, staff: User, rt: Runtime) -> TicketMove:
    return TicketMove(
        before=ticket,
        expected_assignee=None,
        after=replace(_bumped(ticket, rt), assignee_id=staff.id),
        action=AuditAction.TICKET_TAKEN,
        summary="Сотрудник поддержки взял обращение",
        refusal="Обращение уже взял другой сотрудник",
    )


def _return(ticket: Ticket, staff: User, rt: Runtime) -> TicketMove:
    return TicketMove(
        before=ticket,
        expected_assignee=staff.id,
        after=replace(_bumped(ticket, rt), assignee_id=None),
        action=AuditAction.TICKET_RETURNED,
        summary="Обращение возвращено в общую очередь",
        refusal="Обращение закреплено не за вами",
    )


def _close(ticket: Ticket, staff: User, rt: Runtime) -> TicketMove:
    return TicketMove(
        before=ticket,
        expected_assignee=staff.id,
        after=replace(_bumped(ticket, rt), assignee_id=None, status=TicketStatus.CLOSED),
        action=AuditAction.TICKET_CLOSED,
        summary="Обращение закрыто",
        refusal="Обращение закреплено не за вами",
    )


def take_ticket(rt: Runtime, staff: User, ticket_id: UUID) -> SupportResult:
    return _move_ticket(rt, staff, ticket_id, _take)


def return_ticket(rt: Runtime, staff: User, ticket_id: UUID) -> SupportResult:
    return _move_ticket(rt, staff, ticket_id, _return)


def close_ticket(rt: Runtime, staff: User, ticket_id: UUID) -> SupportResult:
    return _move_ticket(rt, staff, ticket_id, _close)


def _has_client_file(repos: Repositories, ticket: Ticket) -> bool:
    return any(
        m.attachment_id is not None and m.author_kind is AuthorKind.CLIENT
        for m in repos.messages.list_for_ticket(ticket.id)
    )


def _correction_problem(repos: Repositories, staff: User, ticket: Ticket) -> Refused | None:
    if not ticket.is_open or ticket.assignee_id != staff.id:
        return Refused(reason="Исправить ФИО можно в открытом обращении, взятом вами")
    if not _has_client_file(repos, ticket):
        return Refused(reason="Клиент ещё не приложил подтверждающий документ")
    return None


def _same_name(client: User, correction: NameCorrection) -> Refused | None:
    if client.name == correction.name:
        return Refused(reason="ФИО совпадает с текущим: исправлять нечего")
    return None


def _apply_correction(
    rt: Runtime, repos: Repositories, staff: User, ticket: Ticket, correction: NameCorrection
) -> SupportResult:
    client = repos.users.find_by_id(ticket.user_id)
    if client is None:
        return NoAccess()
    problem = _correction_problem(repos, staff, ticket) or _same_name(client, correction)
    if problem is not None:
        return problem
    repos.users.update_name(client.id, correction.name)
    draft = AuditDraft(
        action=AuditAction.NAME_CORRECTED,
        summary=f"ФИО изменено: «{client.name.full}» → «{correction.name.full}»",
        reason=correction.reason.strip(),
        ticket_id=ticket.id,
        subject_user_id=client.id,
    )
    write_audit(repos, rt.ids, rt.clock.now(), actor_of(staff), draft)
    text = f"ФИО в учётной записи исправлено: {correction.name.full}."
    _add_message(rt, repos, staff, Post(ticket=ticket, text=text, upload=None))
    return TicketSaved(ticket=ticket)


def correct_name(
    rt: Runtime, staff: User, ticket_id: UUID, correction: NameCorrection
) -> SupportResult:
    """Исправление ФИО клиента по приложенному им документу; прежнее значение остаётся в аудите."""
    if not _is_support(staff):
        return Forbidden()
    with rt.storage.transaction() as repos:
        ticket = repos.tickets.find_by_id(ticket_id)
        if ticket is None:
            return NoAccess()
        return _apply_correction(rt, repos, staff, ticket, correction)


def get_attachment(rt: Runtime, user: User, attachment_id: UUID) -> Attachment | NoAccess:
    with rt.storage.transaction() as repos:
        attachment = repos.attachments.find_by_id(attachment_id)
        if attachment is None:
            return NoAccess()
        ticket = repos.tickets.find_by_id(attachment.ticket_id)
    if ticket is None or not _visible(user, ticket):
        return NoAccess()
    return attachment


def support_draft(rt: Runtime, staff: User, ticket_id: UUID) -> str | None:
    """Черновик ответа для сотрудника, который ведёт открытое обращение; ничего не сохраняет
    (docs/features/support-draft/spec.md)."""
    view = get_ticket(rt, staff, ticket_id)
    if not _is_support(staff) or isinstance(view, NoAccess):
        return None
    ticket = view.ticket
    if not ticket.is_open or ticket.assignee_id != staff.id:
        return None
    from_client = [line for line in view.lines if line.message.author_kind is AuthorKind.CLIENT]
    latest = next(iter(list_applications(rt, view.client)), None)
    context = DraftContext(
        first_name=view.client.name.first_name,
        patronymic=view.client.name.patronymic,
        topic=ticket.topic,
        client_attached_file=view.has_client_file,
        last_client_text=from_client[-1].message.text if from_client else "",
        application=latest.application if latest else None,
        company_title=latest.title if latest else None,
        extended_process=rt.extended_process,
    )
    return compose_draft(context)
