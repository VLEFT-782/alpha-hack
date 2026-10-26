# Участие в проекте

Как устроена работа команды: от задачи до слитого pull request. Описание решения: [README.md](README.md), запуск: [running.md](docs/architecture/running.md).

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

## Нормы и проверки

- Правила для людей и ИИ: [AGENTS.md](AGENTS.md); нормы кода: [docs/standards/code.md](docs/standards/code.md) и [python.md](docs/standards/python.md). Нет спецификации — нет кода.
- Перед отправкой: `python3 tools/check full` и проверки бэкенда ([как запустить локально](docs/architecture/running.md#проверки-и-частые-задачи)).
- Подписей и атрибуции ИИ в коммитах и PR нет; секретов и реальных персональных данных в репозитории нет.
- Закрытые пути (пайплайн, промпты, настройки агентов, `policy.toml`, `.github/`) правит мейнтейнер.
- Решения (`docs/decisions/`) и журнал (`docs/journal/`) только дополняются.
- Устройство пайплайна: [docs/process/pipeline.md](docs/process/pipeline.md), проверки и хуки: [tools/README.md](tools/README.md).
