"""Снимок контракта OpenAPI для docs/architecture/openapi.json (REQ-DOC-003, REQ-QLT-008).

Запуск из backend/: uv run python -m app.api.export_openapi ../docs/architecture/openapi.json
Контрактный тест сравнивает снимок с приложением: после изменения API снимок обновляют этой
командой и проверяют разницу в PR.
"""

import json
import sys
from pathlib import Path

from app.api.application import create_app
from app.storage.readiness import ReadinessProbe


class _NoDatabase:
    def is_ready(self) -> bool:
        return False

    def close(self) -> None:
        return None


def render_openapi(probe: ReadinessProbe) -> str:
    schema = create_app(probe).openapi()
    return json.dumps(schema, ensure_ascii=False, indent=2) + "\n"


def main() -> None:
    target = Path(sys.argv[1])
    target.write_text(render_openapi(_NoDatabase()), encoding="utf-8")


if __name__ == "__main__":
    main()
