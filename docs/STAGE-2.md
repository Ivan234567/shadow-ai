# Этап 2 — регламент как актив

Сделано: регламент больше не «файл в папке сессии», а объект с версиями, параметрами, расписанием и очередью.

## Модель

```
playbooks (id, workspace_id, name, description, tags, status, created_by, updated_at, archived_at)
playbook_versions (id, playbook_id, version, content, goal, params, source_session_id, note)
job_queue (id, workspace_id, session_id, playbook_id, playbook_version_id, params,
           status, priority, source, run_id, job_id, error)
schedules (id, workspace_id, playbook_id, kind, at_time, weekday, params, enabled, next_run_at)
runs.playbook_id / playbook_version_id / params   — какая версия и с какими параметрами исполнялась
```

## Регламенты

- создаются **автоматически** после генерации playbook (`sync_from_session`) и вручную из карточки сессии;
- если текст не изменился — новая версия не создаётся (сравнение по содержимому);
- версии нумеруются, у каждой есть источник (сессия), комментарий и автор;
- diff двух версий — на сервере (`difflib`), в UI выбираются два «пилюлями»;
- статусы `черновик / опубликован`.

## Параметры

Плейсхолдеры вида `{месяц}` в тексте и в цели. Сервер извлекает их (`extract_params`), сортирует по частоте,
UI строит форму. При запуске `substitute()` подставляет значения и в регламент, и в цель.

Значения по умолчанию сохраняются в `playbook_versions.params` (кнопка «Запомнить значения»).

Честное ограничение: если LLM напишет в тексте много служебных плейсхолдеров (бывает в adaptation notes),
форма покажет их все. Лечится редактированием текста версии или сохранением нужных значений по умолчанию.

## Очередь

- одна машина — один прогон; воркер берёт задачу через `FOR UPDATE SKIP LOCKED`;
- при занятом воркере `POST /api/execute` и запуск регламента ставят задачу в очередь и возвращают позицию;
- статусы `queued → running → done | failed | cancelled`;
- в шапке UI — индикатор «в очереди: N / выполняется»;
- отмена — только для задач в статусе `queued`.

## Расписание

- `daily` (каждый день в HH:MM), `hourly` (каждый час в :MM), `weekly` (день недели + HH:MM);
- тик раз в 30 секунд, `next_run_at` пересчитывается после постановки в очередь;
- пауза/удаление, ближайший запуск виден в карточке регламента.

## API

| Метод | Путь |
|---|---|
| GET | `/api/playbooks` |
| POST | `/api/playbooks` |
| GET | `/api/playbooks/<id>` (с версиями, расписаниями, прогонами) |
| POST | `/api/playbooks/<id>/versions` |
| POST | `/api/playbooks/<id>/from-session` |
| POST | `/api/playbooks/<id>/update` (имя, описание, теги, статус) |
| POST | `/api/playbooks/<id>/defaults` (значения параметров) |
| POST | `/api/playbooks/<id>/run` (параметры → прогон или очередь) |
| GET | `/api/playbooks/<id>/diff?from=&to=` |
| GET | `/api/queue`, `/api/queue/<id>/cancel` |
| GET/POST | `/api/playbooks/<id>/schedules`, `/api/schedules/<id>/toggle|delete` |

## Технические решения

- модуль очереди назван `jobqueue.py`, а не `queue.py` — иначе он перекрывает стандартный `queue` и ломает psycopg;
- регламент из сессии не дублируется: `sync_from_session` ищет существующий по `source_session_id`;
- раннер получает подставленный текст через переменные окружения `SHADOW_PLAYBOOK` / `SHADOW_GOAL` — вендорный код агента не тронут;
- Postgres запускается своим `pg_ctl` с логом **вне** каталога данных (внутри Windows блокирует файл и восстановление падает), порт фиксирован — 5433, остановка через `db.stop_embedded()`.

## Тесты

| Файл | Проверки |
|---|---|
| `tests/test_stage2.py` | 19: регламенты, версии, параметры, diff, публикация, расписание, изоляция пространств |
| `tests/test_queue_worker.py` | 14: извлечение/подстановка параметров, арифметика расписаний, воркер с заглушкой раннера, отмена |

## Что осталось

- UI-редактор текста версии (сейчас версия создаётся из сессии или через API);
- полноценный cron-синтаксис (сейчас три понятных режима);
- ограничение числа регламентов по тарифу (появится вместе с биллингом).
