#!/usr/bin/env bash
# Запуск проекта на внешнем сервере: nginx с HTTPS на портах 80 и 443. Подробности:
# docs/architecture/deployment.md и docs/features/deployment/spec.md.
#
#   ./deploy.sh <домен>                 запустить сервер на этом домене (нужен сертификат, см. ниже)
#   ./deploy.sh <домен> --self-signed   то же с самоподписанным сертификатом (проверить сервер до выпуска настоящего)
#   ./deploy.sh stop                    остановить, данные сохраняются
#   ./deploy.sh logs                    смотреть журнал сервера и nginx
#   ./deploy.sh status                  что запущено и готов ли сервер
#
# Параметры:
#   --self-signed         создать самоподписанный сертификат на домен, если файлов ещё нет
#   --open-registration   оставить регистрацию новых клиентов открытой (по умолчанию она закрыта)
#   --no-demo             без демо-учётных записей и демо-инструментов; только вместе с --open-registration
#
# Сертификат: файлы fullchain.pem и privkey.pem в deploy/certs/<домен>/. Нет файлов: скрипт печатает
# команду выпуска Let's Encrypt (certbot) и останавливается.

if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }
fail() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; }
bad_usage() {
  printf 'Ошибка: %s\n\n' "$*" >&2
  usage >&2
  exit 2
}

