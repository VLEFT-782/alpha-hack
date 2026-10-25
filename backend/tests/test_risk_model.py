"""Модель оценки заявки и расширенная анкета (docs/features/neural-scoring/spec.md,
REQ-FUN-014, 017, 021, 024): модель только справка специалисту, сбой модели ничего не ломает."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from browser import Browser
from test_bank_web import NEW_INN, OFFICER, staff_browser, submit
from test_web import open_company, signed_in
from world import World, llc_record, no_history

from app.application.forms import RawFinanceForm, parse_finance
from app.application.review import BankCard, get_bank_card
from app.catalog.risk_model import load_risk_model
from app.domain.base import InvariantError
from app.domain.dossier import UserRole
from app.domain.facts import FactCode
from app.logic.risk_model import (
    FEATURES,
    RiskModel,
    Split,
    assess,
    build_features,
    predict,
)

TODAY = date(2026, 10, 24)
OLD = "2018-03-01"
EPSILON = 1e-4
EXTRAS = {
    "monthly_expenses": "600000",
    "active_loans": "1",
    "cash_reserve": "1800000",
    "customer_share": "30",
    "supplier_share": "40",
    "import_share": "10",
}


def facts(**overrides: str | int | bool) -> dict[FactCode, str | int | bool]:
    base: dict[FactCode, str | int | bool] = {
        FactCode.REVENUE_12M: "12000000",
        FactCode.REGISTRATION_DATE: OLD,
        FactCode.HAS_TAX_DEBT: False,
    }
    base.update({FactCode(key): value for key, value in overrides.items()})
    return base


def vector(**overrides: str | int | bool) -> dict[str, float | None]:
    built = build_features(facts(**overrides), Decimal(3_000_000), TODAY)
    assert built is not None
    return dict(zip(FEATURES, built, strict=True))


def tiny(node: Split, *, features: tuple[str, ...] = ("x",)) -> RiskModel:
    return RiskModel(
        version="t",
        trained_on="t",
        features=features,
        trees={"approved": (node,), "repaid": (node,)},
        check_cases=(),
    )


def test_artifact_reproduces_reference_predictions() -> None:
    model = load_risk_model()
    assert model is not None
    assert model.features == FEATURES
    assert model.check_cases
    for case in model.check_cases:
        assert abs(predict(model, case.features, "approved") - case.approved) < EPSILON
        assert abs(predict(model, case.features, "repaid") - case.repaid) < EPSILON


def test_missing_value_follows_the_default_direction() -> None:
    to_left = tiny(
        Split(feature=0, threshold=5.0, default_left=True, missing_type=2, left=-1.0, right=1.0)
    )
    to_right = tiny(
        Split(feature=0, threshold=5.0, default_left=False, missing_type=2, left=-1.0, right=1.0)
    )
    assert predict(to_left, (None,), "approved") < 0.5
    assert predict(to_right, (None,), "approved") > 0.5
    assert predict(to_left, (3.0,), "approved") < 0.5
    assert predict(to_left, (7.0,), "approved") > 0.5


def test_feature_without_missing_support_reads_none_as_zero() -> None:
    model = tiny(
        Split(feature=0, threshold=5.0, default_left=False, missing_type=0, left=-1.0, right=1.0)
    )
    assert predict(model, (None,), "approved") < 0.5


def test_features_are_built_from_the_snapshot() -> None:
    got = vector(
        declared_monthly_payments="200000",
        monthly_expenses="600000",
        cash_reserve="1800000",
        active_loans_count=2,
        largest_customer_share=30,
        import_cost_share=10,
        bureau_score=700,
        bureau_delinquencies_12m=1,
    )
    assert got["monthly_revenue"] == 1_000_000
    assert got["monthly_debt_share"] == 0.2
    assert got["monthly_cost_share"] == 0.6
    assert got["cash_reserve_months"] == 2.25
    assert got["stress_runway_months"] == 18
    assert got["loan_to_revenue"] == 0.25
    assert got["business_age_months"] == 103
    assert got["business_is_new"] == 0
    assert got["active_loan_count"] == 2
    assert got["bureau_score"] == 700
    assert got["delinquencies_12m"] == 1
    assert got["import_cost_share"] == 0.1
    assert got["tax_debt"] == 0


def test_unknown_values_stay_missing_not_zero() -> None:
    got = vector()
    for name in (
        "monthly_cost_share",
        "cash_reserve_months",
        "stress_runway_months",
        "active_loan_count",
        "import_cost_share",
        "bureau_score",
        "delinquencies_12m",
    ):
        assert got[name] is None, name


def test_young_company_is_a_new_business() -> None:
    got = vector(registration_date="2026-04-24")
    assert got["business_is_new"] == 1
    assert got["business_age_months"] == 0


def test_no_revenue_means_no_assessment() -> None:
    model = load_risk_model()
    assert model is not None
    empty = {FactCode.REGISTRATION_DATE: OLD}
    assert build_features(empty, Decimal(1_000_000), TODAY) is None
    assert assess(model, empty, Decimal(1_000_000), TODAY) is None


def codes(**overrides: str | int | bool) -> set[str]:
    model = load_risk_model()
    assert model is not None
    result = assess(model, facts(**overrides), Decimal(3_000_000), TODAY)
    assert result is not None
    return {flag.code for flag in result.flags}


def test_clean_company_has_no_flags_and_no_history_is_not_a_flag() -> None:
    assert codes() == set()
    assert codes(bureau_history="none") == set()


def test_debt_load_flag_triggers_at_half_of_revenue() -> None:
    assert "debt_load_high" in codes(declared_monthly_payments="500000")
    assert "debt_load_high" not in codes(declared_monthly_payments="490000")


def test_bureau_data_beats_declared_payments_in_flags() -> None:
    assert "debt_load_high" in codes(
        bureau_monthly_payments="600000", declared_monthly_payments="0"
    )


def test_delinquency_tax_and_stress_flags() -> None:
    assert "delinquencies" in codes(bureau_delinquencies_12m=2)
    assert "delinquencies" not in codes(bureau_delinquencies_12m=1)
    assert "tax_debt" in codes(has_tax_debt=True)
    short = codes(monthly_expenses="800000", cash_reserve="100000")
    assert "stress_runway_short" in short


def test_concentration_and_import_flags_have_thresholds() -> None:
    assert "customer_concentration" in codes(largest_customer_share=50)
    assert "customer_concentration" not in codes(largest_customer_share=49)
    assert "supplier_concentration" in codes(largest_supplier_share=60)
    assert "supplier_concentration" not in codes(largest_supplier_share=59)
    assert "import_exposure" in codes(import_cost_share=40)
    assert "import_exposure" not in codes(import_cost_share=39)


def test_flag_states_observed_value_and_threshold() -> None:
    model = load_risk_model()
    assert model is not None
    result = assess(model, facts(declared_monthly_payments="550000"), Decimal(3_000_000), TODAY)
    assert result is not None
    flag = next(f for f in result.flags if f.code == "debt_load_high")
    assert flag.observed == "55%"
    assert flag.threshold == "50%"
    assert flag.message


def test_third_loan_rule_zeroes_only_the_rule_adjusted_probability() -> None:
    model = load_risk_model()
    assert model is not None
    small = assess(
        model, facts(active_loans_count=2, revenue_12m="2400000"), Decimal(1_000_000), TODAY
    )
    assert small is not None
    assert small.rule_blocks_auto
    assert small.approval_with_rule == 0
    assert 0 < small.approval <= 100
    assert "third_loan_block" in {f.code for f in small.flags}
    big = assess(
        model,
        facts(active_loans_count=2, revenue_12m="24000000"),
        Decimal(1_000_000),
        TODAY,
    )
    assert big is not None
    assert not big.rule_blocks_auto
    assert big.approval_with_rule == big.approval


def test_strong_company_looks_better_than_weak_one() -> None:
    model = load_risk_model()
    assert model is not None
    strong = assess(
        model,
        facts(revenue_12m="60000000", bureau_score=820, bureau_delinquencies_12m=0),
        Decimal(3_000_000),
        TODAY,
    )
    weak = assess(
        model,
        facts(
            revenue_12m="1200000",
            registration_date="2026-08-01",
            bureau_score=420,
            bureau_delinquencies_12m=3,
            has_tax_debt=True,
            declared_monthly_payments="70000",
        ),
        Decimal(3_000_000),
        TODAY,
    )
    assert strong is not None
    assert weak is not None
    assert strong.approval > weak.approval
    assert strong.repayment > weak.repayment


def test_extra_fields_are_optional_and_validated() -> None:
    base = {
        "revenue_12m": "24000000",
        "revenue_previous_12m": "",
        "has_tax_debt": "no",
        "has_loans": "no",
        "monthly_payments": "0",
        "debt_balance": "0",
    }
    plain = parse_finance(RawFinanceForm(**base))
    assert plain.monthly_expenses is None
    assert plain.customer_share is None
    full = parse_finance(RawFinanceForm(**base, **EXTRAS))
    assert full.monthly_expenses is not None
    assert full.customer_share == 30
    assert full.active_loans == 1
    for field, bad in (
        ("customer_share", "150"),
        ("supplier_share", "-1"),
        ("import_share", "много"),
        ("monthly_expenses", "-5"),
        ("active_loans", "2.5"),
    ):
        try:
            parse_finance(RawFinanceForm(**base, **{**EXTRAS, field: bad}))
        except InvariantError:
            continue
        raise AssertionError(f"{field}={bad} должно отклоняться")


def case(world: World, **extra: str) -> tuple[Browser, str, str]:
    """Компания без кредитной истории: заявка уходит специалисту. Возвращает браузер и адреса."""
    world.registry.replies[NEW_INN.value] = llc_record()
    world.bureau.replies[NEW_INN.value] = no_history()
    browser = signed_in(world)
    company = open_company(browser, NEW_INN.value)
    page = f"/companies/{company}"
    world.run_worker()
    browser.post(f"{page}/confirm", page)
    browser.post(
        f"{page}/details", page, role="director", city="Казань", employees="5", tax_system="osno"
    )
    browser.post(f"{page}/consent", page, decision="give")
    world.run_worker()
    response = browser.post(
        f"{page}/finance",
        page,
        revenue_12m="24000000",
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="no",
        monthly_payments="0",
        debt_balance="0",
        **extra,
    )
    assert response.status_code == 303, response.text
    return browser, page, str(company)


def stored_codes(world: World, company: str) -> set[FactCode]:
    with world.storage.transaction() as repos:
        return {f.code for f in repos.facts.list_for_company(UUID(company))}


def test_form_without_extras_creates_no_extra_facts() -> None:
    world = World()
    _, _, company = case(world)
    extra = {
        FactCode.MONTHLY_EXPENSES,
        FactCode.ACTIVE_LOANS_COUNT,
        FactCode.CASH_RESERVE,
        FactCode.LARGEST_CUSTOMER_SHARE,
        FactCode.LARGEST_SUPPLIER_SHARE,
        FactCode.IMPORT_COST_SHARE,
    }
    assert not stored_codes(world, company) & extra


def test_extras_are_saved_and_shown_again_in_the_form() -> None:
    world = World()
    browser, page, company = case(world, **EXTRAS)
    assert FactCode.LARGEST_CUSTOMER_SHARE in stored_codes(world, company)
    html = browser.client.get(page).text
    for name, value in EXTRAS.items():
        assert f'name="{name}"' in html
        assert f'value="{value}"' in html


def test_invalid_extras_are_not_saved_and_stay_in_the_form() -> None:
    world = World()
    world.registry.replies[NEW_INN.value] = llc_record()
    browser = signed_in(world)
    company = open_company(browser, NEW_INN.value)
    page = f"/companies/{company}"
    world.run_worker()
    browser.post(f"{page}/confirm", page)
    response = browser.post(
        f"{page}/finance",
        page,
        revenue_12m="24000000",
        has_tax_debt="no",
        has_loans="no",
        monthly_payments="0",
        debt_balance="0",
        **{**EXTRAS, "customer_share": "150"},
    )
    assert response.status_code == 400
    assert 'value="150"' in response.text
    assert FactCode.LARGEST_CUSTOMER_SHARE not in stored_codes(world, str(company))


def test_bank_card_shows_model_block_and_does_not_decide() -> None:
    world = World()
    browser, _, company = case(world, **EXTRAS)
    application = submit(world, browser, UUID(company))
    world.decide_in_background()
    before = world.application(application).status
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    html = officer.client.get(f"/bank/applications/{application}").text
    assert "Оценка модели (прототип)" in html
    assert "вероятность одобрения" in html.lower()
    assert "вероятность возврата" in html.lower()
    assert "синтетических" in html
    assert world.application(application).status is before


def test_bank_card_opens_without_the_model() -> None:
    world = World()
    browser, _, company = case(world)
    application = submit(world, browser, UUID(company))
    world.decide_in_background()
    officer = world.staff(UserRole.CREDIT_OFFICER, OFFICER)
    card = get_bank_card(replace(world.rt, risk_model=None), officer, application)
    assert not hasattr(card, "assessment") or card.assessment is None
    with_model = get_bank_card(world.rt, officer, application)
    assert isinstance(with_model, BankCard)
    assert with_model.assessment is not None
