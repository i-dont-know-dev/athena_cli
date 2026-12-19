@echo off
rem Athena: запуск в один клик для Windows.
rem Если рядом есть .venv - используем его python, иначе системный.
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" run.py %*
) else (
    python run.py %*
)
if errorlevel 1 (
    echo.
    echo Athena завершилась с ошибкой. Проверьте, что установлен Python 3.11+ и зависимости:
    echo   pip install -r requirements.txt
    pause
)
endlocal
