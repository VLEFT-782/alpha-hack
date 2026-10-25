@echo off
chcp 65001 >nul
rem Запуск проекта на Windows: два раза нажмите на этот файл. Нужен Docker Desktop (запущенный).
rem Подробности: README.md, раздел "Быстрый старт".
setlocal enabledelayedexpansion
cd /d "%~dp0"

docker compose version >nul 2>&1
if errorlevel 1 (
  echo.
  echo Docker не найден или не запущен.
  echo 1. Скачайте и установите Docker Desktop: https://www.docker.com/products/docker-desktop/
  echo 2. Запустите Docker Desktop и подождите, пока значок в трее перестанет загружаться.
  echo 3. Снова нажмите на start.bat.
  pause
  exit /b 1
)

if /i "%~1"=="stop" (
  docker compose down
  echo Остановлено. Данные сохранены.
  pause
  exit /b 0
)

if not exist .env (
  echo POSTGRES_PASSWORD=%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%%RANDOM%> .env
  echo APP_PORT=18000>> .env
  echo Создан файл .env со случайным паролем базы.
)

echo Запускаю проект. Первый раз соберёт образы, это займёт несколько минут...
docker compose up --build -d
if errorlevel 1 (
  echo.
  echo Не удалось запустить. Проверьте, что Docker Desktop запущен и есть интернет, затем снова нажмите start.bat.
  pause
  exit /b 1
)

echo Жду, пока сервер будет готов...
powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 80 -and -not $ok;$i++){ try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://localhost:18000/ready | Out-Null; $ok=$true } catch { Start-Sleep -Seconds 3 } }; if(-not $ok){ exit 1 }"
if errorlevel 1 (
  echo Сервер не стал готов за 4 минуты. Журнал: docker compose logs server
  pause
  exit /b 1
)

echo.
echo   Сайт: http://localhost:18000
echo   Демо-учётные записи (пароль у всех: example-demo-password):
echo     клиент anna@example.ru, специалист credit@example.ru, поддержка support@example.ru
echo   Остановить: запустите "start.bat stop"
echo.
start "" http://localhost:18000
pause
endlocal
