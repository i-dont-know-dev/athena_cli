# Athena — локальный ИИ-агент «мозг + модули» (Python 3.11+, Windows)

Мозг понимает запрос и вызывает модуль; модули (`math` на sympy, `files` в песочнице `workspace/`) считают и возвращают результат. Активная модель — в `data/config.json` или командой `/model <имя>`.
Запуск: `python athena.py` (CLI: `/models`, `/model <имя>`, `/exit`) или `python athena.py -q "реши x+3=11"`.
Бенчмарк: `python bench/run_bench.py` (математика + файлы: процент верных и время).
Тесты: `python -m pytest`; установка: `pip install -r requirements.txt`.
Безопасность: все файловые пути идут через `core.safety.safe_path()` (выход из `workspace/` блокируется), перезапись и удаление — только после `confirm()` (y/n).
