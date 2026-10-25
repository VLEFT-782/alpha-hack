# API

Два вида вызовов: диагностика каркаса (ниже, ADR-0013, раздел 4) и бизнес-API `/api/v1` для клиента, кредитного специалиста и поддержки ([ADR-0017](../decisions/0017-bank-side-and-lifecycle.md), предложение ИИ). Веб-страницы кабинета в контракт не входят: это HTML, а не API.

## Диагностика

Контракт инфраструктуры реализует ADR-0013, раздел 4. Эти диагностические методы общедоступны и не возвращают сведения о клиентах, учётные данные или исключения базы.

### api:GET-health

`GET /health`: HTTP 200, JSON `{"status":"ok"}`. Проверяет возможность сервера отвечать на HTTP, не обращается к базе.

### api:GET-ready

`GET /ready`: выполняет `SELECT 1` через соединение PostgreSQL. HTTP 200 и `{"status":"ready"}` при доступной базе; HTTP 503 и `{"status":"unavailable"}` при ошибке соединения или запроса. После восстановления базы возвращает 200 без перезапуска приложения. Проверяет соединение, а не готовность бизнес-таблиц: миграций пока нет.

Соединение ограничено тремя секундами, ожидание пула и запрос — двумя секундами каждое. Это технические начальные значения каркаса. Драйвер не выполняет запрос в основном цикле обработки асинхронных запросов: обработчик синхронный, FastAPI вызывает его в пуле потоков.

### api:GET-metrics

