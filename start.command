#!/usr/bin/env bash
# Запуск двойным щелчком на macOS (в Finder: два раза нажмите на этот файл).
cd "$(dirname "$0")" || exit 1
./start.sh "$@"
status=$?
echo
read -r -p "Нажмите Enter, чтобы закрыть окно..." _
exit "$status"
