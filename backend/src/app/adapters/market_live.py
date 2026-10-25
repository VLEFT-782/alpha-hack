"""Сбор программ других банков с открытых страниц myfin.by в реальном времени (ADR-0026).

`MyfinSource` читает страницы банков и программ (только адреса без параметров, с паузой, как
позволяет `robots.txt`). `LiveMarket` держит каталог продуктов других банков: берёт снимок из
`market.toml`, обновляет его в фоне по расписанию и при любом сбое оставляет последние известные
данные, поэтому без интернета система работает на снимке.
"""

import html
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Final

import httpx

from app.catalog.market import market_products
from app.domain.credit import Product
from app.domain.money import Money, TermMonths
from app.logic.market import MarketOffer
from app.ports.services import MarketInfo

logger = logging.getLogger(__name__)

BASE_URL: Final = "https://ru.myfin.by"
PAUSE_SECONDS: Final = 1.0
PER_BANK: Final = 4
CANDIDATES_PER_BANK: Final = 12
WORKERS: Final = 4
REQUEST_TIMEOUT: Final = 25.0
MAX_PAGE_BYTES: Final = 2 * 1024 * 1024
MAX_TITLE: Final = 120
MAX_NOTE: Final = 60
USER_AGENT: Final = "Mozilla/5.0 (compatible; alpha-hack-prototype; open loan conditions)"
BANKS: Final = {
    "sberbank": "Сбербанк",
    "tcs": "Т-Банк",
    "alfabank": "Альфа-Банк",
    "vtb": "ВТБ",
    "sovcombank": "Совкомбанк",
    "gazprombank": "Газпромбанк",
    "uralsib": "Уралсиб",
    "akbars": "Ак Барс Банк",
    "rshb": "Россельхозбанк",
    "bspb": "Банк Санкт-Петербург",
    "pochtabank": "Почта Банк",
    "mtsbank": "МТС Банк",
    "domrfbank": "Банк ДОМ.РФ",
    "zenit": "Банк Зенит",
    "ubrr": "УБРиР",
    "absolutbank": "Абсолют Банк",
}
SKIP_WORDS: Final = (
    "личные цели",
    "личных целей",
    "аукцион",
    "контракт",
    "гарант",
    "рефинансирование",
    "акцепт",
    "факторинг",
    "лизинг",
)
UNITS: Final = {"": 1, "тыс": 1_000, "млн": 1_000_000, "млрд": 1_000_000_000}
MONTHS_IN_YEAR: Final = 12
AMOUNT = re.compile(
    r"Сумма кредита:\s*([\d\s.,]+?)\s*(тыс|млн|млрд)?\s*(₽)?\s*-\s*"
    r"([\d\s.,]+?)\s*(тыс|млн|млрд)?\s*₽"
)
TERM = re.compile(r"Срок:\s*([\d.,]+)\s*-\s*([\d.,]+)\s*(месяц\w*|лет|год\w*)")
RATE = re.compile(r"ставк\w*\s+от\s+([\d.,]+)\s*%")
UPDATED = re.compile(r"Дата обновления:\s*(\d{2})\.(\d{2})\.(\d{4})")
TITLE = re.compile(r"<title>(.*?)</title>", re.S)
LINK = re.compile(r'href="(/bank/[a-z0-9\-]+/kredity-dlya-biznesa/[^"#?]+)"')


def plain(raw: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))


def _number(raw: str) -> Decimal:
    return Decimal(raw.replace(" ", "").replace(",", "."))


def _money(number: str, unit: str | None) -> Decimal:
    return _number(number) * UNITS[unit or ""]


def program_title(page_title: str) -> str:
    head = html.unescape(page_title).split(" - ")[0]
    head = re.sub(r"^Кредит для бизнеса\s*", "", head)
    head = re.sub(r"\s*\([^)]*\)", "", head)
    head = re.sub(r"\s+от\s+[^\s]+(?:\s+[^\s]+){0,3}$", "", head)
    return head.strip()


def _months(value: str, unit: str) -> int:
    factor = 1 if unit.startswith("месяц") else MONTHS_IN_YEAR
    return round(float(value.replace(",", ".")) * factor)


