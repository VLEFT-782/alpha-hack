import re
from enum import StrEnum

from app.domain.base import require, value_object

INN_LEGAL_ENTITY_LENGTH = 10
INN_ENTREPRENEUR_LENGTH = 12
LEGAL_ENTITY_WEIGHTS = (2, 4, 10, 3, 5, 9, 4, 6, 8)
ENTREPRENEUR_FIRST_WEIGHTS = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
ENTREPRENEUR_SECOND_WEIGHTS = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
CHECKSUM_MODULUS = 11
DIGIT_MODULUS = 10

MAX_EMAIL_LENGTH = 254
MAX_NAME_PART_LENGTH = 60
PHONE_DIGITS_AFTER_COUNTRY = 10
PHONE_PATTERN = re.compile(r"^\+7\d{10}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NAME_PATTERN = re.compile(r"^[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\- ]*$")
PHONE_NOISE = re.compile(r"[\s\-()]")


class InnKind(StrEnum):
    LEGAL_ENTITY = "legal_entity"
    ENTREPRENEUR = "entrepreneur"


def _checksum_digit(digits: str, weights: tuple[int, ...]) -> int:
    head = digits[: len(weights)]
    total = sum(weight * int(digit) for weight, digit in zip(weights, head, strict=True))
    return total % CHECKSUM_MODULUS % DIGIT_MODULUS


def _has_valid_checksum(value: str) -> bool:
    if len(value) == INN_LEGAL_ENTITY_LENGTH:
        return _checksum_digit(value, LEGAL_ENTITY_WEIGHTS) == int(value[9])
    first = _checksum_digit(value, ENTREPRENEUR_FIRST_WEIGHTS) == int(value[10])
    second = _checksum_digit(value, ENTREPRENEUR_SECOND_WEIGHTS) == int(value[11])
    return first and second


@value_object
class Inn:
    value: str

    def __post_init__(self) -> None:
        require(self.value.isascii() and self.value.isdigit(), "ИНН состоит только из цифр")
        require(
            len(self.value) in {INN_LEGAL_ENTITY_LENGTH, INN_ENTREPRENEUR_LENGTH},
            "В ИНН 10 цифр у организации и 12 у предпринимателя",
        )
        require(_has_valid_checksum(self.value), "ИНН не прошёл проверку контрольных цифр")

    @property
    def kind(self) -> InnKind:
        if len(self.value) == INN_LEGAL_ENTITY_LENGTH:
            return InnKind.LEGAL_ENTITY
        return InnKind.ENTREPRENEUR


def parse_inn(raw: str) -> Inn:
    """ИНН из ввода. Код региона 00 не бывает: такой ИНН принимать нельзя, но сохранённые читаем."""
    inn = Inn(value=raw.strip())
    require(inn.value[:2] != "00", "В ИНН неверный код региона: он не может начинаться с 00")
    return inn


def with_checksum(digits: str) -> str:
    """Достраивает контрольные цифры: нужно для тестовых ИНН синтетических данных."""
    if len(digits) == INN_LEGAL_ENTITY_LENGTH - 1:
        return digits + str(_checksum_digit(digits, LEGAL_ENTITY_WEIGHTS))
    first = str(_checksum_digit(digits, ENTREPRENEUR_FIRST_WEIGHTS))
    second = str(_checksum_digit(digits + first, ENTREPRENEUR_SECOND_WEIGHTS))
    return digits + first + second


@value_object
class Email:
    value: str

    def __post_init__(self) -> None:
        require(len(self.value) <= MAX_EMAIL_LENGTH, "Адрес электронной почты слишком длинный")
        require(
            EMAIL_PATTERN.match(self.value) is not None,
            "Укажите адрес электронной почты в формате name@example.ru",
        )
        require(self.value == self.value.lower(), "Адрес хранится строчными буквами")


def parse_email(raw: str) -> Email:
    return Email(value=raw.strip().lower())


@value_object
class PersonName:
    last_name: str
    first_name: str
    patronymic: str | None = None

    def __post_init__(self) -> None:
        require(_is_name_part(self.last_name), "Фамилия: только буквы, дефис и пробел")
        require(_is_name_part(self.first_name), "Имя: только буквы, дефис и пробел")
        require(
            self.patronymic is None or _is_name_part(self.patronymic),
            "Отчество: только буквы, дефис и пробел",
        )

    @property
    def full(self) -> str:
        parts = (self.last_name, self.first_name, self.patronymic)
        return " ".join(part for part in parts if part)


def _is_name_part(value: str) -> bool:
    return len(value) <= MAX_NAME_PART_LENGTH and NAME_PATTERN.match(value) is not None


def parse_person_name(last_name: str, first_name: str, patronymic: str) -> PersonName:
    cleaned = patronymic.strip()
    return PersonName(
        last_name=last_name.strip(),
        first_name=first_name.strip(),
        patronymic=cleaned or None,
    )


@value_object
class Phone:
    value: str

    def __post_init__(self) -> None:
        require(
            PHONE_PATTERN.match(self.value) is not None,
            "Телефон в формате +7 900 000-00-00",
        )


def parse_phone(raw: str) -> Phone:
    digits = PHONE_NOISE.sub("", raw)
    national = digits.removeprefix("+7").removeprefix("8") if digits[:1] in {"+", "8"} else digits
    return Phone(value=f"+7{national}")
