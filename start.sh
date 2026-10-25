#!/usr/bin/env bash
# Запуск проекта одной командой. Подробности: README.md, раздел «Быстрый старт».
#
#   ./start.sh                запустить (первый раз соберёт образы, это 2–5 минут)
#   ./start.sh stop           остановить, данные сохраняются
#   ./start.sh restart        перезапустить
#   ./start.sh rebuild        пересобрать образы с нуля и запустить
#   ./start.sh reset          стереть данные (база) и запустить заново
#   ./start.sh logs           смотреть журнал сервера
#   ./start.sh status         что запущено и готов ли сервер
#   ./start.sh test           прогнать тесты (нужен Python 3.12 и uv, см. README)
#   ./start.sh open           открыть сайт в браузере
#
# Параметры запуска (можно сочетать):
#   --offline     без интернета: программы банков из снимка, сведения о компании из моков
#   --spec-mode   режим из спецификации банка: все заявки решает специалист
#   --no-demo     без демо-учётных записей и демо-инструментов (для общей сети)
#   --lan         открыть сайт для других компьютеров сети (по умолчанию только этот компьютер)
#   --fast        4 рабочих процесса вместо одного: втрое больше запросов в секунду (для большой
#                 нагрузки; страница «Система» и счётчики лимитов тогда считаются по каждому процессу)
#
# Сайт открывается в браузере сам; отключить: NO_OPEN=1 ./start.sh

if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -euo pipefail
cd "$(dirname "$0")"

command_name="start"
case "${1:-}" in
  start | stop | restart | rebuild | reset | logs | status | test | open | help | -h | --help)
    command_name="$1"
    shift
    ;;
esac

for flag in "$@"; do
  case "$flag" in
    --offline)
      export MARKET_SOURCE=snapshot REGISTRY_SOURCE=mock
      ;;
    --spec-mode)
      export PROCESS_EXTENDED=0
      ;;
    --no-demo)
      export SEED_DEMO=0 DEMO_TOOLS=0
      ;;
    --lan)
      export APP_BIND=0.0.0.0
      ;;
    --fast)
      export WEB_CONCURRENCY=4
      ;;
    *)
      echo "Неизвестный параметр: $flag (справка: ./start.sh help)" >&2
      exit 2
      ;;
  esac
done

say() { printf '%s\n' "$*"; }
fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

install_hint() {
  case "$(uname -s)" in
    Darwin) say "  Установите Docker Desktop для Mac: https://www.docker.com/products/docker-desktop/ (или: brew install --cask docker)" ;;
    Linux) say "  Установите Docker Engine: https://docs.docker.com/engine/install/ (Ubuntu: sudo apt install docker.io docker-compose-v2)" ;;
    *) say "  Установите Docker Desktop: https://www.docker.com/products/docker-desktop/" ;;
  esac
}

check_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    say "Docker не найден: он нужен, чтобы запустить проект одной командой."
    install_hint
    fail "после установки запустите скрипт снова."
  fi
  docker compose version >/dev/null 2>&1 \
    || fail "Не найден Docker Compose v2 (команда «docker compose»). Обновите Docker."
  docker info >/dev/null 2>&1 \
    || fail "Docker установлен, но не запущен или нет прав. Запустите Docker Desktop или выполните: sudo systemctl start docker."
}

project_name() {
  basename "$PWD" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-'
}

random_password() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  else
    head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'
  fi
}

prepare_env() {
  if [ -f .env ]; then
    return
  fi
  # Новая установка получает свой случайный пароль базы. Если том базы уже есть (старая установка),
  # пароль менять нельзя: база создана с прежним и перестала бы пускать сервер.
  if docker volume inspect "$(project_name)_postgres_data" >/dev/null 2>&1; then
    say "Найдена прежняя база: оставляю её пароль без изменений."
    printf '# Создан start.sh. Прочие настройки: .env.example\nAPP_PORT=18000\n' > .env
  else
    printf '# Создан start.sh. Прочие настройки: .env.example\nPOSTGRES_PASSWORD=%s\nAPP_PORT=18000\n' \
      "$(random_password)" > .env
    say "Создан файл .env со случайным паролем базы."
  fi
}

app_port() {
  local port="${APP_PORT:-}"
  if [ -z "$port" ] && [ -f .env ]; then
    port="$(grep -E '^APP_PORT=' .env | tail -1 | cut -d= -f2 || true)"
  fi
  printf '%s' "${port:-18000}"
}

