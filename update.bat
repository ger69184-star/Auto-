@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

title Auto-Avito — Автообновление с GitHub

rem v5.8: обновления — из официального репозитория github.com/ger69184-star/Auto-, рабочая ветка arena/937230a2-auto
set "BRANCH=arena/937230a2-auto"
set "ZIP_URL=https://codeload.github.com/ger69184-star/Auto-/zip/refs/heads/%BRANCH%"

echo ============================================================
echo   Auto-Avito: обновление кода с сохранением вашей базы data\
echo ============================================================

rem v3.5: проверки "if errorlevel" вне скобок (раньше %%errorlevel%% внутри блока раскрывался
rem заранее, и ошибка git не замечалась). Сбой git -> автоматически пробуем ZIP-архив.
if not exist ".git" goto :zip_update
where git >nul 2>nul
if errorlevel 1 goto :zip_update

echo Обновляем через Git...
rem v5.8: FETCH_HEAD — работает и в старых копиях, склонированных только с веткой main
git fetch origin %BRANCH%
if errorlevel 1 goto :git_fail
git reset --hard FETCH_HEAD
if errorlevel 1 goto :git_fail
if exist ".venv\deps.stamp" del /q ".venv\deps.stamp"
echo.
echo [ГОТОВО] Код успешно обновлён! Ваша папка data\ сохранена.
echo Запускайте start.bat.
pause
exit /b 0

:git_fail
echo [!] Git не смог обновиться — пробуем скачать ZIP-архив...

:zip_update
echo Скачиваем свежий архив через PowerShell...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; " ^
  "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; " ^
  "$zip = Join-Path $env:TEMP 'auto_avito_upd.zip'; " ^
  "$ext = Join-Path $env:TEMP 'auto_avito_upd_dir'; " ^
  "if (Test-Path $ext) { Remove-Item $ext -Recurse -Force }; " ^
  "Invoke-WebRequest -UseBasicParsing -Uri '%ZIP_URL%' -OutFile $zip; " ^
  "Expand-Archive -Path $zip -DestinationPath $ext -Force; " ^
  "$src = Get-ChildItem -Path $ext -Directory | Select-Object -First 1; " ^
  "if (-not (Test-Path (Join-Path $src.FullName 'app'))) { throw 'archive has no app folder' }; " ^
  "foreach ($item in @('app','frontend','tests','run.py','requirements.txt','README.md','CHANGELOG.md','LICENSE','start.bat','model.bat','pyproject.toml','.gitignore','.gitattributes','.editorconfig')) { " ^
  "  $p = Join-Path $src.FullName $item; " ^
  "  if (Test-Path $p) { " ^
  "    if (Test-Path $p -PathType Container) { " ^
  "      New-Item -ItemType Directory -Force -Path $item | Out-Null; " ^
  "      Copy-Item -Path (Join-Path $p '*') -Destination $item -Recurse -Force " ^
  "    } else { Copy-Item -Path $p -Destination . -Force } " ^
  "  } " ^
  "}; " ^
  "$u = Join-Path $src.FullName 'update.bat'; " ^
  "if (Test-Path $u) { Copy-Item -Path $u -Destination 'update.bat.new' -Force }; " ^
  "Remove-Item $zip -Force -ErrorAction SilentlyContinue; " ^
  "Remove-Item $ext -Recurse -Force -ErrorAction SilentlyContinue;"
if errorlevel 1 goto :zip_fail

if exist ".venv\deps.stamp" del /q ".venv\deps.stamp"
echo.
echo [ГОТОВО] Свежая версия установлена! База данных и куки в папке data\ сохранены.
echo Теперь запустите start.bat.
pause
rem Сам update.bat заменяем последней строкой (cmd читает .bat построчно — безопасно только так)
if exist "update.bat.new" (copy /y "update.bat.new" "update.bat" >nul & del /q "update.bat.new" & exit /b 0)
exit /b 0

:zip_fail
echo [ОШИБКА] Не удалось скачать обновление. Проверьте подключение к интернету.
pause
exit /b 1
