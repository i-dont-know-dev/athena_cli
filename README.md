# Athena — локальный ИИ-агент «мозг + модули» (Python 3.11+, Windows)

Мозг понимает запрос и вызывает модуль; модуль (math на sympy) считает за миллисекунды; мозг строит ответ. Активная модель — в `data/config.json` или командой `/model <имя>`.
Запуск: `python athena.py` (CLI: `/models`, `/model <имя>`, `/exit`) или `python athena.py -q "реши x+3=11"`.
Бенчмарк: `python bench/run_bench.py` (30 вопросов по математике, процент верных и время).
Тесты: `python -m pytest`; установка: `pip install -r requirements.txt`.
Структура: `core/ модули: modules/ скилы: skills/ интерфейс: interface/ песочница: workspace/ бенчмарк: bench/ данные: data/ модели: models/`.
