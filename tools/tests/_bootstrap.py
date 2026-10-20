"""Добавляет tools/ в sys.path, чтобы тесты могли импортировать пакет pipeline."""
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
ROOT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
