from decimal import Decimal

from app.domain.money import Money

NO_BREAK_SPACE = " "
GROUP_SIZE = 3


def format_money(money: Money) -> str:
    """Рубли для показа клиенту: «1 500 000 ₽», копейки только если они есть."""
    rounded = money.amount.quantize(Decimal("0.01"))
    whole, _, cents = f"{rounded:f}".partition(".")
    digits = []
    for index, char in enumerate(reversed(whole)):
        if index and index % GROUP_SIZE == 0:
            digits.append(NO_BREAK_SPACE)
        digits.append(char)
    grouped = "".join(reversed(digits))
    suffix = "" if cents == "00" else f",{cents}"
    return f"{grouped}{suffix}{NO_BREAK_SPACE}₽"


def format_percent(value: Decimal) -> str:
    return f"{value.normalize():f}".replace(".", ",") + "%"
