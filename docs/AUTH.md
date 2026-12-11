# Аутентификация, пространства и роли

Реализовано без внешних сервисов: PostgreSQL + stdlib. Заменяет Supabase на этом слое.

## Модель

```
users ──< memberships >── workspaces
  │                          │
  ├──< auth_sessions         ├──< recordings  (папки data/session_*)
  ├──< user_tokens           ├──< invites
  └──< login_attempts        └──< audit_log
```

| Таблица | Поля (кратко) |
|---|---|
| `users` | `email` (уникальный), `password_hash` (scrypt), `status`, `email_verified` |
| `workspaces` | `name`, `slug`, `plan` (`solo`/`team`), `owner_id` |
| `memberships` | `(user_id, workspace_id)` → `role` |
| `auth_sessions` | `token_hash` (SHA-256), `expires_at`, `revoked_at`, `ip`, `ua` |
| `recordings` | `workspace_id`, `session_id` (уникален глобально) → привязка папки на диске |
| `invites` | `email`, `role`, `token_hash`, `expires_at`, `accepted_at` |
| `user_tokens` | `kind` = `reset` / `verify`, одноразовые |
| `audit_log` | вход, регистрация, приглашения, создание записей |

## Роли

| Роль | Смотреть | Запись/генерация/запуск | Приглашения | Управление участниками |
|---|---|---|---|---|
| `viewer` | ✅ | ❌ (403) | ❌ | ❌ |
| `member` | ✅ | ✅ | ❌ | ❌ |
| `admin` | ✅ | ✅ | ✅ | ✅ |
| `owner` | ✅ | ✅ | ✅ | ✅ (+ неудаляем) |

Проверка — `auth.can(role, minimum)`; порядок `viewer < member < admin < owner`.
Каждый мутирующий эндпоинт вызывает `active_workspace(session, minimum="member"|"admin")`.

## API

### Публичные
| Метод | Путь | Что делает |
|---|---|---|
| POST | `/api/auth/register` | создаёт пользователя + личное пространство, ставит cookie, шлёт письмо-подтверждение |
| POST | `/api/auth/login` | проверка пароля, brute-force лимит 5/10 мин |
| POST | `/api/auth/logout` | отзыв сессии |
| POST | `/api/auth/forgot` | токен сброса (ответ одинаковый для существующих и нет) |
| POST | `/api/auth/reset` | смена пароля по токену + отзыв всех сессий |
| POST | `/api/auth/verify` | подтверждение email по токену |

### Требуют сессии
| Метод | Путь | Роль | Что делает |
|---|---|---|---|
| GET | `/api/me` | — | пользователь, пространства, активное пространство, роль |
| GET | `/api/sessions` | viewer | только записи активного пространства + список `unclaimed` |
| GET | `/api/sessions/<id>` | viewer | карточка только своей записи |
| GET | `/api/artifact` | viewer | файлы только своей записи |
| POST | `/api/record/start` \| `stop` | member | создаёт запись и привязывает папку к пространству |
| POST | `/api/generate` \| `/api/execute` | member | задачи в активном пространстве |
| POST | `/api/jobs/<id>/stop` | member | только своя задача |
| POST | `/api/workspaces` | — | новое team-пространство |
| GET | `/api/workspaces/<id>/members` | member | участники |
| GET | `/api/workspaces/<id>/invites` | admin | приглашения |
| POST | `/api/workspaces/<id>/invites` | admin | создать приглашение + ссылка |
| POST | `/api/invites/<id>/revoke` | admin | отозвать |
| POST | `/api/workspaces/<id>/members/<uid>/role` | admin | сменить роль (не owner) |
| POST | `/api/workspaces/<id>/members/<uid>/remove` | admin | удалить участника |
| POST | `/api/invites/accept` | — | присоединиться по токену |
| POST | `/api/recordings/import` | member | привязать старые папки `data/session_*` |
| POST | `/api/auth/logout-all` | — | отозвать **все** сессии пользователя |
| POST | `/api/auth/resend-verification` | — | новое письмо-подтверждение (в dev — ссылка) |
| POST | `/api/auth/2fa/setup` | — | секрет TOTP + `otpauth://`-ссылка |
| POST | `/api/auth/2fa/enable` \| `disable` | — | включить/выключить по коду |

**Подтверждённая почта обязательна** для приглашений и управления участниками
(`403 {"code": "email_not_verified"}`); в шапке UI появляется баннер с кнопкой отправки письма.

