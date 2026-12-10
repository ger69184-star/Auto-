@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

title Auto-Avito 5.5 Any Brand + Any Model + AI Model Download — комбайн ресейлера одежды и обуви

rem v3.5: проверки через "if errorlevel 1" вне скобок — %errorlevel% внутри ( ) раскрывается
rem при разборе блока и давал ложные срабатывания / пропуски ошибок.

set "PY_CMD="
where python >nul 2>nul
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD goto :have_python
where py >nul 2>nul
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD goto :have_python
echo [ОШИБКА] Python не найден!
echo Скачайте Python 3.11+ с https://www.python.org/downloads/
echo При установке обязательно поставьте галочку "Add Python to PATH".
pause
exit /b 1

:have_python
rem Если папку проекта перенесли, старое окружение .venv ломается — пересоздаём его
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
)
if exist ".venv\Scripts\python.exe" if errorlevel 1 (
    echo [!] Виртуальное окружение повреждено — пересоздаю .venv...
    rmdir /s /q ".venv"
)

if exist ".venv\Scripts\python.exe" goto :have_venv
echo [1/2] Первый запуск: создаём виртуальное окружение .venv...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :venv_fail
if not exist ".venv\Scripts\python.exe" goto :venv_fail
goto :have_venv

:venv_fail
echo [ОШИБКА] Не удалось создать .venv.
pause
exit /b 1

:have_venv
fc /b "requirements.txt" ".venv\deps.stamp" >nul 2>nul
if not errorlevel 1 goto :deps_ok
echo [2/2] Устанавливаем / обновляем библиотеки...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt
if not errorlevel 1 goto :deps_stamp
echo [ПОВТОР] Установка библиотек с подробным логом...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [ВНИМАНИЕ] Часть библиотек не установилась — проверьте интернет и запустите start.bat ещё раз.
    goto :deps_ok
)

:deps_stamp
copy /y "requirements.txt" ".venv\deps.stamp" >nul

:deps_ok
set "PYTHONUTF8=1"
set "AUTO_OPEN_BROWSER=1"

".venv\Scripts\python.exe" run.py
if errorlevel 1 (
    echo.
    echo [ОШИБКА] Сервер остановился с ошибкой. Если порт 8000 занят — закройте другое окно Auto-Avito.
    pause
)
endlocal
