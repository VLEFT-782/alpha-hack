import re

from app.domain.identity import PersonName

SEPARATORS = re.compile(r"\s+")
MIN_NAME_TOKENS = 2


def _tokens(raw: str) -> tuple[str, ...]:
    normalized = raw.casefold().replace("ё", "е")
    return tuple(token for token in SEPARATORS.split(normalized.strip()) if token)


def names_match(name: PersonName, registry_name: str) -> bool:
    """Сравнение ФИО с записью реестра: регистр, «ё» и лишние пробелы не важны.

    Отчество сравнивается, только если оно есть с обеих сторон.
    """
    tokens = _tokens(registry_name)
    if len(tokens) < MIN_NAME_TOKENS:
        return False
    last, first, *rest = tokens
    if (last, first) != (_tokens(name.last_name)[0], _tokens(name.first_name)[0]):
        return False
    if name.patronymic is None or not rest:
        return True
    return _tokens(name.patronymic)[0] == rest[0]
