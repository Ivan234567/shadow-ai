# Shadow AI

Локальный SaaS-прототип: показали задачу один раз — агент превращает показ в регламент и выполняет его.

Стек: Python 3.11 (stdlib HTTP-сервер), PostgreSQL, DeepSeek как vision-модель.

## Требования

- Windows 10/11
- Python 3.11 (`py -3.11 --version` должен отвечать)
- Ключ DeepSeek API

## Установка (5 минут)

```powershell
cd C:\Users\<you>\shadow-ai
py -3.11 -m pip install -r requirements.txt
setx DEEPSEEK_API_KEY "sk-..."      # затем открыть новый терминал
```

Проверка модели:

```powershell
py -3.11 tools\check_llm.py
```

Ожидаемый результат: `RESULT: text + vision OK`.

## Запуск

Двойной клик по **`start-web.cmd`** — поднимет сервер и откроет браузер.

Или вручную:

```powershell
py -3.11 web\server.py --port 8765 --auth on
```

Первый запуск: 20–30 секунд (Postgres инициализирует кластер), затем откройте http://127.0.0.1:8765
и зарегистрируйте аккаунт.

## Что где лежит

| Путь | Что |
|---|---|
| `web/server.py` | HTTP-сервер, API, раздача UI |
| `web/static/index.html` | весь интерфейс (без сборки) |
| `web/auth.py` | пользователи, сессии, роли, 2FA |
| `web/db.py` | слой Postgres (автостарт встроенного кластера) |
| `web/playbooks.py` | регламенты, версии, параметры |
| `web/jobqueue.py` | очередь исполнения (один воркер) |
| `web/schedules.py` | расписание запусков |
| `web/runs.py` | прогоны и шаги |
| `web/runners/` | подпроцессы: запись, генерация, исполнение |
| `vendor/record-and-run/` | движок Microsoft Record-and-Run (MIT), без изменений по смыслу |
| `docs/` | разбор upstream, этапы, заметки по auth |

## Данные

- **Postgres**: `%LOCALAPPDATA%\ShadowAI\pgdata` (вне OneDrive — иначе Windows блокирует файлы и кластер падает).
  Порт 5433, DSN пишется в `web/data/db.url`. Внешняя база — переменная `DATABASE_URL`.
- **Артефакты**: `vendor/record-and-run/data/session_*` (скриншоты, playbook, логи прогонов).
- Ни то, ни другое **не** попадает в git — данные личные.

## Тесты

```powershell
# сервер должен быть запущен на отдельной БД, чтобы тесты не портили рабочие данные
$env:DATABASE_URL="postgresql://postgres@127.0.0.1:5433/shadow_test"
py -3.11 web\server.py --port 8766 --auth on

py -3.11 tests\test_auth_api.py --base http://127.0.0.1:8766 --data-dir vendor\record-and-run\data
py -3.11 tests\test_rbac_2fa.py --base http://127.0.0.1:8766
py -3.11 tests\test_stage0.py   --base http://127.0.0.1:8766 --data-dir vendor\record-and-run\data
py -3.11 tests\test_stage2.py   --base http://127.0.0.1:8766
$env:DATABASE_URL="postgresql://postgres@127.0.0.1:5433/shadow_queue_test"
py -3.11 tests\test_queue_worker.py
```

Создать тестовые базы:

```powershell
py -3.11 -c "import psycopg; c=psycopg.connect('postgresql://postgres@127.0.0.1:5433/postgres', autocommit=True); [c.execute(f'CREATE DATABASE {n}') for n in ['shadow_test','shadow_queue_test'] if not c.execute('select 1 from pg_database where datname=%s',(n,)).fetchone()]"
```

## Важно при работе

- **Не убивайте сервер жёстко** (диспетчер задач, `taskkill /F`) — Postgres — дочерний процесс. Закрывайте окно или `Ctrl+C`, тогда кластер остановится корректно.
- Масштаб экрана Windows — 100 %, один монитор: иначе координаты кликов уедут.
- Демонстрацию записывать латиницей: `pyautogui` не умеет кириллицу.
- Каталог данных Postgres нельзя держать в OneDrive/облачной синхронизации.

## Статус

| Этап | Что | Состояние |
|---|---|---|
| 0 | гигиена данных: поиск, экспорт, архив, журнал | готово |
| 1 | прогоны в БД, таймлайн шагов, цель-шаблон | готово |
| 2 | регламенты, версии, параметры, очередь, расписание | готово |
| 3 | надёжность: guardrails, UI Automation, replay-тесты | впереди |