def parse_program(raw: str, path: str, bank: str) -> MarketOffer | None:
    """Программа со страницы: нужны сумма, срок, ставка «от» и дата; остальное отбрасывается."""
    title = TITLE.search(raw)
    text = plain(raw)
    amount, term, updated = AMOUNT.search(text), TERM.search(text), UPDATED.search(text)
    rate = RATE.search(title.group(1)) if title else None
    if not (title and amount and term and rate and updated):
        return None
    name = program_title(title.group(1))
    if not name or len(name) > MAX_TITLE or any(word in name.lower() for word in SKIP_WORDS):
        return None
    unit_low = amount.group(2) or (None if amount.group(3) else amount.group(5))
    try:
        low, high = _money(amount.group(1), unit_low), _money(amount.group(4), amount.group(5))
        offer = MarketOffer(
            bank=bank,
            title=name,
            min_amount=Money(amount=low),
            max_amount=Money(amount=high),
            min_term=TermMonths(value=_months(term.group(1), term.group(3))),
            max_term=TermMonths(value=_months(term.group(2), term.group(3))),
            rate_from=Decimal(rate.group(1).replace(",", ".")).quantize(Decimal("0.1")),
            source_url=BASE_URL + path,
            checked_on=date(int(updated.group(3)), int(updated.group(2)), int(updated.group(1))),
            note="Нужен залог." if "Требуется залог" in text else "",
        )
    except (InvalidOperation, ValueError):
        return None
    return offer if low < high and offer.rate_from > 0 else None


class MyfinSource:
    """Читает программы банков с myfin.by; любой сбой одной страницы пропускает только её."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        pause: Callable[[float], None] = time.sleep,
        banks: dict[str, str] | None = None,
    ) -> None:
        self._client = client or httpx.Client(
            timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
        )
        self._pause = pause
        self._banks = banks if banks is not None else BANKS

    def _page(self, path: str) -> str | None:
        try:
            response = self._client.get(BASE_URL + path)
        except httpx.HTTPError as error:
            logger.warning("Страница %s недоступна: %s", path, type(error).__name__)
            return None
        self._pause(PAUSE_SECONDS)
        if not response.is_success or len(response.content) > MAX_PAGE_BYTES:
            return None
        return response.text

    def _program(self, path: str, bank: str) -> MarketOffer | None:
        raw = self._page(path)
        return None if raw is None else parse_program(raw, path, bank)

    def _bank(self, slug: str, bank: str) -> list[MarketOffer]:
        listing = self._page(f"/bank/{slug}/kredity-dlya-biznesa")
        if listing is None:
            return []
        links = [
            path
            for path in dict.fromkeys(LINK.findall(listing))
            if path.startswith(f"/bank/{slug}/")
        ][:CANDIDATES_PER_BANK]
        with ThreadPoolExecutor(WORKERS) as pool:
            found = pool.map(lambda path: self._program(path, bank), links)
        return [offer for offer in found if offer is not None][:PER_BANK]

    def fetch_all(self) -> tuple[MarketOffer, ...]:
        offers: list[MarketOffer] = []
        for slug, bank in self._banks.items():
            offers.extend(self._bank(slug, bank))
        return tuple(offers)


class LiveMarket:
    """Каталог продуктов других банков: снимок плюс живые данные, обновляемые в фоне."""

    def __init__(
        self,
        source: MyfinSource | None,
        snapshot: tuple[MarketOffer, ...],
        refresh_minutes: int = 360,
    ) -> None:
        self._source = source
        self._refresh_seconds = refresh_minutes * 60
        self._guard = threading.Lock()
        self._products: dict[str, Product] = {p.code: p for p in market_products(snapshot)}
        self._updated: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def products(self) -> tuple[Product, ...]:
        with self._guard:
            return tuple(self._products.values())

    def info(self) -> MarketInfo:
        with self._guard:
            return MarketInfo(live=self._source is not None, updated_at=self._updated)

    def refresh(self) -> bool:
        """Обновляет каталог живыми данными; при сбое остаётся прежний. Возвращает успех."""
        if self._source is None:
            return False
        try:
            offers = self._source.fetch_all()
        except (httpx.HTTPError, ValueError, OSError):
            logger.warning("Живой сбор программ банков не удался, остаётся прежний каталог")
            return False
        fresh = market_products(offers)
        if not fresh:
            return False
        with self._guard:
            self._products.update({product.code: product for product in fresh})
            self._updated = datetime.now(UTC)
        logger.info("Программы банков обновлены: %s", len(fresh))
        return True

    def start(self) -> None:
        if self._source is None or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="market-refresh", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self._refresh_seconds)
