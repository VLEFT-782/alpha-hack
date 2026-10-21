from app.domain.base import value_object
from app.domain.credit import Product
from app.ports.repositories import Storage
from app.ports.services import BureauSource, Clock, IdSource, PasswordHasher, RegistrySource


@value_object
class Runtime:
    """Всё внешнее, что нужно сценариям веб-части: хранилище, часы, хэширование, каталог."""

    storage: Storage
    hasher: PasswordHasher
    clock: Clock
    ids: IdSource
    products: tuple[Product, ...]


@value_object
class WorkerRuntime:
    """Всё, что нужно фоновой загрузке из реестра и БКИ."""

    storage: Storage
    registry: RegistrySource
    bureau: BureauSource
    clock: Clock
    ids: IdSource
    products: tuple[Product, ...] = ()
