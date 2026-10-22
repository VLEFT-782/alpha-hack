"""Тестовые ИНН синтетических данных: поведение моков реестра и БКИ задаёт сам ИНН.

Любой другой верный ИНН реестр не находит (ответ «не найдено»).
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from app.domain.base import value_object
from app.domain.identity import with_checksum


class BureauKind(StrEnum):
    GOOD = "good"
    BAD = "bad"
    NO_HISTORY = "no_history"
    FAILING = "failing"


@value_object
class CompanyScenario:
    inn: str
    description: str
    legal_name: str
    status: str
    registered: date
    city: str
    head_name: str
    registry_delay_seconds: float = 0
    registry_failing: bool = False
    bureau: BureauKind = BureauKind.GOOD


def _inn(base: str) -> str:
    return with_checksum(base)


SCENARIOS = (
    CompanyScenario(
        inn=_inn("770100001"),
        description="Обычное ООО: всё находится, хорошая кредитная история",
        legal_name='ООО "Ромашка"',
        status="active",
        registered=date(2018, 3, 12),
        city="Казань",
        head_name="Иванова Анна Сергеевна",
    ),
    CompanyScenario(
        inn=_inn("770100002"),
        description="Ликвидированная компания: дальше идти нельзя",
        legal_name='ООО "Закат"',
        status="liquidated",
        registered=date(2012, 5, 20),
        city="Самара",
        head_name="Иванова Анна Сергеевна",
    ),
    CompanyScenario(
        inn=_inn("770100003"),
        description="Реестр отвечает медленно (около 4 секунд)",
        legal_name='ООО "Неспешные поставки"',
        status="active",
        registered=date(2019, 9, 1),
        city="Пермь",
        head_name="Иванова Анна Сергеевна",
        registry_delay_seconds=4,
    ),
    CompanyScenario(
        inn=_inn("770100004"),
        description="Реестр недоступен: сервер отвечает ошибкой",
        legal_name='ООО "Недоступные данные"',
        status="active",
        registered=date(2017, 1, 15),
        city="Томск",
        head_name="Иванова Анна Сергеевна",
        registry_failing=True,
    ),
    CompanyScenario(
        inn=_inn("770100005"),
        description="Молодая компания, кредитной истории нет",
        legal_name='ООО "Новый старт"',
        status="active",
        registered=date(2026, 6, 10),
        city="Тула",
        head_name="Иванова Анна Сергеевна",
        bureau=BureauKind.NO_HISTORY,
    ),
    CompanyScenario(
        inn=_inn("770100006"),
        description="Плохая кредитная история: просрочки и низкий рейтинг",
        legal_name='ООО "Должник"',
        status="active",
        registered=date(2020, 4, 4),
        city="Омск",
        head_name="Иванова Анна Сергеевна",
        bureau=BureauKind.BAD,
    ),
    CompanyScenario(
        inn=_inn("770100007"),
        description="Реестр отвечает, БКИ недоступно",
        legal_name='ООО "Закрытая история"',
        status="active",
        registered=date(2016, 11, 30),
        city="Уфа",
        head_name="Иванова Анна Сергеевна",
        bureau=BureauKind.FAILING,
    ),
    CompanyScenario(
        inn=_inn("770100008"),
        description="Руководитель по реестру не совпадает с демо-пользователем",
        legal_name='ООО "Чужой директор"',
        status="active",
        registered=date(2015, 2, 2),
        city="Сочи",
        head_name="Сидоров Пётр Николаевич",
    ),
    CompanyScenario(
        inn=_inn("7701000011"),
        description="Индивидуальный предприниматель: ФИО совпадает с демо-пользователем",
        legal_name="ИП Иванова Анна Сергеевна",
        status="active",
        registered=date(2021, 7, 7),
        city="Казань",
        head_name="Иванова Анна Сергеевна",
    ),
)

BAD_BUREAU = (380, 3, Decimal(150_000), Decimal(2_400_000))
GOOD_BUREAU = (780, 0, Decimal(20_000), Decimal(400_000))


def find_scenario(inn: str) -> CompanyScenario | None:
    return next((scenario for scenario in SCENARIOS if scenario.inn == inn), None)
