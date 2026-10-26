# История изменений

Формат: [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/). Версией для проверки считается тег `release/<имя>`, который ставит `tools/release-gate` ([REQ-DEL-002](docs/requirements/delivery.md)). Подробности каждого изменения: коммиты и [решения](docs/decisions/).

## Не выпущено

### Добавлено
- Запуск как на сервере: nginx с HTTPS (`./start.sh --edge`) и сценарий `./deploy.sh <домен>`; доверенный прокси `TRUSTED_PROXIES`, закрытая регистрация `REGISTRATION_OPEN` ([ADR-0029](docs/decisions/0029-edge-proxy-and-public-mode.md)).
- CI: проверки бэкенда с тестами на PostgreSQL, сводка тестов на странице запуска, проверка запуска в Docker.
- Страница `/docs` с интерактивной документацией API (Swagger UI из репозитория, без интернета) ([ADR-0030](docs/decisions/0030-swagger-ui-vendored.md)).
- Команды `./start.sh backup` и `./start.sh restore` (и в `deploy.sh`): копия базы в файл и восстановление с проверкой файла и подтверждением; раздел «Эксплуатация» в `docs/architecture/operations.md`.
- Покрытие кода тестами в сводке CI ([ADR-0031](docs/decisions/0031-test-coverage-report.md)); скриншоты интерфейса в README.
- `CONTRIBUTING.md`, `SECURITY.md`, страница «Где что искать» в `docs/architecture`, `docs/architecture/operations.md`.
- Кредитная политика с версиями: страница `/bank/policy`: политику меняет риск-менеджер, кредитный специалист только смотрит, проверка черновика на прошлых заявках с числом «не проверено», воспроизведение прежнего решения по его версии ([кредитная политика](docs/features/credit-policy/spec.md), [ADR-0032](docs/decisions/0032-policy-precision-and-original-terms.md)). Для показа добавлены риск-менеджеры `risk@example.ru` и `risk2@example.ru`.
- Блокировка входа считается по паре «почта и адрес»: чужой перебор не запирает владельца почты, закрытый вход отвечает 429 с `Retry-After` ([ADR-0033](docs/decisions/0033-login-lockout-per-source.md)).
- Правки по аудиту интерфейса: `Cache-Control: no-store` на страницах и в API, очереди поддержки и заявок снова обновляются сами, итог на странице подбора, когда ни один продукт не подходит ([отчёт](QA-REPORT.md)).

### Изменено
- README сокращён до обзора: запуск и команды вынесены в `docs/architecture/running.md`, настройки в `configuration.md`, записи, тестовые ИНН и сценарий на 5 минут в `docs/product/demo-guide.md`; `INSTRUCTION.md` влит в `running.md`.
- По умолчанию программы банков берутся из снимка (`MARKET_SOURCE=snapshot`), живой сбор включается явно.
- README перестроен: схемы, режимы запуска, раздел о качестве; процесс команды вынесен в `CONTRIBUTING.md`.
- Условия автоматического решения сохраняются при принятии встречного предложения, исходная сумма не теряется ([ADR-0032](docs/decisions/0032-policy-precision-and-original-terms.md)).

## Ранее

- В подборе только Альфа-Банк, «Гамма кредитование», мобильная раскладка ([ADR-0028](docs/decisions/0028-alfa-bank-only.md)).
- Единая лента кредитов, диапазоны суммы и срока, кредитный лимит компании ([ADR-0026](docs/decisions/0026-market-catalog-and-credit-limit.md)).
- Модель вероятности одобрения и возврата как справка специалисту ([ADR-0025](docs/decisions/0025-risk-model-prototype.md)).
- Ограничение частоты запросов, безопасность, нагрузочный скрипт, запуск одним действием на Linux, macOS и Windows.
- Клиентский кабинет, банковская часть, поддержка, журнал аудита, наблюдаемость ([ADR-0016](docs/decisions/0016-client-slice.md), [ADR-0017](docs/decisions/0017-bank-side-and-lifecycle.md), [ADR-0020](docs/decisions/0020-observability-and-guided-experience.md)).
