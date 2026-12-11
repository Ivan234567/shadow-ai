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
