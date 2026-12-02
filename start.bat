@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

title Auto-Avito — Сканер одежды и обуви Avito

echo ============================================================
echo   Auto-Avito: проверка окружения и запуск...
echo ============================================================

where python >nul 2>nul
if %errorlevel% neq 0 (
    where py >nul 2>nul
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Python не найден! Установите Python 3.10+ с python.org и поставьте галочку "Add Python to PATH".
        pause
        exit /b 1
    )
    set PY_CMD=py -3
) else (
    set PY_CMD=python
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Создаём виртуальное окружение .venv...
    %PY_CMD% -m venv .venv
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось создать виртуальное окружение.
        pause
        exit /b 1
    )
)

echo [2/2] Проверяем зависимости (тихий режим)...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if %errorlevel% neq 0 (
    echo [ПРЕДУПРЕЖДЕНИЕ] Повторная установка зависимостей с выводом лога...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
)

set PYTHONUTF8=1
set AUTO_OPEN_BROWSER=1

".venv\Scripts\python.exe" run.py
if %errorlevel% neq 0 (
    echo.
    echo [ОШИБКА] Приложение завершилось с ошибкой.
    pause
)
