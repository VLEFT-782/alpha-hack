import hashlib
import tomllib
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.catalog.products import load_products
from app.domain.base import InvariantError
from app.domain.credit import Product
from app.domain.money import Money, TermMonths
from app.logic.market import MarketOffer
from app.ports.services import MarketInfo

DEFAULT_MARKET = Path(__file__).with_name("market.toml")

# Политика симуляции для программ других банков: реальные только сумма, срок и ставка «от».
PARTNER_MIN_AMOUNT = Decimal(50_000)
PARTNER_MAX_AMOUNT = Decimal(30_000_000)
PARTNER_MIN_SCORE = 40
PARTNER_AUTO_LIMIT = Decimal(1_000_000)
PARTNER_WEIGHTS = ((Decimal(1_500_000), 1), (Decimal(7_000_000), 2))
PARTNER_HEAVY_WEIGHT = 4
PARTNER_MAX_TERM = 120


def _text(raw: Mapping[str, object], key: str) -> str:
    value = raw.get(key)
    if isinstance(value, str) and value:
        return value
    raise InvariantError(f"Программа банка: поле {key} должно быть строкой")


def _number(raw: Mapping[str, object], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise InvariantError(f"Программа банка: поле {key} должно быть целым числом")


def _decimal(raw: Mapping[str, object], key: str) -> Decimal:
    try:
        return Decimal(_text(raw, key))
    except InvalidOperation as error:
        raise InvariantError(
            f"Программа банка: поле {key} должно быть числом в кавычках"
        ) from error


def _day(raw: Mapping[str, object], key: str) -> date:
    value = raw.get(key)
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(_text(raw, key))
    except ValueError as error:
        raise InvariantError(f"Программа банка: поле {key} должно быть датой") from error


def parse_offer(raw: Mapping[str, object]) -> MarketOffer:
    return MarketOffer(
        bank=_text(raw, "bank"),
        title=_text(raw, "title"),
        min_amount=Money(amount=_decimal(raw, "min_amount")),
        max_amount=Money(amount=_decimal(raw, "max_amount")),
        min_term=TermMonths(value=_number(raw, "min_term_months")),
        max_term=TermMonths(value=_number(raw, "max_term_months")),
        rate_from=_decimal(raw, "rate_from"),
        source_url=_text(raw, "source_url"),
        checked_on=_day(raw, "checked_on"),
        note=str(raw.get("note", "")),
    )


def parse_market(text: str) -> tuple[MarketOffer, ...]:
    entries = tomllib.loads(text).get("offers")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise InvariantError("В справочнике банков нет программ")
    return tuple(parse_offer(entry) for entry in entries)


def load_market(path: Path = DEFAULT_MARKET) -> tuple[MarketOffer, ...]:
    """Справочник программ других банков; нет файла или он повреждён: блока сравнения нет."""
    try:
        return parse_market(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, InvariantError):
        return ()


def _weight(max_amount: Decimal) -> int:
    return next(
        (weight for limit, weight in PARTNER_WEIGHTS if max_amount <= limit), PARTNER_HEAVY_WEIGHT
    )


def _display_title(title: str) -> str:
    """Название с маленькой буквы («для ИП», «на Проект») читается как «Кредит для ИП»."""
    return f"Кредит {title}" if title[:1].islower() else title


def to_product(offer: MarketOffer) -> Product | None:
    """Программа другого банка как продукт каталога; неподходящие системе отбрасываются."""
    low = max(offer.min_amount.amount, PARTNER_MIN_AMOUNT)
    high = min(offer.max_amount.amount, PARTNER_MAX_AMOUNT)
    if low >= high or offer.min_term.value > PARTNER_MAX_TERM:
        return None
    digest = hashlib.sha1(f"{offer.bank}|{offer.title}|{offer.source_url}".encode()).hexdigest()  # noqa: S324 — не для защиты, а для кода
    reference = (
        f"Реальные условия программы по данным myfin.by на {offer.checked_on:%d.%m.%Y}: ставка от "
        f"{offer.rate_from}%. Одобрение, договор и подписание в системе смоделированы."
    )
    return Product(
        code=f"p-{digest[:12]}",
        title=_display_title(offer.title),
        description=offer.note or "Программа банка для малого бизнеса.",
        min_amount=Money(amount=low),
        max_amount=Money(amount=high),
        min_term=offer.min_term,
        max_term=TermMonths(value=min(offer.max_term.value, PARTNER_MAX_TERM)),
        base_rate=offer.rate_from,
        min_score=PARTNER_MIN_SCORE,
        auto_approve_limit=Money(amount=min(high, PARTNER_AUTO_LIMIT)),
        weight=_weight(high),
        bank=offer.bank,
        reference=reference,
        partner=True,
        source_url=offer.source_url,
        checked_on=offer.checked_on,
    )


def market_products(offers: tuple[MarketOffer, ...]) -> tuple[Product, ...]:
    found = (to_product(offer) for offer in offers)
    return tuple(product for product in found if product is not None)


def load_all_products() -> tuple[Product, ...]:
    """Свои продукты и программы других банков: всё, что видит клиент на экране подбора."""
    return (*load_products(), *market_products(load_market()))


class StaticMarket:
    """Каталог продуктов других банков без обновления: снимок из файла."""

    def __init__(self, products: tuple[Product, ...]) -> None:
        self._products = products

    def products(self) -> tuple[Product, ...]:
        return self._products

    def info(self) -> MarketInfo:
        return MarketInfo(live=False, updated_at=None)
