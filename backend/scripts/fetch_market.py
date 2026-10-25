"""Снимок программ других банков в market.toml по открытым страницам myfin.by.

Запуск из каталога backend (нужен интернет):

    PYTHONPATH=src .venv/bin/python scripts/fetch_market.py

Приложение само обновляет программы в фоне (MARKET_SOURCE=live), этот файл нужен как запасной
вариант без интернета: его читает приложение, если живой сбор не удался (ADR-0026).
"""

from datetime import date
from pathlib import Path

from app.adapters.market_live import MyfinSource
from app.logic.market import MarketOffer

OUTPUT = Path(__file__).resolve().parents[1] / "src/app/catalog/market.toml"


def block(offer: MarketOffer) -> str:
    lines = [
        "[[offers]]",
        f'bank = "{offer.bank}"',
        f'title = "{offer.title}"',
        *([f'note = "{offer.note}"'] if offer.note else []),
        f'min_amount = "{offer.min_amount.amount:.0f}"',
        f'max_amount = "{offer.max_amount.amount:.0f}"',
        f"min_term_months = {offer.min_term.value}",
        f"max_term_months = {offer.max_term.value}",
        f'rate_from = "{offer.rate_from}"',
        f'source_url = "{offer.source_url}"',
        f'checked_on = "{offer.checked_on.isoformat()}"',
    ]
    return "\n".join(lines)


def main() -> None:
    offers = MyfinSource().fetch_all()
    today = f"{date.today():%d.%m.%Y}"
    header = (
        "# Программы других банков: запасной снимок на случай, если живой сбор недоступен\n"
        "# (docs/features/offer-card/spec.md, ADR-0026). Создан скриптом\n"
        f"# backend/scripts/fetch_market.py {today} по открытым страницам myfin.by;\n"
        "# checked_on это дата обновления на странице источника. rate_from это ставка «от»\n"
        "# для лучшего клиента, реальная у банка индивидуальная.\n\n"
    )
    body = "\n\n".join(block(offer) for offer in offers)
    OUTPUT.write_text(header + body + "\n", encoding="utf-8")
    banks = len({offer.bank for offer in offers})
    print(f"Записано программ: {len(offers)} у банков: {banks} -> {OUTPUT}")


if __name__ == "__main__":
    main()
