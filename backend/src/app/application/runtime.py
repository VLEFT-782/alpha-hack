from app.domain.base import value_object
from app.domain.credit import Product
from app.domain.system import OpsConfig
from app.logic.risk_model import RiskModel
from app.ports.repositories import Storage
from app.ports.services import (
    AiModel,
    BureauSource,
    Clock,
    FaultControl,
    IdSource,
    MarketCatalog,
    PasswordHasher,
    PresenceTracker,
    RateLimiter,
    RegistrySource,
    SourceMonitor,
)

WORKER_NAME = "source-worker"


def all_products(own: tuple[Product, ...], market: MarketCatalog | None) -> tuple[Product, ...]:
    return (*own, *(market.products() if market is not None else ()))


@value_object
class Runtime:
    """Всё внешнее, что нужно сценариям веб-части: хранилище, часы, хэширование, каталог.

    `extended_process` включает расширения сверх согласованного MVP банковской фичи: автоматические
    решения, вероятность одобрения, другие условия, договор и выдачу (ADR-0017). Сервер включает его
    по умолчанию (для показа); выключенным остаётся режим спецификации: все заявки рассматривает
    специалист, исходы только «одобрить» и «отказать».
    """

    storage: Storage
    hasher: PasswordHasher
    clock: Clock
    ids: IdSource
    own_products: tuple[Product, ...]
    extended_process: bool = False
    ops: OpsConfig = OpsConfig()
    monitor: SourceMonitor | None = None
    faults: FaultControl | None = None
    limiter: RateLimiter | None = None
    presence: PresenceTracker | None = None
    ai: AiModel | None = None
    risk_model: RiskModel | None = None
    market: MarketCatalog | None = None

    @property
    def products(self) -> tuple[Product, ...]:
        """Свои продукты и программы других банков; последние обновляются в реальном времени."""
        return all_products(self.own_products, self.market)


@value_object
class WorkerRuntime:
    """Всё, что нужно фоновой загрузке из реестра и БКИ."""

    storage: Storage
    registry: RegistrySource
    bureau: BureauSource
    clock: Clock
    ids: IdSource
    own_products: tuple[Product, ...] = ()
    market: MarketCatalog | None = None
    extended_process: bool = False
    ops: OpsConfig = OpsConfig()
    monitor: SourceMonitor | None = None

    @property
    def products(self) -> tuple[Product, ...]:
        return all_products(self.own_products, self.market)
