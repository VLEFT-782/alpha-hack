from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.runtime import Runtime
from app.domain.identity import parse_email, parse_person_name, parse_phone

DEMO_EMAIL = "anna@example.ru"
DEMO_PASSWORD = "example-demo-password"  # noqa: S105 — публичный пароль демо-пользователя
DEMO_PHONE = "+7 900 000-00-00"


def ensure_demo_user(rt: Runtime) -> bool:
    """Заводит демо-пользователя Анну для проверки по README; повторный вызов ничего не меняет."""
    data = RegistrationData(
        email=parse_email(DEMO_EMAIL),
        password=Password(value=DEMO_PASSWORD),
        name=parse_person_name("Иванова", "Анна", "Сергеевна"),
        phone=parse_phone(DEMO_PHONE),
    )
    return isinstance(register_user(rt, data), Registered)
