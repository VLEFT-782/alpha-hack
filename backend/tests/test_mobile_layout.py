"""Работа с телефона (docs/features/mobile-layout/spec.md, REQ-CON-006, REQ-FUN-008).

Раскладку проверяет человек по снимкам экрана; здесь разметка и правила в app.css.
"""

import re
from pathlib import Path

from test_web import finished_path
from world import World

CSS = (Path(__file__).parent.parent / "src/app/web/static/app.css").read_text(encoding="utf-8")
JS = (Path(__file__).parent.parent / "src/app/web/static/app.js").read_text(encoding="utf-8")
FOLDS = ('data-fold="filters"', 'data-fold="what-if"')


def rules(media: str) -> str:
    """Тело блока `@media (...)` с заданным условием, все такие блоки подряд."""
    found = []
    for match in re.finditer(re.escape(media) + r"\s*\{", CSS):
        depth, index = 1, match.end()
        while depth and index < len(CSS):
            depth += {"{": 1, "}": -1}.get(CSS[index], 0)
            index += 1
        found.append(CSS[match.end() : index - 1])
    return "\n".join(found)


def test_every_page_is_safe_for_notches_and_has_a_theme_color() -> None:
    base = (Path(__file__).parent.parent / "src/app/web/templates/base.html").read_text("utf-8")
    assert "viewport-fit=cover" in base
    assert 'name="theme-color"' in base


def test_offers_page_has_foldable_filters_and_what_if_open_by_default() -> None:
    browser, company = finished_path(World(with_market=True))
    html = browser.client.get(f"/companies/{company}/offers").text
    for marker in FOLDS:
        match = re.search(r"<details[^>]*" + re.escape(marker) + r"[^>]*>", html)
        assert match, marker
        assert " open" in match.group(0)


def test_script_collapses_the_folds_only_on_narrow_screens() -> None:
    assert "data-fold" in JS
    assert "max-width: 720px" in JS


def test_form_controls_are_16px_and_touch_sized_on_narrow_screens() -> None:
    narrow = rules("@media (max-width: 720px)")
    block = re.search(r"input[^{}]*select[^{}]*textarea[^{}]*\{([^}]*)\}", narrow)
    assert block, "нет правила для полей ввода"
    assert re.search(r"font-size:\s*16px", block.group(1))
    assert re.search(r"min-height:\s*44px", narrow)


def test_range_pairs_stay_in_two_columns_down_to_360px() -> None:
    assert not re.search(r"@media \(max-width: 640px\)\s*\{\s*\.range-pair", CSS)
    assert re.search(r"@media \(max-width: 359px\)\s*\{[^}]*\.range-pair", CSS)


def test_folds_are_static_on_wide_screens() -> None:
    wide = rules("@media (min-width: 721px)")
    assert re.search(r"\[data-fold\][^{}]*summary[^{}]*\{[^}]*pointer-events:\s*none", wide)


def test_offer_numbers_do_not_wrap_on_narrow_screens() -> None:
    narrow = rules("@media (max-width: 720px)")
    assert re.search(r"\.offer-card \.numbers\s*\{[^}]*flex-wrap:\s*nowrap", narrow)
