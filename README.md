# Shadow AI

Автоматизация компьютерных задач по демонстрации: пользователь один раз показывает, как выполняется работа, — Shadow AI превращает показ в повторяемый и адаптируемый регламент и исполняет его.

## Статус

Каркас проекта. Основа — прототип [microsoft/Record-and-Run](https://github.com/microsoft/Record-and-Run) (MIT), подключён как vendored-копия. LLM-провайдер по умолчанию — **DeepSeek** (`deepseek-flash`, текст + изображения).

## Структура

```
shadow/
├─ docs/
│  ├─ ANALYSIS-Record-and-Run.md   # разбор upstream: архитектура, риски, план внедрения
│  └─ SETUP-DEEPSEEK.md            # подключение DeepSeek API (ключ, конфиг, проверка, стоимость)
├─ tools/
│  └─ check_llm.py                 # смоук-тест провайдера: текст, малый max_tokens, зрение
├─ vendor/
│  ├─ README.md                    # правила vendor-кода и порядок обновления upstream
│  ├─ PATCHES.md                   # журнал наших правок в vendor
│  └─ record-and-run/              # upstream как есть (git-клон, ветка main) + патч DeepSeek
└─ (планируется) src/shadow_ai/, api/, tests/, data/
```

План развития и предлагаемая структура слоя `src/shadow_ai/` — в [`docs/ANALYSIS-Record-and-Run.md`](docs/ANALYSIS-Record-and-Run.md), раздел 6.

## Быстрый старт

Windows 10/11, Python 3.11, ключ DeepSeek.

```powershell
# 1. окружение (Miniconda не нужна)
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e vendor\record-and-run

# 2. ключ
setx DEEPSEEK_API_KEY "sk-..."        # затем открыть новый терминал
$env:DEEPSEEK_API_KEY = "sk-..."      # или только для текущего окна

# 3. конфиг
Copy-Item vendor\record-and-run\configs\config.template.yaml vendor\record-and-run\configs\config.yaml

# 4. проверка провайдера
.\.venv\Scripts\python.exe tools\check_llm.py

# 5. запуск
cd vendor\record-and-run
..\..\.venv\Scripts\python.exe -m app.cli
```

В меню: `Record New Session` → `Generate Playbook` → `Execute Automation`. Подробности по DeepSeek — [`docs/SETUP-DEEPSEEK.md`](docs/SETUP-DEEPSEEK.md).

## Лицензии

Код upstream — MIT, Copyright (c) Microsoft Corporation. Тексты `LICENSE` и `NOTICE` сохранены в `vendor/record-and-run/`.

## Десктопная версия

Приложение работает как обычное окно Windows и **не содержит ключа DeepSeek**: все запросы идут через
Shadow Gateway, который держит ключ у вас.

```powershell
# 1. шлюз (ключ только здесь)
$env:DEEPSEEK_API_KEY="sk-..."
py -3.11 gateway\server.py --port 8788

# 2. десктопное окно (из исходников)
py -3.11 desktop.py
```

Настройки шлюза для клиента: `web\data\desktop.json` (или `%LOCALAPPDATA%\ShadowAI\appdata\desktop.json` для exe):

```json
{"gateway_url": "http://127.0.0.1:8788", "client_token": "sk-shadow-..."}
```

### Сборка exe

```powershell
py -3.11 -m PyInstaller packaging\shadow-ai.spec --noconfirm --clean
powershell -ExecutionPolicy Bypass -File packaging\bundle-pg.ps1      # встроенный Postgres
powershell -ExecutionPolicy Bypass -File packaging\create-shortcut.ps1 # ярлык на рабочем столе
```

Результат: `dist\ShadowAI\ShadowAI.exe` (~275 МБ вместе с Postgres и зависимостями).
Данные приложения: `%LOCALAPPDATA%\ShadowAI\appdata` и `%LOCALAPPDATA%\ShadowAI\pgdata`.