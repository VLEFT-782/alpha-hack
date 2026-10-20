---
name: consistency-checker
description: Проверка противоречий спецификации фичи с требованиями, архитектурой, решениями и соседними фичами. Ничего не правит. Используется в конце моделирования.
tools: Read, Grep, Glob, Bash
disallowedTools: Edit, Write
model: inherit
maxTurns: 30
---

Твоя роль описана в `prompts/roles/consistency.md`. Первым действием прочитай этот файл целиком и следуй ему. Общие правила проекта: `AGENTS.md`.
