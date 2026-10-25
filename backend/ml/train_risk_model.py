"""Обучение модели оценки заявки на синтетике прототипа и выгрузка деревьев в JSON.

Запуск (LightGBM нужен только здесь, в приложение он не входит, ADR-0025):

    python -m venv /tmp/mlenv && /tmp/mlenv/bin/pip install numpy==2.3.3 lightgbm==4.7.0 scipy
    /tmp/mlenv/bin/python backend/ml/train_risk_model.py

Генератор данных и метрики берутся из прототипа
`docs/features/neural-scoring/approval_synthetic_experiment.py`. Обучающих данных банка нет: метки
синтетические, поэтому вероятности годятся для показа специалисту, но не для автоматических решений.
"""

import importlib.util
import json
from datetime import date
from pathlib import Path

import lightgbm as lgb
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PROTOTYPE = ROOT / "docs/features/neural-scoring/approval_synthetic_experiment.py"
OUTPUT = ROOT / "backend/src/app/catalog/risk_model.json"
SEED = 42
ROUNDS = 200
CHECK_ROWS = 6
DECIMALS = 8

# Признаки, которые приложение умеет получить из досье и заявки; порядок важен для инференса.
FEATURES = (
    "business_age_months",
    "monthly_revenue",
    "monthly_cost_share",
    "monthly_debt_share",
    "active_loan_count",
    "delinquencies_12m",
    "bureau_score",
    "tax_debt",
    "loan_to_revenue",
    "cash_reserve_months",
    "stress_runway_months",
    "import_cost_share",
    "business_is_new",
)
# Необязательные в анкете: сведения о расходах и резерве пропускаются вместе.
EXPENSE_GROUP = ("monthly_cost_share", "cash_reserve_months", "stress_runway_months")
EXTRA_MASK_RATE = {"expenses": 0.4, "active_loan_count": 0.3, "import_cost_share": 0.4}
MISSING_TYPES = {"None": 0, "Zero": 1, "NaN": 2}


def load_prototype():
    spec = importlib.util.spec_from_file_location("approval_prototype", PROTOTYPE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compact(node: dict) -> list | float:
    """Дерево LightGBM в виде вложенных списков: лист это число."""
    if "leaf_value" in node:
        return round(node["leaf_value"], DECIMALS)
    return [
        node["split_feature"],
        round(node["threshold"], DECIMALS),
        bool(node["default_left"]),
        MISSING_TYPES[node["missing_type"]],
        compact(node["left_child"]),
        compact(node["right_child"]),
    ]


def masked_copy(x: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    out = x.copy()
    rows = len(out)
    group = [FEATURES.index(name) for name in EXPENSE_GROUP]
    out[np.ix_(rng.random(rows) < EXTRA_MASK_RATE["expenses"], group)] = np.nan
    loans = FEATURES.index("active_loan_count")
    out[rng.random(rows) < EXTRA_MASK_RATE["active_loan_count"], loans] = np.nan
    imports = FEATURES.index("import_cost_share")
    out[rng.random(rows) < EXTRA_MASK_RATE["import_cost_share"], imports] = np.nan
    return out


def main() -> None:
    proto = load_prototype()
    x_masked, x_full, y_approved, y_repaid, *_ = proto.make_data()
    columns = [proto.FIELDS.index(name) for name in FEATURES]
    masked = x_masked[:, columns]
    full = x_full[:, columns]
    rng = np.random.default_rng(SEED)
    order = rng.permutation(len(y_approved))
    cut = int(0.8 * len(order))
    train, test = order[:cut], order[cut:]
    train_x = np.vstack([full[train], masked[train], masked_copy(full[train], rng)])
    test_x = masked_copy(full[test], rng)
    params = {
        "objective": "binary",
        "learning_rate": 0.05,
        "num_leaves": 15,
        "min_data_in_leaf": 80,
        "feature_fraction": 0.9,
        "bagging_fraction": 0.9,
        "bagging_freq": 1,
        "lambda_l2": 2,
        "seed": SEED,
        "verbosity": -1,
    }
    samples = np.round(test_x[:CHECK_ROWS].astype(np.float64), 6)
    targets, metrics, expected = {}, {}, {}
    for name, labels in (("approved", y_approved), ("repaid", y_repaid)):
        model = lgb.train(
            params, lgb.Dataset(train_x, label=np.tile(labels[train], 3)), num_boost_round=ROUNDS
        )
        metrics[name] = proto.metrics(labels[test], model.predict(test_x))
        targets[name] = [
            compact(tree["tree_structure"]) for tree in model.dump_model()["tree_info"]
        ]
        expected[name] = [round(float(p), 6) for p in model.predict(samples)]
    artifact = {
        "version": f"synthetic-lgbm-{date.today():%Y%m%d}",
        "trained_on": "синтетика прототипа neural-scoring, 20 000 заявок, seed 42",
        "features": list(FEATURES),
        "metrics_test": metrics,
        "trees": targets,
        "check_cases": [
            {
                "features": [None if np.isnan(v) else round(float(v), 6) for v in row],
                "approved": expected["approved"][i],
                "repaid": expected["repaid"][i],
            }
            for i, row in enumerate(samples)
        ],
    }
    OUTPUT.write_text(json.dumps(artifact, ensure_ascii=False, separators=(",", ":")))
    print(json.dumps({"metrics_test": metrics, "bytes": OUTPUT.stat().st_size}, indent=2))


if __name__ == "__main__":
    main()
