# Athena — локальный ИИ-агент «мозг + модули» (Python 3.11+, Windows)
Мозг понимает запрос и вызывает модуль: `math` (sympy), `files` (песочница `workspace/`). Активная модель — в `data/config.json` или командой `/model <имя>`.
Запуск: `python run.py` (проверит обновления и запустит Athena), `python run.py --auto` (без вопросов), `python run.py -q "реши x+3=11"`; без автообновления — `python athena.py`.
Команды CLI: `/models`, `/model <имя>`, `/exit`. Бенчмарк: `python bench/run_bench.py`. Тесты: `python -m pytest`; установка: `pip install -r requirements.txt`.
Безопасность: все пути идут через `core.safety.safe_path()` (выход из `workspace/` блокируется), перезапись и удаление — после `confirm()` (y/n); автообновление — `core/updater.py`, версия в `data/version.json`, лог в `data/logs/athena.log`.asssss
