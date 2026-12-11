# Подключение DeepSeek API к Shadow AI (Record-and-Run)

Коротко: Record-and-Run уже умеет работать с любым OpenAI-совместимым API — добавлен провайдер `deepseek`, работающий через тот же `BaseLLM`. Всё, что нужно, — ключ и три строки в `configs/config.yaml`.

**Важно про модель.** Пайплайну нужен **зрение** (VLM): он отправляет скриншоты в `Instructor`, `AgentR2` и `Grounder`. У DeepSeek изображения принимает только `deepseek-flash`; `deepseek-v4-pro` текстовый — с ним запись и генерация playbook сломаются на первом же скриншоте.

| Параметр | Значение |
|---|---|
| Base URL (OpenAI-формат) | `https://api.deepseek.com` |
| Модель | `deepseek-flash` (V4.1-Flash, контекст 1M, изображения ✓) |
| Ключ | `DEEPSEEK_API_KEY` или `model.api_key` в конфиге |
| Лимит картинки | ~1024 токена на изображение (авто-ресайз до ~1300×1300), до 600 картинок в запросе |
| Форматы | JPEG / PNG / GIF / WebP (определяется по содержимому, не по MIME) |

---

## 1. Ключ

1. Создать ключ: <https://platform.deepseek.com/api_keys>.
2. Положить в переменную окружения (постоянно, для новой сессии терминала):

```powershell
setx DEEPSEEK_API_KEY "sk-..."     # один раз; открой новый терминал после этого
```

или только для текущего окна:

```powershell
$env:DEEPSEEK_API_KEY = "sk-..."
```

Проверка, что переменная видна процессу:

```powershell
if ($env:DEEPSEEK_API_KEY) { "key is set" } else { "key is missing" }
```

> На этой машине ключ уже прописан в пользовательскую переменную окружения (`setx`, 2026-12-11) и проверен живым запросом — повторять шаг 1 не нужно. Новые терминалы подхватят его автоматически, текущее окно PowerShell — только после перезапуска.

Ключ **не нужно** вписывать в конфиг, если задана переменная: `api_key: null` означает «взять из окружения». Если ключ всё же пишется в `configs/config.yaml`, помните, что файл лежит на диске открытым текстом (в `.gitignore` он есть, в репозиторий не попадёт).

## 2. Конфиг

```powershell
cd shadow\vendor\record-and-run
Copy-Item configs\config.template.yaml configs\config.yaml
```

Активный блок в шаблоне уже DeepSeek:

```yaml
model:
  provider: deepseek
  model_name: deepseek-flash
  api_base: https://api.deepseek.com   # можно опустить, это дефолт
  api_key: null                        # null = читать DEEPSEEK_API_KEY
  thinking: false
```

`thinking: false` — не прихоть. Режим размышлений у DeepSeek включён по умолчанию, а `Grounder` просит `max_completion_tokens=100`: в режиме размышлений весь лимит уйдёт в цепочку рассуждений, а `content` вернётся пустым. Если хотите включить мышление для более умного планирования шагов, ставьте `thinking: true` и `reasoning_effort: high` и проверяйте, что координаты всё ещё находятся (наш клиент предупредит `[WARN] ... reasoning_content without content`).

## 3. Установка окружения (без conda)

`install.bat` из upstream требует Miniconda — она нам не нужна, достаточно venv.

```powershell
# из корня shadow\
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e vendor\record-and-run
```

`install.bat` создаёт окружение `recordnrun` ровно с теми же зависимостями; если conda уже стоит, можно пользоваться им (`run.bat` активирует её).

## 4. Проверка подключения

```powershell
.\.venv\Scripts\python.exe tools\check_llm.py
```

Скрипт делает три запроса, которые повторяют реальные вызовы пайплайна:

1. **текст** — обычный `get_completion`;
2. **малый лимит** — вызов с `max_completion_tokens=32` (так работает `grounder.py`); проверяет маппинг параметра в `max_tokens`;
3. **зрение** — генерирует PNG с надписью `SHADOW-42` и красным кругом, просит прочитать код.

Ожидаемый хвост:

```
[3/3] vision / screenshot understanding ...
      2.4s -> 'SHADOW-42'
usage: {'completion_tokens': 6, 'prompt_tokens': 1103, ...}

RESULT: text + vision OK
```

Если нужен только текстовый путь (например, для генерации playbook без записи), добавьте `--text-only`.

### 4.1. Результат реальной проверки (2026-12-11)

