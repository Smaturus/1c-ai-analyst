# Минимальные права: GitHub, агент и MCP

- **Статус:** действует с 2026-12-06 (TASK-30)
- **Репозиторий:** `Smaturus/1c-ai-analyst`, ветка по умолчанию `main`
- **Связанные решения:** [ADR 0009](adr/0009-mcp-facade.md) (MCP-фасад),
  [ADR 0013](adr/0013-langgraph-hybrid-contract.md) (гибридный агент),
  [ADR 0015](adr/0015-native-tools-audit.md) (аудит шагов)

Документ фиксирует границы прав и способ их проверки. Он не заменяет ADR:
архитектурные решения остаются в `docs/adr/`, здесь — эксплуатационный
security-чеклист.

## 1. Границы задачи

TASK-30 закрывает только два вопроса:

1. `main` нельзя изменить в обход pull request и CI.
2. Права GitHub Actions, агента и MCP-сервера зафиксированы и не расширены.

Сознательно **вне** этой задачи (follow-up): TASK-26 Bandit, TASK-27
pip-audit, TASK-28 Semgrep/CodeQL, TASK-29 secret scanning / push protection /
Dependabot, TASK-31…34 guardrails против prompt injection.

## 2. GitHub: защита `main`

Защита включена **repository ruleset** (не classic branch protection):
ruleset поддерживает 0 required approvals и условие по default branch, поэтому
выбран именно он.

| Настройка | Значение |
|---|---|
| Ruleset | `main-protection`, `enforcement=active`, условие `~DEFAULT_BRANCH` |
| Удаление ветки | запрещено (`deletion`) |
| Force-push | запрещён (`non_fast_forward`) |
| Прямой push | запрещён: только PR (`pull_request`) |
| Required approvals | `0` — PR обязателен, но solo-владелец мержит сам |
| Required status check | `pytest + smoke (Python 3.12)` |
| Устаревшая ветка PR | не блокирует merge (`strict=false`) |
| Bypass | нет: `bypass_actors: []`, `current_user_can_bypass=never` |
| Collaborators | только владелец; deploy keys — 0 |

**Почему 0 approvals.** GitHub запрещает self-approve: при `1` единственный
мейнтейнер не смог бы смёржить собственный PR, а bypass-актор вернул бы
прямой push. Схема «PR + зелёный CI + 0 approvals» не блокирует solo-работу и
при этом не пропускает изменения в обход проверок. Порог повышается, когда
появится второй мейнтейнер.

**Платформенные ограничения.** GitHub по умолчанию включает
`require_extra_approval_for_unattributed_changes`; для solo-репозитория это
риск deadlock, поэтому параметр явно выставлен в `false`. Админ репозитория
может отредактировать или удалить ruleset — это единственный аварийный путь,
и он остаётся видимым в истории ruleset. Пока CI недоступен, merge в `main` заблокирован: это
намеренное поведение, а не дефект.

Проверка:

```bash
gh api repos/Smaturus/1c-ai-analyst/rulesets
gh api repos/Smaturus/1c-ai-analyst/rules/branches/main
gh api repos/Smaturus/1c-ai-analyst/rulesets/28883015
```

`rules/branches/main` должен вернуть четыре правила: `deletion`,
`non_fast_forward`, `pull_request`, `required_status_checks` — с контекстом
`pytest + smoke (Python 3.12)`.

`strict=false` — сознательный компромисс для solo: `main` двигается только
зелёными merge, поэтому обязательное «update branch» на каждый PR не нужно.
Если появятся параллельные PR, порог поднимается до `strict=true`.

## 3. GitHub Actions

| Настройка | Значение | Статус |
|---|---|---|
| `permissions` workflow | `contents: read` (единственное) | подтверждено |
| `default_workflow_permissions` | `read` | подтверждено |
| `can_approve_pull_request_reviews` | `false` | подтверждено |
| Секреты в workflow | не используются | подтверждено |
| `allowed_actions` | `all` | follow-up, не расширяем TASK-30 |
| `sha_pinning_required` | `false` | follow-up |

Правило: `GITHUB_TOKEN` не расширяется «на будущее». Если новому шагу нужен
`write`, это отдельное решение с обоснованием и ревью workflow, а не правка
«заодно».

Проверка:

```bash
gh api repos/Smaturus/1c-ai-analyst/actions/permissions/workflow
gh api repos/Smaturus/1c-ai-analyst/actions/permissions
```

## 4. Матрица прав

| Возможность | Владелец GitHub | `GITHUB_TOKEN` (CI) | Агент (in-process tools) | MCP-инструменты |
|---|---|---|---|---|
| Push в `main` | только через PR | нет | нет | нет |
| Force-push / удаление `main` | нет | нет | нет | нет |
| Merge PR | да, после зелёного CI | нет | нет | нет |
| Чтение витрины | да | да (`contents: read`) | да, через движок | да |
| Загрузка другой витрины | да | нет | нет такого tool | да, только CSV внутри репозитория |
| Запись в 1С / произвольный SQL | только CLI-скрипты с локальными кредами, вне этой поверхности | нет | нет | нет |
| Shell / exec | только терминал человека | нет | нет | нет |
| Исходящая сеть | браузер/`gh` | PyPI и GitHub по шагам workflow; токен — read-only | только LLM-провайдер из конфигурации | нет |
| Аудит вызовов | — | логи Actions | `.mcp_state/audit.jsonl` | `.mcp_state/audit.jsonl` |

Агент и MCP — разные поверхности: у агента 9 инструментов (7 срезов +
`clarify`/`refuse`), у MCP-сервера 12 (те же 7 срезов, 4 инструмента данных и
`returns_alert`). Ни один из них не публикует `execute_dsl`, SQL или запись.

## 5. Чем ограничены агент и MCP (по коду)

- **Агент.** Схемы — из Pydantic-моделей с `extra="forbid"`; разбор ответа
  модели строгий (ровно один вызов из известного списка, аргументы — объект);
  исполнение — только `dispatch_intent`. Инструментов shell/файлов/сети у
  агента нет.
- **MCP.** Каждый tool валидирует параметры теми же Pydantic-моделями.
  `load_dataset` — единственный STATEFUL-инструмент: меняет текущую витрину в
  памяти процесса; сам tool на диск не пишет (журнал аудита сервера — отдельный
  внутренний канал). Путь ограничен корнем репозитория и
  расширением `.csv`; `Path.resolve()` закрывает выход через symlink,
  абсолютные пути чужой ОС отклоняются отдельной проверкой.
- **Фильтры.** `product_filter`/`group_filter` — подстрока с `regex=False`,
  не регулярное выражение и не SQL.
- **Сеть.** `mcp_server.py` не делает сетевых вызовов; единственный канал
  наружу в агенте — настроенный LLM-провайдер.
- **Аудит.** Путь журнала задаётся сервером, не аргументом инструмента;
  полезная нагрузка — белый список полей (ADR 0015).

Проверка по коду:

```bash
git grep -nE "subprocess|os\.system|os\.popen|\bexec\(|\beval\(" -- src
python -c "import asyncio; from onec_analyst.mcp_server import mcp; print(sorted(t.name for t in asyncio.run(mcp.list_tools())))"
python -m pytest tests/test_mcp_server.py tests/test_agent_tools.py -q
```

Первая команда должна не найти совпадений; вторая — вернуть ровно 12 имён без
`execute_dsl`; тесты фиксируют поверхность инструментов и отказы.

## 6. Чеклист верификации TASK-30

- [x] Ruleset активен, `main` не удаляется и не перезаписывается force-push.
- [x] Прямой push запрещён, merge — только через PR.
- [x] Required check — имя текущего CI-job.
- [x] Bypass для админа не выдан (`current_user_can_bypass=never`).
- [x] `GITHUB_TOKEN` — `contents: read`, write-права не добавлены.
- [x] У агента и MCP нет shell/exec, SQL, записи в 1С и произвольного DSL.
- [x] Поверхность MCP не расширена: 12 инструментов, `execute_dsl` отсутствует.
- [x] Существующие тесты MCP/агента не изменены и входят в CI-прогон.

## 7. Откат

- Ruleset: `gh api --method DELETE repos/Smaturus/1c-ai-analyst/rulesets/28883015`
  (id сохраняется здесь, чтобы откат не искали по имени).
- Документ: вернуть предыдущую ревизию `docs/SECURITY-LEAST-PRIVILEGE.md` и
  строку в `docs/INDEX.md` штатным `git revert`/`git checkout`.
