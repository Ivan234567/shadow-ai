# Backend v2 — этапы 2–4 (готово к интерфейсному срезу)

Новые функции живут в `src/shadow_ai/features/` и доступны через `/api/v2/...`.
Старый дашборд и старые `/api/playbooks`, `/api/runs` пока не переведены на них;
это следующий интерфейсный срез.

## Данные

- `web/data/providers.json` — профили провайдеров и роли (без ключей).
- `web/data/provider-secrets.json` — ключи, зашифрованные Windows DPAPI.
- `web/data/v2/playbooks/<id>.json` — структурированный регламент и все версии.
- `web/data/v2/runs/<run_id>/run.json` — прогон, шаги, подтверждения.
- `web/data/v2/runs/<run_id>/evidence/` — кадры до/после шага.
- `web/data/v2/runs/<run_id>/playbook.txt` — подставленный текст для AgentR2.

## Этап 2: модели

`GET /api/providers` — профили, роли, `capabilities`, fallback-цепочки, `has_key` (без ключей).

`POST /api/providers/role` — `{role, provider_id, model, fallbacks?: [{provider_id, model}]}`.
Если `fallbacks` не передан при старом вызове, сохранённая цепочка не стирается.
При ошибке основной модели `ProviderService.complete()` пробует fallback по порядку.

`model_capabilities(kind, model)` — подсказки `text` / `vision` / `reasoning`.
Они не блокируют выбор роли; интерфейс должен показывать предупреждение для vision на текстовой модели.

Роль `vision` используется старыми генерацией playbook и запуском AgentR2.

## Этап 3: структурированные playbooks

`POST /api/v2/recordings/<id>/playbook` — `{title?}` → синхронно генерирует playbook.
Цепочка: точная запись → жесты → vision-описание шагов → planner-группировка → checker-проверка.
Если LLM возвращает невалидный JSON, остаётся детерминированная структура шагов.

`GET /api/v2/playbooks`, `GET /api/v2/playbooks/<id>`.

`POST /api/v2/playbooks/<id>/versions` — ручная новая версия (тело — content или `{content, note}`).
Версия не создаётся, если канонический content не изменился.
`POST /api/v2/playbooks/<id>/status` — `{status: draft|published|archived}`.
`POST /api/v2/playbooks/<id>/render` — `{version_id?, values?}` → подставленные шаги.
`GET /api/v2/playbooks/<id>/diff?from=<version_id>&to=<version_id>` — unified diff.

Content версии: `goal`, `steps`, `parameters` (name/description/default), `defaults`.
Шаг: `id`, `title`, `instruction`, `expected`, `actions`, `source` (`observation_ids`, `frames`).
Параметры — плейсхолдеры `{имя}`; извлекаются из goal/шагов.

## Этап 4: новые прогоны и безопасность

`POST /api/v2/playbooks/<id>/run` — `{version_id?, params?, max_steps?, timeout_seconds?}` →
создаёт прогон и запускает `web/runners/execute_v2.py` отдельным процессом.

`GET /api/v2/runs`, `GET /api/v2/runs/<id>` — список/детали со шагами и подтверждениями.
`POST /api/v2/runs/<id>/stop` — запросить Stop; `POST /api/v2/stop` — глобальный Stop всех активных.
`POST /api/v2/runs/<id>/confirm` — `{request_id, approved: true|false}`.
`GET /api/v2/runs/<id>/evidence/<name>` — кадр шага.

Статусы: `starting → running → done | failed | stopped | limit | timeout | denied`.
Подтверждение переводит `running` в `awaiting_confirmation`; экран должен показать
`confirmations` с `pending` и дать кнопки, но не автоответ из модели.

Политика сейчас (локальная, до dispatch): подтверждение требуется для
`hot_key` с Win/Alt+F4/Ctrl+Alt+Del/Ctrl+Shift+Esc, `press_key=Delete`,
подозрительных shell/registry-команд в `type` и неизвестных типов действий.
Все остальные действия разрешены. Политика — в `features/runs/safety.py`.

Одновременно допускается один новый прогон; он конфликтует со старой записью/запуском.
Timeout проверяется на границах действий и в прерываемых паузах; Stop-файл проверяется там же.
Перед выполнением и после него сохраняются кадры до/после; `screen_changed` — сравнение хешей.
Outcome по-прежнему даёт старый AgentR2; `run_steps` пишутся в новом `run.json`.

## Ограничения следующего среза

- В старом UI ещё нет экранов новых playbooks, runs, подтверждений и fallback-цепочек.
- Модели planner/checker используются в генерации структуры, но старый AgentR2 исполняет
  регламент через роль vision.
- Автоматическая проверка «цель достигнута по ОС» пока ограничена outcome/скриншотами AgentR2.
- Установщик, Windows CI и e2e с реальными действиями — этап 6.