# Параметры разбираются до обращения к Docker и к файлам: ошибка ввода ничего не меняет.
domain=""
command_name="start"
self_signed=0
open_registration=0
no_demo=0
certificate_created=0
for argument in "$@"; do
  case "$argument" in
    -h | --help | help)
      usage
      exit 0
      ;;
    --self-signed) self_signed=1 ;;
    --open-registration) open_registration=1 ;;
    --no-demo) no_demo=1 ;;
    -*) bad_usage "неизвестный параметр: $argument" ;;
    stop | logs | status) command_name="$argument" ;;
    *)
      if [ -n "$domain" ]; then
        bad_usage "неизвестная подкоманда: $argument (доступны: stop, logs, status)"
      fi
      if ! [[ "$argument" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
        bad_usage "«$argument» не похоже на домен или подкоманду (доступны: stop, logs, status)"
      fi
      if [[ "$argument" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        bad_usage "нужно доменное имя, а не IP-адрес ($argument): сертификат Let's Encrypt выдаётся на имя. Пример: ./deploy.sh example.ru"
      fi
      # Имена без учёта регистра: каталог сертификата и имя в nginx одинаковы при любом написании.
      domain="$(printf '%s' "$argument" | tr '[:upper:]' '[:lower:]')"
      ;;
  esac
done
if [ "$command_name" = "start" ]; then
  [ -n "$domain" ] || bad_usage "не указан домен. Пример: ./deploy.sh example.ru"
  if [ "$no_demo" = "1" ] && [ "$open_registration" = "0" ]; then
    bad_usage "--no-demo требует --open-registration: без демо-записей и при закрытой регистрации в систему не войдёт никто"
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
    say "Docker не найден: он нужен, чтобы запустить проект."
    install_hint
    fail "после установки запустите скрипт снова."
  fi
  docker compose version >/dev/null 2>&1 \
    || fail "Не найден Docker Compose v2 (команда «docker compose»). Обновите Docker."
  docker info >/dev/null 2>&1 \
    || fail "Docker установлен, но не запущен или нет прав. Запустите Docker или выполните: sudo systemctl start docker."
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

# В .env попадают только пароль базы и порт, как у start.sh. Значения сервера сюда не пишутся.
prepare_env() {
  if [ -f .env ]; then
    return
  fi
  if docker volume inspect "$(project_name)_postgres_data" >/dev/null 2>&1; then
    say "Найдена прежняя база: оставляю её пароль без изменений."
    printf '# Создан deploy.sh. Прочие настройки: .env.example\nAPP_PORT=18000\n' > .env
  else
    printf '# Создан deploy.sh. Прочие настройки: .env.example\nPOSTGRES_PASSWORD=%s\nAPP_PORT=18000\n' \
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

# Все команды выполняются со значениями сервера, но только в этом подпроцессе: ни .env, ни оболочка
# пользователя их не получают, и обычный ./start.sh на этом клоне остаётся обычным.
with_server_values() {
  (
    export COOKIE_SECURE=1 REGISTRATION_OPEN=0 TRUSTED_PROXIES='*' MARKET_SOURCE=snapshot
    export APP_BIND=127.0.0.1 EDGE_HTTP_PORT=80 EDGE_HTTPS_PORT=443 COMPOSE_PROFILES=edge
    # Пустой порт в адресе перенаправления: стандартный 443 в адресе не пишется.
    export EDGE_URL_PORT=
    # Самоподписанный сертификат создаётся от имени запустившего пользователя (удаляется без sudo).
    if command -v id >/dev/null 2>&1; then
      HOST_UID="$(id -u)"
      HOST_GID="$(id -g)"
      export HOST_UID HOST_GID
    fi
    export EDGE_SERVER_NAME="${domain:-localhost}"
    if [ "$open_registration" = "1" ]; then export REGISTRATION_OPEN=1; fi
    if [ "$no_demo" = "1" ]; then export SEED_DEMO=0 DEMO_TOOLS=0; fi
    "$@"
  )
}

certificate_files_exist() {
  [ -s "deploy/certs/${domain}/fullchain.pem" ] && [ -s "deploy/certs/${domain}/privkey.pem" ]
}

print_certbot_help() {
  cat >&2 <<TEXT
Нет сертификата для ${domain}: ожидаются файлы deploy/certs/${domain}/fullchain.pem и privkey.pem.

Выпустить настоящий сертификат Let's Encrypt (один раз; домен должен указывать на этот сервер,
порт 80 свободен и открыт):

  sudo certbot certonly --standalone -d ${domain}
  mkdir -p deploy/certs/${domain}
  sudo cp -L /etc/letsencrypt/live/${domain}/fullchain.pem /etc/letsencrypt/live/${domain}/privkey.pem deploy/certs/${domain}/
  sudo chown -R 101:101 deploy/certs/${domain}
  sudo chmod 600 deploy/certs/${domain}/privkey.pem

Продление повторяет эти команды. Затем снова: ./deploy.sh ${domain}

Проверить сервер до выпуска можно с самоподписанным сертификатом (браузер предупредит о нём):

  ./deploy.sh ${domain} --self-signed
TEXT
}

wait_ready() {
  local port waited=0
  port="$(app_port)"
  printf 'Жду, пока сервер будет готов'
  until curl --silent --fail --max-time 3 "http://127.0.0.1:${port}/ready" >/dev/null 2>&1; do
    waited=$((waited + 3))
    if [ "$waited" -ge 240 ]; then
      printf '\n'
      docker compose --profile edge logs --tail 40 server >&2 || true
      fail "сервер не стал готов за 4 минуты. Журнал выше; полный: ./deploy.sh logs"
    fi
    printf '.'
    sleep 3
  done
  printf ' готово\n'
  waited=0
  printf 'Жду nginx'
  until curl --silent --fail --insecure --max-time 3 "https://127.0.0.1:443/ready" >/dev/null 2>&1; do
    waited=$((waited + 3))
    if [ "$waited" -ge 90 ]; then
      printf '\n'
      docker compose --profile edge logs --tail 40 edge edge-certs >&2 || true
      fail "nginx не стал готов за 90 секунд. Журнал выше; полный: ./deploy.sh logs"
    fi
    printf '.'
    sleep 3
  done
  printf ' готово\n'
}

banner() {
  cat <<TEXT

  Сайт:     https://${domain}

  Войти можно демо-учётными записями (пароль у всех: example-demo-password):
    клиент (предприниматель)  anna@example.ru
    кредитный специалист      credit@example.ru
    поддержка                 support@example.ru
  Тестовые ИНН для компании: 7701000019 (хорошая история), 7701000058 (новая, без истории).

  Остановить: ./deploy.sh stop     Журнал: ./deploy.sh logs     Состояние: ./deploy.sh status
TEXT
  if [ "$no_demo" = "1" ]; then
    say "  Демо-записи отключены (--no-demo): войти можно только зарегистрировавшись как клиент."
  else
    say "  Внимание: демо-пароли публичные. Поддержка и кредитный специалист доступны любому, кто знает пароль,"
    say "  включая кнопку «сброс демонстрации». Данные на сервере только синтетические, настоящих не вносите."
    say "  Стереть все данные сервера: ./deploy.sh stop, затем docker compose --profile edge down -v и снова ./deploy.sh ${domain}"
  fi
  if [ "$open_registration" = "0" ]; then
    say "  Регистрация закрыта; открыть: ./deploy.sh ${domain} --open-registration"
  fi
  if [ "$certificate_created" = "1" ]; then
    say "  Сертификат: самоподписанный, создан сейчас в deploy/certs/${domain}. Браузер предупредит о нём, продолжите вручную."
    say "  Перевыпустить: rm -r deploy/certs/${domain} и снова ./deploy.sh ${domain} --self-signed"
  else
    say "  Сертификат из deploy/certs/${domain}"
  fi
}

do_start() {
  check_docker
  if ! certificate_files_exist; then
    if [ "$self_signed" = "0" ]; then
      print_certbot_help
      exit 1
    fi
    say "Создаю самоподписанный сертификат для ${domain}..."
    mkdir -p deploy/certs
    with_server_values docker compose --profile edge run --rm --no-deps edge-certs \
      || fail "не удалось создать сертификат."
    certificate_files_exist || fail "сертификат не появился в deploy/certs/${domain}/. Если там остались пустые или одиночные файлы: sudo rm -r deploy/certs/${domain} и повторите."
    certificate_created=1
  fi
  prepare_env
  say "Запускаю сервер ${domain} (первый раз соберёт образы, это займёт несколько минут)..."
  if ! with_server_values docker compose up --build -d; then
    say "Сборка не удалась (возможно, нет сети). Пробую запустить уже собранные образы..."
    with_server_values docker compose up -d \
      || fail "не удалось запустить. Проверьте интернет, Docker и порты 80 и 443, затем повторите ./deploy.sh ${domain}"
  fi
  wait_ready
  banner
}

case "$command_name" in
  start)
    do_start
    ;;
  stop)
    check_docker
    docker compose --profile edge down
    say "Остановлено. Данные сохранены; запустить снова: ./deploy.sh <домен>"
    ;;
  logs)
    check_docker
    docker compose --profile edge logs -f --tail 100 server edge
    ;;
  status)
    check_docker
    docker compose --profile edge ps
    if curl --silent --fail --insecure --max-time 3 "https://127.0.0.1:443/ready" >/dev/null 2>&1; then
      say "Сервер готов (nginx отвечает на порту 443)."
    else
      say "Сервер не отвечает. Запустить: ./deploy.sh <домен>"
    fi
    ;;
esac
