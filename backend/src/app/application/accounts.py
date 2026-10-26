import hashlib
from dataclasses import field
from datetime import datetime, timedelta

from app.application.runtime import Runtime
from app.domain.base import require, value_object
from app.domain.dossier import Consent, ConsentKind, SessionRecord, User
from app.domain.identity import Email, PersonName, Phone
from app.ports.repositories import DuplicateError, Repositories

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128
SESSION_TTL = timedelta(hours=12)
LOCKOUT_WINDOW = timedelta(minutes=15)
MAX_FAILED_LOGINS = 5  # неудачных попыток по одной почте с одного адреса
MAX_FAILED_LOGINS_ANY_SOURCE = 30  # потолок по одной почте со всех адресов вместе
MIN_RETRY_AFTER = timedelta(seconds=1)
PERSONAL_DATA_CONSENT_VERSION = "2026-10-21"


@value_object
class Password:
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        require(
            MIN_PASSWORD_LENGTH <= len(self.value) <= MAX_PASSWORD_LENGTH,
            f"Пароль от {MIN_PASSWORD_LENGTH} до {MAX_PASSWORD_LENGTH} символов",
        )


@value_object
class RegistrationData:
    email: Email
    password: Password
    name: PersonName
    phone: Phone


@value_object
class Registered:
    user: User


@value_object
class EmailTaken:
    """Адрес уже занят."""


type RegistrationResult = Registered | EmailTaken


@value_object
class LoggedIn:
    token: str
    user: User


@value_object
class LoginFailed:
    """Неверная пара «адрес и пароль»; не сообщаем, что именно неверно."""


@value_object
class LoginLocked:
    """Слишком много неудачных попыток: вход временно закрыт; сколько ждать до новой попытки."""

    retry_after: timedelta


type LoginResult = LoggedIn | LoginFailed | LoginLocked


@value_object
class AuthContext:
    user: User
    session: SessionRecord


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def register_user(rt: Runtime, data: RegistrationData) -> RegistrationResult:
    now = rt.clock.now()
    user = User(
        id=rt.ids.new_id(),
        email=data.email,
        name=data.name,
        phone=data.phone,
        password_hash=rt.hasher.hash(data.password.value),
        created_at=now,
    )
    consent = Consent(
        id=rt.ids.new_id(),
        user_id=user.id,
        company_id=None,
        kind=ConsentKind.PERSONAL_DATA,
        text_version=PERSONAL_DATA_CONSENT_VERSION,
        given=True,
        decided_at=now,
    )
    try:
        with rt.storage.transaction() as repos:
            if repos.users.find_by_email(data.email) is not None:
                return EmailTaken()
            repos.users.add(user)
            repos.consents.add(consent)
    except DuplicateError:
        return EmailTaken()
    return Registered(user=user)


def _wait_for_slot(times: tuple[datetime, ...], limit: int, now: datetime) -> timedelta | None:
    """Сколько ждать, пока самая давняя из решающих неудач выйдет из окна; None: вход открыт."""
    if len(times) < limit:
        return None
    unlocks_at = sorted(times)[len(times) - limit] + LOCKOUT_WINDOW
    return max(unlocks_at - now, MIN_RETRY_AFTER)


def _lock_wait(repos: Repositories, email: Email, source: str, now: datetime) -> timedelta | None:
    """Блокируется перебирающий пароль, а не владелец почты: счёт по паре «почта и адрес»."""
    since = now - LOCKOUT_WINDOW
    waits = (
        _wait_for_slot(repos.attempts.failure_times(email, since, source), MAX_FAILED_LOGINS, now),
        _wait_for_slot(
            repos.attempts.failure_times(email, since, None), MAX_FAILED_LOGINS_ANY_SOURCE, now
        ),
    )
    return max((wait for wait in waits if wait is not None), default=None)


def login(rt: Runtime, email: Email, password: str, source: str = "") -> LoginResult:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        wait = _lock_wait(repos, email, source, now)
        if wait is not None:
            return LoginLocked(retry_after=wait)
        user = repos.users.find_by_email(email)
        if user is None:
            rt.hasher.hash(password)  # то же время ответа, что и при неверном пароле
            repos.attempts.record_failure(email, now, source)
            return LoginFailed()
        if not rt.hasher.verify(password, user.password_hash):
            repos.attempts.record_failure(email, now, source)
            return LoginFailed()
        repos.attempts.clear(email)
        token = _open_session(rt, repos, user, now)
    return LoggedIn(token=token, user=user)


def _open_session(rt: Runtime, repos: Repositories, user: User, now: datetime) -> str:
    token = rt.ids.new_token()
    repos.sessions.add(
        SessionRecord(
            token_hash=hash_token(token),
            user_id=user.id,
            csrf_token=rt.ids.new_token(),
            created_at=now,
            expires_at=now + SESSION_TTL,
        )
    )
    return token


def open_session(rt: Runtime, user: User) -> LoggedIn:
    """Сессия для только что зарегистрированного пользователя: пароль он уже ввёл."""
    with rt.storage.transaction() as repos:
        token = _open_session(rt, repos, user, rt.clock.now())
    return LoggedIn(token=token, user=user)


def find_auth(rt: Runtime, token: str) -> AuthContext | None:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        session = repos.sessions.find_by_token_hash(hash_token(token))
        if session is None:
            return None
        if session.expires_at <= now:
            repos.sessions.delete(session.token_hash)
            return None
        user = repos.users.find_by_id(session.user_id)
    return AuthContext(user=user, session=session) if user is not None else None


def logout(rt: Runtime, token: str) -> None:
    with rt.storage.transaction() as repos:
        repos.sessions.delete(hash_token(token))
