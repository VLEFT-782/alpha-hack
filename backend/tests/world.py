"""Собранная из заглушек система: пользователь проходит путь так же, как в веб-части."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from fakes import FakeBureau, FakeClock, FakeHasher, FakeIds, FakeRegistry, FakeStorage, Tables

from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.applications import (
    ApplicationCreated,
    SubmissionRequest,
    submit_application,
)
from app.application.company_steps import (
    CompanyOpened,
    confirm_company,
    give_bureau_consent,
    save_company_details,
    save_finance,
    start_company,
)
from app.application.demo import StaffAccount, ensure_staff_user
from app.application.forms import (
    RawCompanyDetails,
    RawFinanceForm,
    parse_company_details,
    parse_finance,
)
from app.application.lifecycle import process_applications
from app.application.runtime import Runtime, WorkerRuntime
from app.application.sources import process_due_requests
from app.catalog.market import StaticMarket, load_market, market_products
from app.catalog.products import load_products
from app.catalog.risk_model import load_risk_model
from app.domain.credit import Application, NeedRequest
from app.domain.dossier import User, UserRole
from app.domain.identity import (
    Inn,
    parse_email,
    parse_inn,
    parse_person_name,
    parse_phone,
    with_checksum,
)
from app.domain.money import Money, TermMonths
from app.domain.system import Faults, OpsConfig
from app.observability.monitor import InMemorySourceMonitor
from app.observability.presence import PresenceBoard
from app.observability.ratelimit import SlidingWindowLimiter
from app.ports.repositories import Storage
from app.ports.services import (
    AiModel,
    BureauFound,
    BureauNoHistory,
    BureauRecord,
    RegistryFound,
    RegistryRecord,
)

LLC_INN = parse_inn(with_checksum("770812345"))
ENTREPRENEUR_INN = parse_inn(with_checksum("7708123456"))
PASSWORD = "example-password-1234"  # noqa: S105 — синтетический пароль теста
WRONG_PASSWORD = "example-wrong-pass-1"  # noqa: S105 — синтетический пароль теста
HEAD_NAME = "Иванова Анна Сергеевна"


def llc_record(
    *,
    head_name: str = HEAD_NAME,
    status: str = "active",
    registered: date = date(2018, 3, 1),
) -> RegistryFound:
    record = RegistryRecord(
        legal_name='ООО "Ромашка"',
        status=status,
        registration_date=registered,
        main_okved="10.71",
        city="Казань",
        head_name=head_name,
    )
    return RegistryFound(record=record, raw="{}")


def bad_bureau() -> BureauFound:
    record = BureauRecord(
        score=380,
        delinquencies_12m=3,
        monthly_payments=Money(amount=Decimal(150_000)),
        debt_balance=Money(amount=Decimal(2_400_000)),
    )
    return BureauFound(record=record, raw="{}")


def no_history() -> BureauNoHistory:
    return BureauNoHistory(raw="{}")


def good_bureau() -> BureauFound:
    record = BureauRecord(
        score=780,
        delinquencies_12m=0,
        monthly_payments=Money(amount=Decimal(20_000)),
        debt_balance=Money(amount=Decimal(400_000)),
    )
    return BureauFound(record=record, raw="{}")


class FakeFaults:
    """Управление сбоями без моков: хранит выбранные режимы."""

    def __init__(self) -> None:
        self.current = Faults()

    def get(self) -> Faults:
        return self.current

    def set(self, faults: Faults) -> None:
        self.current = faults


class World:
    def __init__(
        self,
        storage: Storage | None = None,
        *,
        extended_process: bool = True,
        ops: OpsConfig | None = None,
        ai: AiModel | None = None,
        with_market: bool = False,
    ) -> None:
        if storage is None:
            self._fake: FakeStorage | None = FakeStorage()
            self.storage: Storage = self._fake
        else:
            self._fake = None
            self.storage = storage
        self.clock = FakeClock()
        self.ids = FakeIds()
        self.registry = FakeRegistry()
        self.bureau = FakeBureau()
        self.monitor = InMemorySourceMonitor()
        self.faults = FakeFaults()
        settings = ops or OpsConfig(demo_tools=True)
        self.rt = Runtime(
            storage=self.storage,
            hasher=FakeHasher(),
            clock=self.clock,
            ids=self.ids,
            own_products=load_products(),
            market=StaticMarket(market_products(load_market())) if with_market else None,
            extended_process=extended_process,
            ops=settings,
            monitor=self.monitor,
            faults=self.faults,
            limiter=SlidingWindowLimiter(),
            presence=PresenceBoard(),
            ai=ai,
            risk_model=load_risk_model(),
        )
        self.worker = WorkerRuntime(
            storage=self.storage,
            registry=self.registry,
            bureau=self.bureau,
            clock=self.clock,
            ids=self.ids,
            own_products=self.rt.own_products,
            market=self.rt.market,
            extended_process=extended_process,
            ops=settings,
            monitor=self.monitor,
        )
        self.registry.replies[LLC_INN.value] = llc_record()
        self.bureau.replies[LLC_INN.value] = good_bureau()

    @property
    def tables(self) -> Tables:
        """Таблицы заглушки; доступны, только если мир собран без настоящего хранилища."""
        if self._fake is None:
            raise AttributeError("Мир собран на настоящем хранилище")
        return self._fake.tables

    def register(self, email: str = "anna@example.ru") -> User:
        data = RegistrationData(
            email=parse_email(email),
            password=Password(value=PASSWORD),
            name=parse_person_name("Иванова", "Анна", "Сергеевна"),
            phone=parse_phone("+7 900 000-00-00"),
        )
        result = register_user(self.rt, data)
        assert isinstance(result, Registered)
        return result.user

    def run_worker(self) -> int:
        return process_due_requests(self.worker)

    def company_for(self, user: User, inn: Inn = LLC_INN) -> UUID:
        opened = start_company(self.rt, user, inn)
        assert isinstance(opened, CompanyOpened)
        return opened.company.id

    def fill_details(self, user: User, company_id: UUID, role: str = "director") -> None:
        raw = RawCompanyDetails(role=role, city="Казань", employees="12", tax_system="usn_income")
        save_company_details(self.rt, user, company_id, parse_company_details(raw))

    def fill_finance(self, user: User, company_id: UUID, revenue: str = "24000000") -> None:
        raw = RawFinanceForm(
            revenue_12m=revenue,
            revenue_previous_12m="",
            has_tax_debt="no",
            has_loans="yes",
            monthly_payments="20000",
            debt_balance="400000",
        )
        save_finance(self.rt, user, company_id, parse_finance(raw))

    def onboard(self, user: User, inn: Inn = LLC_INN) -> UUID:
        """Полный путь: компания, подтверждение, сведения, согласие, БКИ, финансы."""
        company_id = self.company_for(user, inn)
        self.run_worker()
        confirm_company(self.rt, user, company_id)
        self.fill_details(user, company_id)
        give_bureau_consent(self.rt, user, company_id)
        self.run_worker()
        self.fill_finance(user, company_id)
        return company_id

    def staff(self, role: UserRole, email: str) -> User:
        account = StaffAccount(
            email=email,
            password=PASSWORD,
            name=parse_person_name("Сотрудникова", "Мария", ""),
            role=role,
        )
        assert ensure_staff_user(self.rt, account)
        with self.storage.transaction() as repos:
            user = repos.users.find_by_email(parse_email(email))
        assert user is not None
        return user

    def submit(
        self,
        user: User,
        company_id: UUID,
        product: str = "working-capital",
        amount: int = 1_000_000,
        term: int = 24,
    ) -> Application:
        need = NeedRequest(amount=Money(amount=Decimal(amount)), term=TermMonths(value=term))
        request = SubmissionRequest(
            company_id=company_id,
            product_code=product,
            need=need,
            request_key=self.ids.new_token(),
        )
        result = submit_application(self.rt, user, request)
        assert isinstance(result, ApplicationCreated), result
        return result.application

    def decide_in_background(self) -> int:
        """Сдвигает часы за задержку фоновой обработки и выполняет её шаг."""
        self.clock.advance(timedelta(seconds=10))
        return process_applications(self.worker)

    def application(self, application_id: UUID) -> Application:
        with self.storage.transaction() as repos:
            found = repos.applications.find_by_id(application_id)
        assert found is not None
        return found
