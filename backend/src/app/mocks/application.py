"""Смоделированные внешние источники: реестр и БКИ. Работают отдельным процессом (ADR-0010)."""

import os
import threading
import time

from fastapi import APIRouter, FastAPI, HTTPException, Request, status

from app.domain.base import value_object
from app.domain.system import FaultMode, Faults
from app.mocks.scenarios import BAD_BUREAU, GOOD_BUREAU, BureauKind, find_scenario

MAIN_OKVED = "47.11"
SLOW_SECONDS = 4.0
router = APIRouter()
control = APIRouter()


class FaultState:
    """Сбои смоделированных источников, которые включает режим показа (ADR-0020)."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._faults = Faults()

    def get(self) -> Faults:
        with self._guard:
            return self._faults

    def set(self, faults: Faults) -> None:
        with self._guard:
            self._faults = faults


def _faults(request: Request) -> Faults:
    state = request.app.state.faults
    return state.get() if isinstance(state, FaultState) else Faults()


def _apply_fault(mode: FaultMode, message: str) -> None:
    if mode is FaultMode.DOWN:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, message)
    if mode is FaultMode.SLOW:
        time.sleep(SLOW_SECONDS)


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


@value_object
class FaultsPayload:
    registry: str
    bureau: str


@router.get("/health", operation_id="mocks_health")
def health() -> MocksHealth:
    return MocksHealth(status="ok")


@control.get("/control/faults", operation_id="faults_get")
def faults_get(request: Request) -> FaultsPayload:
    current = _faults(request)
    return FaultsPayload(registry=current.registry.value, bureau=current.bureau.value)


@control.put("/control/faults", operation_id="faults_put")
def faults_put(request: Request, payload: FaultsPayload) -> FaultsPayload:
    try:
        changed = Faults(registry=FaultMode(payload.registry), bureau=FaultMode(payload.bureau))
    except ValueError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Неизвестный режим сбоя"
        ) from error
    request.app.state.faults.set(changed)
    return payload


@router.get("/registry/companies/{inn}", operation_id="registry_company")
def registry_company(inn: str, request: Request) -> RegistryPayload:
    _apply_fault(_faults(request).registry, "Реестр недоступен")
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
def bureau_report(inn: str, request: Request) -> BureauPayload:
    _apply_fault(_faults(request).bureau, "БКИ недоступно")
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


def create_mocks_app(*, control_enabled: bool = False) -> FastAPI:
    app = FastAPI(
        title="Альфа Шанс — смоделированные источники",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )
    app.state.faults = FaultState()
    app.include_router(router)
    if control_enabled:
        app.include_router(control)
    return app


def build_app() -> FastAPI:
    demo = os.environ.get("DEMO_TOOLS", "").strip().lower() in {"1", "true", "yes"}
    return create_mocks_app(control_enabled=demo)
