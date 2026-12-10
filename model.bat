@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title Auto-Avito - model for Blind Hunt (Ollama)

rem v5.5: скачать vision-модель для «Слепой охоты» и ИИ-зрения без браузера.
rem Запуск: model.bat            - qwen3-vl:8b (лучший выбор)
rem         model.bat qwen3-vl:4b - лёгкая модель для ПК с 8 ГБ ОЗУ
rem То же самое есть в программе: Настройки - ИИ-зрение - «Скачать модель».

set "MODEL=%~1"
if "%MODEL%"=="" set "MODEL=qwen3-vl:8b"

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

echo.
echo Скачиваю модель %MODEL% (3-6 ГБ, прерванное скачивание продолжится с того же места)...
echo.
"%OLLAMA%" pull %MODEL%
if errorlevel 1 (
  echo.
  echo [!] Не удалось скачать %MODEL%. Проверьте интернет и название модели, затем повторите.
  pause
  exit /b 1
)

echo.
echo [OK] Модель %MODEL% скачана.
echo      В программе: Настройки - ИИ-зрение - «Включить эту модель» (или «Скачать модель» включит её сама).
echo.
pause
