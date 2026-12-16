@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title Auto-Avito - model for Blind Hunt (Ollama)

rem v5.6: скачать модель для «Слепой охоты» и ИИ-зрения без браузера.
rem Запуск: model.bat             - свой ИИ «Авто-Охотник» (~1,9 ГБ, идёт даже на слабом ПК)
rem         model.bat qwen3-vl:8b  - большая модель (~6 ГБ, нужна видеокарта 8 ГБ или 16 ГБ ОЗУ)
rem То же самое есть в программе: Настройки - ИИ-зрение - «Скачать модель».

set "MODEL=%~1"
if "%MODEL%"=="" set "MODEL=auto-hunter"
set "BASE=qwen3-vl:2b-instruct"
set "PY=.venv\Scripts\python.exe"

set "OLLAMA="
where ollama >nul 2>nul
if not errorlevel 1 set "OLLAMA=ollama"
if not defined OLLAMA if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "OLLAMA=%LOCALAPPDATA%\Programs\Ollama\ollama.exe"
if not defined OLLAMA if exist "%ProgramFiles%\Ollama\ollama.exe" set "OLLAMA=%ProgramFiles%\Ollama\ollama.exe"

if not defined OLLAMA (
  echo.
  echo [!] Ollama не установлена.
  echo     Откроется страница загрузки: установите Ollama и запустите model.bat ещё раз.
  echo     Или в программе: Настройки - ИИ-зрение - «Установить Ollama и скачать модель».
  start "" "https://ollama.com/download"
  echo.
  pause
  exit /b 1
)

rem Сервер Ollama не запущен - запускаем в фоне
"%OLLAMA%" list >nul 2>nul
if errorlevel 1 (
  echo Запускаю Ollama...
  start "Ollama" /min "%OLLAMA%" serve
  timeout /t 5 /nobreak >nul
)

if /i "%MODEL%"=="auto-hunter" goto hunter

echo.
echo Скачиваю модель %MODEL% (3-6 ГБ, прерванное скачивание продолжится с того же места)...
echo.
"%OLLAMA%" pull %MODEL%
if errorlevel 1 goto pull_failed
echo.
echo [OK] Модель %MODEL% скачана.
echo      В программе: Настройки - ИИ-зрение - «Включить эту модель» (или «Скачать модель» включит её сама).
echo.
pause
exit /b 0

:hunter
echo.
echo Свой ИИ «Авто-Охотник»: основа %BASE% (~1,9 ГБ, прерванное скачивание продолжится с того же места)...
echo.
set "MODEL=%BASE%"
"%OLLAMA%" pull %BASE%
if errorlevel 1 goto pull_failed
set "MODEL=auto-hunter"
if not exist "%PY%" goto no_venv
if not exist "data" mkdir "data"
"%PY%" -c "from app import hunt_ai; open(r'data\auto-hunter.Modelfile', 'w', encoding='utf-8').write(hunt_ai.modelfile())"
if errorlevel 1 goto no_venv
echo Собираю «Авто-Охотника» - вшиваю знания о брендах и ценах (пара секунд)...
"%OLLAMA%" create auto-hunter -f "data\auto-hunter.Modelfile"
if errorlevel 1 goto pull_failed
"%PY%" -c "from app import hunt_ai, settings; settings.save_settings({'hunter_model_sig': hunt_ai.model_signature()})" >nul 2>nul
echo.
echo [OK] «Авто-Охотник» готов.
echo      В программе: Настройки - ИИ-зрение - выберите «Авто-Охотник» и нажмите «Включить эту модель».
echo.
pause
exit /b 0

:no_venv
echo.
echo [i] Основа %BASE% скачана. Чтобы собрать «Авто-Охотника», один раз запустите start.bat,
echo     затем в программе: Настройки - ИИ-зрение - «Скачать модель» - это займёт пару секунд.
echo.
pause
exit /b 0

:pull_failed
echo.
echo [!] Не удалось подготовить %MODEL%. Проверьте интернет и название модели, затем повторите.
pause
exit /b 1
