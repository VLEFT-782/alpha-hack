from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.dossier import User, UserRole
from app.domain.identity import PersonName, parse_email, parse_person_name, parse_phone
from app.ports.repositories import DuplicateError

# Публичные учётные записи синтетических данных для проверки по README (REQ-DEL-009).
DEMO_EMAIL = "anna@example.ru"
DEMO_PASSWORD = "example-demo-password"  # noqa: S105 — публичный пароль демо-пользователя
DEMO_PHONE = "+7 900 000-00-00"
OFFICER_EMAIL = "officer@example.ru"
OFFICER_PASSWORD = "example-officer-password"  # noqa: S105 — публичный пароль демо-сотрудника
SUPPORT_EMAIL = "support@example.ru"
SUPPORT_PASSWORD = "example-support-password"  # noqa: S105 — публичный пароль демо-сотрудника


@value_object
class StaffAccount:
    email: str
    password: str
    name: PersonName
    role: UserRole


STAFF = (
    StaffAccount(
        email=OFFICER_EMAIL,
        password=OFFICER_PASSWORD,
        name=PersonName(last_name="Кредитова", first_name="Ольга", patronymic="Игоревна"),
        role=UserRole.CREDIT_OFFICER,
    ),
    StaffAccount(
        email=SUPPORT_EMAIL,
        password=SUPPORT_PASSWORD,
        name=PersonName(last_name="Помогаев", first_name="Сергей", patronymic="Павлович"),
        role=UserRole.SUPPORT,
    ),
)


def ensure_demo_user(rt: Runtime) -> bool:
    """Заводит демо-клиента Анну; повторный вызов ничего не меняет."""
    data = RegistrationData(
        email=parse_email(DEMO_EMAIL),
        password=Password(value=DEMO_PASSWORD),
        name=parse_person_name("Иванова", "Анна", "Сергеевна"),
        phone=parse_phone(DEMO_PHONE),
    )
    return isinstance(register_user(rt, data), Registered)


def ensure_staff_user(rt: Runtime, account: StaffAccount) -> bool:
    """Сотрудник банка заводится только так: самостоятельной регистрации сотрудников нет."""
    email = parse_email(account.email)
    user = User(
        id=rt.ids.new_id(),
        email=email,
        name=account.name,
        phone=parse_phone(DEMO_PHONE),
        password_hash=rt.hasher.hash(Password(value=account.password).value),
        created_at=rt.clock.now(),
        role=account.role,
    )
    try:
        with rt.storage.transaction() as repos:
            if repos.users.find_by_email(email) is not None:
                return False
            repos.users.add(user)
    except DuplicateError:
        return False
    return True


def ensure_demo_users(rt: Runtime) -> None:
    ensure_demo_user(rt)
    for account in STAFF:
        ensure_staff_user(rt, account)
