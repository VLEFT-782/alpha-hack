import json
from pathlib import Path

from app.logic.risk_model import APPROVED, FEATURES, REPAID, CheckCase, RiskModel, Split, Tree

DEFAULT_ARTIFACT = Path(__file__).with_name("risk_model.json")
SPLIT_SIZE = 6


def _items(raw: object) -> list[object]:
    if not isinstance(raw, list):
        raise TypeError("Ожидался список")
    return raw


def _mapping(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise TypeError("Ожидался объект")
    return raw


def _real(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise TypeError("Ожидалось число")
    return float(raw)


def _tree(raw: object) -> Tree:
    """Узел в артефакте: число это лист, список это [признак, порог, влево, тип пропуска, л, п]."""
    if not isinstance(raw, list):
        return _real(raw)
    if len(raw) != SPLIT_SIZE:
        raise ValueError("Узел дерева повреждён")
    feature, threshold, default_left, missing_type, left, right = raw
    return Split(
        feature=int(_real(feature)),
        threshold=_real(threshold),
        default_left=bool(default_left),
        missing_type=int(_real(missing_type)),
        left=_tree(left),
        right=_tree(right),
    )


def _case(raw: object) -> CheckCase:
    case = _mapping(raw)
    return CheckCase(
        features=tuple(None if v is None else _real(v) for v in _items(case["features"])),
        approved=_real(case["approved"]),
        repaid=_real(case["repaid"]),
    )


def parse_risk_model(raw: object) -> RiskModel:
    artifact = _mapping(raw)
    features = tuple(_items(artifact["features"]))
    if features != FEATURES:
        raise ValueError("Признаки модели не совпадают с признаками приложения")
    trees = _mapping(artifact["trees"])
    return RiskModel(
        version=str(artifact["version"]),
        trained_on=str(artifact["trained_on"]),
        features=FEATURES,
        trees={
            target: tuple(_tree(tree) for tree in _items(trees[target]))
            for target in (APPROVED, REPAID)
        },
        check_cases=tuple(_case(case) for case in _items(artifact["check_cases"])),
    )


def load_risk_model(path: Path = DEFAULT_ARTIFACT) -> RiskModel | None:
    """Модель из артефакта; нет файла или он повреждён: модели нет, основной сценарий работает."""
    try:
        return parse_risk_model(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None