port_is_busy() {
  (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

wait_ready() {
  local port="$1" waited=0
  printf 'Жду, пока сервер будет готов'
  until curl --silent --fail --max-time 3 "http://127.0.0.1:${port}/ready" >/dev/null 2>&1; do
    waited=$((waited + 3))
    if [ "$waited" -ge 240 ]; then
      printf '\n'
      docker compose logs --tail 40 server >&2 || true
      fail "сервер не стал готов за 4 минуты. Журнал выше; полный: ./start.sh logs"
    fi
    printf '.'
    sleep 3
  done
  printf ' готово\n'
}

banner() {
  local port="$1"
  cat <<TEXT

  Сайт:     http://localhost:${port}

  Войти можно демо-учётными записями (пароль у всех: example-demo-password):
    клиент (предприниматель)  anna@example.ru
    кредитный специалист      credit@example.ru
    поддержка                 support@example.ru
  Тестовые ИНН для компании: 7701000019 (хорошая история), 7701000058 (новая, без истории).

  Остановить: ./start.sh stop     Журнал: ./start.sh logs     Справка: ./start.sh help
TEXT
  if [ "${SEED_DEMO:-1}" = "0" ]; then
    say "  Демо-записи отключены (--no-demo): войти можно только зарегистрировавшись как клиент."
  fi
  if [ "${APP_BIND:-127.0.0.1}" != "127.0.0.1" ]; then
    say "  Внимание: сайт открыт для всей сети (--lan). Демо-пароли публичные: не делайте так в чужой сети."
  fi
}

do_start() {
  # Параметр "built": образы только что собраны, второй раз их собирать не нужно.
  local built="${1:-}"
  check_docker
  prepare_env
  local port
  port="$(app_port)"
  if port_is_busy "$port" && ! docker compose ps --status running --services 2>/dev/null | grep -qx server; then
    fail "порт ${port} уже занят другой программой. Освободите его или задайте другой: APP_PORT=18080 ./start.sh"
  fi
  say "Запускаю проект (первый раз соберёт образы, это займёт несколько минут)..."
  if [ "$built" = "built" ]; then
    docker compose up -d
  elif ! docker compose up --build -d; then
    say "Сборка не удалась (возможно, нет сети). Пробую запустить уже собранные образы..."
    docker compose up -d || fail "не удалось запустить. Проверьте интернет и Docker, затем повторите ./start.sh"
  fi
  wait_ready "$port"
  banner "$port"
  if [ -t 1 ] && [ -z "${NO_OPEN:-}" ]; then
    do_open
  fi
}

do_open() {
  local url="http://localhost:$(app_port)"
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "$url" >/dev/null 2>&1 &
  elif command -v open >/dev/null 2>&1; then open "$url"
  else say "Откройте в браузере: $url"; fi
}

do_test() {
  [ -d backend ] || fail "каталог backend не найден"
  cd backend
  if command -v uv >/dev/null 2>&1; then
    uv sync --locked
    uv run pytest -q
  elif [ -x .venv/bin/python ]; then
    .venv/bin/python -m pytest -q
  else
    fail "для тестов нужен uv (https://docs.astral.sh/uv/) или готовое окружение backend/.venv. См. README, раздел «Для разработчика»."
  fi
}

case "$command_name" in
  start)
    do_start
    ;;
  stop)
    check_docker
    docker compose down
    say "Остановлено. Данные сохранены; запустить снова: ./start.sh"
    ;;
  restart)
    check_docker
    docker compose down
    do_start
    ;;
  rebuild)
    check_docker
    prepare_env
    docker compose build --no-cache
    do_start built
    ;;
  reset)
    check_docker
    say "Будут стёрты все данные базы (пользователи, компании, заявки). Демо-записи создадутся заново."
    read -r -p "Продолжить? Введите «да»: " answer
    [ "$answer" = "да" ] || { say "Отменено."; exit 0; }
    docker compose down -v
    do_start
    ;;
  logs)
    check_docker
    docker compose logs -f --tail 100 server
    ;;
  status)
    check_docker
    docker compose ps
    if curl --silent --fail --max-time 3 "http://127.0.0.1:$(app_port)/ready" >/dev/null 2>&1; then
      say "Сервер готов: http://localhost:$(app_port)"
    else
      say "Сервер не отвечает. Запустить: ./start.sh"
    fi
    ;;
  test)
    do_test
    ;;
  open)
    do_open
    ;;
  help | -h | --help)
    sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
    ;;
esac
