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
#   ./start.sh backup [файл]  сохранить копию базы (по умолчанию deploy/backups/alpha-ДАТА.dump, права 600)
#   ./start.sh restore <файл> [--yes]  заменить данные копией: стирает текущие, спросит «да»
#
# Параметры запуска (можно сочетать):
#   --offline     без интернета: программы банков из снимка, сведения о компании из моков
#   --spec-mode   режим из спецификации банка: все заявки решает специалист
#   --no-demo     без демо-учётных записей и демо-инструментов (для общей сети)
#   --lan         открыть сайт для других компьютеров сети (по умолчанию только этот компьютер)
#   --edge        как на сервере: nginx с HTTPS на этом компьютере, самоподписанный сертификат
#                 (https://localhost:8443; порты EDGE_HTTP_PORT и EDGE_HTTPS_PORT). С --lan не сочетается
#   --fast        4 рабочих процесса вместо одного: втрое больше запросов в секунду (для большой
#                 нагрузки; страница «Система» и счётчики лимитов тогда считаются по каждому процессу)
#
# Сайт открывается в браузере сам; отключить: NO_OPEN=1 ./start.sh
# Настоящий сервер с доменом: ./deploy.sh <домен> (см. docs/architecture/deployment.md)

if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -euo pipefail
invocation_dir="$PWD"
cd "$(dirname "$0")"

command_name="start"
case "${1:-}" in
  start | stop | restart | rebuild | reset | logs | status | test | open | backup | restore | help | -h | --help)
    command_name="$1"
    shift
    ;;
esac

say() { printf '%s\n' "$*"; }
fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; }
bad_usage() {
  printf 'Ошибка: %s\n\n' "$*" >&2
  usage >&2
  exit 2
}

