# Alpha Hack — умный кредитный кабинет предпринимателя

Хакатон «Альфа Шанс». Прототип цифрового кредитного конвейера для малого и микробизнеса. Условия кейса: [case-brief.pdf](case-brief.pdf).

[![ci](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/VLEFT-782/alpha-hack/actions/workflows/ci.yml)

Статус считает машина, а не ведёт человек: значок выше показывает, проходят ли проверки на `main`; клик ведёт на запуски, а на странице каждого запуска внизу сводка (требования, фичи и их открытые вопросы). Локально то же даёт `python3 tools/status`. Структура кода и запуск решения будут описаны после появления каркаса (стек: [ADR-0010](docs/decisions/0010-technology-stack.md)).

## Первые 10 минут

1. Нужны `git` и Python 3.11+. На Windows работайте в Git Bash или WSL.
2. После клонирования включите локальные проверки: `tools/install-hooks`.
3. Если вы здесь впервые, начните с [руководства для новичка](docs/process/getting-started.md): оно объясняет всё с нуля.
4. Затем [нормы кода](docs/standards/code.md), [AGENTS.md](AGENTS.md) (правила, их читают и люди, и ИИ-агенты) и [docs/process/workflow.md](docs/process/workflow.md) (как устроен процесс и защита).
5. Что где лежит в документации: [docs/README.md](docs/README.md).
6. Если у вас подключён GitHub MCP, ИИ создаёт задачи и PR за вас: [доступ агента к GitHub](docs/process/ai-agents.md).
## Как внести изменение

1. Заведите задачу по форме «Задача»: цель, требования (`REQ-...` из [реестра](docs/requirements/README.md)) и критерии приёмки. Техническую задачу без требования оформите как `нет: причина`.
2. Ветка `тип/описание` от `main` (`feat/`, `fix/`, `docs/`, `chore/`...), коммиты `тип(область): описание`.
3. Pull request по шаблону со ссылкой `Closes #N`. CI проверит всё сам.
4. Когда проверки зелёные, поставьте метку `ready-to-merge`: PR сольёт бот. Кнопку Merge вручную не жмём.

Проверить всё до отправки: `python3 tools/check full`. Устройство проверок: [tools/README.md](tools/README.md); правила: [policy.toml](policy.toml).
