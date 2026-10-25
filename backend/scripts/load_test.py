"""Нагрузочная проверка запущенного сервера: пользователи, кабинет и подбор кредита.

Запуск (сервер должен быть поднят с высокими лимитами запросов, иначе ограничитель частоты
законно режет нагрузку с одного адреса; см. README, раздел «Нагрузка»):

    PYTHONPATH=src python scripts/load_test.py --base http://127.0.0.1:18091 --workers 60

Скрипт создаёт нескольких клиентов с компаниями по тестовым ИНН, затем `--workers` параллельных
виртуальных пользователей случайно ходят по страницам и считают время ответа и ошибки.
"""

import argparse
import asyncio
import random
import re
import statistics
import time
from collections import defaultdict

import httpx

PASSWORD = "example-demo-password"  # noqa: S105 — публичный пароль демо
TEST_INNS = ("7701000019", "7701000058", "7701000065")
FORM_TOKEN = re.compile(r'name="form_token" value="([^"]+)"')
CSRF = re.compile(r'name="csrf" value="([^"]+)"')
COMPANY = re.compile(r"/companies/([0-9a-f-]{36})")
READY_WAIT_SECONDS = 40


class Session:
    def __init__(self, client: httpx.AsyncClient, email: str) -> None:
        self.client = client
        self.email = email
        self.company = ""

    async def csrf(self, path: str) -> str:
        found = CSRF.search((await self.client.get(path)).text)
        assert found, f"нет защитного токена на {path}"
        return found.group(1)

    async def post(self, path: str, page: str, **data: str) -> httpx.Response:
        return await self.client.post(path, data={"csrf": await self.csrf(page), **data})


async def register(base: str, number: int) -> Session:
    """Постоянный нагрузочный пользователь: регистрируется, а если уже есть, входит."""
    client = httpx.AsyncClient(base_url=base, timeout=60, follow_redirects=False)
    email = f"load{number}@example.ru"
    token = FORM_TOKEN.search((await client.get("/register")).text)
    assert token, "нет токена формы регистрации"
    response = await client.post(
        "/register",
        data={
            "form_token": token.group(1),
            "email": email,
            "password": PASSWORD,
            "last_name": "Нагрузкин",
            "first_name": "Пётр",
            "phone": "+7 900 000-00-00",
            "consent": "on",
        },
    )
    if response.status_code != 303:
        token = FORM_TOKEN.search((await client.get("/login")).text)
        assert token, "нет токена формы входа"
        response = await client.post(
            "/login", data={"form_token": token.group(1), "email": email, "password": PASSWORD}
        )
        assert response.status_code == 303, f"вход: {response.status_code}"
    return Session(client, email)


async def onboard(session: Session, inn: str) -> None:
    response = await session.post("/companies/new", "/companies/new", inn=inn)
    found = COMPANY.search(response.headers.get("location", ""))
    assert found, f"компания не создана: {response.status_code}"
    session.company = found.group(1)
    page = f"/companies/{session.company}"
    await asyncio.sleep(3)
    await session.post(f"{page}/confirm", page)
    await session.post(
        f"{page}/details", page, role="director", city="Казань", employees="12", tax_system="osno"
    )
    await session.post(f"{page}/consent", page, decision="give")
    await asyncio.sleep(3)
    await session.post(
        f"{page}/finance",
        page,
        revenue_12m="24000000",
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="no",
        monthly_payments="0",
        debt_balance="0",
    )


def pick(session: Session) -> tuple[str, str]:
    """Случайное действие виртуального пользователя: название и адрес."""
    company = f"/companies/{session.company}"
    amount = random.choice((100_000, 500_000, 1_000_000, 3_000_000, 6_500_000, 20_000_000))
    low = random.choice((None, 50_000, 300_000))
    sort = random.choice(("", "rate", "payment", "amount_desc", "amount_asc"))
    query = f"amount={amount}&term={random.choice((6, 12, 24, 36, 60))}&sort={sort}"
    if low:
        query += f"&amount_from={low}&term_from=12"
    extra = random.choice(("", "&fit=suitable", "&bank=Альфа-Банк", "&max_rate=15", "&instant=1"))
    actions = (
        (30, ("кабинет", "/cabinet")),
        (15, ("компания", company)),
        (15, ("подбор: страница", f"{company}/offers?{query}")),
        (25, ("подбор: список", f"{company}/offers/list?{query}{extra}")),
        (5, ("заявки", "/applications")),
        (5, ("статика", "/static/app.css")),
        (5, ("вход", "/login")),
    )
    weight = random.uniform(0, sum(w for w, _ in actions))
    for share, action in actions:
        weight -= share
        if weight <= 0:
            return action
    return actions[0][1]


async def worker(
    sessions: list[Session], stop: float, stats: dict, errors: list, think: float
) -> None:
    session = random.choice(sessions)
    while time.monotonic() < stop:
        name, path = pick(session)
        started = time.monotonic()
        try:
            response = await session.client.get(path, headers={"HX-Request": "true"})
            stats[name].append((time.monotonic() - started, response.status_code))
        except httpx.HTTPError as error:
            errors.append(f"{name}: {type(error).__name__}")
        await asyncio.sleep(random.uniform(0, think))


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


async def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--base", default="http://127.0.0.1:18091")
    args.add_argument("--workers", type=int, default=60)
    args.add_argument("--seconds", type=int, default=30)
    args.add_argument(
        "--think", type=float, default=0.05, help="пауза между кликами, секунд (0..N случайно)"
    )
    options = args.parse_args()
    sessions = [await register(options.base, n) for n in range(len(TEST_INNS))]
    for session, inn in zip(sessions, TEST_INNS, strict=True):
        await onboard(session, inn)
    print(
        f"Готово: {len(sessions)} клиентов с компаниями. "
        f"Нагрузка {options.workers} пользователей, {options.seconds} с."
    )
    stats: dict[str, list[tuple[float, int]]] = defaultdict(list)
    errors: list[str] = []
    stop = time.monotonic() + options.seconds
    started = time.monotonic()
    await asyncio.gather(
        *(worker(sessions, stop, stats, errors, options.think) for _ in range(options.workers))
    )
    elapsed = time.monotonic() - started
    total = sum(len(v) for v in stats.values())
    rate = total / elapsed
    print(
        f"\nВсего запросов: {total} за {elapsed:.0f} с = {rate:.0f} запросов/с, "
        f"сбоев соединения: {len(errors)}"
    )
    print(f"{'действие':<20}{'шт.':>7}{'p50 мс':>9}{'p95 мс':>9}{'p99 мс':>9}{'макс':>9}   коды")
    bad = 0
    for name, items in sorted(stats.items()):
        times = [t * 1000 for t, _ in items]
        codes: dict[int, int] = defaultdict(int)
        for _, code in items:
            codes[code] += 1
        bad += sum(n for c, n in codes.items() if c >= 500)
        row = (
            f"{name:<20}{len(items):>7}{statistics.median(times):>9.0f}"
            f"{percentile(times, 0.95):>9.0f}{percentile(times, 0.99):>9.0f}{max(times):>9.0f}"
        )
        print(f"{row}   {dict(codes)}")
    print(
        f"\nОшибок сервера (5xx): {bad}; сбоев соединения: {len(errors)} {sorted(set(errors))[:3]}"
    )


if __name__ == "__main__":
    asyncio.run(main())
