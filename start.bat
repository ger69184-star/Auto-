@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

title Auto-Avito 2.0 — Комбайн ресейлера одежды и обуви

where python >nul 2>nul
if %errorlevel% neq 0 (
    where py >nul 2>nul
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Python не найден!
        echo Скачайте Python 3.11+ с https://www.python.org/downloads/
        echo При установке обязательно поставьте галочку "Add Python to PATH".
        pause
        exit /b 1
    )
    set PY_CMD=py -3
) else (
    set PY_CMD=python
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Первый запуск: создаём виртуальное окружение .venv...
    %PY_CMD% -m venv .venv
    if %errorlevel% neq 0 (
        echo [ОШИБКА] Не удалось создать .venv.
        pause
        exit /b 1
    )
)

fc /b "requirements.txt" ".venv\deps.stamp" >nul 2>nul
if %errorlevel% neq 0 (
    echo [2/2] Устанавливаем / обновляем библиотеки...
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
    if %errorlevel% equ 0 (
        copy /y "requirements.txt" ".venv\deps.stamp" >nul
    ) else (
        echo [ПОВТОР] Установка библиотек с подробным логом...
        ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
        if %errorlevel% equ 0 copy /y "requirements.txt" ".venv\deps.stamp" >nul
    )
)

set PYTHONUTF8=1
set AUTO_OPEN_BROWSER=1

".venv\Scripts\python.exe" run.py
if %errorlevel% neq 0 (
    echo.
    echo [ОШИБКА] Сервер остановился с кодом %errorlevel%.
    pause
)
