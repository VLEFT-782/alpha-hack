"""Смоделированные внешние источники: реестр и БКИ. Работают отдельным процессом (ADR-0010)."""

import time

from fastapi import APIRouter, FastAPI, HTTPException, status

from app.domain.base import value_object
from app.mocks.scenarios import BAD_BUREAU, GOOD_BUREAU, BureauKind, find_scenario

MAIN_OKVED = "47.11"
router = APIRouter()


@value_object
class RegistryPayload:
    inn: str
    name: str
    status: str
    registration_date: str
    okved: str
    city: str
    head_name: str


@value_object
class BureauPayload:
    inn: str
    history: str
    score: int | None = None
    delinquencies_12m: int | None = None
    monthly_payments: str | None = None
    debt_balance: str | None = None


@value_object
class MocksHealth:
    status: str


@router.get("/health", operation_id="mocks_health")
def health() -> MocksHealth:
    return MocksHealth(status="ok")


@router.get("/registry/companies/{inn}", operation_id="registry_company")
def registry_company(inn: str) -> RegistryPayload:
    scenario = find_scenario(inn)
    if scenario is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    if scenario.registry_failing:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Реестр недоступен")
    if scenario.registry_delay_seconds:
        time.sleep(scenario.registry_delay_seconds)
    return RegistryPayload(
        inn=scenario.inn,
        name=scenario.legal_name,
        status=scenario.status,
        registration_date=scenario.registered.isoformat(),
        okved=MAIN_OKVED,
        city=scenario.city,
        head_name=scenario.head_name,
    )


@router.get("/bureau/reports/{inn}", operation_id="bureau_report")
def bureau_report(inn: str) -> BureauPayload:
    scenario = find_scenario(inn)
    kind = scenario.bureau if scenario is not None else BureauKind.NO_HISTORY
    if kind is BureauKind.FAILING:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "БКИ недоступно")
    if kind is BureauKind.NO_HISTORY:
        return BureauPayload(inn=inn, history="none")
    score, delinquencies, payments, balance = BAD_BUREAU if kind is BureauKind.BAD else GOOD_BUREAU
    return BureauPayload(
        inn=inn,
        history="present",
        score=score,
        delinquencies_12m=delinquencies,
        monthly_payments=str(payments),
        debt_balance=str(balance),
    )


def create_mocks_app() -> FastAPI:
    app = FastAPI(
        title="Альфа Шанс — смоделированные источники",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )
    app.include_router(router)
    return app


def build_app() -> FastAPI:
    return create_mocks_app()
