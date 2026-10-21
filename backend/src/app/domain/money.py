from decimal import Decimal, InvalidOperation

from app.domain.base import InvariantError, require, value_object

RUB = "RUB"
MAX_TERM_MONTHS = 120
MAX_MONEY = Decimal("1000000000000")
KOPECK = Decimal("0.01")


@value_object
class Money:
    amount: Decimal
    currency: str = RUB

    def __post_init__(self) -> None:
        require(self.amount.is_finite(), "Сумма должна быть числом")
        require(self.amount >= 0, "Сумма не может быть отрицательной")
        require(self.amount <= MAX_MONEY, "Сумма слишком велика")
        require(self.currency == RUB, "Поддерживаются только рубли")

    def text(self) -> str:
        return str(self.amount.quantize(KOPECK))


def parse_money(raw: str) -> Money:
    """Сумма в рублях из текста; пробелы и запятая вместо точки допустимы."""
    cleaned = raw.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as error:
        raise InvariantError("Введите сумму цифрами") from error
    return Money(amount=amount)


@value_object
class TermMonths:
    value: int

    def __post_init__(self) -> None:
        require(1 <= self.value <= MAX_TERM_MONTHS, "Срок от 1 до 120 месяцев")