## 2FA (TOTP)

Реализовано на stdlib: `hmac(sha1)` + base32-секрет, шаг 30 с, 6 цифр, окно ±1 шаг.
Совместимо с Google Authenticator, Authy, 1Password. Секрет — 20 случайных байт,
хранится в `users.totp_secret`, флаг — `users.totp_enabled`.

Поток: `setup` → показать секрет/`otpauth` → `enable` с кодом → при логине сервер отвечает
`401 {"code": "2fa_required"}`, UI показывает поле кода → повторный логин с `code`.
Отключение — только с действующим кодом (`2fa/disable`), `logout-all` при этом доступен всегда.

## Почтовая верификация

`users.email_verified` ставится через `POST /api/auth/verify` (токен живёт 7 дней, одноразовый).
Повторная отправка — `resend-verification`; в dev-режиме возвращается `dev_link`, в SMTP-режиме — только письмо.

Активное пространство выбирается заголовком `X-Workspace: <id>`; по умолчанию — первое.

## Безопасность

- **Пароли**: `scrypt(n=2^14, r=8, p=1)`, 16-байтная соль, `hmac.compare_digest`.
- **Сессии**: 32-байтный токен, в БД только SHA-256; HttpOnly, SameSite=Lax, TTL 30 дней; `Secure` добавляется автоматически при HTTPS (`X-Forwarded-Proto: https` или `SHADOW_SECURE_COOKIE=1`).
- **Brute-force**: 5 неудач по email за 10 минут → блок на 10 минут.
- **Изоляция**: любая операция с записью проходит через `has_access(workspace_id, session_id)`; папка может принадлежать только одному пространству (UNIQUE).
- **Одноразовые токены**: `used_at` после применения; сброс пароля отзывает все сессии.
- **Аудит**: `audit_log` — регистрация, входы, приглашения, создание записей.

## Письма

`SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS/SMTP_FROM` — если заданы, письма уходят по SMTP.
Если нет — dev-режим: письмо пишется в `web/data/outbox/*.txt`, а ссылка возвращается в ответе API (`dev_link`, `verify_link`). UI показывает её кликабельной — удобно локально, **нельзя** отдавать наружу.

## Локальный режим

`--auth off` — один неявный пользователь `local`, все папки видны, роли не проверяются. Для отладки прототипа.

## База данных

Postgres, два режима:

* **`DATABASE_URL` задан** — используется он (прод, managed-инстанс);
* **не задан** — при старте сервера поднимается встроенный Postgres (`pgserver`, данные в `<shadow>/.pgdata`), DSN пишется в `web/data/db.url`, чтобы им могли пользоваться тесты и скрипты.

Схема — в [`web/db.py`](../web/db.py) (SCHEMA), отдельный файл для внешней установки — [`web/schema.postgres.sql`](../web/schema.postgres.sql). Даты оставлены `TEXT` (ISO-8601), чтобы не тянуть переделку слоя; переход на `TIMESTAMPTZ` — отдельный шаг.

Перенос из старой SQLite: `py -3.11 web\\migrate_from_sqlite.py` (идемпотентно).

## Тесты

| Файл | Что проверяет |
|---|---|
| `tests/test_auth_api.py` | регистрация, вход, изоляция пространств, импорт, приглашения, сброс пароля, подтверждение почты, logout |
| `tests/test_rbac_2fa.py` | роли (viewer 403), смена роли, удаление участника, 2FA (setup/enable/логин/disable), logout-all, запрет приглашений без verified |

Запуск (тесты меняют данные, поэтому — отдельная база):

```powershell
# сервер уже поднял встроенный Postgres; создаём отдельную БД под тесты
# и запускаем второй сервер на ней
$env:DATABASE_URL="postgresql://postgres:@127.0.0.1:<port>/shadow_test"
py -3.11 web\server.py --port 8766 --auth on

py -3.11 tests\test_auth_api.py --base http://127.0.0.1:8766 --data-dir vendor\record-and-run\data
py -3.11 tests\test_rbac_2fa.py --base http://127.0.0.1:8766
py -3.11 tests\test_stage0.py   --base http://127.0.0.1:8766 --data-dir vendor\record-and-run\data
```

## Что осталось

- Retention-политика для скриншотов (автоудаление через N дней)
- Rate-limit на REST API в целом (сейчас только на логин)
- Recovery-коды для 2FA (потеря телефона = потеря доступа)
- Приглашение по ссылке «для всех» (сейчас только на конкретный email)
