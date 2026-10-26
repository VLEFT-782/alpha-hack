# Конфигурация

Только переменные окружения. Образец со всеми значениями и пояснениями: [.env.example](../../.env.example). Compose подставляет значения по умолчанию; `./start.sh` при первом запуске сам создаёт `.env` со случайным паролем базы. Значения сервера (`TRUSTED_PROXIES=*`, `REGISTRATION_OPEN=0` и другие) `deploy.sh` передаёт сам на время запуска и в `.env` не пишет ([deployment.md](deployment.md)).

## Запуск и доступ

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `APP_PORT` | 18000 | Порт сервера на хосте |
| `APP_BIND` | 127.0.0.1 | Адрес, на котором слушает сайт; `0.0.0.0` (`--lan`) открывает его для всей сети |
| `POSTGRES_PASSWORD` | example-local-password | Пароль локальной базы; меняет пароль только нового тома |
| `DATABASE_URL` | задаёт Compose | `postgresql+psycopg://user:password@host:5432/db` для запуска без Compose |
| `COOKIE_SECURE` | 0 | 1 включает флаг Secure у cookie, нужно за HTTPS |
| `SEED_DEMO` | 1 в Compose | Создать демо-клиента и сотрудников при старте (`--no-demo` в `start.sh` выключает) |
| `WORKER_ENABLED` | 1 | Фоновый поток: загрузка из источников, решения, выдача |

## Поведение продукта

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `PROCESS_EXTENDED` | 1 | 1: расширенный режим (автоматические решения, вероятность, другие условия, договор, выдача); 0: режим из [спецификации банковской фичи](../features/bank-workplace/spec.md) ([ADR-0017](../decisions/0017-bank-side-and-lifecycle.md)) |
| `DEMO_TOOLS` | 1 в Compose, 0 в коде | Режим показа: сбои источников и сброс демонстрации на странице «Система», переключатель «Подсказки для показа» |
| `REGISTRATION_OPEN` | 1 | `0` закрывает регистрацию (для открытого сервера; вход демо-записями работает) |

## Источники данных

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `REGISTRY_URL`, `BUREAU_URL` | http://mocks:8001 | Адреса моков реестра и БКИ |
| `REGISTRY_SOURCE` | mock | Сведения о компании: `mock` (автономно) или `fns` (публичный поиск ФНС, нужен интернет; БКИ остаётся моком, [ADR-0027](../decisions/0027-fns-registry-source.md)) |
| `MARKET_SOURCE`, `MARKET_REFRESH_MINUTES` | snapshot, 360 | Программы Альфа-Банка: `snapshot` берёт снимок из репозитория (по умолчанию, без интернета, [ADR-0029](../decisions/0029-edge-proxy-and-public-mode.md)), `live` собирает их в фоне с myfin.by (нужен интернет); период обновления в минутах ([спецификация](../features/offer-card/spec.md)) |
| `AI_URL` | пусто (выключено) | Адрес локального сервера модели с открытыми весами по протоколу Chat Completions (Ollama, llama.cpp). Без него ИИ-модуль выключен, основной сценарий не зависит от него ([ADR-0021](../decisions/0021-ai-connector.md)). Внешние и платные модели не подключаются |
| `AI_MODEL`, `AI_API_KEY`, `AI_TIMEOUT_SECONDS` | local-model, пусто, 10 | Имя модели, ключ для сервера, который его требует, время ожидания в секундах |

## Лимиты и прокси

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `RATE_REQUESTS_PER_MINUTE`, `RATE_LOGIN_PER_MINUTE`, `RATE_REGISTER_PER_MINUTE`, `RATE_LOOKUP_PER_MINUTE` | 1200, 20, 5, 15 | Пределы запросов в минуту с одного адреса: общий потолок, вход, регистрация, запрос по ИНН и выписка ([спецификация](../features/rate-limits/spec.md)) |
| `TRUSTED_PROXIES` | пусто | Адреса или сети через запятую, либо `*`: от них принимается `X-Forwarded-For`, чтобы лимиты считались по настоящему клиенту. Пусто: заголовку не верим ([спецификация](../features/deployment/spec.md)) |
| `EDGE_HTTP_PORT`, `EDGE_HTTPS_PORT`, `EDGE_SERVER_NAME` | 8080, 8443, localhost | Порты и имя сайта nginx в режиме `--edge` и в `deploy.sh` |

Пороги наблюдаемости (`HEARTBEAT_STALE_SECONDS`, `STUCK_PROCESSING_MINUTES`, `REVIEW_SLA_MINUTES` и другие) описаны в [observability.md](observability.md).
