# Запуск и команды

Как поставить и запустить проект на своём компьютере, какие есть команды и что делать, если не получилось. Программировать не нужно: нужны Docker и два нажатия на файл. Как открыть проект на сервере: [deployment.md](deployment.md). Что делать на запущенном сайте: [путеводитель по демонстрации](../product/demo-guide.md).

## Что нужно заранее

- **Docker.** Windows и macOS: Docker Desktop ([скачать](https://www.docker.com/products/docker-desktop/)). Linux: Docker Engine с Compose v2 (`sudo apt install docker.io docker-compose-v2`, затем `sudo usermod -aG docker $USER` и перезайти в систему). Docker должен быть **запущен** при каждом запуске проекта. На Windows Docker Desktop может попросить включить WSL 2: согласитесь.
- 4 ГБ свободной памяти и около 2 ГБ на диске. Интернет нужен только при первом запуске (скачать образы), сам сайт работает и без него.
- Python, базу данных и всё остальное ставить не нужно.

## Запуск

1. **Скачайте проект:** `git clone https://github.com/VLEFT-782/alpha-hack.git` или зелёная кнопка Code → Download ZIP на GitHub (распакуйте архив). Репозиторий приватный: сначала примите приглашение на доступ.
2. **Запустите одним действием:**

   | Система | Что сделать |
   |---|---|
   | Windows | два раза нажать `start.bat` |
   | macOS | два раза нажать `start.command` (если система не даёт открыть: правый щелчок → «Открыть») |
   | Linux, а также терминал на любой системе | `./start.sh` |

   Первый запуск собирает образы, это 2–10 минут. Скрипт сам создаст `.env` со случайным паролем базы, дождётся готовности и откроет сайт в браузере (если нет, откройте http://localhost:18000, именно http). Окно не закрывайте.
3. **Войдите** демо-записью из [путеводителя](../product/demo-guide.md#учётные-записи).

Остановить: `./start.sh stop` (Windows: `start.bat stop`), данные сохраняются. Запустить снова: тот же файл, занимает секунды.

## Команды

| Команда | Что делает |
|---|---|
| `./start.sh` | Запускает проект: собирает образы, ждёт готовности, печатает адрес и логины |
| `./start.sh stop` | Останавливает; данные сохраняются |
| `./start.sh restart` | Перезапускает |
| `./start.sh rebuild` | Пересобирает образы с нуля и запускает (после обновления кода) |
| `./start.sh reset` | Стирает базу (после вопроса «да») и запускает с чистыми данными |
| `./start.sh logs` | Журнал сервера |
| `./start.sh status` | Что запущено и готов ли сервер |
| `./start.sh open` | Открывает сайт в браузере |
| `./start.sh backup [файл]` | Копия базы в `deploy/backups/alpha-ДАТА.dump` или в указанный файл ([подробнее](operations.md#резервные-копии-и-восстановление)) |
| `./start.sh restore <файл> [--yes]` | Заменяет данные базы копией; спросит «да» |
| `./start.sh test` | Тесты бэкенда (нужны Python 3.12 и uv) |
| `./start.sh help` | Справка |

Привычные `make run`, `make stop`, `make logs`, `make reset`, `make test` тоже работают (`make help`).

Параметры можно сочетать, например `./start.sh --offline --spec-mode`:

| Параметр | Что меняет |
|---|---|
| `--offline` | Без интернета: программы Альфа-Банка из снимка, сведения о компании из моков (снимок и так используется по умолчанию) |
| `--spec-mode` | Режим из спецификации банка: все заявки решает специалист, вероятности и договора нет |
| `--no-demo` | Без демо-записей с публичным паролем и без демо-инструментов (для общей сети) |
| `--lan` | Открыть сайт другим компьютерам вашей сети: `http://<адрес компьютера>:18000` (по умолчанию он виден только на этом компьютере) |
| `--edge` | nginx с HTTPS, как на сервере: `https://localhost:8443` ([развёртывание](deployment.md)) |
| `--fast` | Четыре рабочих процесса вместо одного: около 140 страниц в секунду вместо 40 ([нагрузка](operations.md)); счётчики лимитов и страница «Система» считаются по каждому процессу |

Настройки через переменные окружения: [configuration.md](configuration.md).

## Если не получилось

| Что видите | Что делать |
|---|---|
| «Docker не найден» или «Cannot connect to the Docker daemon» | Установите и запустите Docker Desktop, дождитесь зелёного значка; на Linux `sudo systemctl start docker` и группа `docker` |
| «порт 18000 уже занят» | Запустите на другом: `APP_PORT=18080 ./start.sh` (Windows: поменяйте `APP_PORT` в `.env`) |
| `Permission denied` на `./start.sh` | `chmod +x start.sh` или `bash start.sh` |
| Долго пишет «Жду, пока сервер будет готов» | Первый запуск медленный; если больше 4 минут, смотрите `./start.sh logs` |
| Окно закрылось сразу | Запустите из командной строки в папке проекта, чтобы увидеть сообщение |
| Нет интернета | `./start.sh --offline` |
| После обновления кода пусто или странные ошибки | `./start.sh rebuild`, если не помогло: `./start.sh reset` |
| Ошибка про базу после смены пароля в `.env` | Пароль меняет только новую базу: `./start.sh reset` |
| Страница не открывается | Подождите минуту и обновите; адрес `http://localhost:18000` (не https) |
| Нужно удалить всё | `docker compose down -v` стирает контейнеры и данные |
| Ничего не помогло | `docker compose logs server`: последние 30 строк пришлите владельцу |

## Запуск без Docker

Нужна доступная PostgreSQL; короче всего поднять только базу: `docker compose up -d db`. Из каталога `backend/` (нужны Python 3.12 и [uv](https://docs.astral.sh/uv/) 0.13.4):

```bash
uv sync --locked
export DATABASE_URL=postgresql+psycopg://alpha:пароль@localhost:5432/alpha
export REGISTRY_URL=http://127.0.0.1:8001 BUREAU_URL=http://127.0.0.1:8001 SEED_DEMO=1
PYTHONPATH=src uv run python -m app.storage.migrate
uv run uvicorn app.mocks.application:build_app --factory --app-dir src --port 8001 &
uv run uvicorn app.api.application:build_app --factory --app-dir src
```

## Проверки и частые задачи

Из каталога `backend/`:

```bash
uv sync --locked
uv run ruff format --check . && uv run ruff check . && uv run mypy src tests
uv run pytest -q                    # без базы часть тестов пропускается
python3 ../tools/check full         # проверки репозитория (из корня: make check)
```

- Тесты на настоящей PostgreSQL включает `TEST_DATABASE_URL` (пользователь с правом создавать базы), живые тесты на запущенном сервере `SMOKE_BASE_URL`. Быстрая проверка запущенного решения: `SMOKE_BASE_URL=http://127.0.0.1:18000 python3 tools/smoke`.
- **Изменить API:** обновите контракт командой `PYTHONPATH=src uv run python -m app.api.export_openapi ../docs/architecture/openapi.json`.
- **Обновить программы банков:** при `MARKET_SOURCE=live` сервер сам читает их с `myfin.by` раз в 6 часов; запасной снимок: `cd backend && PYTHONPATH=src uv run python scripts/fetch_market.py` (нужен интернет, несколько минут).
- **Переобучить модель оценки заявки:** `backend/ml/train_risk_model.py`, объяснение в [model-for-humans.md](../features/neural-scoring/model-for-humans.md).
- **Обновить код в контейнерах:** `./start.sh rebuild`.
