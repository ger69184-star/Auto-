"""
Точка запуска Auto-Avito.
Корректно настраивает консоль Windows (без битых ANSI-символов ←[32m),
при запуске из start.bat автоматически открывает браузер на http://localhost:8000.
"""
import os
import socket
import sys
import threading
import time
import webbrowser

if sys.version_info < (3, 10):  # noqa: UP036 — понятное сообщение вместо SyntaxError на старом Python
    print("=" * 60)
    print(f"  Нужен Python 3.10 или новее, а установлен {sys.version.split()[0]}.")
    print("  Скачайте свежий Python: https://www.python.org/downloads/")
    print("  (при установке поставьте галочку «Add Python to PATH»), затем удалите папку .venv")
    print("=" * 60)
    sys.exit(1)

import uvicorn  # noqa: E402

from app import __version__  # noqa: E402


def _setup_windows_console() -> bool:
    """Включает поддержку цветов в Windows cmd.exe; если не поддерживается — отключает цвет, чтобы не было ←[32m."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            if kernel32.SetConsoleMode(handle, mode.value | 0x0004):
                return True
    except Exception:
        pass
    return False


def _port_busy(port: int) -> bool:
    """True, если порт уже занят (например, Auto-Avito уже открыт в другом окне)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _open_browser_later(url: str, port: int) -> None:
    # v3.5: открываем браузер, когда сервер реально начал слушать порт (а не через фиксированные 1.5 с)
    for _ in range(60):
        if _port_busy(port):
            break
        time.sleep(0.25)
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    use_colors = _setup_windows_console()
    port = int(os.getenv("PORT", "8000"))
    url = f"http://localhost:{port}"

    if _port_busy(port):
        print("=" * 60)
        print(f"  Порт {port} уже занят — похоже, Auto-Avito уже запущен.")
        print(f"  Открываю {url}. Чтобы запустить на другом порту: set PORT=8010")
        print("=" * 60)
        if os.getenv("AUTO_OPEN_BROWSER", "0") == "1":
            webbrowser.open(url)
        sys.exit(0)

    print("=" * 60)
    print(f"  Auto-Avito {__version__} запущен -> {url}")
    print("  Не закрывайте это окно во время работы с приложением.")
    print("=" * 60)

    # v5.7: по умолчанию сервер слушает только этот компьютер — у API нет пароля, а в настройках лежит токен
    # Telegram-бота. Открыть программу с телефона по Wi-Fi: set HOST=0.0.0.0 перед start.bat
    host = (os.getenv("HOST") or "127.0.0.1").strip() or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"  ВНИМАНИЕ: HOST={host} — программа доступна другим устройствам в вашей сети.")

    if os.getenv("AUTO_OPEN_BROWSER", "0") == "1":
        threading.Thread(target=_open_browser_later, args=(url, port), daemon=True).start()

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=False,
        use_colors=use_colors,
        access_log=False,
    )
