# Alpha Hack · умный кредитный кабинет предпринимателя

Прототип цифрового кредитного конвейера для малого и микробизнеса: от потребности в деньгах до результата по заявке, с рабочим местом банка в том же продукте. Хакатон «Альфа Шанс», условия кейса: [case-brief.pdf](case-brief.pdf).

[![ci](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.153-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

| Подбор продукта | Статус заявки у клиента |
|---|---|
| ![Подбор продукта: диапазон суммы и срока, фильтры, карточки с платежом](docs/product/screenshots/03-offers.png) | ![Статус заявки: этапы, вероятность одобрения, история](docs/product/screenshots/04-application.png) |
| **Очередь специалиста** | **Заявка у специалиста: оценка, правила, справка модели** |
| ![Очередь заявок кредитного специалиста](docs/product/screenshots/05-bank-queue.png) | ![Карточка заявки у специалиста](docs/product/screenshots/06-bank-application.png) |

Ещё: [вход](docs/product/screenshots/01-login.png), [карточка компании](docs/product/screenshots/02-company.png), [журнал аудита](docs/product/screenshots/07-bank-audit.png), [документация API](docs/product/screenshots/08-api-docs.png). Все данные синтетические ([как сняты](docs/product/screenshots/README.md)).

## Что это

Предприниматель регистрируется, вводит ИНН, и данные компании приходят из реестра сами. Он подтверждает компанию, дополняет сведения и финансы, соглашается на запрос кредитной истории и подбирает кредит ползунками: по каждому продукту видно, подходит ли он и почему. Ясные заявки система решает за секунды, спорные попадают кредитному специалисту, который одобряет, отказывает или предлагает другие условия. Клиент видит статус, ориентировочную вероятность одобрения и следующий шаг, подписывает договор, и средства «перечисляются». Вопросы идут в чат поддержки внутри кабинета, каждое действие записано в журнал аудита.

| | |
|---|---|
| Роли | клиент (предприниматель), кредитный специалист, поддержка |
| Стек | Python 3.12, FastAPI, Jinja2 и HTMX, PostgreSQL 17, Docker Compose ([ADR-0010](docs/decisions/0010-technology-stack.md)) |
| Данные | только синтетические; реестр, бюро кредитных историй, подписание и выдача смоделированы |
| ИИ | необязательный локальный модуль с открытыми весами; оценка вероятности одобрения как справка специалисту ([ADR-0021](docs/decisions/0021-ai-connector.md), [ADR-0025](docs/decisions/0025-risk-model-prototype.md)) |
| Режимы процесса | расширенный (по умолчанию) и режим из [спецификации банка](docs/features/bank-workplace/spec.md) ([конфигурация](docs/architecture/configuration.md)) |

## Быстрый старт

Нужен только [Docker](https://docs.docker.com/get-docker/) (запущенный). Ни Python, ни базу ставить не нужно.

```bash
git clone https://github.com/VLEFT-782/alpha-hack.git && cd alpha-hack
./start.sh          # Windows: start.bat, macOS: start.command
```

Первый запуск собирает образы (2–10 минут), потом старт занимает секунды. Сайт откроется сам: **http://localhost:18000**. Войдите как предприниматель `anna@example.ru`, пароль `example-demo-password` (все демо-записи и тестовые ИНН: [путеводитель](docs/product/demo-guide.md)). Остановить: `./start.sh stop`, данные сохраняются.

Все команды, параметры и что делать, если не получилось: [docs/architecture/running.md](docs/architecture/running.md).

## Требования к окружению

- **Docker** с Compose v2 (Docker Desktop на Windows и macOS, Docker Engine на Linux), запущенный.
- 4 ГБ свободной памяти и около 2 ГБ на диске; интернет нужен только при первом запуске, чтобы скачать образы.
- Python, базу данных и остальное ставить не нужно. Для разработки без Docker: Python 3.12, [uv](https://docs.astral.sh/uv/) 0.13.4, PostgreSQL 17 ([running.md](docs/architecture/running.md#запуск-без-docker)). Версии библиотек закреплены в `backend/uv.lock`, образов в `compose.yaml`.

## Как запускать

| Режим | Команда | Адрес |
|---|---|---|
| Обычный | `./start.sh` | `http://localhost:18000` |
| Как на сервере: nginx и HTTPS на этом компьютере | `./start.sh --edge` | `https://localhost:8443` (самоподписанный сертификат) |
| Сервер: настоящий домен, регистрация закрыта | `./deploy.sh <домен>` | `https://<домен>` |

Резервная копия базы: `./start.sh backup`, восстановление: `./start.sh restore <файл>`. Схема, сертификаты и проверка: [развёртывание](docs/architecture/deployment.md), [эксплуатация](docs/architecture/operations.md).

## Компоненты

| Компонент | Что делает |
|---|---|
| `server` | Приложение на FastAPI: страницы клиента и банка (Jinja2 и HTMX), JSON API `/api/v1`, интерактивная документация `/docs`, фоновый поток (загрузка из источников, автоматические решения, выдача) |
| `db` | PostgreSQL 17: данные, очереди, сессии, неизменяемый журнал аудита |
| `mocks` | Смоделированные реестр юридических лиц и бюро кредитных историй; поведение задаёт ИНН |
| `edge` | nginx с HTTPS (режимы `--edge` и `deploy.sh`): закрывает служебные адреса, передаёт настоящий адрес клиента |
| Оценка риска | Локальная модель на LightGBM (веса в репозитории) как справка специалисту; необязательный ИИ-модуль на локальной модели ([ADR-0021](docs/decisions/0021-ai-connector.md)) |

Сторонние компоненты, модели и смоделированные интеграции: [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).

## Архитектура

Модульный монолит: один процесс FastAPI со страницами Jinja2 и HTMX, JSON API и фоновым потоком; PostgreSQL для данных, очередей и аудита; отдельный контейнер с моками реестра и БКИ.

```mermaid
flowchart LR
    client["Браузер клиента"]
    staff["Браузер сотрудника"]
    expert["Postman, curl"]
    subgraph server["server: FastAPI"]
        web["web: страницы"]
        api["api: /api/v1"]
        app["application: сценарии и права"]
        core["domain и logic: правила"]
        worker["фоновый поток"]
    end
    db[("PostgreSQL 17<br/>данные, очереди, аудит")]
    mocks["mocks: реестр и БКИ"]
    client --> web
    staff --> web
    expert --> api
    web --> app
    api --> app
    worker --> app
    app --> core
    app --> db
    app -- "HTTP" --> mocks
```

Путь заявки: подача → автоматическое решение или очередь специалиста → при необходимости другие условия → одобрение → договор → выдача. Состояния и переходы: [state-machine.md](docs/architecture/state-machine.md). Остальные схемы и контракты (последовательность, слои, модель данных, API, OpenAPI, коллекция Postman, интерактивная документация `/docs` на запущенном сервере) собраны на одной странице: [docs/architecture](docs/architecture/README.md#где-что-искать).

## Конфигурация

Только переменные окружения; образец с пояснениями [.env.example](.env.example), `./start.sh` сам создаёт `.env`. Главные:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `APP_PORT` | 18000 | Порт сайта на этом компьютере |
| `APP_BIND` | 127.0.0.1 | `0.0.0.0` (`--lan`) открывает сайт для сети; демо-пароли публичные |
| `SEED_DEMO` | 1 | Создавать демо-записи (`--no-demo` выключает) |
| `PROCESS_EXTENDED` | 1 | Расширенный процесс или режим из спецификации банка (`--spec-mode`) |
| `MARKET_SOURCE` | snapshot | Программы Альфа-Банка: снимок или `live` (нужен интернет) |
| `REGISTRY_SOURCE` | mock | Сведения о компании: моки или `fns` (нужен интернет) |
| `COOKIE_SECURE`, `TRUSTED_PROXIES`, `REGISTRATION_OPEN` | 0, пусто, 1 | Для HTTPS и открытого сервера |
| `AI_URL` | пусто | Локальный ИИ-модуль, по умолчанию выключен |

Полный список: [configuration.md](docs/architecture/configuration.md).

## Сценарий проверки

Окно 1: клиент, окно 2 (инкогнито): специалист. Все данные синтетические.

1. **Клиент** `anna@example.ru` / `example-demo-password` → «Добавить компанию» → ИНН `7701000058` → данные компании приходят сами.
2. Подтвердить компанию, ввести сведения, согласиться на запрос кредитной истории, указать финансы (выручка `24000000`, долгов и кредитов нет).
3. «Подобрать продукт»: сумма `1000000`, срок `24` месяца, продукт «Оборотный кредит» → «Выбрать и подать заявку».
4. Статус «В обработке» → у компании нет кредитной истории, заявка уходит специалисту; клиент видит вероятность одобрения.
5. **Специалист** `credit@example.ru` / `example-demo-password` → очередь → открыть заявку (оценка, причины, правила) → «Взять в работу» → «Предложить другие условия» (500 000 ₽, 24 месяца).
6. **Клиент**, без перезагрузки: «Банк предлагает другие условия» → принять → подписать договор → «Кредит выдан».
7. **Специалист** → «Журнал»: подача, передача, другие условия, подписание, выдача (кто, когда, на каком основании).

Другие исходы: ИНН `7701000019` (автоматическое одобрение), `7701000065` (автоматический отказ с объяснением), `7701000040` (реестр недоступен). Полный сценарий с проверками и тестовыми ИНН: [demo-guide.md](docs/product/demo-guide.md), тот же путь по API: [коллекция Postman](docs/architecture/postman_collection.json), сценарии с автотестами: [test-scenarios.md](docs/architecture/test-scenarios.md).

## Качество и CI

Каждый pull request и `main` проверяет GitHub Actions; итог запуска (тесты, самые медленные, покрытие кода) виден во вкладке Summary его страницы.

| Проверка | Что делает |
|---|---|
| `backend` | `ruff`, `mypy` (строгие правила) и около 1450 тестов на настоящей PostgreSQL; покрытие строк около 91% |
| `docker` | поднимает решение с nginx и проверяет вживую: `/ready`, HTTPS, закрытые служебные адреса, `/docs`, вход по API, резервную копию и восстановление |
| `pipeline` | секреты (gitleaks), документы, требования, фичи, сообщения коммитов |
| `workflow lint` | проверка самих workflow (actionlint) |

Как запустить те же проверки локально: [running.md](docs/architecture/running.md#проверки-и-частые-задачи).

## Документация

| Нужно | Где |
|---|---|
| Запустить, команды, неполадки | [running.md](docs/architecture/running.md) |
| Посмотреть работающий продукт: записи, тестовые ИНН, сценарий на 5 минут | [demo-guide.md](docs/product/demo-guide.md) |
| Диаграммы, контракты, модель данных, API | [docs/architecture](docs/architecture/README.md) |
| Настройки (переменные окружения) | [configuration.md](docs/architecture/configuration.md) |
| Нагрузка, безопасность, масштабирование, копии базы | [operations.md](docs/architecture/operations.md) |
| Оценка риска и правила решения | [scoring.md](docs/architecture/scoring.md), [domain-rationale.md](docs/product/domain-rationale.md) |
| Почему так решили | [решения (ADR)](docs/decisions/) |
| Требования, спецификации фич, процесс | [карта документации](docs/README.md) |
| Сторонние компоненты и смоделированные интеграции | [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES) |

## Устройство репозитория

| Папка | Что внутри |
|---|---|
| `backend/src/app/` | Код сервера: `domain`, `logic` (чистые расчёты), `application` (сценарии), `web` и `api`, `storage`, `adapters`, `mocks`, `catalog` (продукты, снимок банков, веса модели) |
| `backend/tests/`, `backend/ml/`, `backend/scripts/` | Тесты; обучение модели; сбор программ банков |
| `deploy/` | Конфигурация nginx, сертификаты и резервные копии (не в репозитории) |
| `docs/` | Требования, решения, спецификации фич, архитектура |
| `tools/`, `prompts/`, `.github/` | Проверки репозитория, процесс работы с ИИ-помощником, CI (правит только мейнтейнер) |

Участие: [CONTRIBUTING.md](CONTRIBUTING.md). Безопасность: [SECURITY.md](SECURITY.md). История изменений: [CHANGELOG.md](CHANGELOG.md).
