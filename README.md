# Alpha Hack — умный кредитный кабинет предпринимателя

Хакатон «Альфа Шанс». Прототип цифрового кредитного конвейера для малого и микробизнеса. Условия кейса: [case-brief.pdf](case-brief.pdf).

[![ci](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml)

Статус считает машина, а не ведёт человек: значок выше показывает, проходят ли проверки на `main`; клик ведёт на запуски, а на странице каждого запуска внизу сводка (требования, фичи и их открытые вопросы). Локально то же даёт `python3 tools/status`. Серверный каркас находится в `backend/` (стек: [ADR-0010](docs/decisions/0010-technology-stack.md)).

## Сервер: текущий объём и запуск

Реализованы FastAPI, PostgreSQL с миграциями, диагностика и **кабинет клиента от регистрации до заявки**: вход, компания по ИНН, подтверждение по данным реестра, сведения о компании, согласие на кредитную историю, финансы, подбор продукта с ползунками суммы и срока, подача заявки. Реестр и бюро кредитных историй смоделированы HTTP-моками, загрузка из них идёт в фоне с повторами при сбоях. Заявка получает статус «В обработке»: решение банка, рабочее место сотрудника, чат поддержки, запрос доступа и приглашения в компанию ещё не реализованы. Это клиентская часть, ещё не сквозной банковский прототип. Решения и упрощения: [ADR-0016](docs/decisions/0016-client-slice.md).

Нужны Docker Engine с доступом к сокету и Docker Compose v2. Запуск из корня:

```bash
docker compose up --build -d
curl --fail http://localhost:8000/health
curl --fail http://localhost:8000/ready
curl --fail http://localhost:8000/openapi.json
```

Кабинет открывается по адресу http://localhost:8000. Демо-пользователь создаётся при запуске: **anna@example.ru**, пароль **example-demo-password** (синтетические данные). Можно зарегистрироваться и самому. Как пройти путь: «Добавить компанию», ввести тестовый ИНН `7701000019` (обычное ООО), подтвердить компанию, заполнить сведения, дать согласие на кредитную историю, заполнить финансы, открыть «Подобрать продукт» и подать заявку. Другие тестовые ИНН (ликвидированная компания, недоступный реестр, плохая кредитная история, ИП) перечислены в [sources.md](docs/architecture/sources.md) и на странице «Добавить компанию».

Адреса `/health` и `/ready` описаны в контракте; `/health` возвращает `{"status":"ok"}`; `/ready` проверяет PostgreSQL и возвращает `{"status":"ready"}` либо HTTP 503 с `{"status":"unavailable"}`. Спецификация API доступна в [контракте](docs/architecture/api.md) и [OpenAPI](docs/architecture/openapi.json). Страницы кабинета в схему не входят ([screens.md](docs/architecture/screens.md)); Swagger UI с CDN не подключён.

Compose поднимает `server`, `mocks` (реестр и БКИ) и `db`. База хранит данные в именованном томе, её порт не открыт на хосте. Порт сервера доступен только на localhost. Миграции применяются при старте сервера. `docker compose down` останавливает сервисы и сохраняет том, `docker compose down -v` стирает данные.

Конфигурация: [пример окружения](.env.example). `APP_PORT` меняет порт HTTP (по умолчанию 8000). `COOKIE_SECURE=1` нужен только за HTTPS. `POSTGRES_PASSWORD` задаёт пароль локальной базы (по умолчанию синтетический `example-local-password`); для Compose используйте URL-безопасное значение. Для самостоятельного запуска сервера задайте `DATABASE_URL` в формате `postgresql+psycopg://user:password@host:5432/database`, со специальными символами пароля в URL-кодировке. Изменение пароля в окружении не меняет пароль уже инициализированного тома PostgreSQL.

Для разработки нужны Python 3.12 и uv 0.13.4. Из `backend/`:

```bash
uv sync --locked
export DATABASE_URL=postgresql+psycopg://alpha:пароль@localhost:5432/alpha
export REGISTRY_URL=http://127.0.0.1:8001 BUREAU_URL=http://127.0.0.1:8001 SEED_DEMO=1
uv run python -m app.storage.migrate
uv run uvicorn app.mocks.application:build_app --factory --app-dir src --port 8001 &
uv run uvicorn app.api.application:build_app --factory --app-dir src
```

`.env` при запуске напрямую не читается. Самостоятельный сервер не требует Docker, нужна доступная PostgreSQL.

Проверки из `backend/`:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest
```

Тесты на настоящей PostgreSQL и сквозной сценарий на запущенном сервере по умолчанию пропускаются. Первые включаются переменной `TEST_DATABASE_URL` (адрес сервера, пользователь с правом создавать базы; на каждый тест создаётся и удаляется своя база), второй переменной `SMOKE_BASE_URL` (например, `http://127.0.0.1:8000`, сервер должен работать с моками и `SEED_DEMO=1`).

CI пайплайна пока не запускает эти команды автоматически. Зависимости закреплены в `backend/uv.lock`, сторонние компоненты перечислены в [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).

## Первые 10 минут

1. Установите `git`, Python 3.11+ и своего ИИ-помощника: Claude Code 2.1.295+ (рекомендуется), Codex или OpenCode. На Windows работайте в Git Bash или WSL.
2. После клонирования включите локальные проверки: `tools/install-hooks`.
3. Откройте помощника в папке проекта и напишите «привет». Он сам покажет состояние проекта и предложит, что делать: смоделировать фичу, продолжить начатое, довести готовую фичу до кода. Команды учить не нужно.
4. Как устроен процесс: [конвейер разработки](docs/process/pipeline.md). Если вы здесь впервые, полезно [руководство для новичка](docs/process/getting-started.md).
5. Правила для людей и ИИ: [AGENTS.md](AGENTS.md), [нормы кода](docs/standards/code.md). Что где лежит в документации: [docs/README.md](docs/README.md).
6. Подключение GitHub MCP (задачи и PR из помощника): [доступ агента к GitHub](docs/process/ai-agents.md).

## Как внести изменение

1. Заведите задачу по форме «Задача»: цель, требования (`REQ-...` из [реестра](docs/requirements/README.md)) и критерии приёмки. Техническую задачу без требования оформите как `нет: причина`.
2. Ветка `тип/описание` от `main` (`feat/`, `fix/`, `docs/`, `chore/`...), коммиты `тип(область): описание`.
3. Pull request по шаблону со ссылкой `Closes #N`. CI проверит всё сам.
4. Когда проверки зелёные, поставьте метку `ready-to-merge`: PR сольёт бот. Кнопку Merge вручную не жмём.

Проверить всё до отправки: `python3 tools/check full`. Устройство проверок: [tools/README.md](tools/README.md); правила: [policy.toml](policy.toml).
