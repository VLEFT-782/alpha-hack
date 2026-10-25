# Короткие команды. Новичку достаточно ./start.sh, см. README.md.
.PHONY: run stop restart rebuild reset logs status test lint check open help

help:  ## Показать команды
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | column -t -s "$$(printf '\t')"

run:  ## Запустить проект (Docker)
	./start.sh

stop:  ## Остановить, данные сохраняются
	./start.sh stop

restart:  ## Перезапустить
	./start.sh restart

rebuild:  ## Пересобрать образы с нуля и запустить
	./start.sh rebuild

reset:  ## Стереть данные базы и запустить заново
	./start.sh reset

logs:  ## Журнал сервера
	./start.sh logs

status:  ## Что запущено
	./start.sh status

open:  ## Открыть сайт в браузере
	./start.sh open

test:  ## Тесты бэкенда
	./start.sh test

lint:  ## Форматирование, правила, типы (из backend/)
	cd backend && uv run ruff format --check . && uv run ruff check . && uv run mypy src tests

check:  ## Проверки репозитория: документы, секреты, требования
	python3 tools/check full
