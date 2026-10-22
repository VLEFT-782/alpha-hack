# Архитектура: обзор

Схема того, что реально работает в прототипе (REQ-DOC-001). Решения: модульный монолит ([ADR-0013](../decisions/0013-modular-monolith-and-scalability.md)), стек ([ADR-0010](../decisions/0010-technology-stack.md)), вход ([ADR-0014](../decisions/0014-authentication.md)), каркас ([ADR-0015](../decisions/0015-server-foundation.md)), клиентский срез ([ADR-0016](../decisions/0016-client-slice.md)), банковская сторона ([ADR-0017](../decisions/0017-bank-side-and-lifecycle.md)).

## Компоненты

```mermaid
flowchart LR
    client["Браузер клиента<br/>кабинет, HTMX"]
    staff["Браузер сотрудника<br/>специалист, поддержка"]
    expert["Postman, curl<br/>JSON API"]
    subgraph server["Сервер: один процесс FastAPI"]
        web["web<br/>страницы Jinja2"]
        api["api<br/>/api/v1, OpenAPI"]
        app["application<br/>сценарии и права"]
        core["domain и logic<br/>правила, чистые функции"]
        storage["storage<br/>PostgreSQL, миграции"]
        worker["фоновый поток<br/>раз в секунду"]
        adapters["adapters<br/>HTTP к источникам"]
    end
    db[("PostgreSQL 17<br/>данные, очереди, аудит")]
    mocks["mocks<br/>реестр и БКИ (смоделированы)"]
    client -- "HTML, cookie сессии" --> web
    staff -- "HTML, cookie сессии" --> web
    expert -- "JSON, Bearer-токен" --> api
    web --> app
    api --> app
    worker --> app
    app --> core
    app --> storage
    app --> adapters
    storage --> db
    adapters -- "HTTP, таймаут 8 с" --> mocks
```

Веб-страницы и JSON API это две оболочки над одними сценариями: правила, права и переходы проверяются в `application`, оболочки только разбирают вход и показывают результат. Режим процесса задаёт переменная `PROCESS_EXTENDED` (по умолчанию 1: автоматические решения, другие условия, договор и выдача; 0: все заявки специалисту, без договора и выдачи, как в спецификации). Фоновый поток живёт в том же процессе: он забирает из базы запросы к реестру и БКИ, новые заявки для автоматического решения и подписанные для выдачи. Внешние вызовы идут вне транзакций базы.

## Слои кода

```mermaid
flowchart TB
    shells["web, api, wiring<br/>оболочки и сборка"]
    application["application<br/>сценарии, транзакции, права, аудит"]
    ports["ports<br/>протоколы хранилища и источников"]
    logic["logic<br/>оценка риска, предложения, решение, снимок, готовность"]
    domain["domain<br/>объекты-значения, состояния и переходы"]
    impl["storage, adapters, mocks<br/>реализации портов"]
    shells --> application
    application --> ports
    application --> logic
    logic --> domain
    ports --> domain
    impl --> ports
```

Стрелка значит «зависит от». Домен и логика не знают о базе и HTTP: их тесты идут на объектах в памяти. Сценарии получают хранилище и источники через порты; в тестах вместо них заглушки (`backend/tests/fakes.py`), в работе PostgreSQL и HTTP-клиенты. Код лежит в `backend/src/app/<слой>/`. [Карта модулей](modules.md) предлагает деление по предметным модулям; код пока разбит по слоям, модули видны как файлы внутри слоёв (`application/review.py`, `application/support.py` и так далее). Это расхождение записано в ADR-0017.

## Путь заявки

```mermaid
sequenceDiagram
    actor Клиент
    participant Сервер
    participant База as PostgreSQL
    participant Фон as Фоновый поток
    participant Реестр as Моки реестра и БКИ
    actor Специалист
    Клиент->>Сервер: ИНН
    Сервер->>База: компания, запрос к реестру в очередь
    Фон->>База: забрать запрос (SKIP LOCKED)
    Фон->>Реестр: GET /registry/companies/{inn}
    Фон->>База: факты из реестра
    Клиент->>Сервер: подтверждение, анкеты, согласие на БКИ
    Фон->>Реестр: GET /bureau/reports/{inn}
    Клиент->>Сервер: подать заявку (ключ повтора)
    Сервер->>База: заявка со снимком данных, запись аудита
    Фон->>База: решение по правилам (одобрить, отказать, специалисту)
    Специалист->>Сервер: взять, решить или предложить другие условия
    Сервер->>База: переход по версии, запись аудита
    Клиент->>Сервер: принять условия, подписать договор
    Фон->>База: выдача (смоделировано)
```

Клиент и специалист видят изменения без перезагрузки: страницы опрашивают сервер раз в 2–3 секунды ([screens.md](screens.md#обновление-без-перезагрузки)).

## Развёртывание

```mermaid
flowchart LR
    host["localhost:18000"] --> server["server<br/>миграции при старте, затем uvicorn"]
    server --> db[("db<br/>PostgreSQL 17, том")]
    server --> mocks["mocks<br/>uvicorn, порт 8001 внутри сети"]
```

`docker compose up --build` поднимает три контейнера из одного образа бэкенда (сервер и моки) и PostgreSQL (REQ-DEL-004, REQ-DEL-005). Конфигурация только через окружение ([.env.example](../../.env.example)). Порт базы наружу не открыт, сервер слушает только localhost. Данные в именованном томе переживают перезапуск (REQ-QLT-003).

## Безопасность

- Пароли хранятся хэшем scrypt; после пяти неудачных входов за 15 минут вход закрывается ([ADR-0014](../decisions/0014-authentication.md)).
- Сессия серверная, в cookie только случайный токен (HttpOnly, SameSite=Lax, Secure за HTTPS); формы несут токен против подделки запросов. API принимает только заголовок `Authorization`, cookie не читает.
- Права проверяются в сценариях по роли и членству в компании; чужой объект неотличим от несуществующего (404).
- Файлы в чате: тип по первым байтам (PDF, PNG, JPEG), до 10 МиБ, имя очищается, скачивание только автору обращения и поддержке, с `Content-Disposition: attachment`.
- Заголовки ответа: `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy`. Данные только синтетические.
