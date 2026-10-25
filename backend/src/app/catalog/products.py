import tomllib
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.domain.base import InvariantError, require
from app.domain.credit import Product
from app.domain.money import Money, TermMonths

DEFAULT_CATALOG = Path(__file__).with_name("products.toml")


def _text(raw: Mapping[str, object], key: str) -> str:
    value = raw.get(key)
    if isinstance(value, str) and value:
        return value
    raise InvariantError(f"Продукт: поле {key} должно быть строкой")


DEFAULT_BANK = "Гамма кредитование"


def _optional_text(raw: Mapping[str, object], key: str, default: str) -> str:
    value = raw.get(key, default)
    if isinstance(value, str):
        return value or default
    raise InvariantError(f"Продукт: поле {key} должно быть строкой")


def _number(raw: Mapping[str, object], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise InvariantError(f"Продукт: поле {key} должно быть целым числом")


def _decimal(raw: Mapping[str, object], key: str) -> Decimal:
    try:
        return Decimal(_text(raw, key))
    except InvalidOperation as error:
        raise InvariantError(f"Продукт: поле {key} должно быть числом в кавычках") from error


def parse_product(raw: Mapping[str, object]) -> Product:
    return Product(
        code=_text(raw, "code"),
        title=_text(raw, "title"),
        description=_text(raw, "description"),
        min_amount=Money(amount=_decimal(raw, "min_amount")),
        max_amount=Money(amount=_decimal(raw, "max_amount")),
        min_term=TermMonths(value=_number(raw, "min_term_months")),
        max_term=TermMonths(value=_number(raw, "max_term_months")),
        base_rate=_decimal(raw, "base_rate"),
        min_score=_number(raw, "min_score"),
        auto_approve_limit=Money(amount=_decimal(raw, "auto_approve_limit")),
        weight=_number(raw, "weight"),
        bank=_optional_text(raw, "bank", DEFAULT_BANK),
        reference=_optional_text(raw, "reference", ""),
    )


def parse_catalog(text: str) -> tuple[Product, ...]:
    document = tomllib.loads(text)
    entries = document.get("products")
    if not isinstance(entries, list) or not entries:
        raise InvariantError("В каталоге нет продуктов")
    if not all(isinstance(entry, dict) for entry in entries):
        raise InvariantError("Каждый продукт описывается блоком [[products]]")
    products = tuple(parse_product(entry) for entry in entries)
    codes = [product.code for product in products]
    require(len(codes) == len(set(codes)), "Коды продуктов не должны повторяться")
    return products


def load_products(path: Path = DEFAULT_CATALOG) -> tuple[Product, ...]:
    return parse_catalog(path.read_text(encoding="utf-8"))
