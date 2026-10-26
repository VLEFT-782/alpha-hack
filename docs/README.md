# Документация

Начните отсюда. Если вы здесь впервые: [руководство для новичка](process/getting-started.md). Правила ведения документации: [process/documentation.md](process/documentation.md).

| Раздел | Что внутри | Для чего |
|---|---|---|
| [product/](product/vision.md) | Видение, потребители, гипотезы, стратегия, [обоснование предметной области](product/domain-rationale.md), [путеводитель по демонстрации](product/demo-guide.md), [сценарий презентации](product/presentation.md) | Зачем делаем и для кого |
| [requirements/](requirements/README.md) | Реестр требований с идентификаторами | Что система обязана делать |
| [decisions/](decisions/0001-ai-and-environment-tooling.md) | Решения (ADR) и упрощения | Почему выбрали так |
| [process/](process/workflow.md) | Как мы работаем, работа с ИИ, ритуал, риски | Как устроена работа команды |
| [standards/](standards/code.md) | Нормы кода | Как пишем код, чтобы он оставался чистым |
| [journal/](journal/2026-10-19.md) | Журнал по дням | Что решали и обсуждали |
| [architecture/](architecture/README.md) | Общие контракты: состояния, сущности, экраны, API, события | Как устроена система; фичи опираются на неё (стек: [ADR-0010](decisions/0010-technology-stack.md)) |
| [features/](features/README.md) | Спецификации фич с макетами | Что делает каждая фича; вход для разработки |

Условия кейса: [case-brief.pdf](../case-brief.pdf). Проверки пайплайна и автоматика: [tools/README.md](../tools/README.md).

## Что читать под задачу

Всё подряд не читайте: документов много, а часть из них история. Читайте по таблице. Журнал целиком не читают: в него смотрят за конкретным решением по ссылке.

| Задача | Читать (в этом порядке) |
|---|---|
| Любая | [AGENTS.md](../AGENTS.md), [конвейер](process/pipeline.md), текст задачи и перечисленные в ней требования из [requirements/](requirements/README.md) |
| Смоделировать фичу | спецификация фичи в `features/<slug>/`, затронутые части [architecture/](architecture/README.md), её требования, соседние фичи с теми же `touches` |
| Написать код | [нормы кода](standards/code.md), [Python](standards/python.md), [стек](decisions/0010-technology-stack.md), документы из `architecture/` по теме |
| Как устроено и как проверить целиком | [overview.md](architecture/overview.md), [state-machine.md](architecture/state-machine.md), [test-scenarios.md](architecture/test-scenarios.md), [api.md](architecture/api.md), [ADR-0017](decisions/0017-bank-side-and-lifecycle.md) |
| Банковская сторона: решение, очередь специалиста, поддержка, оформление, выдача, аудит | [ADR-0017](decisions/0017-bank-side-and-lifecycle.md) (что реализовано и расхождения со спецификацией), [спецификация банковской части](features/bank-workplace/spec.md), [state-machine.md](architecture/state-machine.md), [scoring.md](architecture/scoring.md#решение-по-заявке), [screens.md](architecture/screens.md#рабочие-места-банка), [data-model.md](architecture/data-model.md) |
| Личный кабинет, анкеты, данные о клиенте, доступ к компании, вход | [client-data-flow.md](architecture/client-data-flow.md) (анкеты, экраны доступа, сценарии), [client-facts.md](architecture/client-facts.md) (какие факты и откуда), [ADR-0014](decisions/0014-authentication.md) (вход), [ADR-0016](decisions/0016-client-slice.md) (что реализовано и как), [screens.md](architecture/screens.md), [sources.md](architecture/sources.md), [scoring.md](architecture/scoring.md), [спецификация среза](features/client-cabinet/spec.md), затем требования REQ-FUN-001…008 и REQ-QLT-011 |
| Описать процесс или продукт, написать документ | [documentation.md](process/documentation.md), [видение](product/vision.md), нужные группы требований |
| Оформить задачу или PR | [руководство для новичка](process/getting-started.md), шаги 1 и 5 |
| Понять, почему выбрано так | [решения](decisions/0001-ai-and-environment-tooling.md): открыть нужный по названию файла, остальные не читать |
| Менять пайплайн, хуки, политику | [workflow.md](process/workflow.md), [tools/README.md](../tools/README.md), [ai-agents.md](process/ai-agents.md) (закрытые пути: [policy.toml](../policy.toml), раздел `[risk]`) |
| Вернуться к работе после перерыва | [ritual.md](process/ritual.md) (утренний разбор): смотрите слитые PR и открытые задачи в GitHub, а не журнал |

## Куда что класть

- Что система должна делать: в `requirements/`.
- Почему выбрали так или чем пожертвовали: новая запись в `decisions/`.
- Что решили сегодня: в `journal/`.
- Кто, что и когда делает, что готово: **не в документы**, а в трекер.
