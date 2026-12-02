@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

title Auto-Avito — Автообновление с GitHub

echo ============================================================
echo   Auto-Avito: обновление кода с сохранением вашей базы data\
echo ============================================================

if exist ".git" (
    where git >nul 2>nul
    if %errorlevel% equ 0 (
        echo Обновляем через Git...
        git fetch origin arena/937230a2-auto
        git reset --hard origin/arena/937230a2-auto
        if exist ".venv\deps.stamp" del /q ".venv\deps.stamp"
        echo.
        echo [ГОТОВО] Код успешно обновлён! Ваша папка data\ сохранена.
        echo Запускайте start.bat.
        pause
        exit /b 0
    )
)

echo Git не обнаружен или проект скачан ZIP-архивом — скачиваем свежий архив через PowerShell...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; " ^
  "$zip = Join-Path $env:TEMP 'auto_avito_upd.zip'; " ^
  "$ext = Join-Path $env:TEMP 'auto_avito_upd_dir'; " ^
  "if (Test-Path $ext) { Remove-Item $ext -Recurse -Force }; " ^
  "Invoke-WebRequest -Uri 'https://codeload.github.com/ger69184-star/Auto-/zip/refs/heads/arena/937230a2-auto' -OutFile $zip; " ^
  "Expand-Archive -Path $zip -DestinationPath $ext -Force; " ^
  "$src = Get-ChildItem -Path $ext -Directory | Select-Object -First 1; " ^
  "foreach ($item in @('app','frontend','run.py','requirements.txt','README.md','start.bat')) { " ^
  "  $p = Join-Path $src.FullName $item; " ^
  "  if (Test-Path $p) { Copy-Item -Path $p -Destination . -Recurse -Force } " ^
  "}; " ^
  "Remove-Item $zip -Force -ErrorAction SilentlyContinue; " ^
  "Remove-Item $ext -Recurse -Force -ErrorAction SilentlyContinue;"

if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось скачать обновление. Проверьте подключение к интернету.
    pause
    exit /b 1
)

if exist ".venv\deps.stamp" del /q ".venv\deps.stamp"
echo.
echo [ГОТОВО] Свежая версия установлена! База данных и куки в папке data\ сохранены.
echo Теперь запустите start.bat.
pause
