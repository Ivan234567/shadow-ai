# vendor/ — сторонний код

Здесь лежит код, который мы **не пишем сами**, а берём у upstream-проектов.

Правила:
- код в `vendor/` считается **read-only по умолчанию**: свои доработки — в `src/shadow_ai/`;
- если правка в vendor неизбежна, она фиксируется в `PATCHES.md` рядом с этим файлом (что, зачем, какой коммит upstream);
- каждый vendor-пакет обновляется как единое целое, с проверкой запуска после обновления.

## record-and-run

| | |
|---|---|
| Upstream | https://github.com/microsoft/Record-and-Run |
| Ветка | `main` |
| Зафиксированный коммит | `1fb364005c5a83755d860cfc552cb69e8e60f000` («Initial commit», 2026-05-01) |
| Лицензия | MIT (см. `record-and-run/LICENSE`, `NOTICE`) |
| Добавлено | 2026-12-11 |
| Роль в Shadow AI | прототип трёхфазного пайплайна record → generate → execute (основа) |

Что внутри: `src/recorder` (захват ввода и скриншотов), `src/instructor` (LLM-описание событий, playbook, CLI-инструкция), `src/actor` (агент исполнения, grounder, действия), `app/cli.py` (интерактивный CLI), `install.bat` / `run.bat` (conda-окружение `recordnrun`, Python 3.10).

Подробный разбор: [`../docs/ANALYSIS-Record-and-Run.md`](../docs/ANALYSIS-Record-and-Run.md).

### Как обновиться до свежего upstream

```powershell
# в этом окружении git по умолчанию падает на schannel — нужен openssl-бэкенд
cd shadow\vendor\record-and-run
git -c http.sslBackend=openssl fetch origin main
git -c http.sslBackend=openssl log --oneline HEAD..origin/main   # что нового
git -c http.sslBackend=openssl merge --ff-only origin/main
```

После обновления: обновить коммит в таблице выше и прогнать сквозной сценарий из `docs/ANALYSIS-Record-and-Run.md` (раздел 6.3, M0).
