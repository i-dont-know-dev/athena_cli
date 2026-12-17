# Athena — локальный ИИ-агент «мозг + модули» (Python 3.11+, Windows)

Мозг понимает запрос и вызывает модуль; модули (`math` на sympy, `files` в песочнице `workspace/`) считают и возвращают результат. Активная модель — в `data/config.json` или командой `/model <имя>`.
Запуск: `python run.py` — проверит обновления, при необходимости обновит (с подтверждением) и запустит Athena; `python run.py --auto` — без вопросов; `python run.py -q "реши x+3=11"` — один запрос. Без автообновления: `python athena.py`.
Команды CLI: `/models`, `/model <имя>`, `/exit`. Бенчмарк: `python bench/run_bench.py`. Тесты: `python -m pytest`; установка: `pip install -r requirements.txt`.
Автообновление (`core/updater.py`): репозиторий и ветка задаются в `data/config.json` (`"update": {"repo", "branch"}`), текущая версия — в `data/version.json`. Защищены `data/`, `workspace/`, `.venv/`, `.git/` и свои модели в `models/`; бэкапы — в `data/backups/` (последние 3), при падении тестов — откат.
Безопасность: все файловые пути идут через `core.safety.safe_path()` (выход из `workspace/` блокируется), перезапись и удаление — только после `confirm()` (y/n)..
