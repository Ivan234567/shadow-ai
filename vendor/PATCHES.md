# PATCHES.md — отличия vendor-копии от upstream

База: `microsoft/Record-and-Run`, ветка `main`, коммит `1fb364005c5a83755d860cfc552cb69e8e60f000`.

Все правки ниже — **аддитивные** (новый файл + новые ветки `elif` + новый блок в шаблоне конфига), поэтому при обновлении upstream их достаточно перенести заново, конфликтов в логике нет. Каждая правка помечена в коде комментарием `[shadow-ai patch]`.

## Патч 1 — провайдер DeepSeek (2026-12-11)

**Зачем:** upstream умеет только `azure` / `openai` / `anthropic`. Наш основной провайдер — DeepSeek (`deepseek-flash`, поддерживает изображения).

| Файл | Тип | Что сделано |
|---|---|---|
| `src/llm/deepseek_client.py` | новый | `DeepSeekClient(BaseLLM)`: OpenAI SDK с `base_url=https://api.deepseek.com` **или** сырой HTTPS через `requests`, если SDK не установлен; маппинг `max_completion_tokens → max_tokens`; `thinking` через `extra_body`; ключ из конфига или `DEEPSEEK_API_KEY`; `last_usage` для контроля расхода токенов |
| `src/llm/utils.py` | изменён | ветка `elif provider == "deepseek"` + **ленивые импорты** `litellm` / `azure-identity` (тяжёлые зависимости нужны только для своих провайдеров) |
| `configs/config.template.yaml` | изменён | блок DeepSeek сделан активным примером, Azure-блок закомментирован |
| `app/cli.py` | изменён | в мастер настройки LLM добавлен провайдер `deepseek` (модель, base URL, ключ вводом без эха) |

**Проверка:** `shadow/.venv/Scripts/python.exe shadow/tools/check_llm.py` (скрипт лежит вне vendor).

**Откат:** удалить `src/llm/deepseek_client.py`, убрать блоки с комментарием `[shadow-ai patch]`; остальное поведение upstream не меняется.

## Как переносить при обновлении upstream

```powershell
cd shadow\vendor\record-and-run
git -c http.sslBackend=openssl fetch origin main
git -c http.sslBackend=openssl diff --stat HEAD origin/main   # что изменилось у них
git -c http.sslBackend=openssl stash push -m "shadow patches" # наши правки в сторону
git -c http.sslBackend=openssl merge --ff-only origin/main
git -c http.sslBackend=openssl stash pop                      # вернуть патчи, разрешить конфликты
```

Если upstream сам добавит `deepseek` в `utils.py` — предпочесть их реализацию, а наш `deepseek_client.py` удалить (в нём нет ничего уникального, кроме маппинга `max_completion_tokens` — проверить, что он там есть).