`GET /metrics`: метрики в текстовом формате Prometheus 0.0.4 (`text/plain; version=0.0.4`). Только агрегаты, без персональных данных. Перечень: [наблюдаемость](observability.md#метрики-get-metrics).

### api:GET-status

`GET /status`: JSON `{"status": "ok" | "degraded" | "down", "components": [{"name", "status", "detail", "last_ok_at"}]}` по базе, фоновой работе, реестру, БКИ, очереди источников и сторожу. Всегда HTTP 200: это сводка для людей и мониторинга, а не проверка готовности (для неё `/ready`). Правила статусов: [наблюдаемость](observability.md#состояние-компонентов-get-status).

### api:GET-docs

`GET /docs`: интерактивная документация (Swagger UI) без входа. Читает контракт `GET /openapi.json`; кнопка «Authorize» принимает токен из `POST /api/v1/auth/login`. Библиотека лежит в репозитории, внешних адресов нет, политика CSP не ослаблена ([ADR-0030](../decisions/0030-swagger-ui-vendored.md)). `/redoc` отключён.

### api:POST-demo-faults

`POST /bank/system/faults` (форма страницы системы): только режим показа (`DEMO_TOOLS=1`, иначе 404) и только кредитный специалист (поддержке 403). Тело: источник `registry`, `bureau` или `worker`, режим `ok`, `down`, `slow` (для `worker` `ok` или пауза). Меняет сбой смоделированных источников (через служебный адрес моков) или паузу фоновой работы; действие записывается в аудит.

### api:POST-demo-reset

`POST /bank/system/reset` (форма страницы системы): те же условия, что у `api:POST-demo-faults`; тело содержит подтверждение. Удаляет все данные, заново создаёт демо-учётки, первая запись аудита хранит число удалённых записей и якорный хэш.

Каждый ответ сервера содержит заголовок `X-Request-Id` (номер запроса, ADR-0020). Ответ 500 бизнес-API: `{"detail": "...", "request_id": "..."}`; ответ 429: `{"detail": "..."}` и заголовок `Retry-After`.

## Бизнес-API `/api/v1`

Тот же путь, что в веб-кабинете, но для проверки вручную и для интеграций: те же сценарии, те же правила и та же база (REQ-DOC-002). Готовая коллекция запросов: [postman_collection.json](postman_collection.json) (REQ-DOC-004).

### Соглашения

- **Вход.** `POST /api/v1/auth/login` с почтой и паролем возвращает `token`. Остальные вызовы передают заголовок `Authorization: Bearer <token>`. Токен это та же серверная сессия, что у веб-кабинета: живёт 12 часов, `POST /api/v1/auth/logout` её закрывает. Cookie API не читает, поэтому защита форм от подделки (CSRF) ему не нужна.
- **Роли** (REQ-QLT-011). Клиентские вызовы доступны только клиенту, `/bank/*` только кредитному специалисту, действия с обращениями (`take`, `return`, `close`, `name-correction`) только поддержке. Журнал `/bank/audit` виден обоим сотрудникам. Чужая роль получает 403, чужой объект 404 (детали не раскрываются).
- **Деньги** строкой в рублях (`"1000000.00"`), чтобы не терять точность; ставка строкой в процентах годовых (`"16.5"`). Время в ISO 8601 с часовым поясом.
- **Ошибки** JSON `{"detail": "…"}` с текстом для человека: 401 нет токена, 403 роль, 404 нет объекта или доступа, 409 действие сейчас недоступно (например, решение уже принято), 422 данные не прошли проверку, 429 вход временно закрыт после пяти неудач. Регистрация при `REGISTRATION_OPEN=0` отвечает 403 «Регистрация закрыта.» раньше проверки тела. Отказ в подаче заявки возвращает 409 и список причин `reasons`.
- **Повтор подачи.** `POST /companies/{id}/applications` требует заголовок `Idempotency-Key` (8–64 знака). Повтор с тем же ключом возвращает ту же заявку с кодом 200, вторая не создаётся (REQ-QLT-014). Решения и переходы защищены версией заявки: повтор возвращает 409 «решение уже принято».
- **Режим процесса.** При `PROCESS_EXTENDED=1` (по умолчанию) работает полный путь; при `PROCESS_EXTENDED=0` все заявки идут специалисту, `probability` пуст, «другие условия» и подписание отклоняются. Коллекция запросов рассчитана на расширенный режим.
- **Фоновая обработка.** Данные реестра и БКИ приходят через 1–2 секунды после добавления компании и согласия; автоматическое решение через 3 секунды после подачи; выдача через 5 секунд после подписания. Состояние читается повторным `GET`.

### Вызовы

| Идентификатор | Вызов | Роль | Вход | Ответ | Ошибки |
|---|---|---|---|---|---|
| api:POST-auth-register | `POST /api/v1/auth/register` | все | почта, пароль (10–128), ФИО, телефон, `personal_data_consent: true` | 201 токен и пользователь | 403 регистрация закрыта (`REGISTRATION_OPEN=0`), 409 адрес занят, 422 |
| api:POST-auth-login | `POST /api/v1/auth/login` | все | почта, пароль | токен и пользователь (с ролью) | 401, 429 |
| api:POST-auth-logout | `POST /api/v1/auth/logout` | все | | 204 | |
| api:GET-me | `GET /api/v1/me` | все | | пользователь | 401 |
| api:GET-companies | `GET /api/v1/companies` | клиент | | компании пользователя и готовность | |
| api:POST-companies | `POST /api/v1/companies` | клиент | `inn` | 201 досье; реестр грузится в фоне | 409 компания чужая, 422 неверный ИНН |
| api:GET-companies-id | `GET /api/v1/companies/{id}` | клиент | | досье: факты с источником, состояние реестра и БКИ, согласие, что мешает подаче | 404 |
| api:POST-companies-id-confirm | `POST /api/v1/companies/{id}/confirm` | клиент | | досье | 409 реестр ещё не ответил |
| api:PUT-companies-id-details | `PUT /api/v1/companies/{id}/details` | клиент | роль, город, сотрудники, налоговая система | досье | 422 |
| api:POST-companies-id-bureau-consent | `POST /api/v1/companies/{id}/bureau-consent` | клиент, владелец | `decision`: `give`, `decline`, `revoke` | досье | 409 компания не подтверждена или не владелец |
| api:PUT-companies-id-finance | `PUT /api/v1/companies/{id}/finance` | клиент | выручка, налоговый долг, кредиты, платежи, остаток; необязательно: расходы, число кредитов, резерв, доли клиента, поставщика и импорта ([модель оценки](../features/neural-scoring/spec.md)) | досье | 422 |
| api:GET-companies-id-offers | `GET /api/v1/companies/{id}/offers?amount=&term_months=` | клиент | сумма и срок (по умолчанию 1 млн ₽ на 24 мес.) | оценка риска с причинами, продукты с вердиктом, ставкой, платежом, `provisional` | 409 нет финансов или компания закрыта |
| api:POST-companies-id-applications | `POST /api/v1/companies/{id}/applications` | клиент, владелец | продукт, сумма, срок; заголовок `Idempotency-Key` | 201 заявка, 200 при повторе | 409 с `reasons` |
| api:GET-applications | `GET /api/v1/applications` | клиент | | заявки по всем компаниям | |
| api:GET-applications-id | `GET /api/v1/applications/{id}` | клиент | | статус, подпись для клиента, следующий шаг, условия, встречное предложение, вероятность (только в ручном рассмотрении) | 404 |
| api:POST-applications-id-withdraw | `POST /api/v1/applications/{id}/withdraw` | клиент, владелец | | заявка | 409 |
| api:POST-applications-id-offer-accept | `POST /api/v1/applications/{id}/offer/accept` | клиент, владелец | | заявка `approved` с новыми условиями | 409 |
| api:POST-applications-id-offer-decline | `POST /api/v1/applications/{id}/offer/decline` | клиент, владелец | | заявка `withdrawn` | 409 |
| api:POST-applications-id-sign | `POST /api/v1/applications/{id}/sign` | клиент, владелец | | заявка `signed` | 409 до одобрения |
| api:GET-bank-applications | `GET /api/v1/bank/applications?status=` | специалист | статус необязателен | без статуса: мои и ждущие рассмотрения; со статусом: все в нём | 403 |
| api:GET-bank-applications-id | `GET /api/v1/bank/applications/{id}` | специалист | | заявка, ИНН, кто ведёт, причины оценки, причины передачи, подсказка суммы, история решений | 403, 404 |
| api:POST-bank-applications-id-take | `POST /api/v1/bank/applications/{id}/take` | специалист | | карточка | 409 уже взята |
| api:POST-bank-applications-id-release | `POST /api/v1/bank/applications/{id}/release` | специалист, взявший | | карточка | 409 |
| api:POST-bank-applications-id-decision | `POST /api/v1/bank/applications/{id}/decision` | специалист, взявший | `outcome`: `approve`, `reject`, `counter`; `note` (основание, обязательно); для `counter` сумма и срок | карточка | 409 решение принято или не взята, 422 |
| api:GET-bank-audit | `GET /api/v1/bank/audit` | сотрудники | | последние 100 записей журнала своей роли: специалист видит события заявок, поддержка событий обращений и исправления ФИО | 403 |
| api:GET-support-tickets | `GET /api/v1/support/tickets` | клиент, поддержка | | клиенту свои обращения, поддержке открытые от старых к новым | 403 специалисту |
| api:POST-support-tickets | `POST /api/v1/support/tickets` | клиент | тема, заголовок, текст | 201 обращение | 422 |
| api:GET-support-tickets-id | `GET /api/v1/support/tickets/{id}` | автор, поддержка | | обращение и переписка | 404 |
| api:POST-support-tickets-id-messages | `POST /api/v1/support/tickets/{id}/messages` | автор, поддержка (взявший) | текст | обращение | 409 закрыто или не взято |
| api:POST-support-tickets-id-take | `POST /api/v1/support/tickets/{id}/take` | поддержка | | обращение | 409 уже взято |
| api:POST-support-tickets-id-return | `POST /api/v1/support/tickets/{id}/return` | поддержка, взявший | | обращение | 409 |
| api:POST-support-tickets-id-close | `POST /api/v1/support/tickets/{id}/close` | поддержка, взявший | | обращение | 409 |
| api:POST-support-tickets-id-name-correction | `POST /api/v1/support/tickets/{id}/name-correction` | поддержка, взявший | ФИО, основание | обращение | 409 нет документа клиента, 422 |

Файлы к обращениям прикладываются в веб-кабинете (`multipart/form-data` на странице чата): в JSON API загрузки файлов нет, это упрощение.

### Пример

```bash
BASE=http://localhost:18000
TOKEN=$(curl -s $BASE/api/v1/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"anna@example.ru","password":"example-demo-password"}' | jq -r .token)
curl -s $BASE/api/v1/companies -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"inn":"7701000019"}' | jq .id
```

Дальше по коллекции: подтверждение, анкеты, согласие, финансы, подбор, подача, статус.

### Коллекция запросов

[postman_collection.json](postman_collection.json) (формат Postman 2.1) проходит пять сценариев по папкам: автоматическое одобрение с подписанием и выдачей, ручное рассмотрение с другими условиями, автоматический отказ, поддержка, журнал и права. Переменная `baseUrl` указывает на сервер, учётные записи и тестовые ИНН уже вписаны. Перед запросами, которые ждут фоновую обработку, стоят паузы. Импортируйте в Postman и запустите Collection Runner, либо проверьте машиной: живой тест `test_request_collection_passes_against_server` (`SMOKE_BASE_URL`, раздел проверок в README) проходит коллекцию запрос за запросом и сверяет коды и статусы. Тест `test_request_collection_matches_contract` следит, чтобы каждый запрос коллекции был в OpenAPI.

## OpenAPI

`GET /openapi.json` возвращает схему. Снимок: [openapi.json](openapi.json). Контрактный тест сравнивает снимок с приложением (REQ-QLT-008). После изменения API снимок обновляют из `backend/` командой `PYTHONPATH=src uv run python -m app.api.export_openapi ../docs/architecture/openapi.json` и проверяют разницу в PR. Интерактивная документация (Swagger UI) открыта на `GET /docs` без входа ([api:GET-docs](../features/api-docs/spec.md), [ADR-0030](../decisions/0030-swagger-ui-vendored.md)): библиотека лежит в репозитории, внешних адресов нет, политика CSP не ослаблена. Кнопка Authorize принимает токен из `POST /api/v1/auth/login`. `/redoc` остаётся выключенным.
