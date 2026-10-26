from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object
from app.domain.facts import SourceKind
from app.domain.identity import Email, Inn, PersonName, Phone

MAX_CITY_LENGTH = 100
MAX_EMPLOYEES = 1_000_000


class ParticipantRole(StrEnum):
    DIRECTOR = "director"
    OWNER = "owner"
    ACCOUNTANT = "accountant"
    OTHER = "other"


class TaxSystem(StrEnum):
    USN_INCOME = "usn_income"
    USN_INCOME_EXPENSES = "usn_income_expenses"
    OSNO = "osno"
    PATENT = "patent"
    OTHER = "other"


class UserRole(StrEnum):
    """Роль учётной записи: клиент или сотрудник банка (REQ-QLT-011)."""

    CLIENT = "client"
    CREDIT_OFFICER = "credit_officer"
    RISK_MANAGER = "risk_manager"
    SUPPORT = "support"


class MembershipRole(StrEnum):
    OWNER = "owner"
    MEMBER = "member"


class MembershipStatus(StrEnum):
    ACTIVE = "active"
    REQUESTED = "requested"
    INVITED = "invited"
    DECLINED = "declined"
    REVOKED = "revoked"
    REMOVED = "removed"


class ConsentKind(StrEnum):
    PERSONAL_DATA = "personal_data"
    CREDIT_BUREAU = "credit_bureau"


class RequestStatus(StrEnum):
    PENDING = "pending"
    RETRYING = "retrying"
    DONE = "done"
    NOT_FOUND = "not_found"


def _aware(moment: datetime) -> bool:
    return moment.tzinfo is not None


@value_object
class User:
    id: UUID
    email: Email
    name: PersonName
    phone: Phone
    password_hash: str
    created_at: datetime
    role: UserRole = UserRole.CLIENT

    def __post_init__(self) -> None:
        require(_aware(self.created_at), "Время создания указывается с часовым поясом")
        require(bool(self.password_hash), "Пароль хранится только в виде хэша")

    @property
    def is_staff(self) -> bool:
        return self.role is not UserRole.CLIENT


@value_object
class SessionRecord:
    token_hash: str
    user_id: UUID
    csrf_token: str
    created_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        require(_aware(self.created_at) and _aware(self.expires_at), "Время с часовым поясом")
        require(self.expires_at > self.created_at, "Сессия истекает позже создания")


@value_object
class Company:
    id: UUID
    inn: Inn
    created_at: datetime

    def __post_init__(self) -> None:
        require(_aware(self.created_at), "Время создания указывается с часовым поясом")


@value_object
class Membership:
    user_id: UUID
    company_id: UUID
    role: MembershipRole
    status: MembershipStatus
    created_at: datetime

    def __post_init__(self) -> None:
        require(_aware(self.created_at), "Время создания указывается с часовым поясом")

    @property
    def is_active(self) -> bool:
        return self.status is MembershipStatus.ACTIVE


@value_object
class Consent:
    id: UUID
    user_id: UUID
    company_id: UUID | None
    kind: ConsentKind
    text_version: str
    given: bool
    decided_at: datetime
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        require(_aware(self.decided_at), "Время решения указывается с часовым поясом")
        require(
            self.kind is not ConsentKind.CREDIT_BUREAU or self.company_id is not None,
            "Согласие на запрос в БКИ относится к компании",
        )

    @property
    def is_active(self) -> bool:
        return self.given and self.revoked_at is None


@value_object
class SourceRequest:
    id: UUID
    company_id: UUID
    source: SourceKind
    status: RequestStatus
    attempts: int
    next_attempt_at: datetime
    created_at: datetime
    last_error: str | None = None

    def __post_init__(self) -> None:
        require(self.source in {SourceKind.REGISTRY, SourceKind.BUREAU}, "Неизвестный источник")
        require(self.attempts >= 0, "Число попыток не может быть отрицательным")
        require(
            _aware(self.next_attempt_at) and _aware(self.created_at),
            "Время с часовым поясом",
        )

    @property
    def is_open(self) -> bool:
        return self.status in {RequestStatus.PENDING, RequestStatus.RETRYING}


@value_object
class SourceResponse:
    id: UUID
    company_id: UUID
    request_id: UUID
    source: SourceKind
    obtained_at: datetime
    payload: str

    def __post_init__(self) -> None:
        require(_aware(self.obtained_at), "Время ответа указывается с часовым поясом")