# Копия базы: параметры разбираются до обращения к Docker, ошибка ввода ничего не меняет.
# `--` позволяет назвать файл с ведущим дефисом: ./start.sh backup -- -x.dump
copy_file=""
assume_yes=0
if [ "$command_name" = "backup" ] || [ "$command_name" = "restore" ]; then
  options_ended=0
  for argument in "$@"; do
    if [ "$options_ended" = "1" ] && [ -z "$copy_file" ]; then
      copy_file="$argument"
      continue
    fi
    case "$argument" in
      --)
        [ "$options_ended" = "0" ] || bad_usage "лишний параметр: --"
        options_ended=1
        ;;
      --yes)
        [ "$command_name" = "restore" ] || bad_usage "--yes есть только у restore"
        assume_yes=1
        ;;
      -*) bad_usage "неизвестный параметр: $argument" ;;
      *)
        [ -z "$copy_file" ] || bad_usage "лишний параметр: $argument"
        copy_file="$argument"
        ;;
    esac
  done
  if [ "$command_name" = "restore" ] && [ -z "$copy_file" ]; then
    bad_usage "не указан файл копии. Пример: ./start.sh restore deploy/backups/alpha-20260101-120000.dump"
  fi
  if [ -n "$copy_file" ]; then
    case "$copy_file" in
      /*) ;;
      *) copy_file="${invocation_dir}/${copy_file}" ;;
    esac
  fi
  if [ "$command_name" = "restore" ] && [ ! -f "$copy_file" ]; then
    fail "файл копии не найден: $copy_file"
  fi
  set --
fi

edge_mode=0
lan_mode=0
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
      lan_mode=1
      ;;
    --edge)
      edge_mode=1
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

if [ "$edge_mode" = "1" ] && [ "$lan_mode" = "1" ]; then
  # Приложение доверяет заголовку от nginx (TRUSTED_PROXIES=*), пока его порт виден только этому компьютеру.
  echo "Ошибка: --edge нельзя сочетать с --lan: при открытом порте приложения заголовок X-Forwarded-For можно подделать и обойти лимиты запросов." >&2
  exit 2
fi
# Значение настройки: окружение, затем .env, затем умолчание (так же читает его Compose).
setting() {
  local value="${!1:-}"
  if [ -z "$value" ] && [ -f .env ]; then
    value="$(grep -E "^$1=" .env | tail -1 | cut -d= -f2 || true)"
  fi
  printf '%s' "${value:-$2}"
}

if [ "$edge_mode" = "1" ]; then
  case "$(setting APP_BIND 127.0.0.1)" in
    127.0.0.1 | localhost) ;;
    *)
      echo "Ошибка: --edge требует, чтобы порт приложения слушал только этот компьютер, а APP_BIND=$(setting APP_BIND 127.0.0.1) открывает его для сети: заголовок X-Forwarded-For можно подделать и обойти лимиты запросов. Уберите APP_BIND из окружения и файла .env (или задайте 127.0.0.1)." >&2
      exit 2
      ;;
  esac
fi
if [ "$edge_mode" = "1" ]; then
  export TRUSTED_PROXIES='*'
  export COMPOSE_PROFILES=edge
  if command -v id >/dev/null 2>&1; then
    HOST_UID="$(id -u)"
    HOST_GID="$(id -g)"
    export HOST_UID HOST_GID
  fi
fi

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

edge_http_port() { setting EDGE_HTTP_PORT 8080; }
edge_https_port() { setting EDGE_HTTPS_PORT 8443; }

# Обычный запуск при работающем nginx создал бы второе приложение на тех же данных и портах.
refuse_if_edge_running() {
  if [ "$edge_mode" = "0" ] \
    && docker compose --profile edge ps --status running --services 2>/dev/null | grep -qx edge; then
    fail "сейчас работает nginx (режим --edge или ./deploy.sh). Остановите его: ./start.sh stop, затем повторите запуск. Если нужен режим с HTTPS: ./start.sh --edge"
  fi
}

site_url() {
  if [ "$edge_mode" = "1" ]; then
    printf 'https://localhost:%s' "$(edge_https_port)"
  else
    printf 'http://localhost:%s' "$(app_port)"
  fi
}

wait_edge() {
  local waited=0
  printf 'Жду nginx'
  until curl --silent --fail --insecure --max-time 3 "https://127.0.0.1:$(edge_https_port)/ready" >/dev/null 2>&1; do
    waited=$((waited + 3))
    if [ "$waited" -ge 90 ]; then
      printf '\n'
      docker compose --profile edge logs --tail 40 edge edge-certs >&2 || true
      fail "nginx не стал готов за 90 секунд. Журнал выше; полный: docker compose --profile edge logs edge"
    fi
    printf '.'
    sleep 3
  done
  printf ' готово\n'
}

banner() {
  local port="$1" url
  url="$(site_url)"
  cat <<TEXT

  Сайт:     ${url}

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
  if [ "$edge_mode" = "1" ]; then
    say "  Через nginx (--edge): браузер предупредит о самоподписанном сертификате, продолжите вручную."
    say "  Напрямую, без HTTPS: http://localhost:${port}"
  fi
  if [ "${APP_BIND:-127.0.0.1}" != "127.0.0.1" ]; then
    say "  Внимание: сайт открыт для всей сети (--lan). Демо-пароли публичные: не делайте так в чужой сети."
  fi
}

do_start() {
  # Параметр "built": образы только что собраны, второй раз их собирать не нужно.
  local built="${1:-}"
  check_docker
  refuse_if_edge_running
  prepare_env
  local port
  port="$(app_port)"
  if port_is_busy "$port" && ! docker compose ps --status running --services 2>/dev/null | grep -qx server; then
    fail "порт ${port} уже занят другой программой. Освободите его или задайте другой: APP_PORT=18080 ./start.sh"
  fi
  if [ "$edge_mode" = "1" ]; then
    local edge_name edge_port
    for edge_name in EDGE_HTTP_PORT EDGE_HTTPS_PORT; do
      if [ "$edge_name" = "EDGE_HTTP_PORT" ]; then edge_port="$(edge_http_port)"; else edge_port="$(edge_https_port)"; fi
      if port_is_busy "$edge_port" && ! docker compose --profile edge ps --status running --services 2>/dev/null | grep -qx edge; then
        fail "порт ${edge_port} уже занят другой программой. Освободите его или задайте другой: ${edge_name}=$((edge_port + 1)) ./start.sh --edge"
      fi
    done
    # Каталог создаёт пользователь, а не Docker: сертификат принадлежит запустившему скрипт и удаляется без sudo.
    mkdir -p deploy/certs
  fi
  say "Запускаю проект (первый раз соберёт образы, это займёт несколько минут)..."
  if [ "$built" = "built" ]; then
    docker compose up -d
  elif ! docker compose up --build -d; then
    say "Сборка не удалась (возможно, нет сети). Пробую запустить уже собранные образы..."
    docker compose up -d || fail "не удалось запустить. Проверьте интернет и Docker, затем повторите ./start.sh"
  fi
  wait_ready "$port"
  if [ "$edge_mode" = "1" ]; then wait_edge; fi
  banner "$port"
  if [ -t 1 ] && [ -z "${NO_OPEN:-}" ]; then
    do_open
  fi
}

do_open() {
  local url
  url="$(site_url)"
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "$url" >/dev/null 2>&1 &
  elif command -v open >/dev/null 2>&1; then open "$url"
  else say "Откройте в браузере: $url"; fi
}

# Копия базы (backup и restore): файл читается и пишется через стандартный ввод и вывод контейнера db.
require_db_running() {
  local running
  running="$(docker compose --profile edge ps --status running --services 2>/dev/null || true)"
  printf '%s\n' "$running" | grep -qx db || fail "база не запущена: ./start.sh"
}

# Путь в одинарных кавычках: подсказку можно вставить в оболочку как есть, в том числе с пробелами.
shell_quote() {
  printf "'%s'" "${1//\'/\'\\\'\'}"
}

# Копия читается целиком: pg_restore разбирает весь файл и выбрасывает результат. Обрезанная копия
# проходит pg_restore --list (оглавление в конце файла читается отдельно), но здесь не пройдёт.
dump_is_readable() {
  docker compose --profile edge exec -T db pg_restore -f /dev/null < "$1" > /dev/null 2>&1
}

do_backup() {
  local target="$copy_file"
  if [ -z "$target" ]; then
    mkdir -p "$PWD/deploy/backups"
    target="$PWD/deploy/backups/alpha-$(date +%Y%m%d-%H%M%S).dump"
  fi
  [ ! -e "$target" ] || fail "файл уже существует, перезаписывать не буду: $target"
  check_docker
  require_db_running
  # Копия содержит данные пользователей: читает только владелец (при любой маске создания файлов).
  if ! (set -C; umask 077; : > "$target") 2> /dev/null; then
    fail "не удалось создать файл: $target (нет каталога или прав)"
  fi
  # Файл создан этим запуском: при прерывании (Ctrl-C, завершение) незаконченную копию убираем.
  trap 'rm -f -- "$target"; printf "\nПрервано, незаконченная копия удалена: %s\n" "$target" >&2; exit 130' INT TERM
  chmod 600 -- "$target"
  if ! docker compose --profile edge exec -T db pg_dump -U alpha -d alpha -Fc < /dev/null > "$target"; then
    rm -f -- "$target"
    fail "pg_dump завершился с ошибкой, файл удалён: $target"
  fi
  if [ ! -s "$target" ] || ! dump_is_readable "$target"; then
    rm -f -- "$target"
    fail "копия пуста или не читается целиком (pg_restore), файл удалён: $target"
  fi
  trap - INT TERM
  say "Копия сохранена: $target ($(wc -c < "$target" | tr -d ' ') байт)"
  say "Восстановить: ./start.sh restore -- $(shell_quote "$target")"
}

do_restore() {
  local answer=""
  check_docker
  require_db_running
  dump_is_readable "$copy_file" || fail "файл не читается целиком как копия базы (повреждён или обрезан), данные не тронуты: $copy_file"
  if [ "$assume_yes" = "0" ]; then
    printf 'Все текущие данные базы пропадут, их заменит копия: %s\n' "$copy_file"
    printf 'Свежую копию текущих данных снимает команда: ./start.sh backup\n'
    printf 'Продолжить? Введите «да»: '
    read -r answer || answer=""
    if [ "$answer" != "да" ]; then
      say ""
      say "Отменено."
      exit 1
    fi
  fi
  say "Останавливаю сервер, чтобы никто не писал в базу..."
  docker compose --profile edge stop server
  recreate_failed() {
    fail "$1 Сервер остановлен. Устраните причину и запустите ./start.sh restore -- $(shell_quote "$copy_file") снова; запустить сервер без восстановления: ./start.sh"
  }
  docker compose --profile edge exec -T db psql -U alpha -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS alpha WITH (FORCE)" < /dev/null \
    || recreate_failed "Не удалось удалить старую базу."
  docker compose --profile edge exec -T db psql -U alpha -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE alpha OWNER alpha" < /dev/null \
    || recreate_failed "Не удалось создать новую базу."
  say "Загружаю копию..."
  if ! docker compose --profile edge exec -T db pg_restore -U alpha -d alpha --no-owner --exit-on-error < "$copy_file"; then
    fail "не удалось загрузить файл $copy_file. Сервер остановлен, в базе частично загруженные данные. Восстановите другую копию: ./start.sh restore -- <другой файл>. Запуск без восстановления (./start.sh) поднимет частично загруженную базу."
  fi
  # Сервер запускается с теми же настройками, с которыми был создан: контейнер не пересоздаётся.
  docker compose --profile edge up -d --no-recreate server
  wait_ready "$(app_port)"
  say "Готово: данные заменены копией $copy_file"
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
    docker compose --profile edge down
    say "Остановлено. Данные сохранены; запустить снова: ./start.sh"
    ;;
  restart)
    check_docker
    refuse_if_edge_running
    docker compose --profile edge down
    do_start
    ;;
  rebuild)
    check_docker
    refuse_if_edge_running
    prepare_env
    docker compose build --no-cache
    do_start built
    ;;
  reset)
    check_docker
    say "Будут стёрты все данные базы (пользователи, компании, заявки). Демо-записи создадутся заново."
    read -r -p "Продолжить? Введите «да»: " answer
    [ "$answer" = "да" ] || { say "Отменено."; exit 0; }
    docker compose --profile edge down -v
    do_start
    ;;
  logs)
    check_docker
    docker compose --profile edge logs -f --tail 100 server
    ;;
  status)
    check_docker
    docker compose --profile edge ps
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
  backup)
    do_backup
    ;;
  restore)
    do_restore
    ;;
  help | -h | --help)
    usage
    ;;
esac
