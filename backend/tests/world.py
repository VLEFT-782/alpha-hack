"""Собранная из заглушек система: пользователь проходит путь так же, как в веб-части."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from fakes import FakeBureau, FakeClock, FakeHasher, FakeIds, FakeRegistry, FakeStorage, Tables

from app.application.accounts import Password, Registered, RegistrationData, register_user
from app.application.company_steps import (
    CompanyOpened,
    confirm_company,
    give_bureau_consent,
    save_company_details,
    save_finance,
    start_company,
)
from app.application.forms import (
    RawCompanyDetails,
    RawFinanceForm,
    parse_company_details,
    parse_finance,
)
from app.application.runtime import Runtime, WorkerRuntime
from app.application.sources import process_due_requests
from app.catalog.products import load_products
from app.domain.dossier import User
from app.domain.identity import (
    Inn,
    parse_email,
    parse_inn,
    parse_person_name,
    parse_phone,
    with_checksum,
)
from app.domain.money import Money
from app.ports.repositories import Storage
from app.ports.services import (
    BureauFound,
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


def good_bureau() -> BureauFound:
    record = BureauRecord(
        score=780,
        delinquencies_12m=0,
        monthly_payments=Money(amount=Decimal(20_000)),
        debt_balance=Money(amount=Decimal(400_000)),
    )
    return BureauFound(record=record, raw="{}")


class World:
    def __init__(self, storage: Storage | None = None) -> None:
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
        self.rt = Runtime(
            storage=self.storage,
            hasher=FakeHasher(),
            clock=self.clock,
            ids=self.ids,
            products=load_products(),
        )
        self.worker = WorkerRuntime(
            storage=self.storage,
            registry=self.registry,
            bureau=self.bureau,
            clock=self.clock,
            ids=self.ids,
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

    def onboard(self, user: User) -> UUID:
        """Полный путь: компания, подтверждение, сведения, согласие, БКИ, финансы."""
        company_id = self.company_for(user)
        self.run_worker()
        confirm_company(self.rt, user, company_id)
        self.fill_details(user, company_id)
        give_bureau_consent(self.rt, user, company_id)
        self.run_worker()
        self.fill_finance(user, company_id)
        return company_id
