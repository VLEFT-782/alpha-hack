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
OFFICER_EMAIL = "credit@example.ru"
SUPPORT_EMAIL = "support@example.ru"
RISK_EMAIL = "risk@example.ru"
SECOND_RISK_EMAIL = "risk2@example.ru"


@value_object
class StaffAccount:
    email: str
    password: str
    name: PersonName
    role: UserRole


STAFF = (
    StaffAccount(
        email=RISK_EMAIL,
        password=DEMO_PASSWORD,
        name=PersonName(last_name="Рисков", first_name="Алексей", patronymic="Петрович"),
        role=UserRole.RISK_MANAGER,
    ),
    StaffAccount(
        email=SECOND_RISK_EMAIL,
        password=DEMO_PASSWORD,
        name=PersonName(last_name="Стопин", first_name="Мария", patronymic="Андреевна"),
        role=UserRole.RISK_MANAGER,
    ),
    StaffAccount(
        email=OFFICER_EMAIL,
        password=DEMO_PASSWORD,
        name=PersonName(last_name="Кредитова", first_name="Ольга", patronymic="Игоревна"),
        role=UserRole.CREDIT_OFFICER,
    ),
    StaffAccount(
        email=SUPPORT_EMAIL,
        password=DEMO_PASSWORD,
        name=PersonName(last_name="Помогаев", first_name="Сергей", patronymic="Павлович"),
        role=UserRole.SUPPORT,
    ),
)


@value_object
class DemoLogin:
    """Строка на странице входа в режиме показа: кто это и чем войти."""

    icon: str
    title: str
    hint: str
    email: str
    password: str


DEMO_LOGINS = (
    DemoLogin(
        icon="scale",
        title="Риск-менеджер",
        hint="Меняет кредитную политику: готовит версию",
        email=RISK_EMAIL,
        password=DEMO_PASSWORD,
    ),
    DemoLogin(
        icon="scale",
        title="Второй риск-менеджер (второй ключ)",
        hint="Включает политику, подготовленную первым",
        email=SECOND_RISK_EMAIL,
        password=DEMO_PASSWORD,
    ),
    DemoLogin(
        icon="user",
        title="Предприниматель",
        hint="Кабинет клиента: компании, заявки, чат поддержки",
        email=DEMO_EMAIL,
        password=DEMO_PASSWORD,
    ),
    DemoLogin(
        icon="scale",
        title="Кредитный специалист",
        hint="Очередь заявок, решения, система насквозь",
        email=OFFICER_EMAIL,
        password=DEMO_PASSWORD,
    ),
    DemoLogin(
        icon="headset",
        title="Поддержка",
        hint="Обращения клиентов, поиск запроса, журнал",
        email=SUPPORT_EMAIL,
        password=DEMO_PASSWORD,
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
