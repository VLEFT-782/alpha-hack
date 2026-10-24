from decimal import Decimal
from enum import StrEnum

from app.domain.base import value_object
from app.domain.dossier import ParticipantRole
from app.domain.facts import STATUS_LIQUIDATED, FactCode
from app.domain.identity import PersonName
from app.logic.names import names_match
from app.logic.snapshot import Snapshot

PAYMENT_MISMATCH_SHARE = Decimal("0.1")
REGISTRY_MATCH_ROLES = frozenset({ParticipantRole.DIRECTOR, ParticipantRole.OWNER})
REQUIRED_DETAILS = (
    FactCode.CLIENT_ROLE,
    FactCode.OPERATING_CITY,
    FactCode.EMPLOYEES_COUNT,
    FactCode.TAX_SYSTEM,
)
REQUIRED_FINANCE = (
    FactCode.REVENUE_12M,
    FactCode.HAS_TAX_DEBT,
    FactCode.DECLARED_MONTHLY_PAYMENTS,
    FactCode.DECLARED_DEBT_BALANCE,
)


class SourceState(StrEnum):
    NOT_REQUESTED = "not_requested"
    LOADING = "loading"
    RETRYING = "retrying"
    DONE = "done"
    NOT_FOUND = "not_found"


class ConsentState(StrEnum):
    NOT_ASKED = "not_asked"
    GIVEN = "given"
    DECLINED = "declined"


class BlockerKind(StrEnum):
    COMPANY_NOT_FOUND = "company_not_found"
    COMPANY_LIQUIDATED = "company_liquidated"
    REGISTRY_UNAVAILABLE = "registry_unavailable"
    COMPANY_NOT_CONFIRMED = "company_not_confirmed"
    REPRESENTATIVE_MISMATCH = "representative_mismatch"
    DETAILS_MISSING = "details_missing"
    CONSENT_MISSING = "consent_missing"
    BUREAU_UNAVAILABLE = "bureau_unavailable"
    FINANCE_MISSING = "finance_missing"


@value_object
class Blocker:
    kind: BlockerKind
    message: str


@value_object
class DossierState:
    snapshot: Snapshot
    user_name: PersonName
    registry: SourceState
    bureau: SourceState
    consent: ConsentState


@value_object
class Readiness:
    """Что мешает подать заявку и что можно показать уже сейчас."""

    blockers: tuple[Blocker, ...]
    stop: Blocker | None
    notices: tuple[str, ...]
    offers_available: bool

    @property
    def can_submit(self) -> bool:
        return self.stop is None and self.offers_available and not self.blockers


def _stop(state: DossierState) -> Blocker | None:
    if state.registry is SourceState.NOT_FOUND:
        return Blocker(
            kind=BlockerKind.COMPANY_NOT_FOUND,
            message="Компания с таким ИНН не найдена в реестре. Проверьте ИНН.",
        )
    if state.snapshot.find_text(FactCode.REGISTRY_STATUS) == STATUS_LIQUIDATED:
        return Blocker(
            kind=BlockerKind.COMPANY_LIQUIDATED,
            message="По данным реестра компания ликвидирована, кредит оформить нельзя.",
        )
    return None


def _registry_blockers(state: DossierState) -> tuple[Blocker, ...]:
    if state.snapshot.find(FactCode.REGISTRY_STATUS) is not None:
        return ()
    if state.registry is SourceState.RETRYING:
        message = (
            "Реестр временно недоступен: данные компании не подтверждены и могут измениться. "
            "Мы повторяем запрос сами."
        )
    else:
        message = "Данные компании загружаются из реестра."
    return (Blocker(kind=BlockerKind.REGISTRY_UNAVAILABLE, message=message),)


def _confirmation_blockers(state: DossierState) -> tuple[Blocker, ...]:
    snapshot = state.snapshot
    if snapshot.find(FactCode.REGISTRY_STATUS) is None:
        return ()
    if not snapshot.find_bool(FactCode.COMPANY_CONFIRMED):
        message = "Подтвердите, что это ваша компания."
        return (Blocker(kind=BlockerKind.COMPANY_NOT_CONFIRMED, message=message),)
    return _representative_blockers(state)