Ключ рабочий, провайдер проверен сквозь `model_loader` → `DeepSeekClient` → API:

```
config:   shadow\vendor\record-and-run\configs\config.yaml
provider: deepseek
model:    deepseek-flash
[INFO] openai SDK not found - using the raw HTTP transport for DeepSeek.

[1/3] text completion ...                    1.8s -> 'OK'
[2/3] small max_completion_tokens call ...   1.3s -> 'yes'
[3/3] vision / screenshot understanding ...  1.4s -> 'SHADOW-42'
usage: {'prompt_tokens': 209, 'completion_tokens': 5, 'total_tokens': 214, ...}

RESULT: text + vision OK
```

Важные наблюдения:

- латентность **1.3–1.8 с** на запрос — быстрее, чем 5–8 с/шаг, заложенные в upstream;
- картинка 640×360 стоит **~199 input-токенов** (лимит 1024 на изображение не достигается), так что один шаг агента — доли цента;
- обе ветки транспорта дают одинаковый результат: если пакет `openai` не установлен, клиент автоматически переключается на сырой HTTPS через `requests` (видно по строке `[INFO] ... raw HTTP transport`);
- отдельный офлайн-тест без сети и без ключа (проверяет форму запроса) — `shadow\tests\test_deepseek_client.py`, 15 проверок, все проходят.

`pip` на этой машине качает пакеты крайне медленно, поэтому проверки выше прогнаны системным Python 3.11 (в нём уже есть `requests`, `pillow`, `pyyaml`): `py -3.11 shadow\tools\check_llm.py`. Для полноценного запуска записи/исполнения всё равно нужен venv с `pynput`, `mss`, `pyautogui`, `opencv-python`, `matplotlib`.

## 5. Запуск

```powershell
cd shadow\vendor\record-and-run
..\..\.venv\Scripts\python.exe -m app.cli
```

В меню: `[6] Configure LLM` → провайдер `deepseek` (мастер сам проверит соединение тестовой картинкой) → `[1] Record New Session` → `[2] Generate Playbook` → `[3] Execute Automation`.

Можно и без интерактивного мастера — он нужен только чтобы перезаписать конфиг.

## 6. Сколько это стоит

Цены `deepseek-flash` за 1M токенов (off-peak / peak; peak — 01:00–04:00 и 06:00–10:00 UTC по будням):

| | off-peak | peak |
|---|---|---|
| input, cache miss | $0.15 | $0.30 |
| input, cache hit | $0.003 | $0.006 |
| output | $0.60 | $1.20 |

Грубая оценка одного шага агента: скриншот ≈ до 1024 input-токенов + промпт с playbook ≈ 2–4K, ещё один вызов на разбор результата (before/after — две картинки). То есть ~5–8K input и сотни output — **доли цента за шаг**, порядка $0.02–0.05 за прогон из 20 шагов. Генерация playbook из 40–50 событий — 40–50 параллельных vision-вызовов, тоже единицы центов.

## 7. Если что-то не так

| Симптом | Причина и что делать |
|---|---|
| `401 Authentication Fails` | неверный/просроченный ключ; проверьте `$env:DEEPSEEK_API_KEY` |
| `402 Insufficient Balance` | пополнить баланс на платформе |
| `ValueError: DeepSeek API key is missing` | ключ не попал в конфиг и в окружение (после `setx` нужен новый терминал) |
| `400 ... unknown field 'max_completion_tokens'` | кто-то обошёл наш клиент и бьёт в API напрямую (LiteLLM-ветка); используйте `provider: deepseek` |
| `content` пустой, `finish_reason=length` | включён `thinking` при малом `max_tokens` — поставьте `thinking: false` |
| Модель «не видит» картинку | используется `deepseek-v4-pro`; замените на `deepseek-flash` |
| `[WARN] the model did not read 'SHADOW-42'` | картинка слишком мелкая/размытая, либо модель ответила иначе; проверьте вручную через `curl` |
| Ошибки координат при кликах | не связано с DeepSeek: масштаб экрана Windows должен быть 100 %, монитор — один |

## 8. Что именно изменено в коде

Патчи перечислены в [`shadow/vendor/PATCHES.md`](PATCHES.md): новый `src/llm/deepseek_client.py`, ветка `elif provider == "deepseek"` в `src/llm/utils.py`, блок в `configs/config.template.yaml`, провайдер в мастере `app/cli.py`. Всё помечено комментарием `[shadow-ai patch]`.