def _representative_blockers(state: DossierState) -> tuple[Blocker, ...]:
    snapshot = state.snapshot
    role_text = snapshot.find_text(FactCode.CLIENT_ROLE)
    head = snapshot.find_text(FactCode.REGISTRY_HEAD_NAME)
    if role_text is None or head is None:
        return ()
    if ParticipantRole(role_text) not in REGISTRY_MATCH_ROLES or names_match(state.user_name, head):
        return ()
    message = (
        "ФИО в вашей учётной записи не совпало с реестром. Подать заявку можно после "
        "исправления ФИО через поддержку банка: напишите нам в чате поддержки."
    )
    return (Blocker(kind=BlockerKind.REPRESENTATIVE_MISMATCH, message=message),)


def _details_blockers(state: DossierState) -> tuple[Blocker, ...]:
    if state.snapshot.find(FactCode.REGISTRY_STATUS) is None:
        return ()
    if all(state.snapshot.find(code) is not None for code in REQUIRED_DETAILS):
        return ()
    message = "Заполните сведения о компании."
    return (Blocker(kind=BlockerKind.DETAILS_MISSING, message=message),)


def _consent_blockers(state: DossierState) -> tuple[Blocker, ...]:
    if state.consent is ConsentState.GIVEN:
        return ()
    if state.consent is ConsentState.DECLINED:
        message = (
            "Без согласия на запрос в БКИ заявку подать нельзя, оценка остаётся ориентировочной."
        )
    else:
        message = "Нужно согласие на запрос кредитной истории."
    return (Blocker(kind=BlockerKind.CONSENT_MISSING, message=message),)


def _bureau_blockers(state: DossierState) -> tuple[Blocker, ...]:
    if state.consent is not ConsentState.GIVEN:
        return ()
    if state.snapshot.find(FactCode.BUREAU_HISTORY) is not None:
        return ()
    if state.bureau is SourceState.RETRYING:
        message = (
            "БКИ временно недоступно: кредитная история не получена, оценка ориентировочная. "
            "Мы повторяем запрос сами."
        )
    else:
        message = "Кредитная история загружается."
    return (Blocker(kind=BlockerKind.BUREAU_UNAVAILABLE, message=message),)


def _finance_blockers(state: DossierState) -> tuple[Blocker, ...]:
    if all(state.snapshot.find(code) is not None for code in REQUIRED_FINANCE):
        return ()
    message = "Заполните финансовую анкету."
    return (Blocker(kind=BlockerKind.FINANCE_MISSING, message=message),)


def _early_name_notice(state: DossierState) -> tuple[str, ...]:
    """Роль ещё не выбрана, а ФИО уже не совпадает с руководителем: предупреждаем до анкеты."""
    head = state.snapshot.find_text(FactCode.REGISTRY_HEAD_NAME)
    if head is None or state.snapshot.find_text(FactCode.CLIENT_ROLE) is not None:
        return ()
    if names_match(state.user_name, head):
        return ()
    message = (
        f"По реестру руководитель компании: {head}, а в вашей учётной записи другое ФИО. "
        "Если вы руководитель или собственник, заявку можно будет подать после исправления ФИО "
        "через поддержку. Если вы представляете компанию в другой роли, укажите её в сведениях."
    )
    return (message,)


def _notices(state: DossierState) -> tuple[str, ...]:
    early = _early_name_notice(state)
    if early:
        return early
    declared = state.snapshot.find_money(FactCode.DECLARED_MONTHLY_PAYMENTS)
    bureau = state.snapshot.find_money(FactCode.BUREAU_MONTHLY_PAYMENTS)
    if declared is None or bureau is None:
        return ()
    gap = abs(declared.amount - bureau.amount)
    if gap > bureau.amount * PAYMENT_MISMATCH_SHARE:
        message = (
            "В бюро кредитных историй платежи по вашим кредитам другие, чем в анкете. "
            "Для расчёта мы берём данные бюро: они подтверждены банками. "
            "Если считаете, что данные бюро неверны, напишите в поддержку."
        )
        return (message,)
    return ()


def assess_readiness(state: DossierState) -> Readiness:
    stop = _stop(state)
    blockers = (
        *_registry_blockers(state),
        *_confirmation_blockers(state),
        *_details_blockers(state),
        *_consent_blockers(state),
        *_bureau_blockers(state),
        *_finance_blockers(state),
    )
    offers_available = stop is None and state.snapshot.find(FactCode.REVENUE_12M) is not None
    return Readiness(
        blockers=blockers,
        stop=stop,
        notices=_notices(state),
        offers_available=offers_available,
    )
